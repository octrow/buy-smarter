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
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from market_sources.ozon.browser import OzonBrowser
from market_sources.ozon.parse import parse_search

from buysmarter.config import get_settings
from buysmarter.db import repo
from buysmarter.db.base import async_session, utcnow
from buysmarter.db.models import CatalogSection
from buysmarter.services import catalog_walk as walk
from buysmarter.services.ozon_browser import channel, search_browser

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


def open_browser() -> OzonBrowser | None:
    """Ozon on the browser searches use; ``None`` when none starts here."""
    browser = search_browser()
    if browser is None:
        return None
    return OzonBrowser(base_url=get_settings().ozon_base_url, channel=channel(browser))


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


async def collect(
    plan: list[CatalogSection],
    on_section: Callable[[walk.SectionWalk], None] | None = None,
    browser: Any | None = None,
) -> walk.WalkResult:
    """Walk the planned Ozon sections (``catalog_walk.planned`` of ``stored_sections``).

    The browser starts only when a section is due; without one the walk stops at the first.
    """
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
    """Follow the section's answers for up to ``pages`` of them and store every card."""
    saved: set[str] = set()
    requests = 0
    started = utcnow()
    path: str | None = section.code
    async with async_session() as session:
        while path and requests < pages:
            if requests:
                await asyncio.sleep(random.uniform(*PAUSE_S))
            payload = await _answer(browser, path)
            requests += 1
            for product in parse_search(payload):
                if product.product_id in saved:
                    continue
                await repo.save_card(session, section.id, product, len(saved), None)
                saved.add(product.product_id)
            path = next_path(payload)
        await repo.mark_section_collected(session, section.id, started)
    return walk.SectionWalk(title=section.title, cards=len(saved), requests=requests)
