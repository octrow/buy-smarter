"""SQLAlchemy 2 typed ORM models for the persistence layer.

Products, seller offers, price-history snapshots, reviews, single-user
preferences, LLM-generated category schemas, style vectors, and the gift showcase's catalog
sections and cards. The LLM response cache
(``LlmCache``) lives in ``buysmarter.llm.models``.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from buysmarter.db.base import Base, JsonType, UTCDateTime, utcnow


class Product(Base):
    """A canonical product aggregated from a marketplace source."""

    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("source", "source_product_id", name="uq_product_source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(16))
    source_product_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(Text)
    brand: Mapped[str | None] = mapped_column(String(128), nullable=True)
    category: Mapped[str | None] = mapped_column(String(128), nullable=True)
    url: Mapped[str] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    specs: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now(), onupdate=utcnow
    )

    offers: Mapped[list["Offer"]] = relationship(back_populates="product")
    reviews: Mapped[list["Review"]] = relationship(back_populates="product")
    snapshots: Mapped[list["PriceSnapshot"]] = relationship(back_populates="product")


class Offer(Base):
    """A single seller offer for a product (price in KZT)."""

    __tablename__ = "offers"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    merchant_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    merchant_name: Mapped[str] = mapped_column(String(256))
    price: Mapped[int] = mapped_column(Integer)
    delivery_info: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )

    product: Mapped["Product"] = relationship(back_populates="offers")


class PriceSnapshot(Base):
    """Point-in-time price aggregate for a product (price-trend history)."""

    __tablename__ = "price_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    min_price: Mapped[int] = mapped_column(Integer)
    offer_count: Mapped[int] = mapped_column(Integer)
    review_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )

    product: Mapped["Product"] = relationship(back_populates="snapshots")


class Review(Base):
    """A single user review for a product."""

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    author: Mapped[str | None] = mapped_column(String(256), nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    date: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JsonType, nullable=True)

    product: Mapped["Product"] = relationship(back_populates="reviews")


class UserPreference(Base):
    """Single-user memory: one key/value row per preference."""

    __tablename__ = "user_preferences"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    value: Mapped[dict[str, Any]] = mapped_column(JsonType)


class CategoryKnowledge(Base):
    """LLM-generated schema for a product category (keyed by category name)."""

    __tablename__ = "category_knowledge"

    id: Mapped[int] = mapped_column(primary_key=True)
    category: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    schema_json: Mapped[dict[str, Any]] = mapped_column(JsonType)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now(), onupdate=utcnow
    )


class StyleVector(Base):
    """A clothing-style embedding: a card photo (``card``, keyed by its URL) or a profile item.

    ``vector`` is the model's float32 output as bytes; ``label`` is what the report names
    ("your photo «…»"). Written by ``buysmarter.style``.
    """

    __tablename__ = "style_vectors"
    __table_args__ = (UniqueConstraint("kind", "key", name="uq_style_vectors_kind_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    key: Mapped[str] = mapped_column(String(1024))
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )


class CatalogSection(Base):
    """One node of a marketplace's catalog tree with its section priority (terms: CONTEXT.md).

    ``code`` is the marketplace's own id, sent back as the filter (Kaspi:
    ``:category:Camping and hiking``); ``path`` is the chain of titles, root first. ``count`` is
    the number of goods under the walk's price cap. ``user_priority`` is the user's own value:
    only the user writes it. ``collected_at`` is when the last finished walk of the section began.
    """

    __tablename__ = "catalog_sections"
    __table_args__ = (
        UniqueConstraint("source", "code", name="uq_catalog_sections_source_code"),
        CheckConstraint("auto_priority BETWEEN 0 AND 3", name="ck_catalog_sections_auto_priority"),
        CheckConstraint("user_priority BETWEEN 0 AND 3", name="ck_catalog_sections_user_priority"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(16))
    code: Mapped[str] = mapped_column(String(256))
    parent_code: Mapped[str | None] = mapped_column(String(256), nullable=True)
    title: Mapped[str] = mapped_column(Text)
    path: Mapped[list[str]] = mapped_column(JsonType)
    level: Mapped[int] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer)
    auto_priority: Mapped[int] = mapped_column(Integer)
    user_priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    collected_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Card(Base):
    """A product as a catalog walk found it: its section, place in the popular order and price.

    One card per product. A later walk updates everything but ``gift_appeal`` (the assistant's
    estimate) and ``gift_mark`` (the user's 0-3). ``collected_at`` is when the price was last
    read, by a walk or by a shortlist refresh: a card that dropped out of its section's walk
    keeps an older date. ``delivery`` is Kaspi's term code (``EXPRESS``); ``delivery_date`` (ISO)
    and ``in_stock`` come from a shortlist refresh, and a walk that meets the card again resets
    them.
    """

    __tablename__ = "cards"
    __table_args__ = (
        UniqueConstraint("product_id", name="uq_cards_product_id"),
        CheckConstraint("gift_mark BETWEEN 0 AND 3", name="ck_cards_gift_mark"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    section_id: Mapped[int] = mapped_column(
        ForeignKey("catalog_sections.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    price: Mapped[int] = mapped_column(Integer)
    delivery: Mapped[str | None] = mapped_column(String(32), nullable=True)
    delivery_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    in_stock: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    image_urls: Mapped[list[str]] = mapped_column(JsonType)
    gift_appeal: Mapped[float | None] = mapped_column(Float, nullable=True)
    gift_mark: Mapped[int | None] = mapped_column(Integer, nullable=True)
    collected_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )
