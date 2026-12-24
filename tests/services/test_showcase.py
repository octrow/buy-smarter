"""The showcase and the shortlist on the suite's tmp SQLite store; Kaspi replays saved responses."""

import asyncio
import csv
import io
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select, update

from buysmarter.db import repo
from buysmarter.db.base import async_session, utcnow
from buysmarter.db.models import Card, CatalogSection, PriceSnapshot
from buysmarter.services import catalog_walk as walk
from buysmarter.services import showcase
from tests.fakes import FakeKaspiCatalog

SAMPLE_DELIVERY_DATE = "2026-07-19"  # the seller of tests/samples/kaspi/offers.json


async def _walked() -> FakeKaspiCatalog:
    """Fifteen cards of «Туризм и отдых на природе», none with gift appeal or a gift mark."""
    kaspi = FakeKaspiCatalog(full_pages=1)
    sections = await walk.load_sections(kaspi)
    (camping,) = [s for s in sections if s.title == "Туризм и отдых на природе"]
    await walk.collect(kaspi, section=camping)
    return kaspi


async def _section(title: str) -> CatalogSection:
    async with async_session() as session:
        (section,) = [s for s in await repo.list_sections(session, walk.SOURCE) if s.title == title]
    return section


async def _card(card_id: int) -> Card:
    async with async_session() as session:
        card = await session.get(Card, card_id)
    assert card is not None
    return card


async def test_the_showcase_goes_from_the_highest_gift_appeal_and_unrated_cards_go_last() -> None:
    await _walked()
    popular, total = await showcase.list_cards()
    async with async_session() as session:
        await repo.set_gift_appeal(session, {popular[3].id: 0.2, popular[7].id: 0.9})

    cards, _ = await showcase.list_cards()

    assert total == len(cards) == 15
    assert [c.id for c in cards[:2]] == [popular[7].id, popular[3].id]
    rest = [c.id for c in popular if c.id not in {popular[3].id, popular[7].id}]
    assert [c.id for c in cards[2:]] == rest  # the popular order
    first = cards[0]
    assert first.section == "Туризм и отдых на природе" and first.in_stock
    assert first.url.startswith("https://kaspi.kz/shop/p/") and first.image_urls


async def test_the_filters_narrow_the_showcase_by_price_section_and_gift_mark() -> None:
    await _walked()
    cards, _ = await showcase.list_cards()
    await showcase.mark_cards([cards[0].id], 2)
    await showcase.mark_cards([cards[1].id], 0)

    cheap, cheap_total = await showcase.list_cards(cap=2_000)
    assert 0 < cheap_total < 15 and max(c.price for c in cheap) <= 2_000
    # A section's filter covers the sections under it.
    assert (await showcase.list_cards(section=await _section("Спорт, туризм")))[1] == 15
    assert (await showcase.list_cards(section=await _section("Товары для рыбалки")))[1] == 0
    assert [c.id for c in (await showcase.list_cards(mark=1))[0]] == [cards[0].id]
    assert (await showcase.list_cards(mark=0))[1] == 2
    assert (await showcase.list_cards(unmarked=True))[1] == 13
    page, total = await showcase.list_cards(limit=5, offset=5)
    assert ([c.id for c in page], total) == ([c.id for c in cards[5:10]], 15)


async def test_a_section_of_priority_0_leaves_the_showcase_but_not_the_shortlist() -> None:
    await _walked()
    cards, _ = await showcase.list_cards()
    await showcase.mark_cards([cards[0].id], 2)
    async with async_session() as session:
        await repo.set_section_priority(session, (await _section("Спорт, туризм")).id, 0)

    assert (await showcase.list_cards())[1] == 0  # the priority covers the sections under it
    assert (await showcase.list_cards(similar=False))[1] == 0
    assert [c.id for c in (await showcase.list_cards(mark=1))[0]] == [cards[0].id]
    # The user picks the hidden section by hand: its cards show.
    assert (await showcase.list_cards(section=await _section("Туризм и отдых на природе")))[1] == 15


async def test_a_gift_mark_goes_to_every_named_card_and_an_unknown_number_writes_none() -> None:
    await _walked()
    cards, _ = await showcase.list_cards()
    first, second = cards[0].id, cards[1].id

    marked = await showcase.mark_cards([first, second], 2)

    assert {c.id for c in marked} == {first, second}
    with pytest.raises(showcase.UnknownCards) as unknown:
        await showcase.mark_cards([first, 9_999], 3)
    assert unknown.value.card_ids == [9_999]
    assert (await _card(first)).gift_mark == 2  # the 3 was not written to the known one either


async def test_a_refresh_asks_only_about_the_shortlist_and_reports_what_changed() -> None:
    kaspi = await _walked()
    cards, _ = await showcase.list_cards()
    cheaper, same, dismissed = cards[0], cards[1], cards[2]
    await showcase.mark_cards([cheaper.id, same.id], 1)
    await showcase.mark_cards([dismissed.id], 0)
    kaspi.offer_prices[cheaper.product_code] = cheaper.price - 400

    result = await showcase.refresh_shortlist(kaspi)

    assert sorted(kaspi.offer_calls) == sorted([cheaper.product_code, same.product_code])
    assert (result.checked, result.total, result.error) == (2, 2, None)
    (change,) = result.changes
    assert (change.title, change.old_price, change.new_price) == (
        cheaper.title,
        cheaper.price,
        cheaper.price - 400,
    )
    card = await _card(cheaper.id)
    assert (card.price, card.delivery, card.delivery_date) == (
        cheaper.price - 400,
        "TOMORROW",
        SAMPLE_DELIVERY_DATE,
    )
    async with async_session() as session:
        snapshots = await session.scalar(
            select(func.count(PriceSnapshot.id)).where(PriceSnapshot.product_id == card.product_id)
        )
    assert snapshots == 2  # the walk's and the refresh's


async def test_a_card_nobody_sells_goes_out_of_stock_and_a_walk_brings_it_back() -> None:
    kaspi = await _walked()
    cards, _ = await showcase.list_cards()
    gone = cards[0]
    await showcase.mark_cards([gone.id], 3)
    kaspi.offer_prices[gone.product_code] = None

    result = await showcase.refresh_shortlist(kaspi)

    (change,) = result.changes
    assert (change.old_price, change.new_price) == (gone.price, None)
    card = await _card(gone.id)
    assert (card.in_stock, card.price) == (False, gone.price)

    async with async_session() as session:
        await session.execute(update(CatalogSection).values(collected_at=None))
        await session.commit()
    await walk.collect(kaspi, section=await _section("Туризм и отдых на природе"))
    card = await _card(gone.id)
    assert (card.in_stock, card.gift_mark) == (True, 3)


async def test_a_product_kaspi_no_longer_knows_reads_as_out_of_stock() -> None:
    kaspi = await _walked()
    cards, _ = await showcase.list_cards()
    await showcase.mark_cards([cards[0].id], 1)
    request = httpx.Request("POST", "https://kaspi.kz/yml/offer-view/offers/1")
    kaspi.offers_answer = httpx.HTTPStatusError(
        "404", request=request, response=httpx.Response(404, request=request)
    )

    result = await showcase.refresh_shortlist(kaspi)

    assert (result.checked, result.error) == (1, None)
    assert not (await _card(cards[0].id)).in_stock


@pytest.mark.parametrize(
    ("fail_on", "answer", "error"),
    [
        ("offers", None, "HTTP 429"),
        (None, {"data": "<html>"}, "непонятный ответ"),
        (None, {"offers": [{"price": "15 900"}]}, "непонятный ответ"),
    ],
    ids=["refused", "not-a-list-of-sellers", "an-unreadable-seller"],
)
async def test_a_refresh_kaspi_stopped_changes_nothing_and_says_why(fail_on, answer, error) -> None:
    kaspi = await _walked()
    cards, _ = await showcase.list_cards()
    await showcase.mark_cards([cards[0].id], 1)
    kaspi.fail_on, kaspi.offers_answer = fail_on, answer

    result = await showcase.refresh_shortlist(kaspi)

    assert (result.checked, result.total, result.error) == (0, 1, error)
    card = await _card(cards[0].id)
    assert (card.in_stock, card.price) == (True, cards[0].price)


async def test_a_refresh_starts_with_the_cards_checked_longest_ago() -> None:
    kaspi = await _walked()
    cards, _ = await showcase.list_cards()
    recent, old = cards[0], cards[1]
    await showcase.mark_cards([recent.id, old.id], 1)
    async with async_session() as session:
        long_ago = utcnow() - timedelta(days=3)
        await session.execute(update(Card).where(Card.id == old.id).values(collected_at=long_ago))
        await session.commit()

    await showcase.refresh_shortlist(kaspi)

    assert kaspi.offer_calls == [old.product_code, recent.product_code]


async def test_the_export_holds_only_the_shortlist_the_highest_gift_mark_first(tmp_path) -> None:
    await _walked()
    cards, _ = await showcase.list_cards()
    good, best, dismissed = cards[0], cards[1], cards[2]
    await showcase.mark_cards([good.id], 1)
    await showcase.mark_cards([best.id], 3)
    await showcase.mark_cards([dismissed.id], 0)

    exported = await showcase.export_shortlist(tmp_path)

    assert exported is not None and exported.cards == 2
    rows = list(csv.reader(io.StringIO(exported.csv.read_text(encoding="utf-8"))))
    assert rows[0] == ["Название", "Цена", "Ссылка", "Балл", "Дата сбора", "Доставка"]
    today = utcnow().astimezone().strftime("%Y-%m-%d")
    assert rows[1:] == [
        [best.title, str(best.price), best.url, "3", today, "экспресс"],
        [good.title, str(good.price), good.url, "1", today, "экспресс"],
    ]
    markdown = exported.markdown.read_text(encoding="utf-8")
    assert f"[{best.title}]({best.url})" in markdown and dismissed.title not in markdown
    assert markdown.index(best.title) < markdown.index(good.title)


async def test_an_empty_shortlist_writes_no_files(tmp_path) -> None:
    await _walked()

    assert await showcase.export_shortlist(tmp_path) is None
    assert list(tmp_path.iterdir()) == []


async def test_a_title_that_begins_like_a_formula_stays_text_in_the_csv() -> None:
    await _walked()
    (card, *_), _ = await showcase.list_cards()

    table = showcase.shortlist_csv([card.model_copy(update={"title": "=HYPERLINK(1)"})])

    assert "\n'=HYPERLINK(1)," in table


async def test_a_turned_page_gives_0_to_its_unmarked_cards_and_keeps_the_marks_given() -> None:
    await _walked()
    cards, _ = await showcase.list_cards()
    page = [c.id for c in cards[:5]]
    await showcase.mark_cards(page[:1], 3)

    assert await showcase.mark_seen(page) == 4

    assert [(await _card(i)).gift_mark for i in page] == [3, 0, 0, 0, 0]
    assert (await _card(cards[5].id)).gift_mark is None  # the next page is not seen yet
    assert await showcase.mark_seen(page) == 0


class _Photos:
    """The photos' HTTP: ``asked`` is every link, ``fail_from`` the first refused."""

    def __init__(self, fail_from: int | None = None) -> None:
        self.asked: list[str] = []
        self.fail_from = fail_from
        self.body, self.kind = b"jpeg", "image/jpeg"

    async def get(self, url: str) -> httpx.Response:
        request = httpx.Request("GET", url)
        if self.fail_from is not None and len(self.asked) >= self.fail_from:
            raise httpx.HTTPStatusError("429", request=request, response=httpx.Response(429))
        self.asked.append(url)
        return httpx.Response(200, content=self.body, headers={"content-type": self.kind})


def _photo_client(monkeypatch: pytest.MonkeyPatch, photos: _Photos) -> None:
    @asynccontextmanager
    async def client():
        yield photos

    monkeypatch.setattr(showcase, "photo_client", client)


async def test_a_photo_is_downloaded_at_the_first_show_and_read_from_disk_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _walked()
    cards, _ = await showcase.list_cards(limit=3)
    photos = _Photos()
    _photo_client(monkeypatch, photos)
    shown: dict[int, Path] = {}

    await showcase.load_photos(cards, shown.__setitem__)
    await showcase.load_photos(cards, shown.__setitem__)

    assert photos.asked == [c.image_urls[0] for c in cards]  # once each
    assert set(shown) == {c.id for c in cards}
    assert all(path.read_bytes() == b"jpeg" for path in shown.values())
    assert {path.parent for path in shown.values()} == {showcase.photos_dir()}


async def test_photos_stop_when_kaspi_refuses_and_a_strange_product_code_stays_in_the_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _walked()
    cards, _ = await showcase.list_cards(limit=3)
    photos = _Photos(fail_from=1)
    _photo_client(monkeypatch, photos)
    shown: dict[int, Path] = {}

    await showcase.load_photos(cards, shown.__setitem__)

    assert list(shown) == [cards[0].id] and len(photos.asked) == 1
    odd = cards[0].model_copy(update={"product_code": "../../x", "image_urls": ["https://c/a.exe"]})
    path = showcase.photo_path(odd)
    assert path is not None and path.parent == showcase.photos_dir() and path.suffix == ".jpg"
    assert showcase.photo_path(odd.model_copy(update={"image_urls": []})) is None


async def test_an_answer_that_is_no_picture_is_not_kept_as_the_photo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _walked()
    cards, _ = await showcase.list_cards(limit=2)
    photos = _Photos()
    photos.body, photos.kind = b"<html>robot?</html>", "text/html"
    _photo_client(monkeypatch, photos)
    shown: dict[int, Path] = {}

    await showcase.load_photos(cards, shown.__setitem__)

    assert not shown  # the downloads under way stop with the first answer that is no picture
    assert not showcase.photos_dir().exists() or not list(showcase.photos_dir().iterdir())
    photos.body, photos.kind = b"jpeg", "image/jpeg"
    await showcase.load_photos(cards, shown.__setitem__)
    assert set(shown) == {card.id for card in cards}  # asked again at the next show


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Худи Urban Outfit однотонный черный", "худи"),
        ("Мягкая игрушка Мишка 30 см", "мягкая игрушка"),
        ("Набор кружек , 300 мл, фарфор, 6 шт.", "набор кружек"),
        ("Комплект Ease 2-спальный хлопок", "комплект"),  # a brand after the set word
        ("Магнит-сувенир Алматы", "магнит-сувенир"),
    ],
)
def test_a_cards_kind_is_its_titles_first_words_up_to_the_noun(title, expected) -> None:
    assert showcase.kind(title) == expected


def test_one_of_similar_keeps_the_first_card_of_a_kind_in_each_section() -> None:
    rows = [(1, 10, "Худи черный"), (2, 10, "Свитшот"), (3, 10, "Худи белый"), (4, 20, "Худи")]

    assert showcase.one_of_similar(rows) == {1: 2, 2: 1, 4: 1}


async def test_without_similar_one_card_of_a_kind_shows_but_the_shortlist_shows_all() -> None:
    await _walked()
    every, _ = await showcase.list_cards()
    lamps = [c for c in every if showcase.kind(c.title) == "фонарь"]
    assert len(lamps) > 1

    cards, total = await showcase.list_cards(similar=False)

    assert total == len(cards) < len(every)
    (lamp,) = [c for c in cards if showcase.kind(c.title) == "фонарь"]
    assert (lamp.id, lamp.similar) == (lamps[0].id, len(lamps) - 1)
    assert sum(c.similar for c in cards) == len(every) - len(cards)
    page, _ = await showcase.list_cards(similar=False, limit=3, offset=3)
    assert [c.id for c in page] == [c.id for c in cards[3:6]]
    await showcase.mark_cards([c.id for c in lamps], 1)
    assert (await showcase.list_cards(mark=1, similar=False))[1] == len(lamps)


async def test_a_turned_page_of_one_card_a_kind_gives_0_to_the_whole_kind() -> None:
    await _walked()
    every, _ = await showcase.list_cards()
    lamps = [c.id for c in every if showcase.kind(c.title) == "фонарь"]
    await showcase.mark_cards(lamps[-1:], 2)
    cards, _ = await showcase.list_cards(similar=False)
    (lamp,) = [c.id for c in cards if c.id in lamps]

    assert await showcase.mark_seen([lamp], kinds=True) == len(lamps) - 1

    assert [(await _card(i)).gift_mark for i in lamps] == [0] * (len(lamps) - 1) + [2]
    others = [c.id for c in every if c.id not in lamps]
    assert {(await _card(i)).gift_mark for i in others} == {None}


async def test_a_marked_card_on_a_turned_page_leaves_its_kind_unmarked() -> None:
    await _walked()
    every, _ = await showcase.list_cards()
    lamps = [c.id for c in every if showcase.kind(c.title) == "фонарь"]
    await showcase.mark_cards(lamps[:1], 3)

    assert await showcase.mark_seen(lamps[:1], kinds=True) == 0

    assert {(await _card(i)).gift_mark for i in lamps[1:]} == {None}


async def test_a_refresh_checks_ozon_cards_on_their_product_page_after_kaspi() -> None:
    from market_sources.ozon.source import almaty_today

    from buysmarter.services import ozon_walk
    from tests.fakes import FakeOzonProduct

    kaspi = await _walked()
    cards, _ = await showcase.list_cards()
    await showcase.mark_cards([cards[0].id], 1)
    await ozon_walk.import_products("ozon.kz/product/111/ ozon.kz/product/222/", FakeOzonProduct())
    ozon = FakeOzonProduct()
    ozon.prices.update({"111": 12_000, "222": None})

    result = await showcase.refresh_shortlist(kaspi, ozon)

    assert kaspi.offer_calls == [cards[0].product_code]  # Kaspi is not asked about Ozon cards
    assert ozon.calls == ["/product/111/", "/product/222/"]
    assert (result.checked, result.total, result.error) == (3, 3, None)
    changes = {(c.old_price, c.new_price) for c in result.changes}
    assert {(14_589, 12_000), (14_589, None)} <= changes
    tomorrow = (almaty_today() + timedelta(days=1)).isoformat()
    on_sale = [c for c in (await showcase.list_cards(mark=1))[0] if c.product_code == "111"]
    assert [c.delivery_date for c in on_sale] == [tomorrow]  # the delivery widget's date
    assert len(ozon.posts) == 1  # an off-sale card does not ask its delivery
    assert not ozon.closed  # the caller's browser


async def test_a_refresh_without_a_browser_for_ozon_stops_at_its_first_card(monkeypatch) -> None:
    from buysmarter.services import ozon_walk
    from tests.fakes import FakeOzonProduct

    await ozon_walk.import_products("ozon.kz/product/111/", FakeOzonProduct())
    monkeypatch.setattr(ozon_walk, "open_browser", lambda: None)

    result = await showcase.refresh_shortlist(FakeKaspiCatalog())

    assert (result.checked, result.total, result.error) == (0, 1, ozon_walk.NO_BROWSER)


async def test_an_ozon_answer_that_is_no_product_page_stops_the_refresh() -> None:
    from buysmarter.services import ozon_walk
    from tests.fakes import FakeOzonProduct

    kaspi = await _walked()
    await ozon_walk.import_products("ozon.kz/product/111/", FakeOzonProduct())
    ozon = FakeOzonProduct()
    ozon.page = {}

    result = await showcase.refresh_shortlist(kaspi, ozon)

    assert (result.checked, result.error, result.changes) == (0, "непонятный ответ", [])
    assert [c.in_stock for c in (await showcase.list_cards(mark=1))[0]] == [True]


async def test_a_turned_page_leaves_the_cards_over_its_price_cap_unmarked() -> None:
    await _walked()
    every, _ = await showcase.list_cards()
    lamps = [c.id for c in every if showcase.kind(c.title) == "фонарь"]
    async with async_session() as session:
        await session.execute(update(Card).where(Card.id.in_(lamps)).values(price=3_000))
        await session.execute(update(Card).where(Card.id == lamps[-1]).values(price=9_000))
        await session.commit()

    assert await showcase.mark_seen(lamps[:1], kinds=True, cap=5_000) == len(lamps) - 1

    assert (await _card(lamps[-1])).gift_mark is None  # the page never counted it


async def test_a_photo_gone_from_the_site_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _walked()
    cards, _ = await showcase.list_cards(limit=3)
    gone = cards[0].image_urls[0]

    class _OneGone(_Photos):
        async def get(self, url: str) -> httpx.Response:
            if url == gone:
                request = httpx.Request("GET", url)
                raise httpx.HTTPStatusError("404", request=request, response=httpx.Response(404))
            await asyncio.sleep(0.01)  # the refusal comes before the other answers
            return await super().get(url)

    _photo_client(monkeypatch, _OneGone())
    shown: dict[int, Path] = {}

    await showcase.load_photos(cards, shown.__setitem__)

    assert set(shown) == {c.id for c in cards[1:]}
