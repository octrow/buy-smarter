"""«Подарки»: the showcase grid, as ``buysmarter gifts list`` and ``gifts mark``."""

import asyncio
from contextlib import asynccontextmanager
from urllib.parse import quote

import httpx
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLabel

from buysmarter.cli import gifts as gifts_cli
from buysmarter.db.base import async_session
from buysmarter.db.models import Card
from buysmarter.gui import app as gui_app
from buysmarter.gui.screens import gifts as gifts_screen
from buysmarter.gui.screens.gift_panels import how
from buysmarter.gui.screens.gifts import GiftsScreen
from buysmarter.services import catalog_walk as walk
from buysmarter.services import showcase
from tests.fakes import FakeKaspiCatalog
from tests.gui.conftest import WAIT_MS

PAGE = 6  # a small page: the fifteen walked cards make three
NO_CARDS = how(gifts_cli.NO_CARDS)  # the CLI's line, then where the screen collects them
CAMPING_TITLE = "Туризм и отдых на природе"


class _Photos:
    """The photos' HTTP: a JPEG for every link; ``asked`` is every link."""

    def __init__(self, photo) -> None:
        self.asked: list[str] = []
        self.jpeg = photo().read_bytes()

    async def get(self, url: str) -> httpx.Response:
        self.asked.append(url)
        return httpx.Response(200, content=self.jpeg, headers={"content-type": "image/jpeg"})


@pytest.fixture
def photos(monkeypatch, photo) -> _Photos:
    fake = _Photos(photo)

    @asynccontextmanager
    async def client():
        yield fake

    monkeypatch.setattr(showcase, "photo_client", client)
    return fake


@pytest.fixture
def walked(monkeypatch) -> list[showcase.ShowcaseCard]:
    """Fifteen cards of «Туризм и отдых на природе» in the store, shown six a page."""
    monkeypatch.setattr(gifts_screen, "PAGE_SIZE", PAGE)

    async def collect() -> list[showcase.ShowcaseCard]:
        kaspi = FakeKaspiCatalog(full_pages=1)
        sections = await walk.load_sections(kaspi)
        (camping,) = [s for s in sections if s.title == "Туризм и отдых на природе"]
        await walk.collect(kaspi, section=camping)
        return (await showcase.list_cards())[0]

    return asyncio.run(collect())


def _screen(qtbot, runner, opened: list[str] | None = None) -> GiftsScreen:
    screen = GiftsScreen(runner, open_url=(opened if opened is not None else []).append)
    screen.similar.setChecked(True)  # every card of the fixture: the collapse has its own test
    qtbot.addWidget(screen)
    screen.resize(1000, 700)
    screen.show()
    qtbot.waitUntil(lambda: screen.loaded, timeout=WAIT_MS)
    return screen


def _marks(card_ids: list[int]) -> list[int | None]:
    async def read() -> list[int | None]:
        async with async_session() as session:
            return [(await session.get(Card, card_id)).gift_mark for card_id in card_ids]

    return asyncio.run(read())


def _shown(screen: GiftsScreen) -> list[int]:
    return [tile.card.id for tile in screen.grid.tiles]


def test_the_window_has_a_gifts_screen(qtbot, runner):
    window = gui_app.MainWindow(runner)
    qtbot.addWidget(window)

    assert isinstance(window.gifts, GiftsScreen)
    titles = [window.sidebar.item(i).text() for i in range(window.sidebar.count())]
    assert "Подарки" in titles


def test_without_cards_the_screen_says_how_to_collect_them(qtbot, runner, photos):
    screen = _screen(qtbot, runner)

    assert screen.status.text() == NO_CARDS
    assert not screen.grid.isVisibleTo(screen) and not screen.next_button.isVisibleTo(screen)


def test_a_page_shows_the_cards_in_the_showcase_order_with_their_photos(
    qtbot, runner, walked, photos
):
    screen = _screen(qtbot, runner)

    assert _shown(screen) == [card.id for card in walked[:PAGE]]
    assert screen.summary.text() == "Карточки 1–6 из 15."
    assert not screen.back_button.isEnabled() and screen.next_button.isEnabled()
    # The photos of the page and of the one after it, the first photo of each card.
    qtbot.waitUntil(lambda: len(photos.asked) == 2 * PAGE, timeout=WAIT_MS)
    assert photos.asked == [card.image_urls[0] for card in walked[: 2 * PAGE]]
    qtbot.waitUntil(lambda: not screen.grid.tiles[-1].photo.pixmap().isNull(), timeout=WAIT_MS)
    assert walked[0].title in screen.grid.tiles[0].toolTip()


def test_a_key_gives_the_current_card_its_gift_mark(qtbot, runner, walked, photos):
    screen = _screen(qtbot, runner)

    qtbot.keyClick(screen.grid, Qt.Key.Key_Right)
    qtbot.keyClick(screen.grid, Qt.Key.Key_2)

    second = walked[1].id
    qtbot.waitUntil(lambda: _marks([second]) == [2], timeout=WAIT_MS)
    tile = screen.grid.tile(second)
    assert tile.mark.text() == "2" and tile.mark.isVisibleTo(screen)
    assert tile.property("current") == "true"
    assert _marks([walked[0].id]) == [None]


def test_turning_the_page_gives_0_to_its_unmarked_cards_and_shows_the_next(
    qtbot, runner, walked, photos
):
    screen = _screen(qtbot, runner)
    qtbot.keyClick(screen.grid, Qt.Key.Key_3)

    qtbot.keyClick(screen.grid, Qt.Key.Key_Space)

    second_page = [card.id for card in walked[PAGE : 2 * PAGE]]
    qtbot.waitUntil(lambda: _shown(screen) == second_page, timeout=WAIT_MS)
    assert _marks([card.id for card in walked[:PAGE]]) == [3, 0, 0, 0, 0, 0]
    assert _marks([walked[PAGE].id]) == [None]  # the page now shown is not seen yet
    assert screen.summary.text() == "Карточки 7–12 из 15."

    screen.back_button.click()

    qtbot.waitUntil(lambda: _shown(screen) == [c.id for c in walked[:PAGE]], timeout=WAIT_MS)
    assert [tile.mark.text() for tile in screen.grid.tiles] == ["3", "0", "0", "0", "0", "0"]
    assert _marks([walked[PAGE].id]) == [None]  # going back marks nothing


def test_among_unmarked_cards_a_turned_page_brings_the_next_ones_and_the_last_ends_it(
    qtbot, runner, walked, photos
):
    screen = _screen(qtbot, runner)
    screen.marks.setCurrentIndex(1)  # «Без балла»
    qtbot.waitUntil(lambda: screen.summary.text() == "Карточки 1–6 из 15.", timeout=WAIT_MS)

    screen.next_button.click()
    qtbot.waitUntil(lambda: screen.summary.text() == "Карточки 1–6 из 9.", timeout=WAIT_MS)
    assert _shown(screen) == [card.id for card in walked[PAGE : 2 * PAGE]]

    screen.next_button.click()
    qtbot.waitUntil(lambda: screen.summary.text() == "Карточки 1–3 из 3.", timeout=WAIT_MS)
    assert screen.next_button.isEnabled()  # the last page still has cards to see

    screen.next_button.click()
    qtbot.waitUntil(lambda: screen.status.text() == NO_CARDS, timeout=WAIT_MS)
    assert _marks([card.id for card in walked]) == [0] * 15


def test_the_last_page_stays_when_turned_and_shows_its_zeros(qtbot, runner, walked, photos):
    screen = _screen(qtbot, runner)
    screen.next_button.click()
    qtbot.waitUntil(lambda: screen.summary.text() == "Карточки 7–12 из 15.", timeout=WAIT_MS)
    screen.next_button.click()
    qtbot.waitUntil(lambda: screen.summary.text() == "Карточки 13–15 из 15.", timeout=WAIT_MS)

    screen.next_button.click()

    qtbot.waitUntil(lambda: not screen.next_button.isEnabled(), timeout=WAIT_MS)
    assert screen.summary.text() == "Карточки 13–15 из 15."
    assert [tile.mark.text() for tile in screen.grid.tiles] == ["0", "0", "0"]


def test_the_filters_narrow_the_page_by_price_gift_mark_and_section(qtbot, runner, walked, photos):
    asyncio.run(showcase.mark_cards([walked[4].id], 2))
    screen = _screen(qtbot, runner)

    screen.marks.setCurrentIndex(3)  # «От 1: шорт-лист»
    qtbot.waitUntil(lambda: _shown(screen) == [walked[4].id], timeout=WAIT_MS)

    screen.marks.setCurrentIndex(0)
    screen.cap.setValue(2_000)
    cheap = [card.id for card in walked if card.price <= 2_000]
    qtbot.waitUntil(lambda: _shown(screen) == cheap[:PAGE], timeout=WAIT_MS)

    screen.cap.setValue(0)
    screen.similar.setChecked(False)  # one card of a kind, with a line for the rest
    one_of_kind = asyncio.run(showcase.list_cards(similar=False, limit=PAGE))[0]
    qtbot.waitUntil(lambda: _shown(screen) == [c.id for c in one_of_kind], timeout=WAIT_MS)
    assert any("похожих" in label.text() for label in screen.grid.findChildren(QLabel))

    screen.similar.setChecked(True)
    screen.section.setText("товары для рыбалки")
    screen.section.editingFinished.emit()
    qtbot.waitUntil(lambda: screen.status.text() == NO_CARDS, timeout=WAIT_MS)

    screen.section.setText("нет такого раздела")
    screen.section.editingFinished.emit()
    assert "не найден" in screen.status.text()
    screen.section.setText("туризм")
    screen.section.editingFinished.emit()
    assert "несколько разделов" in screen.status.text()
    screen.section.setText("товары для рыбалки")  # the shown section again: the line goes
    screen.section.editingFinished.emit()
    assert screen.status.text() == NO_CARDS


def test_enter_opens_the_current_card_at_kaspi(qtbot, runner, walked, photos):
    opened: list[str] = []
    screen = _screen(qtbot, runner, opened)

    qtbot.keyClick(screen.grid, Qt.Key.Key_Down)  # three columns at this width: the row below
    qtbot.keyClick(screen.grid, Qt.Key.Key_Return)

    assert opened == [walked[screen.grid.current].url] and screen.grid.current > 0


def test_two_marks_on_one_card_are_stored_in_the_order_of_the_keys(qtbot, runner, walked, photos):
    screen = _screen(qtbot, runner)

    for key in (Qt.Key.Key_2, Qt.Key.Key_3, Qt.Key.Key_1):
        qtbot.keyClick(screen.grid, key)

    qtbot.waitUntil(lambda: not runner.busy(), timeout=WAIT_MS)
    assert _marks([walked[0].id]) == [1] and screen.grid.tiles[0].mark.text() == "1"


def test_only_the_newest_of_two_loads_fills_the_screen(qtbot, runner, walked, photos):
    screen = _screen(qtbot, runner)
    filled = []
    fill = screen._fill
    screen._fill = lambda page: (filled.append(page.total), fill(page))

    screen.marks.setCurrentIndex(1)  # «Без балла»: 15 cards
    screen.cap.setValue(2_000)  # asked before the first answer is delivered

    cheap = sum(card.price <= 2_000 for card in walked)
    qtbot.waitUntil(lambda: not runner.busy(), timeout=WAIT_MS)
    assert filled == [cheap]


def test_a_walk_started_on_the_screen_fills_the_showcase_and_holds_the_shortlist_back(
    qtbot, runner, monkeypatch
):
    class Kaspi(FakeKaspiCatalog):
        async def get(self, url: str) -> httpx.Response:  # no photo: the tiles stay without one
            return httpx.Response(404)

    fake = Kaspi(full_pages=1)

    @asynccontextmanager
    async def client():
        yield fake

    monkeypatch.setattr(walk, "kaspi_client", client)
    monkeypatch.setattr(showcase, "photo_client", client)
    asyncio.run(walk.load_sections(fake))
    screen = _screen(qtbot, runner)
    assert screen.status.text() == NO_CARDS
    find = Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive
    qtbot.waitUntil(lambda: bool(screen.walk.tree.findItems(CAMPING_TITLE, find)), timeout=WAIT_MS)
    assert any(CAMPING_TITLE in path for path in screen._paths.stringList())
    free: list[bool] = []  # the shortlist panel, as the walk begins and as it ends
    screen.walk.busy.connect(lambda _: free.append(screen.shortlist.isEnabled()))

    screen.walk.tree.setCurrentItem(screen.walk.tree.findItems(CAMPING_TITLE, find)[0])
    screen.walk.tree.setFocus()
    screen.walk.one_button.click()

    qtbot.waitUntil(lambda: screen.summary.text() == "Карточки 1–15 из 15.", timeout=WAIT_MS)
    assert free == [False, True]
    assert len(screen.grid.tiles) == 15 and screen.status.text() == ""
    # The keys stay in the tree: on the grid a 3 would mark a card the user is not looking at.
    assert screen.focusWidget() is screen.walk.tree


@pytest.mark.parametrize(("key", "site"), [(Qt.Key.Key_O, "ozon.kz"), (ord("Ц"), "wildberries")])
def test_o_and_w_open_the_current_cards_title_as_a_search_on_ozon_and_wb(
    qtbot, runner, walked, photos, key, site
):
    opened: list[str] = []
    screen = _screen(qtbot, runner, opened)

    # Ц: W on the Russian layout; a Cyrillic key code is no Qt.Key, so no qtbot.keyClick.
    press = QKeyEvent(QEvent.Type.KeyPress, int(key), Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(screen.grid, press)

    (url,) = opened
    assert site in url and quote(walked[0].title) in url


def _press(widget, key: int) -> None:
    """A key on ``widget``; a Cyrillic key code is no Qt.Key, so no qtbot.keyClick."""
    event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def test_k_searches_an_ozon_cards_title_on_kaspi_and_a_cards_own_site_is_no_search(
    qtbot, runner, walked, photos
):
    opened: list[str] = []
    screen = _screen(qtbot, runner, opened)
    _press(screen.grid, int(Qt.Key.Key_K))  # a Kaspi card: K would search where it already is
    assert opened == []
    ozon = walked[0].model_copy(update={"source": "ozon"})
    screen.grid.show_cards([ozon])
    assert "Ozon" in [label.text() for label in screen.grid.tiles[0].findChildren(QLabel)]

    _press(screen.grid, ord("Л"))  # K on the Russian layout
    _press(screen.grid, int(Qt.Key.Key_O))

    (url,) = opened
    assert url == f"https://kaspi.kz/shop/search/?text={quote(ozon.title)}"


def test_a_turned_page_under_a_price_cap_marks_no_card_over_it(qtbot, runner, walked, monkeypatch):
    caps: list[int | None] = []

    async def mark_seen(card_ids, *, kinds=False, cap=None) -> int:
        caps.append(cap)
        return 0

    monkeypatch.setattr(showcase, "mark_seen", mark_seen)
    query = {**gifts_screen._NO_FILTERS, "cap": 2_000}

    asyncio.run(gifts_screen._page_after(query, gifts_screen._Turn([1], 0, 0)))

    assert caps == [2_000]


def test_markup_in_a_title_is_shown_as_text(qtbot, walked):
    title = 'Кружка <img src="/etc/x.png"> <b>1</b>'
    tile = gifts_screen._Tile(walked[0].model_copy(update={"title": title, "section": title}))
    qtbot.addWidget(tile)

    labels = [label for label in tile.findChildren(QLabel) if "<img" in label.text()]

    assert len(labels) == 2  # the title, the section
    assert {label.textFormat() for label in labels} == {Qt.TextFormat.PlainText}
    assert "<img" not in tile.toolTip() and "&lt;img" in tile.toolTip()
