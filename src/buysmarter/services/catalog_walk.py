"""Catalog walk: the popular cards of Kaspi's catalog sections under a price cap (gift showcase).

No search phrase and no request stand behind it. The tree of catalog sections is read from
Kaspi's own answers, every section has a priority, and a walk stores the cards of the sections it
reaches: the product, a price snapshot, the section and the place in the popular order.
Terms (Catalog section, Catalog walk, Section priority, Card): CONTEXT.md.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
from market_sources.cities import kaspi_city_id
from market_sources.kaspi.client import BASE_URL, DEFAULT_CITY, PRICE_BUCKETS, KaspiClient
from market_sources.kaspi.parse import parse_search
from market_sources.playwright_session import BrowserSessionError
from pydantic import BaseModel, Field

from buysmarter.config import get_settings
from buysmarter.db import repo
from buysmarter.db.base import async_session, utcnow
from buysmarter.db.models import CatalogSection
from buysmarter.llm import gift_appeal
from buysmarter.memory import prefs
from buysmarter.memory.prefs import GIFT_TASTE
from buysmarter.services.recommend import resolve_city

logger = logging.getLogger(__name__)

SOURCE = "kaspi"
PAGE_SIZE = 12  # cards on one page of a section
PAGES_BY_PRIORITY = {0: 0, 1: 2, 2: 5, 3: 20}
DEFAULT_PRIORITY = 2
# A section holding more goods than this gives way to its subsections.
DESCENT_THRESHOLD = 50_000
MAX_LEVEL = 3
# The top of Kaspi's lowest price bucket ("до 10 000 т"): the only one a walk asks so far.
PRICE_CAP = 10_000
FRESH_FOR = timedelta(days=7)
PATH_SEPARATOR = gift_appeal.PATH_SEPARATOR
# The site's own paging of a section. `KaspiClient.search` asks `pl/filters`, which carries the
# tree but answers 400 from the third page on (live, 2026-12-02); both give the same cards in the
# same order for the same page.
RESULTS_URL = f"{BASE_URL}/yml/product-view/pl/results"
# Автозапчасти, Автохимия и автокосметика, Защита и внешний тюнинг: priority 0 from the start.
SKIPPED_BY_DEFAULT = frozenset(
    {
        ":category:Replacement parts",
        ":category:Car chemistry and car care products",
        ":category:Protection and exterior tuning",
    }
)


@dataclass(frozen=True)
class SectionNode:
    """A catalog section as Kaspi's tree gives it."""

    code: str
    title: str
    parent_code: str | None
    path: list[str]
    level: int
    count: int
    auto_priority: int


class UnexpectedAnswer(Exception):
    """Kaspi answered 200 with something a walk cannot read: not JSON, or not the known shape.

    It stops the walk like a refusal: an anti-bot page read as "no cards" would mark every
    section as walked for a week.
    """


# What stops a walk or a read of the tree, to go on from the same place later. The Ozon
# browser's errors (a block, an anti-bot page, a lost session) are among them.
WALK_ERRORS = (httpx.HTTPError, UnexpectedAnswer, BrowserSessionError)


class SectionWalk(BaseModel):
    """One walked section: how many cards it gave and how many requests it took.

    ``unrated`` is how many of the section's cards have no gift appeal after the walk.
    """

    title: str
    cards: int
    requests: int
    unrated: int = 0


class JevRun(BaseModel):
    """How many sections or cards Jev was asked about and how many it answered."""

    asked: int = 0
    answered: int = 0


class WalkResult(BaseModel):
    """A walk's outcome; ``stopped_at`` names the section Kaspi refused, the next walk's first."""

    walked: list[SectionWalk] = Field(default_factory=list)
    fresh: int = 0
    stopped_at: str | None = None
    error: str | None = None

    @property
    def unrated(self) -> int:
        """The walked sections' cards left without gift appeal."""
        return sum(w.unrated for w in self.walked)

    @property
    def idle(self) -> bool:
        """No section was walked, skipped as fresh or refused: priority left out all it had."""
        return not (self.walked or self.fresh or self.stopped_at)


async def read_answer(request: Awaitable[Any]) -> Any:
    """The decoded answer; a 200 that is not JSON (an anti-bot or redirect page) stops the walk."""
    try:
        return await request
    except ValueError as exc:
        raise UnexpectedAnswer("not JSON") from exc


def _data(payload: Any) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, dict) else {}


def parse_tree(payload: Any) -> list[SectionNode]:
    """Every section of an answer's ``treeCategory`` down to ``MAX_LEVEL``, parents first."""
    nodes: list[SectionNode] = []

    def visit(raw: Any, parent: SectionNode | None) -> None:
        if not isinstance(raw, dict) or not raw.get("id") or not raw.get("titleRu"):
            return
        code, title = str(raw["id"]), str(raw["titleRu"])
        skipped = code in SKIPPED_BY_DEFAULT or (parent is not None and parent.auto_priority == 0)
        path = [*(parent.path if parent else []), title]
        node = SectionNode(
            code=code,
            title=title,
            parent_code=parent.code if parent else None,
            path=path,
            level=len(path),
            count=max(int(raw.get("count") or 0), 0),
            auto_priority=0 if skipped else DEFAULT_PRIORITY,
        )
        nodes.append(node)
        if node.level < MAX_LEVEL:
            for child in raw.get("items") or []:
                visit(child, node)

    for raw in (_data(payload).get("treeCategory") or {}).get("items") or []:
        visit(raw, None)
    return nodes


def effective_priority(section: CatalogSection, by_code: dict[str, CatalogSection]) -> int:
    """The user's value on the section or the nearest one above it, else the automatic one."""
    node: CatalogSection | None = section
    while node is not None:
        if node.user_priority is not None:
            return node.user_priority
        node = by_code.get(node.parent_code) if node.parent_code else None
    return section.auto_priority


def is_fresh(section: CatalogSection) -> bool:
    """Walked within ``FRESH_FOR``: a walk does not ask the section again."""
    return section.collected_at is not None and utcnow() - section.collected_at < FRESH_FOR


def walk_plan(
    sections: Iterable[CatalogSection], threshold: int = DESCENT_THRESHOLD
) -> list[CatalogSection]:
    """The sections a walk asks, the highest priority first.

    A section holding more goods than ``threshold`` gives way to its subsections; the deepest
    stored level is walked whatever its size. Priority 0 leaves a section out.
    """
    rows = list(sections)
    by_code = {s.code: s for s in rows}
    parents = {s.parent_code for s in rows}

    def descended(section: CatalogSection) -> bool:
        return section.count > threshold and section.code in parents

    def reached(section: CatalogSection) -> bool:
        parent = by_code.get(section.parent_code) if section.parent_code else None
        return parent is None or (descended(parent) and reached(parent))

    walked = [s for s in rows if reached(s) and not descended(s)]
    walked = [s for s in walked if effective_priority(s, by_code) > 0]
    return sorted(walked, key=lambda s: -effective_priority(s, by_code))


def find_sections(sections: Iterable[CatalogSection], term: str) -> list[CatalogSection]:
    """The sections ``term`` names: by code, whole path or whole title, else a part of the path."""
    rows = list(sections)
    needle = term.strip().casefold()
    paths = {s.code: PATH_SEPARATOR.join(s.path).casefold() for s in rows}
    # The whole path before the title: two sections may share a title, never a path.
    for exact in (
        [s for s in rows if s.code.casefold() == needle],
        [s for s in rows if paths[s.code] == needle],
        [s for s in rows if s.title.casefold() == needle],
    ):
        if exact:
            return exact
    return [s for s in rows if needle in paths[s.code]]


@asynccontextmanager
async def kaspi_client() -> AsyncIterator[KaspiClient]:
    """A Kaspi client for the user's city, paced as the client paces itself; closed on exit."""
    city, _ = await resolve_city(None, None)
    client = KaspiClient(kaspi_city_id(city) or DEFAULT_CITY, proxy=get_settings().kaspi_proxy)
    try:
        yield client
    finally:
        await client.aclose()


async def load_sections(
    client: KaspiClient, *, refresh: bool = False, cap: int = PRICE_CAP
) -> list[CatalogSection]:
    """The stored tree of catalog sections; read from Kaspi when none is stored or on ``refresh``.

    One request names the top sections, then one per top section: its answer goes two levels
    down. Counts are the goods under ``cap``'s price bucket.
    """
    async with async_session() as session:
        sections = await repo.list_sections(session, SOURCE)
    if sections and not refresh:
        return sections
    root = await read_answer(client.search("", budget=cap - 1))
    tops = [n for n in parse_tree(root) if n.level == 1]
    if not tops:
        raise UnexpectedAnswer("no catalog sections in the answer")
    nodes: dict[str, SectionNode] = {}
    for top in tops:
        payload = await read_answer(client.search("", budget=cap - 1, filters=top.code))
        nodes.update((n.code, n) for n in parse_tree(payload) or [top])
    async with async_session() as session:
        await repo.upsert_sections(session, SOURCE, nodes.values())
    await rate_sections()
    async with async_session() as session:
        return await repo.list_sections(session, SOURCE)


def _skipped_by_default(section: CatalogSection, by_code: dict[str, CatalogSection]) -> bool:
    """The section or one above it is in ``SKIPPED_BY_DEFAULT``."""
    node: CatalogSection | None = section
    while node is not None:
        if node.code in SKIPPED_BY_DEFAULT:
            return True
        node = by_code.get(node.parent_code) if node.parent_code else None
    return False


async def rate_sections() -> JevRun:
    """Ask Jev about every stored section and write the automatic priority from its answer.

    The sections skipped by default keep their 0 and are not asked about; the user's own value
    is never written. A section Jev did not answer for keeps the automatic priority it had.
    """
    async with async_session() as session:
        sections = await repo.list_sections(session, SOURCE)
    by_code = {s.code: s for s in sections}
    asked = [s for s in sections if not _skipped_by_default(s, by_code)]
    taste = await prefs.get(GIFT_TASTE) or ""
    scores = await gift_appeal.section_scores([s.path for s in asked], taste)
    priorities = {
        section.id: gift_appeal.priority_of(score)
        for section, score in zip(asked, scores, strict=True)
        if score is not None
    }
    async with async_session() as session:
        await repo.set_auto_priorities(session, priorities)
    return JevRun(asked=len(asked), answered=len(priorities))


async def rate_cards(section_id: int | None = None, *, rated_too: bool = False) -> JevRun:
    """Ask Jev for the gift appeal of the cards that have none (``rated_too``: of every card, as
    after a new gift taste), of one section or of all. The user's gift marks are not touched."""
    async with async_session() as session:
        cards = await repo.cards_without_appeal(session, section_id, rated_too=rated_too)
    taste = await prefs.get(GIFT_TASTE) or ""
    scores = await gift_appeal.card_scores([title for _, title in cards], taste)
    appeal = {
        card_id: score
        for (card_id, _), score in zip(cards, scores, strict=True)
        if score is not None
    }
    async with async_session() as session:
        await repo.set_gift_appeal(session, appeal)
    return JevRun(asked=len(cards), answered=len(appeal))


def planned(
    sections: list[CatalogSection],
    section: CatalogSection | None = None,
    *,
    threshold: int = DESCENT_THRESHOLD,
    min_priority: int = 1,
) -> list[CatalogSection]:
    """The sections a walk asks, in order: the plan of ``min_priority`` and up, or only
    ``section`` unless it stands at 0."""
    by_code = {s.code: s for s in sections}
    plan = [by_code[section.code]] if section is not None else walk_plan(sections, threshold)
    lowest = 1 if section is not None else min_priority
    return [s for s in plan if effective_priority(s, by_code) >= lowest]


def pending(plan: Iterable[CatalogSection]) -> int:
    """How many of the planned sections a walk will ask: the fresh ones are skipped."""
    return sum(not is_fresh(s) for s in plan)


async def collect(
    client: KaspiClient,
    *,
    section: CatalogSection | None = None,
    cap: int = PRICE_CAP,
    threshold: int = DESCENT_THRESHOLD,
    min_priority: int = 1,
    on_plan: Callable[[int], None] | None = None,
    on_section: Callable[[SectionWalk], None] | None = None,
) -> WalkResult:
    """Walk the plan (or only ``section``), the highest priority first, and store the cards.

    ``min_priority`` narrows the plan only: a named ``section`` is walked unless it stands at 0.
    ``on_plan`` hears once how many sections the walk will ask, ``on_section`` each walked one.
    The rest is ``walk_sections``.
    """
    sections = await load_sections(client, cap=cap)
    plan = planned(sections, section, threshold=threshold, min_priority=min_priority)
    if on_plan is not None:
        on_plan(pending(plan))

    async def walk_one(planned_section: CatalogSection, pages: int) -> SectionWalk:
        return await _walk_section(client, planned_section, pages, cap)

    return await walk_sections(plan, sections, walk_one, on_section)


async def walk_sections(
    plan: list[CatalogSection],
    sections: list[CatalogSection],
    walk_one: Callable[[CatalogSection, int], Awaitable[SectionWalk]],
    on_section: Callable[[SectionWalk], None] | None = None,
) -> WalkResult:
    """Walk each planned section with ``walk_one(section, pages)``, on any marketplace.

    A section walked within ``FRESH_FOR`` is not asked again. When the marketplace refuses or the
    network fails the walk stops there: what is stored stays, and the next walk goes on from that
    section. Jev gives each walked section's cards their gift appeal; once it leaves a card
    without one it is not asked again in this walk (a Jev that is away would cost a timeout per
    section). ``sections`` is the tree the priorities are read from.
    """
    by_code = {s.code: s for s in sections}
    result = WalkResult()
    jev_answers = True
    for section in plan:
        if is_fresh(section):
            result.fresh += 1
            continue
        try:
            walked = await walk_one(
                section, PAGES_BY_PRIORITY[effective_priority(section, by_code)]
            )
        except WALK_ERRORS as exc:
            logger.warning("Catalog walk stopped at %r: %r", section.code, exc)
            result.stopped_at = section.title
            result.error = failure(exc)
            break
        unrated = await _unrated_after(section.id, ask_jev=jev_answers)
        jev_answers = jev_answers and unrated == 0
        walked = walked.model_copy(update={"unrated": unrated})
        result.walked.append(walked)
        if on_section is not None:
            on_section(walked)
    return result


def failure(exc: Exception) -> str:
    """A stop in a few words for the user: "HTTP 429", the kind of network failure, or an answer
    the walk cannot read."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, BrowserSessionError):
        return f"Ozon: {type(exc).__name__}"
    return "непонятный ответ" if isinstance(exc, UnexpectedAnswer) else type(exc).__name__


async def _section_page(
    client: KaspiClient, code: str, page: int, cap: int
) -> list[dict[str, Any]]:
    """One page of a section's popular cards under ``cap``'s price bucket.

    Only the answer's own cards: Kaspi keeps the paid ones apart, in ``promotedCards``.
    """
    # ponytail: the request is built here, on the client's paced HTTP; it belongs in
    # market-sources as `KaspiClient.results()`, move it there at that library's next release.
    price = "".join(f":price:{label}" for low, label in PRICE_BUCKETS if low < cap)
    request = client.http.get_json(
        RESULTS_URL,
        params={
            "text": "",
            "page": page,
            "c": client.city,
            "ui": "d",
            "sort": "relevance",
            "q": price + code,
        },
        referer=f"{BASE_URL}/shop/search/",
        headers={"x-ks-city": client.city, "cookie": f"kaspi.storefront.cookie.city={client.city}"},
    )
    payload = await read_answer(request)
    cards = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(cards, list):
        raise UnexpectedAnswer(f"no list of cards for {code}, page {page}")
    return [card for card in cards if isinstance(card, dict)]


async def _walk_section(
    client: KaspiClient, section: CatalogSection, pages: int, cap: int
) -> SectionWalk:
    """Ask the section's popular pages in turn and store the cards priced at or under ``cap``."""
    saved: set[str] = set()
    requests = 0
    started = utcnow()
    async with async_session() as session:
        for page in range(pages):
            cards = await _section_page(client, section.code, page, cap)
            requests += 1
            for index, card in enumerate(cards):
                # One card at a time: the parser drops a card it cannot read, and the place of
                # the ones after it must not shift.
                product = next(iter(parse_search({"data": {"cards": [card]}})), None)
                if product is None or product.price is None or product.price > cap:
                    continue
                delivery = card.get("deliveryDuration")
                await repo.save_card(
                    session,
                    section.id,
                    product,
                    page * PAGE_SIZE + index,
                    delivery if isinstance(delivery, str) else None,
                )
                saved.add(product.product_id)
            if len(cards) < PAGE_SIZE:
                break
        await repo.mark_section_collected(session, section.id, started)
    return SectionWalk(title=section.title, cards=len(saved), requests=requests)


async def _unrated_after(section_id: int, *, ask_jev: bool) -> int:
    """How many of the section's cards have no gift appeal, once Jev was asked about them.

    Without Jev the walk is as good: the cards stay in the popular order.
    """
    if ask_jev:
        rated = await rate_cards(section_id)
        return rated.asked - rated.answered
    async with async_session() as session:
        return len(await repo.cards_without_appeal(session, section_id))
