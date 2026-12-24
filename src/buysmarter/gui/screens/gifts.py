"""«Подарки»: the gift showcase as a grid of cards with photos, as ``buysmarter gifts list``.

The cards, the filters and the gift marks are the core's (``services/showcase``), the texts the
CLI's (``cli/gifts``), so either entry point sees what the other wrote. A key 0-3 gives the
current card its gift mark; «Дальше» turns the page, and its cards without a mark get 0.
Under the showcase: the shortlist, the catalog walk and the tree of sections (``gift_panels``).
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, QStringListModel, Qt, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices,
    QImageReader,
    QKeyEvent,
    QMouseEvent,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from buysmarter.cli.gifts import CARD_HEADERS, NO_CARDS, PAGE_SIZE, card_rows
from buysmarter.cli.prefs import STORE_DOWN
from buysmarter.db.models import CatalogSection
from buysmarter.gui.bridge import CoreRunner, Job, in_turn
from buysmarter.gui.prefs_fields import budget_box
from buysmarter.gui.screens.gift_panels import (
    PickFolder,
    ShortlistPanel,
    WalkPanel,
    how,
    pick_folder,
)
from buysmarter.gui.theme import (
    PAGE_GAP,
    SPACE,
    Prose,
    caption,
    card_body,
    plain_label,
    plain_tip,
    set_state,
)
from buysmarter.i18n import kzt
from buysmarter.services import catalog_walk as walk
from buysmarter.services import showcase
from buysmarter.services.showcase import ShowcaseCard

logger = logging.getLogger(__name__)

KEYS_HINT = (
    "Клавиши: 0–3 — балл выбранной карточки, стрелки — выбор, Enter — открыть на её сайте, "
    "K, O и W — искать такое же на Kaspi, Ozon и WB, пробел — дальше, Backspace — назад. "
    "«Дальше» ставит 0 карточкам страницы без балла и их похожим."
)
SHOWN = "Карточки {first}–{last} из {total}."
NO_SECTION = "Раздел «{term}» не найден: выберите его из списка под полем."
MANY_SECTIONS = "Под «{term}» подходят несколько разделов: выберите один из списка под полем."
ANY_SECTION = "любой"
ANY_PRICE = "любая"
# The mark filter: (label, lowest gift mark, only the cards without a mark).
MARK_FILTERS: tuple[tuple[str, int | None, bool], ...] = (
    ("Все", None, False),
    ("Без балла", None, True),
    ("От 0", 0, False),
    ("От 1: шорт-лист", showcase.SHORTLIST_MARK, False),
    ("От 2", 2, False),
    ("От 3", 3, False),
)
# The filters `showcase.list_cards` takes, as the fields stand when the screen opens.
_NO_FILTERS: dict[str, Any] = {
    "section": None,
    "cap": None,
    "mark": None,
    "unmarked": False,
    "similar": False,
}
SIMILAR_TEXT = "Похожие"
SIMILAR_HINT = "Все карточки, а не одна карточка каждого вида в разделе"
SIMILAR_LINE = "ещё {count} похожих"
_CAP_STEP = 500
_PHOTO_PX = 144
_BADGE_PX = 24
_TILE_FRAME_PX = 2  # the tile's border and padding together (theme: ``QFrame#giftTile``)
_TILE_MIN_PX = _PHOTO_PX + 2 * (SPACE["md"] + _TILE_FRAME_PX)
_MARK_KEYS = {int(Qt.Key.Key_0) + mark: mark for mark in showcase.MARKS}
_OPEN_KEYS = (int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter))
# The site a key searches the card's title on; Л, Щ and Ц are K, O and W on the Russian layout.
_ELSEWHERE_KEYS = {
    int(Qt.Key.Key_K): "Kaspi",
    ord("Л"): "Kaspi",
    int(Qt.Key.Key_O): "Ozon",
    ord("Щ"): "Ozon",
    int(Qt.Key.Key_W): "WB",
    ord("Ц"): "WB",
}
_WEB = ("https://", "http://")

type OpenUrl = Callable[[str], object]


def open_card(url: str) -> None:
    """Open the card's page in the browser; only a web link, whatever the store holds."""
    if url.startswith(_WEB):
        QDesktopServices.openUrl(QUrl(url))


@dataclass(frozen=True)
class _Page:
    """A loaded page: its cards, the cards after it (their photos are read ahead), the total."""

    cards: list[ShowcaseCard]
    upcoming: list[ShowcaseCard]
    total: int
    offset: int


@dataclass(frozen=True)
class _Turn:
    """A page turned forward: its cards, where it began and where the next one begins."""

    card_ids: list[int]
    offset: int
    next_offset: int


async def _page(query: dict[str, Any], offset: int) -> _Page:
    cards, total = await showcase.list_cards(**query, limit=2 * PAGE_SIZE, offset=offset)
    return _Page(cards[:PAGE_SIZE], cards[PAGE_SIZE:], total, offset)


async def _page_after(query: dict[str, Any], turn: _Turn) -> _Page:
    """The turned page is seen: its unmarked cards get 0, then the next page is read.

    No next page means the last one was turned: it is shown again, now with its zeros.
    """
    await showcase.mark_seen(turn.card_ids, kinds=not query["similar"], cap=query["cap"])
    page = await _page(query, turn.next_offset)
    if page.cards or turn.next_offset == turn.offset:
        return page
    return await _page(query, turn.offset)


def _scroll_area(widget: QWidget) -> QScrollArea | None:
    """The scroll area ``widget`` sits in, if any (the window scrolls the whole screen)."""
    area = widget.parentWidget()
    while area is not None and not isinstance(area, QScrollArea):
        area = area.parentWidget()
    return area


def _tooltip(card: ShowcaseCard) -> str:
    """Everything `gifts list` says about the card, a line a column."""
    (row,) = card_rows([card])
    return "\n".join(f"{head}: {cell}" for head, cell in zip(CARD_HEADERS, row, strict=True))


def _photo(path: Path) -> QPixmap:
    """The whole photo inside the tile's square, decoded at that size."""
    reader = QImageReader(str(path))
    if (size := reader.size()).isValid():
        box = QSize(_PHOTO_PX, _PHOTO_PX)
        reader.setScaledSize(size.scaled(box, Qt.AspectRatioMode.KeepAspectRatio))
    return QPixmap.fromImage(reader.read())


def _captioned(text: str, field: QWidget) -> QVBoxLayout:
    """``field`` with a small label above it (as the search form)."""
    column = QVBoxLayout()
    column.setSpacing(SPACE["xs"])
    column.addWidget(caption(text))
    column.addWidget(field)
    return column


class _Tile(QFrame):
    """One card: its photo, price, gift mark, title, section and delivery."""

    clicked = Signal()
    opened = Signal()

    def __init__(self, card: ShowcaseCard) -> None:
        super().__init__()
        self.card = card
        self.setObjectName("giftTile")
        self.setToolTip(plain_tip(_tooltip(card)))
        self.photo = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.photo.setFixedHeight(_PHOTO_PX)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE["md"], SPACE["md"], SPACE["md"], SPACE["md"])
        layout.setSpacing(SPACE["sm"])
        layout.addWidget(self.photo)
        layout.addLayout(self._build_price_row())
        layout.addWidget(plain_label(card.title))
        layout.addWidget(caption(f"{card.section} · {card.delivery_text}"))
        if card.similar:
            layout.addWidget(caption(SIMILAR_LINE.format(count=card.similar)))
        layout.addStretch(1)  # a short card in a row of tall ones keeps its text at the top
        for label in self.findChildren(QLabel):  # a click anywhere picks the tile
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.set_mark(card.gift_mark)

    def _build_price_row(self) -> QHBoxLayout:
        """The price, the card's site, and the gift mark's badge at the right."""
        self.mark = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.mark.setObjectName("giftMark")
        self.mark.setFixedSize(_BADGE_PX, _BADGE_PX)
        price = QLabel(kzt(self.card.price))
        price.setObjectName("giftPrice")
        row = QHBoxLayout()
        row.setSpacing(SPACE["sm"])
        row.addStrut(_BADGE_PX)  # the row keeps its height when the mark appears
        row.addWidget(price, 1)
        row.addWidget(caption(showcase.SITES.get(self.card.source, self.card.source)))
        row.addWidget(self.mark)
        return row

    def set_mark(self, mark: int | None) -> None:
        self.mark.setText("" if mark is None else str(mark))
        self.mark.setVisible(mark is not None)
        set_state(self.mark, "mark", "" if mark is None else str(mark))

    def set_photo(self, path: Path) -> None:
        if not (pixmap := _photo(path)).isNull():
            self.photo.setPixmap(pixmap)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        self.clicked.emit()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        self.opened.emit()


class _Grid(QWidget):
    """The page's tiles in as many columns as fit; the keyboard picks, marks and turns."""

    marked = Signal(int, int)  # (card id, gift mark)
    turned = Signal(int)  # +1: the next page, -1: the one before
    opened = Signal(str)  # the card's link

    def __init__(self) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Карточки витрины")
        self.tiles: list[_Tile] = []
        self.current = 0
        self._columns = 0
        self._cells = QGridLayout(self)
        self._cells.setContentsMargins(0, 0, 0, 0)
        self._cells.setSpacing(SPACE["md"])

    def show_cards(self, cards: list[ShowcaseCard]) -> None:
        for tile in self.tiles:
            self._cells.removeWidget(tile)
            tile.deleteLater()
        self.tiles = [_Tile(card) for card in cards]
        for index, tile in enumerate(self.tiles):
            tile.clicked.connect(lambda index=index: self._clicked(index))
            tile.opened.connect(lambda url=tile.card.url: self.opened.emit(url))
        self.current = 0
        self._place(self._fitting())
        self._paint_current()

    def tile(self, card_id: int) -> _Tile | None:
        return next((tile for tile in self.tiles if tile.card.id == card_id), None)

    def select(self, index: int) -> None:
        """Make the tile at ``index`` the current one and bring it into view."""
        if not 0 <= index < len(self.tiles):
            return
        self.current = index
        self._paint_current()
        if (area := _scroll_area(self)) is not None:
            area.ensureWidgetVisible(self.tiles[index], 0, SPACE["xl"])

    def _clicked(self, index: int) -> None:
        self.setFocus()
        self.select(index)

    def _paint_current(self) -> None:
        for index, tile in enumerate(self.tiles):
            set_state(tile, "current", "true" if index == self.current else "false")

    def _fitting(self) -> int:
        gap = self._cells.spacing()
        return max(1, (self.width() + gap) // (_TILE_MIN_PX + gap))

    def _place(self, columns: int) -> None:
        for column in range(max(columns, self._columns)):
            used = column < columns
            self._cells.setColumnStretch(column, int(used))
            # A column of a short last page holds no tile: its width keeps the others in place.
            self._cells.setColumnMinimumWidth(column, _TILE_MIN_PX if used else 0)
        self._columns = columns
        for index, tile in enumerate(self.tiles):
            self._cells.removeWidget(tile)
            self._cells.addWidget(tile, index // columns, index % columns)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        # One tile wide, not the columns placed now: or a narrower window could never drop one.
        return QSize(_TILE_MIN_PX, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(event)
        if (columns := self._fitting()) != self._columns:
            self._place(columns)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt's name
        key = event.key()
        if not self.tiles:
            super().keyPressEvent(event)
        elif key in _MARK_KEYS:
            self.marked.emit(self.tiles[self.current].card.id, _MARK_KEYS[key])
        elif step := self._step(key):
            self.select(self.current + step)
        elif key in _OPEN_KEYS:
            self.opened.emit(self.tiles[self.current].card.url)
        elif key in _ELSEWHERE_KEYS:
            card = self.tiles[self.current].card
            # The card's own site is no search: K on a Kaspi card, O on an Ozon one do nothing.
            if url := showcase.same_elsewhere(card.title, card.source).get(_ELSEWHERE_KEYS[key]):
                self.opened.emit(url)
        elif key == Qt.Key.Key_Space:
            self.turned.emit(1)
        elif key == Qt.Key.Key_Backspace:
            self.turned.emit(-1)
        else:
            super().keyPressEvent(event)

    def _step(self, key: int) -> int:
        """How many tiles an arrow key moves the current one by; 0 for any other key."""
        steps = {
            int(Qt.Key.Key_Left): -1,
            int(Qt.Key.Key_Right): 1,
            int(Qt.Key.Key_Up): -self._columns,
            int(Qt.Key.Key_Down): self._columns,
        }
        return steps.get(key, 0)


class GiftsScreen(QWidget):
    """The showcase: filters, a page of cards, gift marks by key, zeros on a turned page."""

    _photo_ready = Signal(int, object)  # (card id, file): the core loop thread -> the GUI thread

    def __init__(
        self, runner: CoreRunner, open_url: OpenUrl = open_card, pick: PickFolder = pick_folder
    ) -> None:
        super().__init__()
        self._runner = runner
        self._open_url = open_url
        self._sections: list[CatalogSection] = []
        self._query: dict[str, Any] = dict(_NO_FILTERS)
        self._offset = 0
        self._total = 0
        self._marks: dict[int, int | None] = {}  # the shown page: card id -> gift mark
        self._request = 0  # the newest load: an older one's answer is dropped
        self._store_turn = (
            asyncio.Lock()
        )  # a mark and a page turn reach the store in the order of the keys
        self._photos: Job | None = None
        self._keys_stay = False  # the next load does not take the keys (``_panel_done``)
        self.loaded = False  # the first page has arrived
        self._photo_ready.connect(self._show_photo)
        layout = QVBoxLayout(self)
        # Under the screen heading (app._centered): no top gap of its own.
        layout.setContentsMargins(SPACE["xxl"], SPACE["lg"], SPACE["xxl"], SPACE["xl"])
        layout.setSpacing(PAGE_GAP)
        layout.addWidget(self._build_filters())
        layout.addWidget(self._build_grid())
        layout.addLayout(self._build_pager())
        self._build_panels(layout, pick)
        layout.addStretch(1)  # the grid is as tall as its rows: spare height goes below

    def _build_panels(self, layout: QVBoxLayout, pick: PickFolder) -> None:
        """The shortlist and the walk under the showcase: one of them asks Kaspi at a time."""
        self.shortlist = ShortlistPanel(self._runner, pick)
        self.walk = WalkPanel(self._runner)
        self.walk.sections.connect(self._fill_sections)
        for panel, other in ((self.shortlist, self.walk), (self.walk, self.shortlist)):
            panel.busy.connect(other.setDisabled)
            panel.changed.connect(self._panel_done)
            layout.addWidget(panel)

    def _build_grid(self) -> _Grid:
        self.grid = _Grid()
        self.grid.marked.connect(self._mark)
        self.grid.turned.connect(self._turn)
        self.grid.opened.connect(self._open_url)
        return self.grid

    def _build_fields(self) -> None:
        """The three filters, as `gifts list` has them: section, price cap, gift mark."""
        self._build_section_field()
        self._build_cap_field()
        self.marks = QComboBox()
        self.marks.setAccessibleName("Балл")
        for label, mark, unmarked in MARK_FILTERS:
            self.marks.addItem(label, (mark, unmarked))
        self.marks.currentIndexChanged.connect(self._filter_changed)
        self.similar = QCheckBox(SIMILAR_TEXT)
        self.similar.setToolTip(SIMILAR_HINT)
        self.similar.toggled.connect(self._filter_changed)

    def _build_section_field(self) -> None:
        """A section is typed or picked from the tree's paths the field lists."""
        self.section = QLineEdit(placeholderText=ANY_SECTION, clearButtonEnabled=True)
        self.section.setAccessibleName("Раздел")
        self.section.editingFinished.connect(self._filter_changed)
        self._paths = QStringListModel(self)  # the tree's paths, for the field's list
        completer = QCompleter(self._paths, self.section)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        if (popup := completer.popup()) is not None:
            popup.setObjectName("completerPopup")  # the theme styles it as a combo's list
        self.section.setCompleter(completer)

    def _build_cap_field(self) -> None:
        self.cap = budget_box()
        self.cap.setMaximum(walk.PRICE_CAP)
        self.cap.setSingleStep(_CAP_STEP)
        self.cap.setSpecialValueText(ANY_PRICE)
        self.cap.setKeyboardTracking(False)  # a typed price filters once, when it is finished
        self.cap.setAccessibleName("Цена до")
        self.cap.valueChanged.connect(self._filter_changed)

    def _build_filters(self) -> QGroupBox:
        self._build_fields()
        self.status = Prose()
        set_state(self.status, "role", "muted")
        self.status.hide()  # until there is something to say
        row = QHBoxLayout()
        row.setSpacing(SPACE["md"])
        row.addLayout(_captioned("Раздел", self.section), 1)
        row.addLayout(_captioned("Цена до", self.cap))
        row.addLayout(_captioned("Балл", self.marks))
        row.addWidget(self.similar, 0, Qt.AlignmentFlag.AlignBottom)
        card = QGroupBox("Витрина")
        inside = card_body(QVBoxLayout(card))
        inside.addLayout(row)
        inside.addWidget(self.status)
        inside.addWidget(caption(KEYS_HINT))
        return card

    def _build_pager(self) -> QHBoxLayout:
        self.back_button = QPushButton("Назад")
        self.back_button.clicked.connect(lambda: self._turn(-1))
        self.next_button = QPushButton("Дальше")
        set_state(self.next_button, "primary", "true")
        self.next_button.clicked.connect(lambda: self._turn(1))
        self.summary = QLabel()
        set_state(self.summary, "role", "muted")
        row = QHBoxLayout()
        row.setSpacing(SPACE["md"])
        row.addWidget(self.back_button)
        row.addWidget(self.next_button)
        row.addWidget(self.summary, 1)
        return row

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self.walk.reload()  # the tree: its paths fill the section field too
        self._reload(self._offset)

    def _fill_sections(self, sections: list[CatalogSection]) -> None:
        self._sections = sections
        self._paths.setStringList([walk.PATH_SEPARATOR.join(s.path) for s in sections])

    def _filter_changed(self) -> None:
        """Read the filters; a section the field does not name keeps the page that is shown."""
        term = self.section.text().strip()
        found = walk.find_sections(self._sections, term) if term else []
        if term and len(found) != 1:
            self._say((MANY_SECTIONS if found else NO_SECTION).format(term=term))
            return
        mark, unmarked = self.marks.currentData()
        query = {
            "section": found[0] if found else None,
            "cap": self.cap.value() or None,
            "mark": mark,
            "unmarked": unmarked,
            "similar": self.similar.isChecked(),
        }
        if query != self._query:
            self._query = query
            self._reload(0)
        else:  # the field names the shown section again: its "not found" line goes
            self._say("" if self._marks else how(NO_CARDS))

    def _panel_done(self) -> None:
        """A panel's job ended: read the page again, and leave the keys where the user is."""
        self._keys_stay = True
        self._reload(self._offset)

    def _reload(self, offset: int) -> None:
        self._show(_page(self._query, offset))

    def _show(self, loading: Coroutine[Any, Any, _Page]) -> None:
        """Fill the screen with the page ``loading`` gives, unless a newer load was asked since."""
        self._request += 1
        request = self._request
        # Only this load leaves the keys where they are, whether it fills the screen or not.
        fill = self._fill if self._keys_stay else self._fill_with_keys
        self._keys_stay = False
        job = self._runner.submit(in_turn(self._store_turn, loading))
        job.finished.connect(lambda page: fill(page) if request == self._request else None)
        job.failed.connect(lambda text: self._failed(text) if request == self._request else None)

    def _fill(self, page: _Page) -> None:
        self._offset, self._total = page.offset, page.total
        self._marks = {card.id: card.gift_mark for card in page.cards}
        self.grid.show_cards(page.cards)
        self.grid.setVisible(bool(page.cards))
        self._say("" if page.cards else how(NO_CARDS))
        self._render()
        if self._photos is not None:
            self._photos.cancel()  # the photos of a page no longer shown
        cards = [*page.cards, *page.upcoming]
        self._photos = self._runner.submit(showcase.load_photos(cards, self._photo_ready.emit))
        self.loaded = True

    def _fill_with_keys(self, page: _Page) -> None:
        """Fill the screen and give the grid the keys: they mark at once, without a click first."""
        self._fill(page)
        if not (self.section.hasFocus() or self.cap.hasFocus()):
            self.grid.setFocus()

    def _render(self) -> None:
        shown = len(self._marks)
        first, last = self._offset + 1, self._offset + shown
        self.summary.setText(SHOWN.format(first=first, last=last, total=self._total))
        self.summary.setVisible(bool(shown))
        self.back_button.setVisible(bool(shown))
        self.next_button.setVisible(bool(shown))
        self.back_button.setEnabled(self._offset > 0)
        unmarked = any(mark is None for mark in self._marks.values())
        self.next_button.setEnabled(last < self._total or unmarked)

    def _show_photo(self, card_id: int, path: Path) -> None:
        if (tile := self.grid.tile(card_id)) is not None:  # else: read ahead for the next page
            tile.set_photo(path)

    def _mark(self, card_id: int, mark: int) -> None:
        """Show the mark at once and store it."""
        self._marks[card_id] = mark
        if (tile := self.grid.tile(card_id)) is not None:
            tile.set_mark(mark)
        self._render()
        marking = in_turn(self._store_turn, showcase.mark_cards([card_id], mark))
        self._runner.submit(marking).failed.connect(self._failed)

    def _fits(self, mark: int) -> bool:
        """Whether a card with this gift mark still passes the mark filter."""
        if self._query["unmarked"]:
            return False
        lowest = self._query["mark"]
        return lowest is None or mark >= lowest

    def _turn(self, step: int) -> None:
        """Back: the page before, as it is. Forward: this page is seen, its unmarked cards get 0."""
        if step < 0 and self._offset > 0:
            self._reload(max(0, self._offset - PAGE_SIZE))
        elif step > 0 and self.next_button.isEnabled():
            self._turn_forward()

    def _turn_forward(self) -> None:
        # A card the filter drops after its mark leaves the list: the next page moves up by it.
        seen = [showcase.SEEN_MARK if mark is None else mark for mark in self._marks.values()]
        stay = sum(self._fits(mark) for mark in seen)
        turn = _Turn(list(self._marks), self._offset, self._offset + stay)
        self._show(_page_after(self._query, turn))
        if (area := _scroll_area(self)) is not None:
            area.verticalScrollBar().setValue(0)  # the next page is read from its top

    def _failed(self, _message: str) -> None:
        self._say(STORE_DOWN)  # the details are in the log

    def _say(self, line: str) -> None:
        self.status.setText(line)
        self.status.setVisible(bool(line))
