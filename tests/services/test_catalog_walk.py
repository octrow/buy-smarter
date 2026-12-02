"""Catalog walk on the suite's tmp SQLite store; Kaspi replays saved responses (tests/fakes.py)."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from buysmarter.db import repo
from buysmarter.db.base import async_session, utcnow
from buysmarter.db.models import Card, CatalogSection, PriceSnapshot, Product
from buysmarter.llm import gift_appeal
from buysmarter.llm.adapter import LlmError
from buysmarter.services import catalog_walk as walk
from tests.fakes import CAMPING, CAR_GOODS, FISHING, SPORTS, FakeKaspiCatalog, jev_scores

REPLACEMENT_PARTS = ":category:Replacement parts"


async def _synced() -> list[CatalogSection]:
    return await walk.load_sections(FakeKaspiCatalog())


def _titled(sections: list[CatalogSection], title: str) -> CatalogSection:
    (section,) = [s for s in sections if s.title == title]
    return section


async def _set_priority(section: CatalogSection, priority: int | None) -> None:
    async with async_session() as session:
        await repo.set_section_priority(session, section.id, priority)


async def _cards() -> list[Card]:
    async with async_session() as session:
        return list((await session.execute(select(Card).order_by(Card.position))).scalars())


def test_the_tree_is_read_with_each_sections_place_and_chain_of_names() -> None:
    nodes = {n.title: n for n in walk.parse_tree(FakeKaspiCatalog().trees[SPORTS])}

    camping = nodes["Кемпинг"]
    assert (camping.level, camping.parent_code, camping.count) == (3, CAMPING, 9377)
    assert camping.path == ["Спорт, туризм", "Туризм и отдых на природе", "Кемпинг"]
    assert nodes["Спорт, туризм"].parent_code is None


async def test_the_tree_is_stored_once_and_read_from_kaspi_one_top_section_at_a_time() -> None:
    kaspi = FakeKaspiCatalog()

    sections = await walk.load_sections(kaspi)
    again = await walk.load_sections(kaspi)

    assert kaspi.calls == [("", 0), (CAR_GOODS, 0), (SPORTS, 0)]  # the second read asks nothing
    assert [s.code for s in again] == [s.code for s in sections]
    assert {s.level for s in sections} == {1, 2, 3}


async def test_a_section_over_the_threshold_gives_way_to_its_subsections() -> None:
    plan = {s.title for s in walk.walk_plan(await _synced(), threshold=50_000)}

    assert "Туризм и отдых на природе" in plan  # 42 335 cards: walked whole
    assert "Кемпинг" not in plan  # its parent covers it
    assert "Товары для рыбалки" not in plan  # 133 681: its subsections go instead
    assert "Товары для оснасток" in plan  # 80 343, but the third level is the deepest


async def test_the_three_car_sections_are_left_out_until_the_user_says_otherwise() -> None:
    sections = await _synced()

    plan = {s.title for s in walk.walk_plan(sections)}

    assert not plan & {"Двигатель", "Автохимия и автокосметика", "Защита и внешний тюнинг"}
    assert "Чехлы для салона" in plan  # Автоаксессуары are walked
    await _set_priority(_titled(sections, "Автозапчасти"), 1)
    assert "Двигатель" in {s.title for s in walk.walk_plan(await _synced())}


async def test_the_users_priority_covers_the_subsections_and_goes_first() -> None:
    sections = await _synced()
    await _set_priority(_titled(sections, "Товары для рыбалки"), 3)
    await _set_priority(_titled(sections, "Товары для оснасток"), 0)

    sections = await _synced()
    plan = walk.walk_plan(sections)

    by_code = {s.code: s for s in sections}
    fishing = [s for s in sections if s.parent_code == FISHING]
    assert [s.parent_code for s in plan[: len(fishing) - 1]] == [FISHING] * (len(fishing) - 1)
    assert walk.effective_priority(plan[0], by_code) == 3
    assert "Товары для оснасток" not in {s.title for s in plan}  # its own 0 wins over the 3 above


async def test_a_repeated_read_of_the_tree_keeps_the_users_priority() -> None:
    sections = await _synced()
    await _set_priority(_titled(sections, "Кемпинг"), 3)

    again = await walk.load_sections(FakeKaspiCatalog(), refresh=True)

    assert len(again) == len(sections)
    assert _titled(again, "Кемпинг").user_priority == 3
    assert _titled(again, "Автозапчасти").auto_priority == 0


async def test_a_section_is_found_by_its_title_before_a_part_of_a_path() -> None:
    sections = await _synced()

    assert [s.level for s in walk.find_sections(sections, "кемпинг")] == [3]
    assert [s.title for s in walk.find_sections(sections, CAMPING)] == ["Туризм и отдых на природе"]
    assert len(walk.find_sections(sections, "туризм")) > 1  # every section under «Спорт, туризм»
    whole_path = (
        "спорт, туризм → туризм и отдых на природе"  # also a part of its subsections' paths
    )
    assert [s.code for s in walk.find_sections(sections, whole_path)] == [CAMPING]
    assert walk.find_sections(sections, "нет такого") == []


async def test_a_priority_2_section_gives_five_pages_under_the_price_cap() -> None:
    kaspi = FakeKaspiCatalog()
    camping = _titled(await walk.load_sections(kaspi), "Туризм и отдых на природе")
    kaspi.calls.clear()

    result = await walk.collect(kaspi, section=camping, cap=5_000)

    assert kaspi.calls == [(CAMPING, page) for page in range(5)]
    assert kaspi.urls == {walk.RESULTS_URL}  # `pl/filters` answers 400 from the third page on
    cards = await _cards()
    assert 0 < len(cards) <= 60
    assert [(w.title, w.cards, w.requests) for w in result.walked] == [
        ("Туризм и отдых на природе", len(cards), 5)
    ]
    assert max(card.price for card in cards) <= 5_000
    first = cards[0]  # the top of the popular order: a 1 600 ₸ flashlight with eight photos
    assert (first.position, first.price, first.delivery) == (0, 1_600, "EXPRESS")
    assert first.section_id == camping.id
    assert len(first.image_urls) == 8
    assert cards[-1].position > 48  # the place counts every card on the pages before, dear ones too
    async with async_session() as session:
        product = await session.get(Product, first.product_id)
        snapshot = await repo.latest_snapshot(session, first.product_id)
    assert product is not None and product.url.startswith("https://kaspi.kz/shop/p/")
    assert snapshot is not None and snapshot.min_price == 1_600


async def test_a_fresh_section_is_not_asked_again() -> None:
    kaspi = FakeKaspiCatalog()
    camping = _titled(await walk.load_sections(kaspi), "Туризм и отдых на природе")
    await walk.collect(kaspi, section=camping)
    kaspi.calls.clear()

    result = await walk.collect(kaspi, section=camping)

    assert kaspi.calls == []
    assert (result.walked, result.fresh) == ([], 1)


async def test_a_short_page_ends_the_section() -> None:
    kaspi = FakeKaspiCatalog(full_pages=1)
    camping = _titled(await walk.load_sections(kaspi), "Туризм и отдых на природе")
    kaspi.calls.clear()

    await walk.collect(kaspi, section=camping)

    assert kaspi.calls == [(CAMPING, 0), (CAMPING, 1)]
    assert len(await _cards()) == 15


async def test_a_walk_kaspi_stopped_goes_on_from_the_same_section() -> None:
    sections = await _synced()
    for title in ("Удилища, катушки, леска", "Прикормки для рыбалки", "Жерлицы"):
        await _set_priority(_titled(sections, title), 3)
    bait = _titled(sections, "Прикормки для рыбалки")
    planned = [s.code for s in walk.walk_plan(await _synced()) if s.user_priority == 3]
    assert planned.index(bait.code) == 1

    failing = FakeKaspiCatalog(full_pages=0, fail_on=bait.code)
    stopped = await walk.collect(failing, min_priority=3)

    assert [w.cards for w in stopped.walked] == [3]
    assert stopped.stopped_at == "Прикормки для рыбалки"
    assert stopped.error == "HTTP 429"
    assert failing.calls == [(planned[0], 0), (bait.code, 0)]

    healthy = FakeKaspiCatalog(full_pages=0)
    resumed = await walk.collect(healthy, min_priority=3)

    assert healthy.calls == [(bait.code, 0), (planned[2], 0)]
    assert (resumed.fresh, resumed.stopped_at) == (1, None)


async def test_a_later_walk_adds_a_snapshot_and_moves_the_place_but_keeps_the_gift_mark() -> None:
    camping = _titled(await _synced(), "Туризм и отдых на природе")
    await walk.collect(FakeKaspiCatalog(full_pages=0), section=camping)
    top = (await _cards())[0]
    async with async_session() as session:
        await session.execute(update(Card).where(Card.id == top.id).values(gift_mark=2))
        await session.execute(
            update(CatalogSection)
            .where(CatalogSection.id == camping.id)
            .values(collected_at=utcnow() - timedelta(days=8))
        )
        await session.commit()

    camping = _titled(await _synced(), "Туризм и отдых на природе")
    await walk.collect(FakeKaspiCatalog(full_pages=0, reverse=True), section=camping)

    cards = {card.id: card for card in await _cards()}
    assert len(cards) == 3
    assert (cards[top.id].position, cards[top.id].gift_mark) == (2, 2)
    async with async_session() as session:
        snapshots = await session.scalar(
            select(func.count(PriceSnapshot.id)).where(PriceSnapshot.product_id == top.product_id)
        )
    assert snapshots == 2


async def test_specs_a_search_saved_survive_the_walk() -> None:
    camping = _titled(await _synced(), "Туризм и отдых на природе")
    await walk.collect(FakeKaspiCatalog(full_pages=0), section=camping)
    top = (await _cards())[0]
    async with async_session() as session:
        await session.execute(
            update(Product).where(Product.id == top.product_id).values(specs={"IPX": "4"})
        )
        await session.execute(update(CatalogSection).values(collected_at=None))
        await session.commit()

    camping = _titled(await _synced(), "Туризм и отдых на природе")
    await walk.collect(FakeKaspiCatalog(full_pages=0), section=camping)

    async with async_session() as session:
        product = await session.get(Product, top.product_id)
    assert product is not None and product.specs == {"IPX": "4"}


async def test_a_priority_0_section_is_not_walked_even_by_name() -> None:
    kaspi = FakeKaspiCatalog()
    parts = _titled(await walk.load_sections(kaspi), "Автозапчасти")
    assert parts.code == REPLACEMENT_PARTS
    kaspi.calls.clear()

    result = await walk.collect(kaspi, section=parts)

    assert (kaspi.calls, result.walked) == ([], [])


@pytest.mark.parametrize(
    "answer",
    [{"data": {"cards": []}}, {"data": None}, [], json.JSONDecodeError("not JSON", "<html>", 0)],
    ids=["search-shaped", "no-data", "a-list", "an-html-page"],
)
async def test_an_answer_the_walk_cannot_read_stops_it_and_leaves_the_section_unwalked(
    answer,
) -> None:
    kaspi = FakeKaspiCatalog()
    camping = _titled(await walk.load_sections(kaspi), "Туризм и отдых на природе")
    kaspi.answer = answer

    result = await walk.collect(kaspi, section=camping)

    assert (result.walked, result.stopped_at) == ([], "Туризм и отдых на природе")
    assert result.error == "непонятный ответ"
    assert _titled(await _synced(), "Туризм и отдых на природе").collected_at is None


async def test_a_tree_answer_without_sections_is_not_stored_as_an_empty_tree() -> None:
    kaspi = FakeKaspiCatalog()
    kaspi.trees[""] = {"data": {"cards": []}}

    with pytest.raises(walk.UnexpectedAnswer):
        await walk.load_sections(kaspi)


async def test_a_card_of_an_older_walk_is_told_by_its_sections_walk_time() -> None:
    camping = _titled(await _synced(), "Туризм и отдых на природе")
    await walk.collect(FakeKaspiCatalog(full_pages=0), section=camping)

    walked_at = _titled(await _synced(), "Туризм и отдых на природе").collected_at
    assert walked_at is not None
    assert all(card.collected_at >= walked_at for card in await _cards())


def _jev(monkeypatch, score_of, calls: list[list[str]] | None = None) -> None:
    monkeypatch.setattr(gift_appeal, "system_one", jev_scores(score_of, calls))


async def test_jev_gives_every_section_a_priority_and_never_touches_the_users(monkeypatch) -> None:
    sections = await _synced()
    await _set_priority(_titled(sections, "Кемпинг"), 1)
    _jev(
        monkeypatch,
        lambda item: 3.0 if "рыбалк" in str(item) or item["section"] == "Жерлицы" else 0.0,
    )

    run = await walk.rate_sections()

    sections = await _synced()
    car_parts = [s for s in sections if s.auto_priority == 0]
    assert {"Автозапчасти", "Двигатель", "Защита и внешний тюнинг"} <= {s.title for s in car_parts}
    assert run.asked == run.answered == len(sections) - len(car_parts)
    assert _titled(sections, "Товары для рыбалки").auto_priority == 3
    assert _titled(sections, "Жерлицы").auto_priority == 3
    assert _titled(sections, "Туризм и отдых на природе").auto_priority == 1
    camping = _titled(sections, "Кемпинг")
    assert (camping.auto_priority, camping.user_priority) == (1, 1)

    _jev(monkeypatch, lambda item: 3.0)  # Jev asked again, with another opinion
    await walk.rate_sections()

    camping = _titled(await _synced(), "Кемпинг")
    assert (camping.auto_priority, camping.user_priority) == (3, 1)
    assert _titled(await _synced(), "Автозапчасти").auto_priority == 0


async def test_a_tree_read_from_kaspi_gets_jevs_priorities_at_once(monkeypatch) -> None:
    _jev(monkeypatch, lambda item: 3.0)

    sections = await _synced()

    assert {s.auto_priority for s in sections} == {0, 3}


async def test_without_jev_sections_keep_priority_2_and_the_walk_stores_cards_unrated() -> None:
    kaspi = FakeKaspiCatalog(full_pages=1)
    camping = _titled(await walk.load_sections(kaspi), "Туризм и отдых на природе")
    assert camping.auto_priority == walk.DEFAULT_PRIORITY
    assert (await walk.rate_sections()).answered == 0

    result = await walk.collect(kaspi, section=camping)

    cards = await _cards()
    assert len(cards) == 15 and all(card.gift_appeal is None for card in cards)
    assert [card.position for card in cards] == list(range(15))  # the popular order is what is left
    assert (result.walked[0].cards, result.walked[0].unrated, result.stopped_at) == (15, 15, None)
    assert _titled(await _synced(), "Туризм и отдых на природе").collected_at is not None


async def test_a_walked_card_gets_its_gift_appeal_once(monkeypatch) -> None:
    camping = _titled(await _synced(), "Туризм и отдых на природе")
    _jev(monkeypatch, lambda title: 0.7)
    result = await walk.collect(FakeKaspiCatalog(full_pages=0), section=camping)
    assert result.walked[0].unrated == 0
    assert [card.gift_appeal for card in await _cards()] == [0.7] * 3
    async with async_session() as session:
        await session.execute(update(CatalogSection).values(collected_at=None))
        await session.commit()

    asked: list[list[str]] = []
    _jev(monkeypatch, lambda title: 0.2, asked)
    camping = _titled(await _synced(), "Туризм и отдых на природе")
    await walk.collect(FakeKaspiCatalog(full_pages=0), section=camping)

    assert asked == []  # the same three cards: nothing new to ask about
    assert [card.gift_appeal for card in await _cards()] == [0.7] * 3


async def test_cards_a_walk_left_unrated_are_rated_later(monkeypatch) -> None:
    camping = _titled(await _synced(), "Туризм и отдых на природе")
    await walk.collect(FakeKaspiCatalog(full_pages=0), section=camping)
    asked: list[list[str]] = []
    _jev(monkeypatch, lambda title: 0.6, asked)

    run = await walk.rate_cards()

    assert (run.asked, run.answered) == (3, 3)
    assert len(asked) == 1 and all(isinstance(title, str) and title for title in asked[0])
    assert [card.gift_appeal for card in await _cards()] == [0.6] * 3


async def test_a_jev_that_failed_once_is_not_asked_again_in_the_same_walk(monkeypatch) -> None:
    sections = await _synced()
    for title in ("Удилища, катушки, леска", "Прикормки для рыбалки", "Жерлицы"):
        await _set_priority(_titled(sections, title), 3)
    asked: list[dict] = []

    async def away(state, questions):
        asked.append(state)
        raise LlmError("Jev timed out")

    monkeypatch.setattr(gift_appeal, "system_one", away)

    result = await walk.collect(FakeKaspiCatalog(full_pages=0), min_priority=3)

    assert [(w.cards, w.unrated) for w in result.walked] == [(3, 3)] * 3
    assert len(asked) == 1
