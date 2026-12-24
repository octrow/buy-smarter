"""Ozon sections on the gift showcase: ozon.kz links the user added, walked like Kaspi's sections.

There is no tree: a section is one link (a category or a search, with its price range), its
``code`` the site path without paging. One composer-api answer carries 8 cards; ``page=N`` jumps
a whole site page and skips the cards between, so the walk follows each answer's own
``nextPage`` (live check of 2026-12-03, docs/tasks/2026-12-03-ozon-showcase.md).
Terms (Catalog section, Catalog walk): CONTEXT.md.
"""

import asyncio
import json
import random
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from market_sources.base import RawOffer, RawProduct
from market_sources.ozon.browser import OzonBrowser, OzonError, OzonSessionExpired
from market_sources.ozon.parse import _widget, parse_offer, parse_search
from market_sources.ozon.source import OzonSource, product_path
from pydantic import BaseModel, Field

from buysmarter.config import get_settings
from buysmarter.db import repo
from buysmarter.db.base import async_session, utcnow
from buysmarter.db.models import CatalogSection
from buysmarter.services import catalog_walk as walk
from buysmarter.services.ozon_browser import channel, search_browser, set_aside_session

SOURCE = "ozon"
HOSTS = frozenset({"ozon.kz", "www.ozon.kz"})
# The site's paging state: dropped from a link, the walk follows the answers' own nextPage.
PAGING_PARAMS = frozenset(
    {
        "page",
        "layout_page_index",
        "layout_container",
        "paginator_token",
        "search_page_state",
        "start_page_id",
    }
)
CODE_LIMIT = 256  # CatalogSection.code
PAUSE_S = (2.0, 4.0)  # between two answers of a walk: a browser is easier to spot than HTTP
NO_BROWSER = "нет браузера для Ozon, проверка: buysmarter doctor"
# Products the user picked by hand (`gifts import`): a section of its own, never walked.
PICKED_CODE = "/picked"
PICKED_TITLE = "Ozon: отобрано вручную"
PICKED_MARK = 3  # a hand-picked product is a ready positive example
# A product link of any Ozon site (the sku is the same on all), the sku the slug's last number.
PRODUCT_LINK = re.compile(r"ozon\.[a-z]+/product/(?:[\w-]*-)?(\d+)(?![\w-])")


class BadLink(ValueError):
    """The text is not an ozon.kz link to a list of cards; the message says why, in Russian."""


class OzonUnavailable(Exception):
    """No browser to open Ozon with on this machine."""


def section_code(link: str) -> str:
    """The site path of an ozon.kz category or search link, its paging left out."""
    parts = urlsplit(link.strip())
    if parts.hostname not in HOSTS:
        raise BadLink("нужна ссылка на ozon.kz")
    if parts.path in ("", "/") or parts.path.startswith("/product/"):
        raise BadLink("нужна ссылка на раздел или поиск, не на товар")
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in PAGING_PARAMS]
    code = parts.path + (f"?{urlencode(query)}" if query else "")
    if len(code) > CODE_LIMIT:
        raise BadLink(f"ссылка длиннее {CODE_LIMIT} знаков")
    return code


def _price_range(value: str | None) -> str:
    """Ozon's ``currency_price=3000.000;5000.000`` as «3 000–5 000 ₸»; "" without one."""
    try:
        low, high = (int(float(part)) for part in (value or "").split(";"))
    except ValueError:
        return ""
    return f"{low:,}–{high:,} ₸".replace(",", " ")


def section_title(code: str, heading: str | None) -> str:
    """«Ozon: Электроника, 3 000–5 000 ₸» or «Ozon: «mijia»»: the page heading or the search
    phrase, then the price range of the link."""
    query = dict(parse_qsl(urlsplit(code).query))
    text = query.get("text")
    name = f"«{text}»" if text else heading or code
    price = _price_range(query.get("currency_price"))
    return f"Ozon: {name}" + (f", {price}" if price else "")


def next_path(payload: dict[str, Any]) -> str | None:
    """Where the next 8 cards are: the answer's own ``nextPage`` (the follow-up answers), else
    the one in the first answer's ``infiniteVirtualPaginator`` widget."""
    if isinstance(payload.get("nextPage"), str):
        return payload["nextPage"] or None
    for key, state in (payload.get("widgetStates") or {}).items():
        if key.startswith("infiniteVirtualPaginator"):
            try:
                return json.loads(state).get("nextPage") or None
            except (TypeError, ValueError, AttributeError):
                return None
    return None


@contextmanager
def _browser_failures() -> Iterator[None]:
    """Playwright's own errors (a dropped connection) as ``OzonError``, which stops the work
    cleanly: `market_sources` lets them through as they are."""
    from playwright.async_api import Error  # the `browser` extra: only where a browser runs

    try:
        yield
    except Error as exc:
        raise OzonError(f"browser failure: {exc}") from exc


class ShowcaseOzon(OzonBrowser):
    """Ozon for the showcase. A saved session Ozon rejects is set aside and the page asked again
    without it, on the browser that passes anonymously, as the search does (``_collect_ozon``)."""

    async def post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        with _browser_failures():
            return await super().post_json(path, payload)

    async def fetch_json(self, path: str, retries: int = 1) -> dict[str, Any]:
        with _browser_failures():
            payload = await self._fetch(path, retries)
        if not isinstance(payload, dict):  # `OzonSource` reads it as a page without a check
            raise walk.UnexpectedAnswer(f"not a page for {path}")
        return payload

    async def _fetch(self, path: str, retries: int) -> dict[str, Any]:
        try:
            return await super().fetch_json(path, retries=retries)
        except OzonSessionExpired:
            set_aside_session()
            browser = search_browser()
            if browser is None:  # only Chrome, which needs a session: run `ozon-setup`
                raise
            await self.aclose()
            self.state_path, self.channel = None, channel(browser)
            return await super().fetch_json(path, retries=retries)


def open_browser() -> OzonBrowser | None:
    """Ozon on the browser searches use; ``None`` when none starts here."""
    browser = search_browser()
    if browser is None:
        return None
    return ShowcaseOzon(base_url=get_settings().ozon_base_url, channel=channel(browser))


async def _answer(browser: Any, path: str) -> dict[str, Any]:
    payload = await browser.fetch_json(path)
    if not isinstance(payload, dict):
        raise walk.UnexpectedAnswer(f"not a page for {path}")
    return payload


async def stored_sections() -> list[CatalogSection]:
    """The Ozon sections the user added, in the order they were added."""
    async with async_session() as session:
        return await repo.list_sections(session, SOURCE)


async def add_section(link: str, browser: Any | None = None) -> CatalogSection:
    """Store the link as an Ozon section of the default priority, named by its first answer.

    A link whose page holds no cards is refused: it would walk to nothing every week.
    """
    code = section_code(link)
    own = browser is None
    browser = browser or open_browser()
    if browser is None:
        raise OzonUnavailable(NO_BROWSER)
    try:
        payload = await _answer(browser, code)
    finally:
        if own:
            await browser.aclose()
    async with async_session() as session:
        await repo.upsert_sections(session, SOURCE, [section_node(code, payload)])
    return next(s for s in await stored_sections() if s.code == code)


def section_node(code: str, payload: dict[str, Any]) -> walk.SectionNode:
    """The section a link's first answer describes; an answer with no cards is refused."""
    if not parse_search(payload):
        raise BadLink("на странице по ссылке нет карточек")
    heading = (payload.get("seo") or {}).get("h1")
    title = section_title(code, heading if isinstance(heading, str) else None)
    return walk.SectionNode(
        code=code,
        title=title,
        parent_code=None,
        path=[title],
        level=1,
        count=0,  # Ozon does not say how many goods a link holds
        auto_priority=walk.DEFAULT_PRIORITY,
    )


class ImportResult(BaseModel):
    """`gifts import`: the titles stored, the skus whose page held no product on sale, and why
    Ozon stopped the import (the rest of the links then wait for the next run)."""

    links: int = 0
    saved: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    error: str | None = None


def product_skus(text: str) -> list[str]:
    """The skus of every Ozon product link in ``text``, once each, in the text's order."""
    return list(dict.fromkeys(PRODUCT_LINK.findall(text)))


def product_title(sku: str, payload: dict[str, Any]) -> str:
    """The product page's heading; an answer without one is no product page (an anti-bot page, a
    redirect) and raises ``UnexpectedAnswer``."""
    title = (_widget(payload, "webProductHeading") or {}).get("title")
    if not isinstance(title, str) or not title:
        raise walk.UnexpectedAnswer(f"no product page for {sku}")
    return title


async def product_offers(browser: Any, sku: str) -> list[RawOffer]:
    """The product's offer now, with its delivery date; none when it is not on sale.

    No price on an answer that is no product page stops the refresh: read as "nobody sells it",
    an anti-bot page would put the whole shortlist out of stock.
    """
    source = OzonSource(browser, delivery=True)
    offers = await source.offers(sku)
    if not offers:
        product_title(sku, await source._product(sku))  # the page just read, from its cache
    return [offer for offer in offers if offer.in_stock and offer.price > 0]


def product_card(sku: str, payload: dict[str, Any]) -> RawProduct | None:
    """The product a product page shows; ``None`` when it is not on sale (no price).

    A page that is no product page stops the import, as an unreadable answer stops a walk.
    """
    title = product_title(sku, payload)
    offer = parse_offer(payload, sku)
    if offer is None or not offer.in_stock:
        return None
    gallery = _widget(payload, "webGallery") or {}
    images = [i["src"] for i in gallery.get("images") or [] if isinstance(i, dict) and i.get("src")]
    return RawProduct(
        source=SOURCE,
        product_id=sku,
        title=title,
        price=offer.price,
        url=f"{get_settings().ozon_base_url}{product_path(sku)}",
        image_url=images[0] if images else None,
        image_urls=images,
    )


async def import_products(text: str, browser: Any | None = None) -> ImportResult:
    """`gifts import`: every Ozon product link in ``text`` as a card of the picked section with
    gift mark 3. A block stops the import; the cards stored so far stay."""
    skus = product_skus(text)
    result = ImportResult(links=len(skus))
    if not skus:
        return result
    own = browser is None
    browser = browser or open_browser()
    if browser is None:
        return result.model_copy(update={"error": NO_BROWSER})
    try:
        section = await _picked_section()
        for index, sku in enumerate(skus):
            if index:
                await asyncio.sleep(random.uniform(*PAUSE_S))
            try:
                product = product_card(sku, await _answer(browser, product_path(sku)))
            except walk.WALK_ERRORS as exc:
                result.error = walk.failure(exc)
                break
            if product is None:
                result.skipped.append(sku)
                continue
            async with async_session() as session:
                card = await repo.save_card(session, section.id, product, index, None)
                await repo.set_gift_marks(session, [card.id], PICKED_MARK)
            result.saved.append(product.title)
    finally:
        if own:
            await browser.aclose()
    return result


async def _picked_section() -> CatalogSection:
    """The section of the hand-picked products, added on the first import; priority 0 (no walk)."""
    node = walk.SectionNode(
        code=PICKED_CODE,
        title=PICKED_TITLE,
        parent_code=None,
        path=[PICKED_TITLE],
        level=1,
        count=0,
        auto_priority=0,
    )
    async with async_session() as session:
        await repo.upsert_sections(session, SOURCE, [node])
    return next(s for s in await stored_sections() if s.code == PICKED_CODE)


async def collect(
    plan: list[CatalogSection],
    on_section: Callable[[walk.SectionWalk], None] | None = None,
    browser: Any | None = None,
) -> walk.WalkResult:
    """Walk the planned Ozon sections (``catalog_walk.planned`` of ``stored_sections``).

    The browser starts only when a section is due; without one the walk stops at the first.
    The picked section has no page to walk: it is left out even at a priority the user gave it.
    """
    plan = [s for s in plan if s.code != PICKED_CODE]
    due = [s for s in plan if not walk.is_fresh(s)]
    if not due:
        return walk.WalkResult(fresh=len(plan))
    own = browser is None
    browser = browser or open_browser()
    if browser is None:
        return walk.WalkResult(
            fresh=len(plan) - len(due), stopped_at=due[0].title, error=NO_BROWSER
        )

    async def walk_one(section: CatalogSection, pages: int) -> walk.SectionWalk:
        return await _walk_section(browser, section, pages)

    try:
        return await walk.walk_sections(plan, plan, walk_one, on_section)
    finally:
        if own:
            await browser.aclose()


async def _walk_section(browser: Any, section: CatalogSection, pages: int) -> walk.SectionWalk:
    """Follow the section's answers for up to ``pages`` of them and store every card.

    A first answer that is no page at all (no widgets, no heading) stops the walk: read as "no
    cards", it would mark the section as walked for a week. A real page without cards is a link
    whose goods ran out: walked, or it would keep the sections after it from ever being reached.
    """
    saved: set[str] = set()
    requests = 0
    started = utcnow()
    path: str | None = section.code
    async with async_session() as session:
        while path and requests < pages:
            if requests:
                await asyncio.sleep(random.uniform(*PAUSE_S))
            payload = await _answer(browser, path)
            products = parse_search(payload)
            # ponytail: the first answer only; how a list's last answer looks is not known, so a
            # stub in the middle still ends the section early.
            if not (requests or products or payload.get("widgetStates") or payload.get("seo")):
                raise walk.UnexpectedAnswer(f"no page for {path}")
            requests += 1
            for product in products:
                if product.product_id in saved:
                    continue
                await repo.save_card(session, section.id, product, len(saved), None)
                saved.add(product.product_id)
            path = next_path(payload)
        await repo.mark_section_collected(session, section.id, started)
    return walk.SectionWalk(title=section.title, cards=len(saved), requests=requests)
