"""Ozon sections of the gift showcase on the tmp SQLite store; Ozon replays saved answers."""

import pytest
from sqlalchemy import select

from buysmarter.db import repo
from buysmarter.db.base import async_session
from buysmarter.db.models import Card
from buysmarter.services import catalog_walk as walk
from buysmarter.services import ozon_walk
from tests.fakes import OZON_CODE, OZON_LINK, FakeOzonBrowser


@pytest.fixture(autouse=True)
def no_pause(monkeypatch) -> None:
    monkeypatch.setattr(ozon_walk, "PAUSE_S", (0.0, 0.0))


async def _cards() -> list[Card]:
    async with async_session() as session:
        return list((await session.execute(select(Card).order_by(Card.position))).scalars())


def test_a_link_keeps_its_filters_and_loses_the_sites_paging() -> None:
    assert ozon_walk.section_code(OZON_LINK) == OZON_CODE
    search = "https://www.ozon.kz/search/?text=mijia&from_global=true"
    assert ozon_walk.section_code(search) == "/search/?text=mijia&from_global=true"


@pytest.mark.parametrize(
    "link",
    [
        "https://kaspi.kz/shop/c/electronics/",
        "https://ozon.kz/product/kruzhka-123/",
        "https://ozon.kz/",
        "https://ozon.kz/category/x/?text=" + "a" * 300,
    ],
)
def test_a_link_that_is_no_ozon_list_of_cards_is_refused(link: str) -> None:
    with pytest.raises(ozon_walk.BadLink):
        ozon_walk.section_code(link)


def test_a_section_is_named_by_its_heading_or_search_and_price_range() -> None:
    assert ozon_walk.section_title(OZON_CODE, "Электроника") == "Ozon: Электроника, 3–5 000 ₸"
    assert ozon_walk.section_title("/search/?text=mijia", "Результаты") == "Ozon: «mijia»"


async def test_an_added_link_is_a_section_of_the_default_priority() -> None:
    browser = FakeOzonBrowser()

    added = await ozon_walk.add_section(OZON_LINK, browser)

    assert browser.calls == [OZON_CODE]
    assert (added.source, added.code, added.title) == ("ozon", OZON_CODE, added.path[0])
    assert added.title == "Ozon: Электроника, 3–5 000 ₸"
    assert added.auto_priority == walk.DEFAULT_PRIORITY
    again = await ozon_walk.add_section(OZON_LINK, FakeOzonBrowser())
    assert again.id == added.id  # no second row


async def test_a_walk_follows_the_answers_next_page_and_stores_every_card() -> None:
    section = await ozon_walk.add_section(OZON_LINK, FakeOzonBrowser())
    async with async_session() as session:
        await repo.set_section_priority(session, section.id, 1)  # two answers
    plan = walk.planned(await ozon_walk.stored_sections())
    browser = FakeOzonBrowser()

    result = await ozon_walk.collect(plan, browser=browser)

    assert [(w.cards, w.requests) for w in result.walked] == [(16, 2)]
    assert browser.calls[0] == OZON_CODE
    assert "layout_page_index=2" in browser.calls[1]  # the paginator's nextPage, not page=2
    assert [c.position for c in await _cards()] == list(range(16))
    again = await ozon_walk.collect(walk.planned(await ozon_walk.stored_sections()))
    assert (again.fresh, again.walked) == (1, [])  # fresh: no browser is even started


async def test_a_walk_stops_where_its_answers_end() -> None:
    plan = [await ozon_walk.add_section(OZON_LINK, FakeOzonBrowser())]
    browser = FakeOzonBrowser(answers=3)

    result = await ozon_walk.collect(plan, browser=browser)

    assert [(w.cards, w.requests) for w in result.walked] == [(24, 3)]


async def test_a_block_stops_the_walk_and_keeps_what_it_stored() -> None:
    plan = [await ozon_walk.add_section(OZON_LINK, FakeOzonBrowser())]

    result = await ozon_walk.collect(plan, browser=FakeOzonBrowser(fail_on=1))

    assert result.stopped_at == "Ozon: Электроника, 3–5 000 ₸"
    assert result.error == "Ozon: OzonBlocked"
    assert len(await _cards()) == 8
    resumed = await ozon_walk.collect(
        walk.planned(await ozon_walk.stored_sections()), browser=FakeOzonBrowser(answers=1)
    )
    assert resumed.fresh == 0 and resumed.walked  # not marked walked: asked again


async def test_without_a_browser_the_walk_stops_at_the_first_due_section(monkeypatch) -> None:
    plan = [await ozon_walk.add_section(OZON_LINK, FakeOzonBrowser())]
    monkeypatch.setattr(ozon_walk, "open_browser", lambda: None)

    result = await ozon_walk.collect(plan)

    assert result.stopped_at == plan[0].title
    assert result.error == ozon_walk.NO_BROWSER
