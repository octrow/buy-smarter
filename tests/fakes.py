"""Shared test doubles."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from market_sources.base import RawOffer, RawProduct

from buysmarter.capabilities import REGISTRY
from buysmarter.capabilities.flow import ActiveCapabilities, activate
from buysmarter.knowledge.ingredients import ActiveSubstance, IngredientBook
from buysmarter.knowledge.profile import COMPOSITION, CapabilitySetting, ResolvedProfile
from buysmarter.ranking.models import QueryConstraints, RankHooks


def composition_profile(book: IngredientBook | None = None) -> ResolvedProfile:
    """A profile with composition on (adapalene by default)."""
    book = book or IngredientBook(substances=[ActiveSubstance(canonical="адапален")])
    params = {"ingredient_book": book.model_dump(mode="json")}
    return ResolvedProfile(
        slug="test", capabilities={COMPOSITION: CapabilitySetting(params=params)}
    )


def capability_hooks(
    constraints: QueryConstraints, profile: ResolvedProfile | None = None
) -> RankHooks:
    """What the flow hands ``rank()`` for this profile (none by default) and constraints."""
    profile = profile or ResolvedProfile(slug="test")
    return activate(REGISTRY, profile, constraints, query="", use_llm=False).rank_hooks()


def judging(active: ActiveCapabilities) -> list[str]:
    """The capabilities on for a query that judge offers: the default-on switches left out."""
    return [cap.name for cap, _ in active.items if not cap.default_on]


def composition_hooks(constraints: QueryConstraints) -> RankHooks:
    """What the flow hands ``rank()`` for a composition category and these constraints."""
    return capability_hooks(constraints, composition_profile())


@dataclass
class FakeSource:
    """In-memory marketplace: per-query cards (``main`` otherwise), specs and offers."""

    name: str
    main: list[RawProduct]
    by_query: dict[str, list[RawProduct]] = field(default_factory=dict)
    spec_map: dict[str, dict[str, str]] = field(default_factory=dict)
    offer_map: dict[str, list[RawOffer]] = field(default_factory=dict)
    searched: list[str] = field(default_factory=list)

    async def search(self, query: str, city: str | None = None) -> list[RawProduct]:
        self.searched.append(query)
        return list(self.by_query.get(query, self.main))

    async def specs(self, product_id: str) -> dict[str, str]:
        return dict(self.spec_map.get(product_id, {}))

    async def offers(self, product_id: str) -> list[RawOffer]:
        return list(self.offer_map.get(product_id, []))

    async def reviews(self, product_id: str) -> list[Any]:
        return []


_KASPI_SAMPLES = Path(__file__).parent / "samples" / "kaspi"
_KASPI_URL = httpx.Request("GET", "https://kaspi.kz/yml/product-view/pl/filters")
SPORTS = ":category:Sports and outdoors"
CAR_GOODS = ":category:Car goods"
CAMPING = ":category:Camping and hiking"
FISHING = ":category:Fishing equipment"


def _kaspi_sample(name: str) -> dict[str, Any]:
    return json.loads((_KASPI_SAMPLES / name).read_text())


class FakeKaspiCatalog:
    """Kaspi's catalog from saved responses: the tree of two top sections and one page of cards.

    ``calls`` is every request as ``(section code, page)``; ``urls`` is where the pages of cards
    were asked. Pages from ``full_pages`` on carry three cards, which ends a section.
    ``fail_on`` answers 429 for that section; ``reverse`` turns the popular order around;
    ``answer``, when set, is what every page of cards answers (an exception is raised).
    ``offers`` answers a product's sellers: one seller at the card's own price, or at
    ``offer_prices[product id]`` (``None``: no seller); ``offers_answer`` replaces every answer
    (an exception is raised), ``fail_on = "offers"`` answers 429. ``offer_calls`` is every
    product asked about.
    """

    city = "750000000"

    def __init__(
        self, *, full_pages: int = 99, fail_on: str | None = None, reverse: bool = False
    ) -> None:
        self.calls: list[tuple[str, int]] = []
        self.urls: set[str] = set()
        self.full_pages = full_pages
        self.fail_on = fail_on
        self.reverse = reverse
        self.answer: Any = None
        self.http = self  # the pages of cards go through the client's own HTTP
        self.trees = {
            "": _kaspi_sample("tree_root.json"),
            SPORTS: _kaspi_sample("tree_sports.json"),
            CAR_GOODS: _kaspi_sample("tree_car_goods.json"),
        }
        self.cards = _kaspi_sample("section_page.json")["data"]  # a saved `pl/results` answer
        self.offer_prices: dict[str, float | None] = {}
        self.offers_answer: Any = None
        self.offer_calls: list[str] = []

    async def search(
        self,
        query: str,
        page: int = 0,
        sort: str = "relevance",
        budget: int | None = None,
        filters: str = "",
    ) -> Any:
        """The tree: the top sections, or one top section two levels down."""
        self.calls.append((filters, page))
        return self.trees[filters]

    async def get_json(self, url: str, *, params: dict[str, Any], **_: Any) -> Any:
        """A page of a section's cards; ``q`` is the price bucket, then the section code."""
        price, _, name = params["q"].partition(":category:")
        assert price == ":price:до 10 000 т", params["q"]
        code, page = f":category:{name}", params["page"]
        self.calls.append((code, page))
        self.urls.add(url)
        if code == self.fail_on:
            response = httpx.Response(429, request=_KASPI_URL)
            raise httpx.HTTPStatusError("429", request=_KASPI_URL, response=response)
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is not None:
            return self.answer
        cards = self.cards if page < self.full_pages else self.cards[:3]
        # A digit after the id makes every page its own twelve products.
        cards = [{**card, "id": f"{card['id']}{page}"} for card in cards]
        return {"data": cards[::-1] if self.reverse else cards, "promotedCards": None}

    async def offers(self, product_id: str) -> Any:
        """A product's sellers, in the shape of the saved `offer-view/offers` answer."""
        self.offer_calls.append(product_id)
        if self.fail_on == "offers":
            response = httpx.Response(429, request=_KASPI_URL)
            raise httpx.HTTPStatusError("429", request=_KASPI_URL, response=response)
        if isinstance(self.offers_answer, Exception):
            raise self.offers_answer
        if self.offers_answer is not None:
            return self.offers_answer
        # A card's id is the sample's id and the digit of its page.
        own = {card["id"]: card["unitPrice"] for card in self.cards}[product_id[:-1]]
        price = self.offer_prices.get(product_id, own)
        (seller,) = _kaspi_sample("offers.json")["offers"]
        return {"offers": [] if price is None else [{**seller, "price": price}]}

    async def aclose(self) -> None:
        pass


def jev_scores(
    score_of: Callable[[Any], float], calls: list[list[Any]] | None = None
) -> Callable[..., Any]:
    """A stand-in for a module's ``system_one`` asked one question per item of the state's one list.

    ``score_of`` gives an item its answer, under the key of the question's type (``noul``,
    ``score``); ``calls`` collects the list of every request.
    """

    async def system_one(state: dict[str, Any], questions: dict[str, Any]) -> dict[str, Any]:
        (items,) = [value for value in state.values() if isinstance(value, list)]
        if calls is not None:
            calls.append(items)
        assert list(questions) == [f"q{i}" for i in range(len(items))]
        return {
            key: {asked["type"]: score_of(item)}
            for (key, asked), item in zip(questions.items(), items, strict=True)
        }

    return system_one


_OZON_SAMPLES = Path(__file__).parent / "samples" / "ozon"
OZON_LINK = "https://ozon.kz/category/elektronika-15500/?currency_price=3.000%3B5000.000&page=3"
OZON_CODE = "/category/elektronika-15500/?currency_price=3.000%3B5000.000"


class FakeOzonBrowser:
    """Ozon's composer-api from saved answers of one section (live, 2026-12-03).

    The section's own path answers its first 8 cards, every later path the next 8, the last
    one with no ``nextPage`` after ``answers`` of them. ``calls`` is every path asked;
    ``fail_on`` (an index into ``calls``) raises ``OzonBlocked`` there. ``closed`` after aclose.
    """

    def __init__(self, *, answers: int = 99, fail_on: int | None = None) -> None:
        self.first = json.loads((_OZON_SAMPLES / "section_first.json").read_text())
        self.next = json.loads((_OZON_SAMPLES / "section_next.json").read_text())
        self.answers = answers
        self.fail_on = fail_on
        self.calls: list[str] = []
        self.closed = False

    async def fetch_json(self, path: str) -> dict[str, Any]:
        from market_sources.ozon.browser import OzonBlocked

        self.calls.append(path)
        if self.fail_on == len(self.calls) - 1:
            raise OzonBlocked(403, path)
        if len(self.calls) == 1:
            return self.first
        payload = dict(self.next)
        # The saved follow-up answer, shifted so each one is new cards.
        grid_key = next(k for k in payload["widgetStates"] if k.startswith("tileGridDesktop"))
        grid = json.loads(payload["widgetStates"][grid_key])
        for item in grid["items"]:
            item["sku"] = f"{item['sku']}{len(self.calls)}"
        payload["widgetStates"] = {**payload["widgetStates"], grid_key: json.dumps(grid)}
        payload["nextPage"] = "" if len(self.calls) >= self.answers else f"/next/{len(self.calls)}"
        return payload

    async def aclose(self) -> None:
        self.closed = True


class FakeOzonProduct:
    """Ozon's product pages from one saved page (live, 2026-10). ``prices`` overrides the price
    by sku, ``None`` taking the product off sale; ``fail_on`` (an index into ``calls``) raises
    ``OzonBlocked`` there. ``calls`` is every path asked, ``closed`` after aclose. The delivery
    widget answers ``delivery`` as its date line; ``posts`` is every widget path asked."""

    def __init__(self, *, fail_on: int | None = None) -> None:
        self.page = json.loads((_OZON_SAMPLES / "product.json").read_text())
        self.prices: dict[str, int | None] = {}
        self.fail_on = fail_on
        self.calls: list[str] = []
        self.delivery = "Завтра"
        self.posts: list[str] = []
        self.closed = False

    async def post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.posts.append(path)
        lines = [
            {"type": "text", "content": "Курьером Ozon"},
            {"type": "text", "content": self.delivery},
        ]
        return {"state": {"sections": [{"descriptionRs": lines}]}}

    async def fetch_json(self, path: str) -> dict[str, Any]:
        from market_sources.ozon.browser import OzonBlocked

        self.calls.append(path)
        if self.fail_on == len(self.calls) - 1:
            raise OzonBlocked(403, path)
        sku = path.strip("/").rsplit("/", 1)[-1]
        if sku not in self.prices:
            return self.page
        states = dict(self.page["widgetStates"])
        key = next(k for k in states if k.startswith("webPrice-"))
        price = json.loads(states[key])
        new = self.prices[sku]
        price.update(isAvailable=new is not None, price=f"{new or 0} ₸", cardPrice=None)
        states[key] = json.dumps(price)
        return {**self.page, "widgetStates": states}

    async def aclose(self) -> None:
        self.closed = True
