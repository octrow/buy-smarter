"""Store roundtrip, merge logic, and resolution order.

No network/LLM: the store is the suite's tmp SQLite (tests/conftest.py), emptied per test.
"""

from buysmarter.db import repo
from buysmarter.db.base import async_session
from buysmarter.knowledge import store as store_mod
from buysmarter.knowledge.brands import IRRIGATOR_BRAND_BOOK, BrandBook
from buysmarter.knowledge.ingredients import ActiveSubstance, IngredientBook
from buysmarter.knowledge.models_book import IRRIGATOR_MODEL_BOOK, ModelBook, ModelEntry
from buysmarter.knowledge.store import (
    get_stored_books,
    merge_brand_books,
    merge_model_books,
    resolve_books,
    save_knowledge,
)


def _sample_books() -> tuple[BrandBook, ModelBook]:
    brand = BrandBook(tiers={"Roborock": "A", "Xiaomi": "C"}, aliases={"Сяоми": "Xiaomi"})
    model = ModelBook(entries=[ModelEntry(canonical="Roborock S8", brand="Roborock", codes=["S8"])])
    return brand, model


async def test_save_then_load_roundtrip() -> None:
    brand, model = _sample_books()
    await save_knowledge("робот-пылесос", brand, model, "opus")

    got_brand, got_model = await get_stored_books("робот-пылесос")
    assert got_brand is not None and got_model is not None
    assert got_brand.tiers == {"Roborock": "A", "Xiaomi": "C"}
    assert got_brand.aliases == {"Сяоми": "Xiaomi"}
    assert got_model.entries[0].canonical == "Roborock S8"


async def test_get_stored_books_missing_category_is_none() -> None:
    assert await get_stored_books("unknown-category") == (None, None)


async def test_resolution_prefers_stored_over_seed() -> None:
    # "ирригатор" has a static seed; a stored book must win over it.
    brand = BrandBook(tiers={"Waterpik": "A"}, aliases={})
    model = ModelBook(entries=[ModelEntry(canonical="Custom X", brand="Waterpik")])
    await save_knowledge("ирригатор", brand, model, "opus")

    got_brand, got_model = await resolve_books("ирригатор")
    assert got_brand is not brand  # re-parsed, not the same instance
    assert got_brand.tiers == {"Waterpik": "A"}
    assert got_brand is not IRRIGATOR_BRAND_BOOK
    assert got_model.entries[0].canonical == "Custom X"


async def test_resolution_falls_back_to_seed_when_unstored() -> None:
    got_brand, got_model = await resolve_books("ирригатор портативный")
    assert got_brand is IRRIGATOR_BRAND_BOOK
    assert got_model is IRRIGATOR_MODEL_BOOK


async def test_resolution_none_when_no_store_and_no_seed() -> None:
    assert await resolve_books("совершенно новая категория") == (None, None)


# --- Related-category matching (fix B: "sunscreen" must find "kosmetika") -


async def test_no_substring_match_tea_does_not_find_kettle() -> None:
    """Finding #15: "чай" used to borrow "чайник"'s books by plain substring."""
    await save_knowledge("чайник", BrandBook(tiers={"Tefal": "A"}), ModelBook(), "opus")

    assert await resolve_books("чай", use_llm=False) == (None, None)


async def test_a_synonym_finds_its_profile_without_an_llm(caplog) -> None:
    await _put_raw(
        "кроссовки",
        {"brand_book": {"tiers": {"Nike": "A"}}, "synonyms": ["кеды спортивные"]},
    )

    with caplog.at_level("INFO"):
        resolved = await store_mod.resolve_profile("кеды спортивные", use_llm=False)

    assert resolved.brand_book is not None and resolved.brand_book.tiers == {"Nike": "A"}
    assert resolved.brand_book_owner == "кроссовки"
    assert "knowledge matched" in caplog.text


async def test_a_related_profile_gives_books_and_capabilities_with_its_owner(monkeypatch) -> None:
    await save_knowledge(
        "косметика",
        BrandBook(tiers={"CeraVe": "B"}),
        ModelBook(),
        "opus",
        category_type="composition_driven",
        ingredient_book=IngredientBook(substances=[ActiveSubstance(canonical="адапален")]),
    )
    monkeypatch.setattr(store_mod, "system_one", _jev_choice("косметика", 0.98))

    resolved = await store_mod.resolve_profile("крем с адапаленом", use_llm=True)

    assert resolved.slug == "крем-с-адапаленом"
    assert resolved.brand_book_owner == resolved.model_book_owner == "косметика"
    assert resolved.found == "косметика"
    assert resolved.ingredient_book is not None
    assert await store_mod.resolve_composition("крем с адапаленом") == (
        "composition_driven",
        resolved.ingredient_book,
    )


async def test_the_parent_fills_what_the_profile_lacks() -> None:
    model = ModelBook(entries=[ModelEntry(canonical="Клензит", brand="Glenmark")])
    await save_knowledge("косметика", BrandBook(tiers={"CeraVe": "B"}), model, "opus")
    await _put_raw(
        "крем-от-акне", {"brand_book": {"tiers": {"Galderma": "A"}}, "parent": "косметика"}
    )

    resolved = await store_mod.resolve_profile("крем от акне", use_llm=False)

    assert resolved.brand_book is not None and resolved.brand_book.tiers == {"Galderma": "A"}
    assert resolved.model_book == model
    assert resolved.model_book_owner == "косметика"


async def test_resolution_matches_via_llm_when_substring_misses(monkeypatch) -> None:
    """LLM path: "sunscreen" doesn't substring-match "kosmetika" but should."""
    brand = BrandBook(tiers={"La Roche-Posay": "A"}, aliases={})
    model = ModelBook(entries=[])
    await save_knowledge("косметика", brand, model, "opus")

    async def _fake_generate(prompt, response_model, *, model=None, **kwargs):
        return response_model(index=0)

    monkeypatch.setattr(store_mod, "generate", _fake_generate)

    got_brand, _got_model = await resolve_books("sunscreen", use_llm=True)

    assert got_brand is not None
    assert got_brand.tiers == {"La Roche-Posay": "A"}


async def test_resolution_llm_null_index_returns_seed_fallback(monkeypatch) -> None:
    """LLM says no stored category applies -> falls through to seed/None, not a crash."""
    brand = BrandBook(tiers={"La Roche-Posay": "A"}, aliases={})
    model = ModelBook(entries=[])
    await save_knowledge("косметика", brand, model, "opus")

    async def _fake_generate(prompt, response_model, *, model=None, **kwargs):
        return response_model(index=None)

    monkeypatch.setattr(store_mod, "generate", _fake_generate)

    assert await resolve_books("sunscreen", use_llm=True) == (None, None)


async def test_resolution_llm_failure_is_graceful(monkeypatch) -> None:
    """An LLM error during category matching must not raise — fail to None."""
    brand = BrandBook(tiers={"La Roche-Posay": "A"}, aliases={})
    model = ModelBook(entries=[])
    await save_knowledge("косметика", brand, model, "opus")

    async def _boom(prompt, response_model, *, model=None, **kwargs):
        raise store_mod.LlmError("cli down")

    monkeypatch.setattr(store_mod, "generate", _boom)

    assert await resolve_books("sunscreen", use_llm=True) == (None, None)


# --- Jev first, LLM fallback ----------------------------------------------


def _jev_choice(choice: str, confidence: float):
    async def _fake_system_one(state, questions):
        return {"match": {"type": "choice", "choice": choice, "confidence": confidence}}

    return _fake_system_one


def _llm_must_not_run(*args, **kwargs):
    raise AssertionError("LLM fallback ran although Jev was confident")


async def test_jev_confident_match_skips_llm(monkeypatch) -> None:
    await save_knowledge("косметика", BrandBook(tiers={"CeraVe": "B"}), ModelBook(), "opus")
    monkeypatch.setattr(store_mod, "system_one", _jev_choice("косметика", 0.98))
    monkeypatch.setattr(store_mod, "generate", _llm_must_not_run)

    got_brand, _ = await resolve_books("sunscreen", use_llm=True)

    assert got_brand is not None
    assert got_brand.tiers == {"CeraVe": "B"}


async def test_jev_confident_no_match_returns_none(monkeypatch) -> None:
    await save_knowledge("косметика", BrandBook(tiers={"CeraVe": "B"}), ModelBook(), "opus")
    monkeypatch.setattr(store_mod, "system_one", _jev_choice(store_mod._NO_MATCH, 1.0))
    monkeypatch.setattr(store_mod, "generate", _llm_must_not_run)

    assert await resolve_books("ноутбук", use_llm=True) == (None, None)


async def test_jev_unsure_is_no_match_without_asking_the_llm(monkeypatch) -> None:
    # The LLM behind this fallback answered "чехол для iPhone 15" -> "смартфон" and found
    # nothing for "кроссовки" and "крем": an unsure Jev now means no related category.
    await save_knowledge("косметика", BrandBook(tiers={"CeraVe": "B"}), ModelBook(), "opus")
    monkeypatch.setattr(store_mod, "system_one", _jev_choice("косметика", 0.51))
    monkeypatch.setattr(store_mod, "generate", _llm_must_not_run)

    assert await resolve_books("зубная щетка", use_llm=True) == (None, None)


def test_jev_question_lists_stored_slugs_and_no_match() -> None:
    question = store_mod.match_category_question("sunscreen", ["косметика", "смартфон"])
    assert question["type"] == "choice"
    assert list(question["criteria"]) == ["косметика", "смартфон", store_mod._NO_MATCH]


def test_merge_brand_books_keeps_the_base_brands_and_adds_new_ones() -> None:
    base = BrandBook(
        tiers={"Xiaomi": "C", "Dreame": "B"},
        aliases={"Сяоми": "Xiaomi"},
        official_sellers={"Xiaomi": ["Xiaomi Official"]},
    )
    overlay = BrandBook(
        tiers={"XIAOMI": "A", "Roborock": "A", "ROBOROCK": "B"},
        aliases={"сяоми": "XIAOMI", "Робо": "ROBOROCK"},
        official_sellers={"xiaomi": ["Technodom"], "Roborock": ["Roborock KZ"]},
    )

    merged = merge_brand_books(base, overlay)
    assert merged.tiers == {"Xiaomi": "C", "Dreame": "B", "Roborock": "A"}
    assert merged.aliases == {"Сяоми": "Xiaomi", "Робо": "Roborock"}
    assert merged.official_sellers == {"Xiaomi": ["Xiaomi Official"], "Roborock": ["Roborock KZ"]}
    assert merge_brand_books(base, overlay, rated=["xiaomi"]).tiers["Xiaomi"] == "A"


def test_merge_model_books_overlay_wins_by_canonical() -> None:
    base = ModelBook(
        entries=[
            ModelEntry(canonical="Roborock S8", brand="Roborock", codes=["S8"]),
            ModelEntry(canonical="Xiaomi X10", brand="Xiaomi"),
        ]
    )
    overlay = ModelBook(
        entries=[ModelEntry(canonical="Roborock S8", brand="Roborock", codes=["S8", "S8PRO"])]
    )

    merged = merge_model_books(base, overlay)
    by_canon = {e.canonical: e for e in merged.entries}
    assert set(by_canon) == {"Roborock S8", "Xiaomi X10"}
    assert by_canon["Roborock S8"].codes == ["S8", "S8PRO"]


def test_merge_model_books_matches_a_model_whatever_the_case_and_brand_prefix() -> None:
    base = ModelBook(
        entries=[
            ModelEntry(canonical="Comfee CDWC421BE-i", brand="Comfee", aliases=["421"]),
            ModelEntry(canonical="Midea MCFD42900 MINI", brand="Midea"),
        ]
    )
    overlay = ModelBook(
        entries=[
            ModelEntry(canonical="CDWC421BE-i", brand="comfee", aliases=["кубик"]),
            ModelEntry(canonical="Midea MCFD42900 Mini", brand="midea"),
        ]
    )

    merged = merge_model_books(base, overlay)
    assert [e.canonical for e in merged.entries] == [
        "Comfee CDWC421BE-i",
        "Midea MCFD42900 Mini",
    ]
    assert merged.entries[0].aliases == ["421", "кубик"]
    kept = merge_model_books(
        ModelBook(entries=[ModelEntry(canonical="A1", brand="A", specs={"Высота": "50 см"})]),
        ModelBook(entries=[ModelEntry(canonical="A1", brand="A", codes=["A1"])]),
    )
    assert kept.entries[0].specs == {"Высота": "50 см"}


# --- one-time import of the pre-store JSON files ------------------------------


def _legacy_dir():
    import os
    import shutil
    from pathlib import Path

    path = Path(os.environ["BUYSMARTER_KNOWLEDGE_DIR"])
    for leftover in (path, path.with_name(path.name + ".imported")):
        shutil.rmtree(leftover, ignore_errors=True)
    path.mkdir(parents=True)
    return path


def _legacy_payload(canonical: str) -> str:
    import json

    model = ModelBook(entries=[ModelEntry(canonical=canonical, brand="Acme", codes=["X1"])])
    return json.dumps(
        {"brand_book": BrandBook().model_dump(mode="json"), "model_book": model.model_dump()},
        ensure_ascii=False,
    )


async def test_legacy_import_adds_missing_categories_and_keeps_stored_ones() -> None:
    legacy = _legacy_dir()
    brand, model = _sample_books()
    await save_knowledge("пылесос", brand, model, generated_by="test")
    (legacy / "пылесос.json").write_text(_legacy_payload("Old"), encoding="utf-8")
    (legacy / "фен.json").write_text(_legacy_payload("Acme X1"), encoding="utf-8")
    (legacy / "битый.json").write_text("{not json", encoding="utf-8")

    await store_mod.import_legacy_dir()

    _, kept = await get_stored_books("пылесос")
    _, imported = await get_stored_books("фен")
    assert kept is not None and [e.canonical for e in kept.entries] == ["Roborock S8"]
    assert imported is not None and [e.canonical for e in imported.entries] == ["Acme X1"]
    assert await get_stored_books("битый") == (None, None)
    assert not legacy.exists() and legacy.with_name(legacy.name + ".imported").is_dir()


# --- saving merges into the stored record (phase 1, decision 2) --------------


async def _raw(slug: str) -> dict:
    return await store_mod.load_knowledge(slug) or {}


async def _put_raw(slug: str, payload: dict) -> None:
    async with async_session() as session:
        await repo.upsert_category_knowledge(session, slug, payload)


async def test_saving_a_model_book_keeps_every_other_key() -> None:
    brand, model = _sample_books()
    await _put_raw(
        "косметика",
        {
            "brand_book": brand.model_dump(mode="json"),
            "model_book": ModelBook().model_dump(mode="json"),
            "parent": "уход",
            "synonyms": ["cosmetics"],
            "capabilities": {"composition": {"enabled": True, "params": {}, "set_by": "user"}},
            "generated_by": "opus",
        },
    )

    await save_knowledge("косметика", model_book=model, generated_by="free-stack")

    raw = await _raw("косметика")
    assert raw["parent"] == "уход"
    assert raw["synonyms"] == ["cosmetics"]
    assert raw["capabilities"]["composition"]["set_by"] == "user"
    assert raw["brand_book"] == brand.model_dump(mode="json")
    assert raw["model_book"] == model.model_dump(mode="json")


async def test_generated_by_is_kept_and_the_last_writer_is_updated_by() -> None:
    brand, model = _sample_books()
    await save_knowledge("робот-пылесос", brand, model, "opus")

    await save_knowledge("робот-пылесос", model_book=model, generated_by="free-stack")

    raw = await _raw("робот-пылесос")
    assert raw["generated_by"] == "opus"
    assert raw["updated_by"] == "free-stack"


async def test_a_model_only_save_to_a_new_slug_writes_no_brand_book_or_type() -> None:
    _, model = _sample_books()

    await save_knowledge("пылесос", model_book=model, generated_by="free-stack")

    raw = await _raw("пылесос")
    assert "brand_book" not in raw and "category_type" not in raw
    assert raw["generated_by"] == "free-stack"


# --- healing records the old alias save copied (phase 1, decision 8) --------------


def _cosmetics_books() -> tuple[BrandBook, ModelBook]:
    brand = BrandBook(tiers={"CeraVe": "B", "Galderma": "A"})
    model = ModelBook(entries=[ModelEntry(canonical="Дифферин", brand="Galderma")])
    return brand, model


async def _store_cosmetics() -> None:
    brand, model = _cosmetics_books()
    await save_knowledge(
        "косметика",
        brand,
        model,
        "opus",
        category_type="composition_driven",
        ingredient_book=IngredientBook(substances=[ActiveSubstance(canonical="адапален")]),
    )


async def test_a_copy_left_by_the_alias_save_is_healed_once(monkeypatch, caplog) -> None:
    await _store_cosmetics()
    brand, model = _cosmetics_books()
    learned = ModelBook(
        entries=[ModelEntry(canonical="Дифферин", brand="Galderma", aliases=["дифферин гель б/у"])]
    )
    await _put_raw(  # what _persist_learned_aliases wrote before phase 1
        "крем-с-адапаленом",
        {
            "brand_book": brand.model_dump(mode="json"),
            "model_book": learned.model_dump(mode="json"),
            "category_type": "spec_driven",
            "generated_by": "free-stack",
        },
    )
    monkeypatch.setattr(store_mod, "system_one", _jev_choice("косметика", 0.98))

    with caplog.at_level("INFO"):
        resolved = await store_mod.resolve_profile("крем с адапаленом", use_llm=True)

    assert resolved.ingredient_book is not None  # composition again, from the parent
    assert "knowledge healed: крем-с-адапаленом -> parent косметика" in caplog.text
    child = await _raw("крем-с-адапаленом")
    assert child["parent"] == "косметика" and child["heal_checked"] is True
    assert "brand_book" not in child and "model_book" not in child
    parent = await _raw("косметика")
    assert parent["model_book"]["entries"][0]["aliases"] == ["дифферин гель б/у"]
    assert parent["brand_book"] == brand.model_dump(mode="json")

    monkeypatch.setattr(store_mod, "system_one", _llm_must_not_run)
    again = await store_mod.resolve_profile("крем с адапаленом", use_llm=True)
    assert again.model_book_owner == "косметика"


async def test_a_real_spec_driven_record_with_aliases_is_not_healed(monkeypatch) -> None:
    await _store_cosmetics()
    own = BrandBook(tiers={"La Roche-Posay": "A"})
    await _put_raw(  # learned before phase 1, aliases added since
        "крем-для-рук",
        {
            "brand_book": own.model_dump(mode="json"),
            "model_book": ModelBook().model_dump(mode="json"),
            "category_type": "spec_driven",
            "generated_by": "opus",
            "updated_by": "free-stack",
        },
    )
    monkeypatch.setattr(store_mod, "system_one", _jev_choice("косметика", 0.98))

    resolved = await store_mod.resolve_profile("крем для рук", use_llm=True)

    assert resolved.ingredient_book is None
    raw = await _raw("крем-для-рук")
    assert raw["heal_checked"] is True and "parent" not in raw
    assert raw["brand_book"] == own.model_dump(mode="json")


# --- A closer composition profile per query (finding #25) -------------------------


async def _creams() -> None:
    """A general "крем" learned with its own book, and the closer acne profile."""
    await save_knowledge(
        "крем",
        BrandBook(tiers={"Nivea": "B"}),
        ModelBook(),
        "opus",
        category_type="composition_driven",
        ingredient_book=IngredientBook(substances=[ActiveSubstance(canonical="пантенол")]),
    )
    await save_knowledge(
        "средства-от-акне",
        BrandBook(tiers={"Galderma": "A"}),
        ModelBook(),
        "opus",
        category_type="composition_driven",
        ingredient_book=IngredientBook(substances=[ActiveSubstance(canonical="адапален")]),
    )


def _substances(resolved) -> list[str]:
    return [s.canonical for s in resolved.ingredient_book.substances]


def _jev_must_not_run(*args, **kwargs):
    raise AssertionError("Jev ran for a query its own record covers")


async def test_a_closer_composition_profile_beats_the_general_own_record(monkeypatch) -> None:
    await _creams()
    await store_mod.set_user_choice("крем", "used_market", False)
    before = await store_mod.load_knowledge("крем")
    monkeypatch.setattr(store_mod, "system_one", _jev_choice("средства-от-акне", 0.98))

    resolved = await store_mod.resolve_profile("крем", search_phrase="крем от акне")

    assert _substances(resolved) == ["адапален"]
    assert resolved.brand_book.tiers == {"Galderma": "A"}
    assert resolved.brand_book_owner == resolved.model_book_owner == "средства-от-акне"
    assert resolved.found == "средства-от-акне"
    assert resolved.capabilities["used_market"].user is False  # the own record's switch
    assert await store_mod.load_knowledge("крем") == before  # nothing written


async def test_no_closer_profile_keeps_the_own_record(monkeypatch) -> None:
    await _creams()
    monkeypatch.setattr(store_mod, "system_one", _jev_choice("средства-от-акне", 0.2))

    resolved = await store_mod.resolve_profile("крем", search_phrase="крем для рук")

    assert _substances(resolved) == ["пантенол"]
    assert resolved.found == "крем"


async def test_no_closer_lookup_without_more_words_an_llm_or_composition(monkeypatch) -> None:
    await _creams()
    await save_knowledge(
        "смартфон",
        BrandBook(tiers={"Apple": "A"}),
        ModelBook(),
        "opus",
        category_type="spec_driven",
    )
    monkeypatch.setattr(store_mod, "system_one", _jev_must_not_run)
    monkeypatch.setattr(store_mod, "generate", _jev_must_not_run)

    same = await store_mod.resolve_profile("крем", search_phrase="крем")
    offline = await store_mod.resolve_profile("крем", use_llm=False, search_phrase="крем от акне")
    phone = await store_mod.resolve_profile("смартфон", search_phrase="смартфон iPhone 13")

    assert _substances(same) == _substances(offline) == ["пантенол"]
    assert phone.found == "смартфон"


async def test_a_switch_on_a_related_profile_binds_no_other_query_to_it(monkeypatch) -> None:
    await save_knowledge(
        "средства-от-акне",
        BrandBook(tiers={"Galderma": "A"}),
        ModelBook(),
        "opus",
        category_type="composition_driven",
        ingredient_book=IngredientBook(substances=[ActiveSubstance(canonical="адапален")]),
    )
    await store_mod.set_user_choice("крем", "used_market", False)  # the report's switch (В4)

    monkeypatch.setattr(store_mod, "system_one", _jev_choice("средства-от-акне", 0.98))
    acne = await store_mod.resolve_profile("крем", search_phrase="крем от акне")
    monkeypatch.setattr(store_mod, "system_one", _jev_choice(store_mod._NO_MATCH, 1.0))
    hands = await store_mod.resolve_profile("крем", search_phrase="крем для рук")

    assert _substances(acne) == ["адапален"]
    assert acne.capabilities["used_market"].user is False
    assert hands.ingredient_book is None
    assert hands.capabilities["used_market"].user is False


def test_merge_brand_books_takes_the_notes_counterfeit_risk() -> None:
    base = BrandBook(tiers={"Adidas": "A"}, counterfeit_risk={"Adidas": "normal", "Puma": "high"})
    overlay = BrandBook(counterfeit_risk={"adidas": "high"})

    merged = merge_brand_books(base, overlay)

    assert merged.counterfeit_risk == {"Adidas": "high", "Puma": "high"}
