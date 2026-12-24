"""Showcase and shortlist: browse the collected cards, give gift marks, check the shortlist again.

The cards come from a catalog walk (``services/catalog_walk``). Nothing here is ranked or hidden:
the showcase is ordered by gift appeal, and the shortlist is the cards the user marked 1 or more.
Terms (Showcase, Card, Gift appeal, Gift mark, Shortlist): CONTEXT.md.
"""

import asyncio
import csv
import io
import logging
import os
import re
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from market_sources.base import RawOffer
from market_sources.kaspi.client import BASE_URL as KASPI_URL
from market_sources.kaspi.client import TIMEOUT_S, USER_AGENT, KaspiClient
from market_sources.kaspi.parse import parse_offers
from market_sources.polite_http import PoliteClient
from market_sources.wb.browser import search_url as wb_search_url
from platformdirs import user_data_dir
from pydantic import BaseModel, Field

from buysmarter.config import get_settings
from buysmarter.db import repo
from buysmarter.db.base import async_session, utcnow
from buysmarter.db.models import Card, CatalogSection, Product
from buysmarter.i18n import kzt
from buysmarter.services import catalog_walk as walk
from buysmarter.services import ozon_walk

logger = logging.getLogger(__name__)

SHORTLIST_MARK = 1  # the lowest gift mark of the shortlist
SEEN_MARK = 0  # what a card gets when the user turns its page without marking it
MARKS = (0, 1, 2, 3)
PHOTO_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")  # the first is taken for any other
# Photos come from Kaspi's static CDN (resources.cdn-kaspi.kz), not its guarded API: no pause
# between them. Measured 2026-12-03: 12 photos 13 s through KaspiClient's pacing, 0.15 s so.
PHOTO_CONCURRENCY = 6
DATE_FORMAT = "%Y-%m-%d"
OUT_OF_STOCK = "нет в продаже"
UNKNOWN = "—"
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
# Kaspi's delivery term codes as a catalog card carries them (seen live 2026-12-02); a code not
# here is shown as it is.
DELIVERY_TERMS = {
    "EXPRESS": "экспресс",
    "TOMORROW": "завтра",
    "TILL_2_DAYS": "до 2 дней",
    "TILL_5_DAYS": "до 5 дней",
    "TILL_7_DAYS": "до 7 дней",
    "OTHER": "иной срок",
}
EXPORT_STEM = "gifts-shortlist-{date}"
EXPORT_TITLE = "# Шорт-лист подарков, {date}"
CSV_HEADERS = ("Название", "Цена", "Ссылка", "Балл", "Дата сбора", "Доставка")
MARKDOWN_HEADERS = ("Балл", "Карточка", "Цена", "Доставка", "Дата сбора")
# A kind is the title's first words up to its first noun: «Худи», «Мягкая игрушка», «Набор
# кружек». An adjective is told by its ending, a set word takes the noun after it.
ADJECTIVE_ENDINGS = ("ая", "яя", "ый", "ий", "ой", "ое", "ее", "ые", "ие")
SET_WORDS = frozenset({"набор", "комплект"})
KIND_WORDS = 3


SITES = {walk.SOURCE: "Kaspi", ozon_walk.SOURCE: "Ozon"}  # a card's source as people name it


class ShowcaseCard(BaseModel):
    """A card as the showcase shows it; ``product_code`` is the marketplace's own product id."""

    id: int
    source: str = walk.SOURCE
    product_code: str
    title: str
    url: str
    price: int
    section: str
    gift_appeal: float | None
    gift_mark: int | None
    delivery: str | None
    delivery_date: str | None
    in_stock: bool
    collected_at: datetime
    image_urls: list[str]
    similar: int = 0  # cards of the same kind and section the showcase does not show

    @property
    def delivery_text(self) -> str:
        """The cheapest seller's delivery date a refresh read, else the term the walk saw."""
        if not self.in_stock:
            return OUT_OF_STOCK
        if self.delivery_date or not self.delivery:
            return self.delivery_date or UNKNOWN
        return DELIVERY_TERMS.get(self.delivery, self.delivery)

    @property
    def collected(self) -> str:
        """The day the price was last read, by the user's clock, as the export's own date."""
        return self.collected_at.astimezone().strftime(DATE_FORMAT)


class UnknownCards(Exception):
    """A gift mark was asked for cards the showcase does not hold; nothing was written."""

    def __init__(self, card_ids: list[int]) -> None:
        super().__init__(f"no cards {card_ids}")
        self.card_ids = card_ids


class CardChange(BaseModel):
    """What a refresh found different about a shortlist card.

    ``new_price`` is ``None`` when nobody sells it any more; ``back`` when it is sold again.
    """

    title: str
    old_price: int
    new_price: int | None
    back: bool = False
    old_delivery_date: str | None = None
    new_delivery_date: str | None = None


class ShortlistRefresh(BaseModel):
    """A refresh's outcome; ``error`` says why a site stopped it before all ``total`` cards."""

    total: int = 0
    checked: int = 0
    changes: list[CardChange] = Field(default_factory=list)
    error: str | None = None


class ShortlistExport(BaseModel):
    """The two files of an export and how many cards each holds."""

    cards: int
    csv: Path
    markdown: Path


def _shown(card: Card, product: Product, section: CatalogSection) -> ShowcaseCard:
    return ShowcaseCard(
        id=card.id,
        source=product.source,
        product_code=product.source_product_id,
        title=product.title,
        url=product.url,
        price=card.price,
        section=section.title,
        gift_appeal=card.gift_appeal,
        gift_mark=card.gift_mark,
        delivery=card.delivery,
        delivery_date=card.delivery_date,
        in_stock=card.in_stock,
        collected_at=card.collected_at,
        image_urls=list(card.image_urls),
    )


def kind(title: str) -> str:
    """What the card is, from its title: «Худи Urban Outfit черный» is «худи»."""
    words: list[str] = []
    for word in re.findall(r"[\w-]+", title)[:KIND_WORDS]:
        if words and words[-1] in SET_WORDS and not word.islower():
            break  # «Комплект Ease»: a brand after the set word, not what the set holds
        words.append(word.lower())
        if words[-1] not in SET_WORDS and not words[-1].endswith(ADJECTIVE_ENDINGS):
            break
    return " ".join(words)


def one_of_similar(rows: list[tuple[int, int, str]]) -> dict[int, int]:
    """The first card of each kind in each section, and how many of its kind it stands for.

    ``rows`` are (card id, section id, title) in the showcase order; the result keeps it.
    """
    firsts: dict[tuple[int, str], int] = {}
    counts: dict[int, int] = {}
    for card_id, section_id, title in rows:
        first = firsts.setdefault((section_id, kind(title)), card_id)
        counts[first] = counts.get(first, 0) + 1
    return counts


def _hidden(sections: list[CatalogSection]) -> set[int]:
    """The sections a walk leaves out (priority 0), except the hand-picked Ozon one."""
    by_source: dict[str, dict[str, CatalogSection]] = {}
    for s in sections:
        by_source.setdefault(s.source, {})[s.code] = s
    return {
        s.id
        for s in sections
        if s.code != ozon_walk.PICKED_CODE and walk.effective_priority(s, by_source[s.source]) == 0
    }


def _shown_section_ids(
    sections: list[CatalogSection], section: CatalogSection | None, *, shortlist: bool
) -> list[int] | None:
    """The sections to read cards from: ``section`` with those under it, without the hidden ones.

    ``None`` means every section.
    """
    hidden = _hidden(sections)
    if shortlist or (section and section.id in hidden):
        hidden = set()  # the shortlist stays whole; a hidden section the user picked shows
    if section is None:
        return [s.id for s in sections if s.id not in hidden] if hidden else None
    depth = len(section.path)
    return [
        s.id
        for s in sections
        if s.id not in hidden and s.source == section.source and s.path[:depth] == section.path
    ]


async def list_cards(
    *,
    section: CatalogSection | None = None,
    cap: int | None = None,
    mark: int | None = None,
    unmarked: bool = False,
    similar: bool = True,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[ShowcaseCard], int]:
    """A page of the showcase, the highest gift appeal first, and how many cards fit in all.

    ``section`` also covers the sections under it; ``cap`` is the highest price; ``mark`` the
    lowest gift mark; ``unmarked`` leaves only the cards the user has not marked. Without
    ``similar`` a section shows one card of a kind, the one with the highest gift appeal, and
    the total counts such cards; the shortlist (``mark`` 1 and up) always shows every card.
    A section of priority 0 (a walk leaves it out) is hidden, except on the shortlist, when the
    user picks it as ``section``, and for the hand-picked Ozon section.
    """
    async with async_session() as session:
        sections = [
            s
            for source in (walk.SOURCE, ozon_walk.SOURCE)
            for s in await repo.list_sections(session, source)
        ]
        shortlist = mark is not None and mark >= SHORTLIST_MARK
        section_ids = _shown_section_ids(sections, section, shortlist=shortlist)
        if similar or shortlist:
            rows, total = await repo.list_cards(
                session,
                section_ids=section_ids,
                cap=cap,
                mark=mark,
                unmarked=unmarked,
                limit=limit,
                offset=offset,
            )
            return [_shown(*row) for row in rows], total
        titles = await repo.list_card_titles(
            session, section_ids=section_ids, cap=cap, mark=mark, unmarked=unmarked
        )
        counts = one_of_similar(titles)
        shown = list(counts)[offset : None if limit is None else offset + limit]
        rows, _ = await repo.list_cards(session, card_ids=shown)
    by_id = {row[0].id: _shown(*row) for row in rows}
    cards = [by_id[i].model_copy(update={"similar": counts[i] - 1}) for i in shown if i in by_id]
    return cards, len(counts)


async def mark_cards(card_ids: Collection[int], mark: int) -> list[ShowcaseCard]:
    """Give the cards the user's gift mark; an unknown card id writes nothing at all."""
    async with async_session() as session:
        rows, _ = await repo.list_cards(session, card_ids=card_ids)
        unknown = sorted(set(card_ids) - {card.id for card, _, _ in rows})
        if unknown:
            raise UnknownCards(unknown)
        await repo.set_gift_marks(session, card_ids, mark)
    return [_shown(*row).model_copy(update={"gift_mark": mark}) for row in rows]


async def get_card(card_id: int) -> ShowcaseCard:
    """The card with this number; ``UnknownCards`` when the showcase does not hold it."""
    async with async_session() as session:
        rows, _ = await repo.list_cards(session, card_ids=[card_id])
    if not rows:
        raise UnknownCards([card_id])
    return _shown(*rows[0])


def same_elsewhere(title: str, source: str = walk.SOURCE) -> dict[str, str]:
    """The card's title as a search on the other sites (Kaspi, Ozon, WB): page links by site.

    The card's own site is left out. The user's own browser opens them: no scripted search, so
    WB never sees a bot from this IP, and ozon.ru, which refuses the Ozon source with 403, is not
    asked (gift showcase task, risks); Ozon is the configured site, ozon.kz.
    """
    searches = {
        "Kaspi": f"{KASPI_URL}/shop/search/?text={quote(title)}",
        "Ozon": f"{get_settings().ozon_base_url}/search/?text={quote(title)}",
        "WB": wb_search_url(title),
    }
    searches.pop(SITES[source], None)
    return searches


async def mark_seen(
    card_ids: Collection[int], *, kinds: bool = False, cap: int | None = None
) -> int:
    """A page the user turned: its cards without a gift mark get 0; returns how many did.

    A mark the user gave stays, also one written while the page was being turned. With
    ``kinds`` the page showed one card of a kind: an unmarked one stands for its kind, so the
    unmarked cards of its kind in its section, the «ещё N похожих», get 0 with it. ``cap`` is the
    page's price cap: the cards over it were not among those N and stay unmarked.
    """
    async with async_session() as session:
        ids = set(card_ids)
        if kinds:
            unmarked = await repo.list_card_titles(session, cap=cap, unmarked=True)
            seen = {(section, kind(title)) for i, section, title in unmarked if i in ids}
            ids = {i for i, section, title in unmarked if (section, kind(title)) in seen}
        return await repo.mark_unmarked_cards(session, ids, SEEN_MARK)


def photos_dir() -> Path:
    """Where the cards' photos stay once shown (``$BUYSMARTER_GIFT_PHOTOS_DIR`` overrides)."""
    override = os.environ.get("BUYSMARTER_GIFT_PHOTOS_DIR")
    return Path(override) if override else Path(user_data_dir("buysmarter")) / "gift-photos"


def photo_path(card: ShowcaseCard) -> Path | None:
    """The file of the card's first photo, downloaded or not; ``None`` for a card without one."""
    if not card.image_urls:
        return None
    # Both parts come from Kaspi's answer: nothing of them may leave the photo folder.
    suffix = Path(urlsplit(card.image_urls[0]).path).suffix.lower()
    name = re.sub(r"[^\w-]", "_", card.product_code)
    if card.source != walk.SOURCE:  # Kaspi's names stay as they were; Ozon's codes may clash
        name = f"{card.source}-{name}"
    return photos_dir() / (name + (suffix if suffix in PHOTO_SUFFIXES else PHOTO_SUFFIXES[0]))


async def load_photos(
    cards: Collection[ShowcaseCard], on_photo: Callable[[int, Path], None]
) -> None:
    """Name every card's photo file through ``on_photo(card id, file)``.

    A photo not on disk yet is downloaded first, a few at a time in the cards' order and without
    pauses (the photos are on a static CDN), and stays on disk: a card shown once keeps its picture
    when the product is gone. A photo the site no longer has (404) is skipped. When Kaspi refuses,
    the network fails or the answer is no picture, the downloads stop and the rest stay without
    one until the next show.
    """
    missing: list[tuple[ShowcaseCard, Path]] = []
    for card in cards:
        path = photo_path(card)
        if path is None:
            continue
        if path.exists():
            on_photo(card.id, path)
        else:
            missing.append((card, path))
    if not missing:
        return
    try:
        async with photo_client() as client, asyncio.TaskGroup() as downloads:
            for card, path in missing:  # the semaphore lets them in this order: page first
                downloads.create_task(_download_photo(client, card, path, on_photo))
    except* walk.WALK_ERRORS as group:
        logger.warning("Photos stopped, %d were to download: %r", len(missing), group.exceptions[0])


@asynccontextmanager
async def photo_client() -> AsyncIterator[PoliteClient]:
    """HTTP for the cards' photos: a few at once, no pause, Kaspi's proxy if one is set."""
    async with PoliteClient(
        user_agent=USER_AGENT,
        max_concurrency=PHOTO_CONCURRENCY,
        min_delay_s=0,
        max_delay_s=0,
        timeout_s=TIMEOUT_S,
        max_retries=1,
        proxy=get_settings().kaspi_proxy,
    ) as client:
        yield client


async def _download_photo(
    client: PoliteClient, card: ShowcaseCard, path: Path, on_photo: Callable[[int, Path], None]
) -> None:
    """Download the card's first photo into its file and name it; a failure but a 404 raises."""
    try:
        response = await client.get(card.image_urls[0])
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != httpx.codes.NOT_FOUND:
            raise
        logger.info("Photo of %r is gone from the site", card.product_code)
        return
    # A 200 that is no picture (an anti-bot page, an empty body) kept as the photo would never
    # be asked for again.
    kind = response.headers.get("content-type", "")
    if not response.content or not kind.startswith("image/"):
        raise walk.UnexpectedAnswer(f"no picture for {card.product_code}: {kind!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")  # a half-written file is never shown
    part.write_bytes(response.content)
    part.replace(path)
    on_photo(card.id, path)


async def refresh_shortlist(client: KaspiClient, ozon: Any | None = None) -> ShortlistRefresh:
    """Ask the shortlist cards' sites for their price: store the cheapest, its delivery date
    and a price snapshot, and list what changed.

    One request a card, Kaspi's cards first, each site's checked longest ago first: when a site
    refuses or the network fails the refresh stops, what it checked stays, and the next one
    begins with the rest. Ozon (product page through ``ozon``, a browser) starts only when the
    shortlist holds an Ozon card.
    """
    cards, _ = await list_cards(mark=SHORTLIST_MARK)
    cards = sorted(cards, key=lambda c: (c.source != walk.SOURCE, c.collected_at))
    result = ShortlistRefresh(total=len(cards))
    own = ozon is None
    try:
        for card in cards:
            if card.source == ozon_walk.SOURCE and ozon is None:
                ozon = ozon_walk.open_browser()
                if ozon is None:
                    result.error = ozon_walk.NO_BROWSER
                    break
            try:
                change = await _check(client, ozon, card)
            except walk.WALK_ERRORS as exc:
                logger.warning("Shortlist refresh stopped at %r: %r", card.product_code, exc)
                result.error = walk.failure(exc)
                break
            result.checked += 1
            if change is not None:
                result.changes.append(change)
    finally:
        if own and ozon is not None:
            await ozon.aclose()
    return result


async def _check(client: KaspiClient, ozon: Any, card: ShowcaseCard) -> CardChange | None:
    """Read one card's sellers, store its cheapest seller's values, and say what changed."""
    if card.source == ozon_walk.SOURCE:
        sellers = await ozon_walk.product_offers(ozon, card.product_code)
    else:
        sellers = await _sellers(client, card.product_code)
    best = min(sellers, key=lambda offer: offer.price, default=None)
    async with async_session() as session:
        await repo.save_card_check(
            session,
            card.id,
            price=int(best.price) if best else None,
            offer_count=len(sellers),
            delivery=best.delivery if best else None,
            delivery_date=best.delivery_date if best else None,
        )
    return _change(card, best)


async def _sellers(client: KaspiClient, product_code: str) -> list[RawOffer]:
    """The product's sellers now; none when Kaspi no longer knows the product (404).

    An answer without a list of sellers stops the refresh like a refusal: an anti-bot page read
    as "nobody sells it" would put the whole shortlist out of stock.
    """
    try:
        payload = await walk.read_answer(client.offers(product_code))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != httpx.codes.NOT_FOUND:
            raise
        return []
    offers = payload.get("offers") if isinstance(payload, dict) else None
    if not isinstance(offers, list):
        raise walk.UnexpectedAnswer(f"no list of sellers for {product_code}")
    try:
        read = parse_offers({"offers": [o for o in offers if isinstance(o, dict)]}, product_code)
    except (ValueError, TypeError) as exc:  # a seller the parser cannot read
        raise walk.UnexpectedAnswer(f"unreadable seller for {product_code}") from exc
    return [offer for offer in read if offer.price > 0]


def _change(card: ShowcaseCard, best: RawOffer | None) -> CardChange | None:
    """What differs between the stored card and its cheapest seller now, if anything."""
    if best is None:
        gone = CardChange(title=card.title, old_price=card.price, new_price=None)
        return gone if card.in_stock else None
    # The first date read is not a change: a walk stores the term, not the date.
    new_date = bool(card.delivery_date) and best.delivery_date != card.delivery_date
    if card.in_stock and int(best.price) == card.price and not new_date:
        return None
    return CardChange(
        title=card.title,
        old_price=card.price,
        new_price=int(best.price),
        back=not card.in_stock,
        old_delivery_date=card.delivery_date if new_date else None,
        new_delivery_date=best.delivery_date if new_date else None,
    )


def shortlist_csv(cards: list[ShowcaseCard]) -> str:
    """The shortlist as a table for a spreadsheet: the price is a bare number."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_HEADERS)
    for card in cards:
        # A seller writes the title: one that begins like a formula must stay text in a sheet.
        title = "'" + card.title if card.title.startswith(FORMULA_STARTS) else card.title
        writer.writerow(
            [title, card.price, card.url, card.gift_mark, card.collected, card.delivery_text]
        )
    return out.getvalue()


def _cell(text: str) -> str:
    """Text safe inside a Markdown table cell and a link's text."""
    return re.sub(r"[|\[\]]", r"\\\g<0>", text.replace("\n", " "))


def shortlist_markdown(cards: list[ShowcaseCard], date: str) -> str:
    """The shortlist as a Markdown table; a card's title is the link to it."""
    lines = [
        EXPORT_TITLE.format(date=date),
        "",
        "| " + " | ".join(MARKDOWN_HEADERS) + " |",
        "|" + "---|" * len(MARKDOWN_HEADERS),
    ]
    for card in cards:
        cells = (
            str(card.gift_mark),
            f"[{_cell(card.title)}]({card.url})",
            kzt(card.price),
            card.delivery_text,
            card.collected,
        )
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


async def export_shortlist(directory: Path) -> ShortlistExport | None:
    """Write the shortlist into ``directory`` as CSV and Markdown, the highest gift mark first.

    The stored values go out as they are: refresh first for today's prices. ``None`` (and no
    file) when no card has a gift mark of 1 or more. A later export of the same day replaces
    the files.
    """
    cards, _ = await list_cards(mark=SHORTLIST_MARK)
    if not cards:
        return None
    cards = sorted(cards, key=lambda card: -(card.gift_mark or 0))  # stable: gift appeal within
    date = utcnow().astimezone().strftime(DATE_FORMAT)
    directory.mkdir(parents=True, exist_ok=True)
    stem = directory / EXPORT_STEM.format(date=date)
    table, page = stem.with_suffix(".csv"), stem.with_suffix(".md")
    table.write_text(shortlist_csv(cards), encoding="utf-8", newline="")
    page.write_text(shortlist_markdown(cards, date), encoding="utf-8")
    return ShortlistExport(cards=len(cards), csv=table, markdown=page)
