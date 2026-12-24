"""Ozon sections of the gift showcase on the tmp SQLite store; Ozon replays saved answers."""

import pytest
from market_sources.ozon.browser import OzonBrowser, OzonSessionExpired
from sqlalchemy import select

from buysmarter.db import repo
from buysmarter.db.base import async_session
from buysmarter.db.models import Card
from buysmarter.services import catalog_walk as walk
from buysmarter.services import ozon_walk, showcase
from tests.fakes import OZON_CODE, OZON_LINK, FakeOzonBrowser, FakeOzonProduct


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


SKU = "1710439815"  # the saved product page's


def test_product_links_are_read_from_any_text_once_each() -> None:
    text = (
        f"смотри https://ozon.kz/product/irrigator-pc-117-1-{SKU}/?sh=x и "
        f"https://www.ozon.ru/product/{SKU}/, ещё ozon.kz/product/lampa-555/ "
        "и раздел https://ozon.kz/category/elektronika-15500/"
    )
    assert ozon_walk.product_skus(text) == [SKU, "555"]


async def test_an_import_stores_each_product_with_mark_3_in_the_picked_section() -> None:
    browser = FakeOzonProduct()
    browser.prices["555"] = None  # sold out: skipped
    text = f"https://ozon.kz/product/x-{SKU}/ https://ozon.kz/product/y-555/"

    result = await ozon_walk.import_products(text, browser)

    assert browser.calls == [f"/product/{SKU}/", "/product/555/"]
    assert (result.links, result.skipped, result.error) == (2, ["555"], None)
    (card,) = await _cards()
    assert (card.price, card.gift_mark, card.image_urls[0][:16]) == (
        14_589,
        3,
        "https://ir.ozone",
    )
    (picked,) = [s for s in await ozon_walk.stored_sections() if s.code == ozon_walk.PICKED_CODE]
    assert (card.section_id, picked.title) == (picked.id, "Ozon: отобрано вручную")
    walked = await ozon_walk.collect([picked], browser=FakeOzonBrowser())
    assert walked.walked == [] and walked.fresh == 0  # never walked
    assert (await showcase.list_cards())[1] == 1  # priority 0, still on the showcase


async def test_a_block_stops_the_import_and_keeps_what_it_stored() -> None:
    text = f"ozon.kz/product/{SKU}/ ozon.kz/product/555/ ozon.kz/product/777/"

    result = await ozon_walk.import_products(text, FakeOzonProduct(fail_on=1))

    assert (len(result.saved), result.error) == (1, "Ozon: OzonBlocked")
    assert len(await _cards()) == 1


async def test_a_rejected_saved_session_is_set_aside_and_the_page_asked_again_anonymously(
    tmp_path, monkeypatch
) -> None:
    state = tmp_path / "ozon_state.json"
    state.write_text("{}")
    monkeypatch.setenv("OZON_STATE_PATH", str(state))
    monkeypatch.setattr(ozon_walk, "search_browser", lambda: "chromium")
    asked: list[tuple[str | None, str | None]] = []

    async def fetch_json(self, path: str, retries: int = 1) -> dict:
        asked.append((self.channel, self.state_path and self.state_path.name))
        if self.state_path is not None:
            raise OzonSessionExpired(403, path)
        return {"widgetStates": {}}

    monkeypatch.setattr(OzonBrowser, "fetch_json", fetch_json)
    browser = ozon_walk.ShowcaseOzon(state_path=state, channel="chrome")

    assert await browser.fetch_json("/product/1/") == {"widgetStates": {}}
    assert asked == [("chrome", "ozon_state.json"), (None, None)]
    assert not state.exists() and (tmp_path / "ozon_state.json.expired").exists()


async def test_a_first_answer_that_is_no_page_stops_the_walk_and_leaves_the_section_due() -> None:
    plan = [await ozon_walk.add_section(OZON_LINK, FakeOzonBrowser())]
    browser = FakeOzonBrowser()
    browser.first = {}

    result = await ozon_walk.collect(plan, browser=browser)

    assert (result.walked, result.stopped_at) == ([], plan[0].title)
    assert not walk.is_fresh((await ozon_walk.stored_sections())[0])


@pytest.mark.parametrize("call", ["fetch_json", "post_json"])
async def test_a_network_failure_in_the_browser_stops_the_work_like_a_block(
    monkeypatch, call: str
) -> None:
    from playwright.async_api import Error

    async def reset(self, *args, **kwargs) -> dict:
        raise Error("Page.goto: net::ERR_CONNECTION_RESET")

    monkeypatch.setattr(OzonBrowser, call, reset)
    browser = ozon_walk.ShowcaseOzon()

    with pytest.raises(walk.WALK_ERRORS):
        await getattr(browser, call)("/product/1/", *([{}] if call == "post_json" else []))


async def test_a_section_whose_goods_ran_out_is_walked_and_blocks_no_other() -> None:
    plan = [await ozon_walk.add_section(OZON_LINK, FakeOzonBrowser())]
    browser = FakeOzonBrowser()
    browser.first = {"seo": {"h1": "Электроника"}, "widgetStates": {}}

    result = await ozon_walk.collect(plan, browser=browser)

    assert ([w.cards for w in result.walked], result.stopped_at) == ([0], None)


async def test_an_answer_that_is_not_an_object_stops_the_work(monkeypatch) -> None:
    async def fetch_json(self, path: str, retries: int = 1) -> list:
        return []

    monkeypatch.setattr(OzonBrowser, "fetch_json", fetch_json)

    with pytest.raises(walk.UnexpectedAnswer):
        await ozon_walk.product_offers(ozon_walk.ShowcaseOzon(), SKU)
