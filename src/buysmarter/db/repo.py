"""Minimal async persistence helpers (flat functions, not a class hierarchy).

Each function takes an ``AsyncSession`` and commits its own unit of work.
Input products/offers/reviews are the raw source-shaped Pydantic models from
``market_sources.base`` (or any object exposing the same attributes).
"""

from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from buysmarter.db.base import utcnow
from buysmarter.db.models import (
    Card,
    CatalogSection,
    CategoryKnowledge,
    Offer,
    PriceSnapshot,
    Product,
    Review,
    StyleVector,
    UserPreference,
)

# Single-user memory key holding the JSON list of recently queried categories.
TRACKED_CATEGORIES_KEY = "tracked_categories"
_TRACKED_CAP = 20
_HISTORY_DAYS = 30


async def _stage_product(session: AsyncSession, raw: Any) -> Product:
    """The row for ``(source, source_product_id)`` with ``raw``'s fields on it; not committed."""
    stmt = select(Product).where(
        Product.source == raw.source,
        Product.source_product_id == raw.product_id,
    )
    product = (await session.execute(stmt)).scalar_one_or_none()
    if product is None:
        product = Product(source=raw.source, source_product_id=raw.product_id)
        session.add(product)

    product.title = raw.title
    product.brand = getattr(raw, "brand", None)
    product.category = getattr(raw, "category", None)
    product.url = raw.url or ""
    product.image_url = raw.image_url
    product.rating = raw.rating
    product.review_count = raw.review_count
    product.specs = getattr(raw, "specs", None)
    return product


async def upsert_product(session: AsyncSession, raw: Any) -> Product:
    """Insert or update a product keyed by ``(source, source_product_id)``."""
    product = await _stage_product(session, raw)
    await session.commit()
    await session.refresh(product)
    return product


async def add_offers(session: AsyncSession, product_id: int, raws: Iterable[Any]) -> list[Offer]:
    """Append seller offers for a product; price is coerced to int KZT."""
    offers = [
        Offer(
            product_id=product_id,
            merchant_id=raw.merchant_id,
            merchant_name=raw.seller or "",
            price=int(raw.price),
            delivery_info={"delivery": raw.delivery, "city": raw.city, "in_stock": raw.in_stock},
        )
        for raw in raws
    ]
    session.add_all(offers)
    await session.commit()
    return offers


async def add_reviews(session: AsyncSession, product_id: int, raws: Iterable[Any]) -> list[Review]:
    """Append user reviews for a product."""
    reviews = [
        Review(
            product_id=product_id,
            author=raw.author,
            rating=raw.rating,
            text=raw.text,
            date=raw.created_at,
        )
        for raw in raws
    ]
    session.add_all(reviews)
    await session.commit()
    return reviews


async def add_price_snapshot(
    session: AsyncSession,
    product_id: int,
    min_price: int,
    offer_count: int,
    review_count: int | None = None,
    rating: float | None = None,
) -> PriceSnapshot:
    """Record a point-in-time price aggregate (plus review stats) for trend history."""
    snapshot = PriceSnapshot(
        product_id=product_id,
        min_price=min_price,
        offer_count=offer_count,
        review_count=review_count,
        rating=rating,
    )
    session.add(snapshot)
    await session.commit()
    await session.refresh(snapshot)
    return snapshot


async def find_product_by_url(session: AsyncSession, url: str) -> Product | None:
    """The stored product at this link, its stored query tail ignored; the latest if several."""
    stmt = (
        select(Product)
        .where(or_(Product.url == url, Product.url.startswith(url + "?", autoescape=True)))
        .order_by(Product.updated_at.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_product(session: AsyncSession, source: str, source_product_id: str) -> Product | None:
    """Look up a stored product by its ``(source, source_product_id)`` identity."""
    stmt = select(Product).where(
        Product.source == source,
        Product.source_product_id == source_product_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def latest_snapshot(session: AsyncSession, product_id: int) -> PriceSnapshot | None:
    """Return the most recently captured snapshot for a product, or ``None``."""
    stmt = (
        select(PriceSnapshot)
        .where(PriceSnapshot.product_id == product_id)
        .order_by(PriceSnapshot.captured_at.desc(), PriceSnapshot.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_snapshots(
    session: AsyncSession, product_id: int, limit: int = 50
) -> list[PriceSnapshot]:
    """Return a product's snapshots, newest first (for the ``history`` command)."""
    stmt = (
        select(PriceSnapshot)
        .where(PriceSnapshot.product_id == product_id)
        .order_by(PriceSnapshot.captured_at.desc(), PriceSnapshot.id.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def price_history(
    session: AsyncSession, product_id: int, days: int = _HISTORY_DAYS
) -> tuple[float, int, int] | None:
    """Return ``(avg, min, count)`` of ``min_price`` over the last ``days``, or ``None``.

    ``None`` when the product has no snapshots in the window (so the caller
    attaches no history rather than a zero-count aggregate).
    """
    since = datetime.now(UTC) - timedelta(days=days)
    stmt = select(
        func.avg(PriceSnapshot.min_price),
        func.min(PriceSnapshot.min_price),
        func.count(PriceSnapshot.id),
    ).where(PriceSnapshot.product_id == product_id, PriceSnapshot.captured_at >= since)
    avg, minimum, count = (await session.execute(stmt)).one()
    if not count:
        return None
    return float(avg), int(minimum), int(count)


async def find_products(session: AsyncSession, term: str, limit: int = 10) -> list[Product]:
    """Find products whose title or source url contains ``term`` (case-insensitive)."""
    like = f"%{term}%"
    stmt = (
        select(Product)
        .where(or_(Product.title.ilike(like), Product.url.ilike(like)))
        .order_by(Product.updated_at.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


def merge_tracked_categories(
    existing: list[str], category: str, cap: int = _TRACKED_CAP
) -> list[str]:
    """Prepend ``category`` (most recent first), drop exact duplicates, cap length.

    Pure helper so the dedup/cap policy is unit-testable without a database.
    """
    merged = [category] + [c for c in existing if c != category]
    return merged[:cap]


async def track_category(session: AsyncSession, category: str) -> list[str]:
    """Record a queried category into the ``tracked_categories`` preference list."""
    current = await get_preference(session, TRACKED_CATEGORIES_KEY) or []
    merged = merge_tracked_categories(current, category)
    await set_preference(session, TRACKED_CATEGORIES_KEY, merged)
    return merged


async def get_tracked_categories(session: AsyncSession) -> list[str]:
    """Return the tracked-category list (empty when unset)."""
    return await get_preference(session, TRACKED_CATEGORIES_KEY) or []


async def get_preference(session: AsyncSession, key: str) -> Any | None:
    """Return the stored value for ``key``, or ``None`` if unset."""
    stmt = select(UserPreference).where(UserPreference.key == key)
    pref = (await session.execute(stmt)).scalar_one_or_none()
    return pref.value if pref is not None else None


async def get_all_preferences(session: AsyncSession) -> dict[str, Any]:
    """Return every stored preference as a ``{key: value}`` mapping."""
    rows = (await session.execute(select(UserPreference))).scalars().all()
    return {row.key: row.value for row in rows}


async def set_preference(session: AsyncSession, key: str, value: Any) -> UserPreference:
    """Insert or update a single preference row."""
    (pref,) = await set_preferences(session, {key: value})
    return pref


async def set_preferences(session: AsyncSession, values: Mapping[str, Any]) -> list[UserPreference]:
    """Insert or update several preference rows in one transaction: all of them or none."""
    prefs: list[UserPreference] = []
    for key, value in values.items():
        stmt = select(UserPreference).where(UserPreference.key == key)
        pref = (await session.execute(stmt)).scalar_one_or_none()
        if pref is None:
            pref = UserPreference(key=key, value=value)
            session.add(pref)
        else:
            pref.value = value
        prefs.append(pref)
    await session.commit()
    for pref in prefs:
        await session.refresh(pref)
    return prefs


async def get_category_knowledge(session: AsyncSession, category: str) -> dict[str, Any] | None:
    """Return the stored schema JSON for ``category``, or ``None``."""
    stmt = select(CategoryKnowledge).where(CategoryKnowledge.category == category)
    row = (await session.execute(stmt)).scalar_one_or_none()
    return row.schema_json if row is not None else None


async def upsert_category_knowledge(
    session: AsyncSession, category: str, schema_json: dict[str, Any]
) -> CategoryKnowledge:
    """Insert or update the LLM-generated schema for a category."""
    stmt = select(CategoryKnowledge).where(CategoryKnowledge.category == category)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        row = CategoryKnowledge(category=category, schema_json=schema_json)
        session.add(row)
    else:
        row.schema_json = schema_json
    await session.commit()
    await session.refresh(row)
    return row


RecordEdit = Callable[[str, dict[str, Any]], dict[str, Any] | None]


async def rename_category_knowledge(
    session: AsyncSession, old: str, new: str, edit: RecordEdit
) -> bool:
    """Move the record ``old`` to ``new`` and apply ``edit`` to every record, in one transaction.

    ``edit(slug, payload)`` returns a record's new payload (the moved record's synonyms, a
    child's ``parent``) or ``None`` to leave it. False when ``old`` is gone (another writer
    was first); ``IntegrityError`` when ``new`` already exists. Any failure rolls it all back.
    """
    stmt = (
        update(CategoryKnowledge)
        .where(CategoryKnowledge.category == old)
        .values(category=new)
        .execution_options(synchronize_session=False)
    )
    try:
        result = await session.execute(stmt)
        if getattr(result, "rowcount", 0) != 1:
            await session.rollback()
            return False
        for row in (await session.execute(select(CategoryKnowledge))).scalars():
            if (payload := edit(row.category, dict(row.schema_json))) is not None:
                row.schema_json = payload
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return True


async def delete_category_knowledge(session: AsyncSession, category: str) -> None:
    """Remove the record ``category`` (no-op when it is gone); the caller commits.

    A rename deletes the bookless record it lands over in its own transaction, so a failed
    move rolls the delete back too.
    """
    await session.execute(delete(CategoryKnowledge).where(CategoryKnowledge.category == category))


async def list_category_slugs(session: AsyncSession) -> list[str]:
    """Return every stored ``CategoryKnowledge`` slug (for fallback category matching)."""
    stmt = select(CategoryKnowledge.category)
    return list((await session.execute(stmt)).scalars().all())


async def list_category_knowledge(session: AsyncSession) -> dict[str, dict[str, Any]]:
    """Every stored ``CategoryKnowledge`` schema by slug (related-profile lookup)."""
    stmt = select(CategoryKnowledge.category, CategoryKnowledge.schema_json)
    return {slug: schema for slug, schema in (await session.execute(stmt)).all()}


async def review_count_history(
    session: AsyncSession, product_id: int
) -> list[tuple[datetime, int]]:
    """Return ``(captured_at, review_count)`` pairs with a known count, oldest first."""
    stmt = (
        select(PriceSnapshot.captured_at, PriceSnapshot.review_count)
        .where(
            PriceSnapshot.product_id == product_id,
            PriceSnapshot.review_count.is_not(None),
        )
        .order_by(PriceSnapshot.captured_at.asc())
    )
    return [(captured_at, count) for captured_at, count in (await session.execute(stmt)).all()]


async def get_style_vectors(
    session: AsyncSession, kind: str, keys: Iterable[str]
) -> dict[str, bytes]:
    """The stored vectors of ``kind`` for these keys, ``{key: bytes}`` (absent keys left out)."""
    wanted = list(keys)
    if not wanted:
        return {}
    stmt = select(StyleVector.key, StyleVector.vector).where(
        StyleVector.kind == kind, StyleVector.key.in_(wanted)
    )
    return {key: vector for key, vector in (await session.execute(stmt)).all()}


async def add_style_vectors(
    session: AsyncSession,
    kind: str,
    vectors: Mapping[str, bytes],
    labels: Mapping[str, str] | None = None,
) -> None:
    """Store new vectors of ``kind``; a key already stored keeps its vector."""
    known = await get_style_vectors(session, kind, vectors)
    session.add_all(
        StyleVector(kind=kind, key=key, vector=vector, label=(labels or {}).get(key))
        for key, vector in vectors.items()
        if key not in known
    )
    await session.commit()


async def list_style_vectors(
    session: AsyncSession, kinds: Iterable[str]
) -> list[tuple[str, str, str | None]]:
    """``(kind, key, label)`` of every vector of these kinds, oldest first."""
    stmt = (
        select(StyleVector.kind, StyleVector.key, StyleVector.label)
        .where(StyleVector.kind.in_(list(kinds)))
        .order_by(StyleVector.id)
    )
    return [(kind, key, label) for kind, key, label in (await session.execute(stmt)).all()]


async def delete_style_vectors(session: AsyncSession, kinds: Iterable[str], key: str) -> int:
    """Drop the vectors of these kinds stored under ``key``; how many there were."""
    stmt = delete(StyleVector).where(StyleVector.kind.in_(list(kinds)), StyleVector.key == key)
    result = await session.execute(stmt)
    await session.commit()
    return int(result.rowcount)  # type: ignore[attr-defined]


async def list_sections(session: AsyncSession, source: str) -> list[CatalogSection]:
    """Every stored catalog section of ``source``, in the order the tree was read."""
    stmt = select(CatalogSection).where(CatalogSection.source == source).order_by(CatalogSection.id)
    return list((await session.execute(stmt)).scalars().all())


async def upsert_sections(session: AsyncSession, source: str, nodes: Iterable[Any]) -> None:
    """Add new catalog sections; refresh the title, place in the tree and count of known ones.

    Both priorities and the time of the last walk stay as they are. A section the marketplace
    dropped stays too: its cards point at it.
    """
    known = {section.code: section for section in await list_sections(session, source)}
    for node in nodes:
        section = known.get(node.code)
        if section is None:
            section = CatalogSection(
                source=source, code=node.code, auto_priority=node.auto_priority
            )
            session.add(section)
        section.title = node.title
        section.parent_code = node.parent_code
        section.path = node.path
        section.level = node.level
        section.count = node.count
    await session.commit()


async def set_section_priority(
    session: AsyncSession, section_id: int, priority: int | None
) -> None:
    """Write the user's own section priority; ``None`` gives the section back the automatic one."""
    stmt = (
        update(CatalogSection).where(CatalogSection.id == section_id).values(user_priority=priority)
    )
    await session.execute(stmt)
    await session.commit()


async def set_auto_priorities(session: AsyncSession, priorities: dict[int, int]) -> None:
    """Write the automatic section priority by section id; the user's own value is not touched."""
    if priorities:
        rows = [{"id": key, "auto_priority": value} for key, value in priorities.items()]
        await session.execute(update(CatalogSection), rows)
        await session.commit()


async def cards_without_appeal(
    session: AsyncSession, section_id: int | None = None, *, rated_too: bool = False
) -> list[tuple[int, str]]:
    """``(card id, product title)`` of the cards with no gift appeal yet (``rated_too``: every
    card), of one section or all."""
    stmt = select(Card.id, Product.title).join(Product, Product.id == Card.product_id)
    if not rated_too:
        stmt = stmt.where(Card.gift_appeal.is_(None))
    stmt = stmt.order_by(Card.id)
    if section_id is not None:
        stmt = stmt.where(Card.section_id == section_id)
    return [(row[0], row[1]) for row in (await session.execute(stmt)).all()]


async def set_gift_appeal(session: AsyncSession, appeal: dict[int, float]) -> None:
    """Write the gift appeal by card id."""
    if appeal:
        rows = [{"id": key, "gift_appeal": value} for key, value in appeal.items()]
        await session.execute(update(Card), rows)
        await session.commit()


async def mark_section_collected(session: AsyncSession, section_id: int, started: datetime) -> None:
    """Stamp a finished walk of the section with the time it began: fresh from then on.

    The start, not the end: a card of the section collected before it was not in this walk.
    """
    stmt = (
        update(CatalogSection).where(CatalogSection.id == section_id).values(collected_at=started)
    )
    await session.execute(stmt)
    await session.commit()


async def save_card(
    session: AsyncSession, section_id: int, raw: Any, position: int, delivery: str | None
) -> Card:
    """Store a walked card in one transaction: the product, a price snapshot, its section, place.

    Gift appeal and the gift mark of a card seen before stay; so do the specs and category a
    search saved with the product (a catalog card carries neither).
    """
    stored = await get_product(session, raw.source, raw.product_id)
    kept = (stored.specs, stored.category) if stored is not None else (None, None)
    product = await _stage_product(session, raw)
    product.specs, product.category = kept
    await session.flush()  # a new product gets its id
    price = int(raw.price)
    session.add(
        PriceSnapshot(
            product_id=product.id,
            min_price=price,
            offer_count=0,
            review_count=raw.review_count,
            rating=raw.rating,
        )
    )
    card = (
        await session.execute(select(Card).where(Card.product_id == product.id))
    ).scalar_one_or_none()
    if card is None:
        card = Card(product_id=product.id)
        session.add(card)
    card.section_id = section_id
    card.position = position
    card.price = price
    card.delivery = delivery
    card.delivery_date = None  # a catalog card carries the term, not the date
    card.in_stock = True
    card.image_urls = list(raw.image_urls)
    card.collected_at = utcnow()
    await session.commit()
    return card


async def list_cards(
    session: AsyncSession,
    *,
    card_ids: Collection[int] | None = None,
    section_ids: Collection[int] | None = None,
    cap: int | None = None,
    mark: int | None = None,
    unmarked: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[tuple[Card, Product, CatalogSection]], int]:
    """The showcase: cards with their product and section, and how many fit the filters in all.

    The highest gift appeal first, the cards without one last, in the popular order. ``mark`` is
    the lowest gift mark to show; ``unmarked`` shows only the cards the user has not marked.
    """
    where = _card_filters(card_ids, section_ids, cap, mark, unmarked)
    total = await session.scalar(select(func.count(Card.id)).where(*where)) or 0
    stmt = (
        select(Card, Product, CatalogSection)
        .join(Product, Product.id == Card.product_id)
        .join(CatalogSection, CatalogSection.id == Card.section_id)
        .where(*where)
        .order_by(*_SHOWCASE_ORDER)
        .limit(limit)
        .offset(offset)
    )
    return [(row[0], row[1], row[2]) for row in (await session.execute(stmt)).all()], total


_SHOWCASE_ORDER = (Card.gift_appeal.desc().nulls_last(), Card.position, Card.id)


def _card_filters(
    card_ids: Collection[int] | None,
    section_ids: Collection[int] | None,
    cap: int | None,
    mark: int | None,
    unmarked: bool,
) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = []
    if card_ids is not None:
        where.append(Card.id.in_(card_ids))
    if section_ids is not None:
        where.append(Card.section_id.in_(section_ids))
    if cap is not None:
        where.append(Card.price <= cap)
    if unmarked:
        where.append(Card.gift_mark.is_(None))
    elif mark is not None:
        where.append(Card.gift_mark >= mark)
    return where


async def list_card_titles(
    session: AsyncSession,
    *,
    section_ids: Collection[int] | None = None,
    cap: int | None = None,
    mark: int | None = None,
    unmarked: bool = False,
) -> list[tuple[int, int, str]]:
    """Every card the filters let through as (card id, section id, title), in the showcase order.

    Light rows: the showcase groups similar cards over all of them before it reads one page.
    """
    stmt = (
        select(Card.id, Card.section_id, Product.title)
        .join(Product, Product.id == Card.product_id)
        .where(*_card_filters(None, section_ids, cap, mark, unmarked))
        .order_by(*_SHOWCASE_ORDER)
    )
    return [(row[0], row[1], row[2]) for row in (await session.execute(stmt)).all()]


async def set_gift_marks(session: AsyncSession, card_ids: Collection[int], mark: int) -> None:
    """Write the user's gift mark on the cards."""
    await session.execute(update(Card).where(Card.id.in_(card_ids)).values(gift_mark=mark))
    await session.commit()


async def mark_unmarked_cards(session: AsyncSession, card_ids: Collection[int], mark: int) -> int:
    """Write ``mark`` on those of the cards that have no gift mark; returns how many had none."""
    stmt = update(Card).where(Card.id.in_(card_ids), Card.gift_mark.is_(None))
    result = await session.execute(stmt.values(gift_mark=mark))
    await session.commit()
    return int(result.rowcount)  # type: ignore[attr-defined]


async def save_card_check(
    session: AsyncSession,
    card_id: int,
    *,
    price: int | None,
    offer_count: int = 0,
    delivery: str | None = None,
    delivery_date: str | None = None,
) -> None:
    """Write what a shortlist refresh read about a card, with a price snapshot.

    ``price`` is the cheapest seller's; ``None`` means nobody sells the product: the card goes
    out of stock and keeps the price and delivery it had.
    """
    card = await session.get(Card, card_id)
    if card is None:
        return
    card.in_stock = price is not None
    card.collected_at = utcnow()
    if price is not None:
        card.price = price
        card.delivery = delivery
        card.delivery_date = delivery_date
        session.add(
            PriceSnapshot(product_id=card.product_id, min_price=price, offer_count=offer_count)
        )
    await session.commit()
