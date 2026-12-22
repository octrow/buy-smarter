"""LLM generation + extraction of per-category BrandBook + ModelBook.

Two entry points, both routed through the mandatory LLM cache (``llm.adapter``):

* ``generate_category_knowledge`` — builds knowledge for ANY category from the
  model's own knowledge. This is a deep-knowledge task (real reasoning over the
  brand landscape of an arbitrary category, incl. CIS-region brands on
  Kaspi/Wildberries), so it uses real Sonnet 5.6 (the ``sonnet-sub`` combo) per the
  model policy in ``llm/adapter.py``.
* ``extract_category_knowledge`` — pulls the same two books out of the user's own
  research notes (a markdown file). This is a mechanical extraction from supplied
  text, so it uses ``sonnet``.
"""

import asyncio
import re
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel, Field, field_validator, model_validator

from buysmarter.capabilities.benchmark import BENCHMARK
from buysmarter.capabilities.benchmark_providers import (
    BENCHMARK_PROVIDERS,
    PROVIDER_KEY,
    ProviderName,
)
from buysmarter.knowledge.brands import BrandBook
from buysmarter.knowledge.ingredients import IngredientBook, merge_ingredient_books
from buysmarter.knowledge.models_book import ModelBook
from buysmarter.knowledge.profile import (
    COMPOSITION_DRIVEN,
    SPEC_DRIVEN,
    CapabilitySetting,
    CategoryProfile,
)
from buysmarter.knowledge.store import (
    load_profile,
    merge_brand_books,
    merge_model_books,
    save_knowledge,
    with_book_spelling,
)
from buysmarter.llm.adapter import generate
from buysmarter.services.official_stores import verify_store_floors

# Deep-knowledge task with web search: Sonnet 5.6 through the OmniRoute "sonnet-sub"
# combo (the "sonnet" alias is the free stack), per the model policy in llm/adapter.py.
GENERATE_KNOWLEDGE_MODEL = "sonnet-sub"
# Extraction from user-supplied notes is mechanical — sonnet is enough.
EXTRACT_KNOWLEDGE_MODEL = "sonnet"


class CategoryKnowledgeResult(BaseModel):
    """LLM response envelope: the books + type for one product category.

    ``category_type`` classifies the category (docs/PLAN.md); ``ingredient_book``
    is populated only for ``composition_driven`` categories (cosmetics/pharma);
    ``benchmark_provider`` names a provider from the registry (an enum in the schema),
    and anything else reads as none.
    """

    brand_book: BrandBook
    model_book: ModelBook
    category_type: str = SPEC_DRIVEN
    ingredient_book: IngredientBook = Field(default_factory=IngredientBook)
    benchmark_provider: ProviderName | None = None
    # From notes only: brands whose trust the notes judge themselves; their tier
    # beats the stored one, every other notes tier only fills a missing brand.
    rated_brands: list[str] = Field(default_factory=list)

    @field_validator("benchmark_provider", mode="before")
    @classmethod
    def _known_provider(cls, value: Any) -> Any:
        return value if value in BENCHMARK_PROVIDERS else None

    @model_validator(mode="before")
    @classmethod
    def _hoist_nested_type(cls, data: object) -> object:
        """Lift ``category_type`` the model nested inside a book (live opus answer
        put it in ``model_book``), so the top-level default never silently wins."""
        if not isinstance(data, dict) or "category_type" in data:
            return data
        for book in ("model_book", "brand_book", "ingredient_book"):
            nested = data.get(book)
            if isinstance(nested, dict) and "category_type" in nested:
                return {**data, "category_type": nested["category_type"]}
        return data


def _normalize_type(category_type: str, ingredient_book: IngredientBook) -> str:
    """Coerce the model's classification to a known value (default spec-driven).

    The schema allows substances only for composition-driven categories, so a
    non-empty ingredient book outvotes a missing or garbled type.
    """
    if category_type == COMPOSITION_DRIVEN or ingredient_book.substances:
        return COMPOSITION_DRIVEN
    return SPEC_DRIVEN


# Web-search grounding (docs/PLAN.md "Ranking-фиксы"): parametric memory alone
# goes stale fast for a fast-moving category — this preamble is prepended to
# the generate prompt when ``web_search=True`` so the CLI call actually
# runs its built-in WebSearch tool before answering, instead of guessing from
# training data. The tool is CLI-only (``llm.adapter.generate(cli_tools="WebSearch")``):
# an API-key route gets the same text without it, so the text covers both cases.
_WEB_RESEARCH_GUIDE = (
    "If you have a web search tool, run several searches before answering, to ground this "
    "in the CURRENT market, not just what you already know. If you have none, do not claim "
    "to have searched: answer from your own knowledge and leave reference_price null and "
    "official_stores and official_sellers empty. What to search for:\n"
    '1. "лучшие <category>" / "best <category>" rankings and reviews for the '
    "current year;\n"
    "2. availability and popular brands for this category on Kaspi.kz, Ozon "
    "and Wildberries specifically for Kazakhstan/CIS shoppers;\n"
    "3. known counterfeit-prone or fake/mimicked brand names in this "
    "category (e.g. spaced-out or homoglyph spellings of a real brand). "
    "These must NOT get a tier: a mimicked or counterfeit spelling belongs in "
    "NEITHER `tiers` NOR `aliases`;\n"
    "4. current model lines with their codes/SKUs;\n"
    "5. for each tier A/B brand, its official Kazakhstan online store (e.g. "
    "puma.kz, adidas.kz) and the URL of that store's catalog page for this "
    "category, sorted by price ascending when the site supports it; and the "
    "seller names of its official store / distributor on Kaspi.kz and Ozon.kz;\n"
    "6. the official KZ price of the model lines you list.\n\n"
    "With search results, base tiers, aliases and model entries on what they "
    "confirm; omit what you cannot verify.\n\n"
)

_SCHEMA_GUIDE = (
    "Return one JSON object with these top-level keys: `brand_book`, `model_book`, "
    "`category_type`, `ingredient_book`, `benchmark_provider`, `rated_brands` ([] unless "
    "the task above says how to fill it).\n\n"
    "`brand_book`:\n"
    "- `tiers`: map each well-known brand name to a trust tier string:\n"
    '  - "A" = clinically/expert-proven category leaders;\n'
    '  - "B" = solid mid-tier, INCLUDING CIS-region brands sold on Kaspi.kz / '
    "Wildberries (e.g. reputable local/regional makers);\n"
    '  - "C" = budget but genuinely decent — do NOT include pure noname brands;\n'
    "  tiers rate trust and authenticity, not price: a big retailer's own budget "
    "brand with verified sellers is B, not C;\n"
    "- `price_floors`: always {}; the app reads real prices from `official_stores` itself;\n"
    "- `aliases`: map alternate spellings to the canonical brand name, INCLUDING "
    'Cyrillic transliterations (e.g. "Сяоми" -> "Xiaomi", "Филипс" -> '
    '"Philips") and sub-brand names sold under their own label (e.g. "Mijia" -> '
    '"Xiaomi"). NEVER alias a product line or model to its brand ("Yeezy", '
    '"Jordan", "Air Max", "iPhone" are models: they go to `model_book`), since '
    "counterfeits put exactly those names in their titles. No alias of 1-2 "
    'letters and no alias that is an ordinary word ("Он", "NB");\n'
    "- `official_stores`: canonical brand -> URL of the brand's official KZ store "
    "catalog page for this category (omit when the brand has no KZ store);\n"
    "- `official_sellers`: canonical brand -> seller/shop names of the brand's "
    "own store or official distributors on Kaspi.kz / Ozon.kz (omit if unknown);\n"
    "- `counterfeit_risk`: canonical brand -> how often it is faked on marketplaces: "
    '"high" (widely faked, e.g. Adidas, Nike, Levi\'s), "low" (small or niche brands '
    'nobody copies), "normal" otherwise; omit when unsure.\n\n'
    "`model_book`:\n"
    "- `entries`: a list of well-known model lines, each with:\n"
    "  - `canonical`: the clean product/model name;\n"
    "  - `brand`: its canonical brand (matching a brand_book tier key);\n"
    '  - `codes`: model codes / SKUs (e.g. "MEO703", "F300", "RL-670");\n'
    "  - `aliases`: common marketplace/OLX title variants for the same model;\n"
    "  - `reference_price`: official price of a genuine item in Kazakhstan, KZT "
    "integer, or null when unknown;\n"
    '  - `specs`: the model\'s sizes when known, as a card states them: {"Ширина": '
    '"55 см", "Глубина": "34.5 см", "Высота": "50 см"}; {} when unknown.\n\n'
    "`category_type`: classify the category as one of:\n"
    f'  - "{SPEC_DRIVEN}" (default) — ranked on specs + brand (electronics, '
    "appliances, tools, irrigators...);\n"
    f'  - "{COMPOSITION_DRIVEN}" — cosmetics, pharmacy, or supplements where the '
    "ACTIVE SUBSTANCE and its concentration matter as much as (or more than) the "
    "brand (e.g. an acne cream is defined by adapalene/benzoyl peroxide, not the "
    "brand name).\n\n"
    f'`ingredient_book`: ONLY for "{COMPOSITION_DRIVEN}" categories (leave '
    "its `substances` list empty otherwise). List the canonical active "
    "substances of this category, each with:\n"
    '  - `canonical`: the active substance name in Russian (e.g. "адапален", '
    '"бензоила пероксид", "азелаиновая кислота");\n'
    "  - `aliases`: spelling/latin/brand-as-substance variants (e.g. "
    '"adapalene", "Differin", "Дифферин");\n'
    '  - `typical_concentrations`: common strengths (e.g. ["0.1%", "0.3%"]);\n'
    "  - `equivalents`: known products sharing this substance, each `{name, "
    "concentration}` — the generic-equivalence group (e.g. Клензит == Differin "
    "== Адаклин by adapalene 0.1%).\n\n"
    "`benchmark_provider`: a performance-index source for the category's models, one of "
    + ", ".join(f'"{key}" ({p.jev_question})' for key, p in BENCHMARK_PROVIDERS.items())
    + ", or null when none applies (most categories).\n\n"
    "Prefer real, verifiable brands, models and substances over guesses. Omit "
    "anything you are unsure exists."
)


def generate_prompt(category: str, *, web_search: bool = True) -> str:
    """Prompt asking the model to build both books for ``category`` from scratch.

    When ``web_search``, the research preamble (``_WEB_RESEARCH_GUIDE``) is
    inserted before the schema guide so the model searches before answering;
    the schema guide itself is unchanged either way.
    """
    preamble = _WEB_RESEARCH_GUIDE if web_search else ""
    return (
        f"You are a product-category expert. For the category: {category!r} "
        "(a shopping category on Kazakhstani/CIS marketplaces such as Kaspi.kz, "
        "Wildberries, Ozon and OLX), produce brand-trust and product-identity "
        "knowledge.\n\n" + preamble + _SCHEMA_GUIDE
    )


def extract_prompt(category: str, notes: str) -> str:
    """Prompt asking the model to extract both books from the user's own notes."""
    return (
        f"Extract brand-trust and product-identity knowledge for the category "
        f"{category!r} from the user's research notes below. Take brands, models, "
        "prices, sellers and stores ONLY from the notes; do not add brands or models that "
        "are not mentioned. Spelling aliases, counterfeit_risk, category_type, ingredient "
        "aliases and benchmark_provider may come from your own knowledge. "
        "A shop or marketplace where a product is sold (Kaspi, Ozon, "
        "Technodom, Sulpak, Mechta, a dealer's site) is NOT an official seller or store: "
        "fill `official_sellers` and `official_stores` only where the notes say outright "
        "that the seller or site is the brand's own or its official distributor; else "
        "leave them empty. Spell each brand one way. `rated_brands`: the brands whose "
        'trust or quality the notes judge themselves ("X is solid", "avoid Y"); a '
        "brand only listed, priced or sold is not rated.\n\n"
        + _SCHEMA_GUIDE
        + f"\n\n--- USER NOTES ---\n{notes}"
    )


class CategoryKnowledge(NamedTuple):
    """What learning returns: both books, the category type, ingredients, the provider."""

    brand: BrandBook
    model: ModelBook
    category_type: str
    ingredient: IngredientBook
    benchmark_provider: str | None = None
    rated_brands: tuple[str, ...] = ()


def _knowledge(result: Any) -> CategoryKnowledge:
    return CategoryKnowledge(
        result.brand_book,
        result.model_book,
        _normalize_type(result.category_type, result.ingredient_book),
        result.ingredient_book,
        result.benchmark_provider,
        tuple(result.rated_brands),
    )


# Web-search calls are slower than a pure-reasoning one — give the CLI enough
# room for several searches plus the actual generation.
_WEB_SEARCH_TIMEOUT = 600


async def generate_category_knowledge(
    category: str, *, web_search: bool = True
) -> CategoryKnowledge:
    """Generate books + type + ingredients for any category (Sonnet 5.6, cached).

    One call classifies the category and, for composition-driven ones,
    returns the ingredient book too — no extra LLM call (docs/PLAN.md).

    ``web_search`` (default True) grounds the call in current (2026) market
    data via the local claude CLI's built-in WebSearch tool (CLI-only —
    ``llm.adapter.generate`` ignores ``cli_tools``/``cli_timeout`` for API
    providers). The prompt text changes with the flag, so the mandatory LLM
    cache naturally keys web-search and non-web-search results separately.
    """
    prompt = generate_prompt(category, web_search=web_search)
    if web_search:
        result = await generate(
            prompt,
            CategoryKnowledgeResult,
            model=GENERATE_KNOWLEDGE_MODEL,
            cli_tools="WebSearch",
            cli_timeout=_WEB_SEARCH_TIMEOUT,
        )
    else:
        result = await generate(prompt, CategoryKnowledgeResult, model=GENERATE_KNOWLEDGE_MODEL)
    return _knowledge(result)


def learned_benchmark(provider: str | None) -> dict[str, Any]:
    """Learning's benchmark setting: on with its provider, or off (phase 3, decision 10)."""
    params = {PROVIDER_KEY: provider} if provider else {}
    setting = CapabilitySetting(enabled=provider is not None, params=params)
    return {BENCHMARK: setting.model_dump(mode="json")}


async def learn_category(category: str, *, web_search: bool = True) -> CategoryKnowledge:
    """Generate a category's knowledge and save it (CLI ``learn-category``, GUI, auto-learning).

    Composition and benchmark are written as learned capabilities, merged by name: a
    user's own choice stays (``update_knowledge``).
    """
    knowledge = await generate_category_knowledge(category, web_search=web_search)
    knowledge = knowledge._replace(brand=await verify_store_floors(knowledge.brand, category))
    await save_knowledge(
        category,
        knowledge.brand,
        knowledge.model,
        GENERATE_KNOWLEDGE_MODEL,
        category_type=knowledge.category_type,
        ingredient_book=knowledge.ingredient,
        capabilities=learned_benchmark(knowledge.benchmark_provider),
    )
    return knowledge


async def _extract_chunk(category: str, notes: str) -> CategoryKnowledge:
    result = await generate(
        extract_prompt(category, notes), CategoryKnowledgeResult, model=EXTRACT_KNOWLEDGE_MODEL
    )
    return _knowledge(result)


# A sonnet answer is cut off at ~12.8k output tokens: ~30 phone models broke the JSON,
# so long notes go to the LLM in chunks of at most this many top-level list items.
MAX_MODELS_PER_CHUNK = 10
_LIST_ITEM = re.compile(r"([-*+]|\d+[.)])\s")


def split_notes(notes: str, max_items: int = MAX_MODELS_PER_CHUNK) -> list[str]:
    """Split notes into chunks of at most ``max_items`` top-level list items each.

    The preamble (lines before the first list item) heads every chunk, and a chunk
    that starts mid-section repeats the section's ``#`` heading. Notes with up to
    ``max_items`` items come back whole, so their prompt and cached answer stay as is.
    """
    lines = notes.splitlines()
    starts = [i for i, line in enumerate(lines) if _LIST_ITEM.match(line)]
    if len(starts) <= max_items:
        return [notes]
    preamble = lines[: starts[0]]
    return ["\n".join(preamble + chunk) for chunk in _chunked(lines[starts[0] :], max_items)]


def _chunked(lines: list[str], max_items: int) -> list[list[str]]:
    """``lines`` cut before the item (or heading) past ``max_items``; a chunk that starts
    mid-section repeats the section's ``#`` heading."""
    chunks: list[list[str]] = [[]]
    count, heading = 0, ""
    for line in lines:
        is_heading, is_item = line.startswith("#"), bool(_LIST_ITEM.match(line))
        if count >= max_items and (is_heading or is_item):
            chunks.append([] if is_heading or not heading else [heading])
            count = 0
        heading = line if is_heading else heading
        count += is_item
        chunks[-1].append(line)
    return chunks


async def extract_category_knowledge(category: str, notes: str) -> CategoryKnowledge:
    """Extract books + type + ingredients from user research notes (sonnet, cached).

    Long notes are extracted chunk by chunk (``split_notes``) and merged; any failed
    chunk fails the whole extraction.
    """
    parts = await asyncio.gather(*(_extract_chunk(category, c) for c in split_notes(notes)))
    knowledge = parts[0]
    for part in parts[1:]:
        knowledge = knowledge._replace(
            brand=merge_brand_books(knowledge.brand, part.brand),
            model=merge_model_books(knowledge.model, part.model),
            ingredient=merge_ingredient_books(knowledge.ingredient, part.ingredient),
            benchmark_provider=knowledge.benchmark_provider or part.benchmark_provider,
            rated_brands=knowledge.rated_brands + part.rated_brands,
        )
        if part.category_type == COMPOSITION_DRIVEN:
            knowledge = knowledge._replace(category_type=COMPOSITION_DRIVEN)
    return knowledge


async def learn_from_notes(
    file: Path, category: str
) -> tuple[BrandBook, ModelBook, str, IngredientBook]:
    """Extract knowledge from research notes and merge it over the category's own record.

    CLI ``learn`` and the app's «Из заметок…»; returns the merged books and the shown type.
    """
    notes = file.read_text(encoding="utf-8")
    (
        new_brand,
        new_model,
        new_type,
        new_ingredient,
        provider,
        rated,
    ) = await extract_category_knowledge(category, notes)
    # The category's own record only: a parent's or a related category's knowledge
    # must not be copied into this one (phase 1, decision 6).
    stored = await load_profile(category) or CategoryProfile(slug=category)
    stored_brand, stored_model = stored.brand_book, stored.model_book
    stored_ingredient = stored.ingredient_book
    # The notes are the overlay: they add brands; a stored brand keeps its tier. Notes never
    # write official stores: the extractor took product pages and RU sites for them, and
    # only web learning checks a store's prices (``verify_store_floors``).
    new_brand = new_brand.model_copy(update={"official_stores": {}})
    merged_brand = merge_brand_books(stored_brand or BrandBook(), new_brand, rated)
    merged_model = with_book_spelling(
        merge_model_books(stored_model or ModelBook(), new_model), merged_brand
    )
    merged_ingredient = merge_ingredient_books(
        stored_ingredient or IngredientBook(), new_ingredient
    )
    # An extraction that found no substances neither downgrades a stored composition
    # category nor writes a type, which would stop the record inheriting its parent's.
    composition = new_type == COMPOSITION_DRIVEN or stored_ingredient is not None
    await save_knowledge(
        category,
        merged_brand,
        merged_model,
        EXTRACT_KNOWLEDGE_MODEL,
        category_type=COMPOSITION_DRIVEN if composition else None,
        ingredient_book=merged_ingredient if composition else None,
        # notes that name no provider say nothing about benchmark: it stays as stored
        capabilities=learned_benchmark(provider) if provider else None,
    )
    shown_type = COMPOSITION_DRIVEN if composition else new_type
    return merged_brand, merged_model, shown_type, merged_ingredient
