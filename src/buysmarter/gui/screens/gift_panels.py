"""«Подарки», under the showcase: the shortlist, the catalog walk and the tree of catalog sections.

``buysmarter gifts refresh``, ``export``, ``collect``, ``rate``, ``import``, ``sections``,
``sections set`` and ``sections add`` in the window. The work and the lines are the CLI's
(``cli/gifts``, ``services/catalog_walk``, ``services/ozon_walk``, ``services/showcase``);
what to do about a line names this screen's buttons, not commands.
Kaspi is asked by one job at a time: a panel says when it is busy (``busy``), and the screen
holds the other one back.
"""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from buysmarter.cli import gifts as cli
from buysmarter.db.models import CatalogSection
from buysmarter.gui.bridge import CoreRunner, Job, in_turn
from buysmarter.gui.theme import PAGE_GAP, SPACE, Prose, caption, card_body, plain_tip, set_state
from buysmarter.services import catalog_walk as walk
from buysmarter.services import ozon_walk, showcase

REFRESH_TEXT = "Обновить цены"
EXPORT_TEXT = "Выгрузить…"
CHECK_TEXT = "Проверять цены перед выгрузкой"
SHORTLIST_HINT = (
    "Карточки с баллом 1 и выше. Выгрузка — CSV и Markdown в папку, которую вы выберете."
)
REFRESHING = "Проверяю цены и доставку шорт-листа у Kaspi и Ozon…"
COLLECT_TEXT = "Собрать"
ONE_TEXT = "Только выбранный раздел"
READ_TEXT = "Прочитать разделы"
REREAD_TEXT = "Прочитать заново"
RATE_TEXT = "Оценить заново"
# Which sections a walk asks, by the lowest section priority (`collect --priority`).
FROM_PRIORITY = {1: "Приоритет 1 и выше", 2: "Приоритет 2 и выше", 3: "Только приоритет 3"}
COLLECTING = "Обхожу разделы каталога…"
READING = "Читаю дерево разделов у Kaspi, около минуты…"
RATING = "Спрашиваю Jev о разделах и карточках…"
TASTE_TITLE = "Вкус"
TASTE_HINT = (
    "Что вы любите дарить и что нет. Jev оценивает разделы и карточки с поправкой на это; "
    "после сохранения — все заново, около пары минут. Баллы не меняются."
)
TASTE_PLACEHOLDER = "Нравится: ночники, пледы, таймеры… Не дарю: цветы, сувениры…"
TASTE_SAVE = "Сохранить и оценить заново"
TASTE_LINES = 4  # rows of the taste field on show
TREE_READ = "Дерево разделов прочитано: разделов {sections}."
DONE_OF = "{done} из {total}"
STOPPED = "Остановлено."
WALK_STOPPED = (
    "Остановлено. Собранное сохранено, повторный запуск продолжит с несобранных разделов."
)
PRIORITY_LABEL = "Приоритет выбранного раздела"
AUTO_PRIORITY = "автоматический"
SKIP_PRIORITY = "0: не обходить"
PRIORITY = "{priority}: страниц {pages}"
OZON_LABEL = "Добавить раздел Ozon"
OZON_PLACEHOLDER = "Ссылка ozon.kz на раздел или поиск, с вилкой цены"
OZON_ADD = "Добавить"
ADDING = "Проверяю ссылку у Ozon…"
IMPORT_TEXT = "Товары из файла…"
IMPORTING = "Открываю товары по ссылкам у Ozon, по 2–4 с на товар…"
LINKS_FILTER = "Текст со ссылками (*.txt *.md *.csv *.html);;Все файлы (*)"
PRIORITY_HINT = (
    "Клавиши 0–3 задают приоритет выбранного раздела; он действует и на разделы под ним."
)
# What to do about a line of the CLI's, as this screen names it.
_HOW = {
    cli.LEFT_OUT: " Включить: приоритет от 1 до 3 в разделах каталога ниже.",
    cli.UNRATED: f" Дооценить: «{RATE_TEXT}».",
    cli.JEV_DOWN: " Проверка: экран «Состояние и ключи».",
    cli.NO_TREE: f" Нажмите «{READ_TEXT}»: около 20 запросов к Kaspi.",
    cli.NO_CARDS: f" Собрать: кнопка «{COLLECT_TEXT}» ниже.",
    cli.EMPTY_SHORTLIST: " Балл ставится на витрине клавишами 1–3.",
    # The showcase is above the walk's card, out of sight when the walk ends.
    cli.TOTAL: " Карточки — на витрине вверху экрана.",
    cli.OZON_ADDED: f" Собрать: выберите его и «{ONE_TEXT}».",
    cli.IMPORTED: " Карточки — на витрине вверху экрана, с баллом 3.",
}
_PRIORITY_KEYS = {int(Qt.Key.Key_0) + priority: priority for priority in walk.PAGES_BY_PRIORITY}
_CODE_ROLE = Qt.ItemDataRole.UserRole

type PickFolder = Callable[[QWidget], str]
type Sections = list[CatalogSection]


def how(line: str) -> str:
    """``line`` with what to do about it on this screen."""
    return line + _HOW[line]


def pick_folder(parent: QWidget) -> str:
    """The folder the user picks for the export, ``""`` when cancelled (as ``export --out``)."""
    return QFileDialog.getExistingDirectory(parent, "Папка для шорт-листа")


def pick_links_file(parent: QWidget) -> str:
    """The text file with Ozon product links (`gifts import`), ``""`` when cancelled."""
    path, _ = QFileDialog.getOpenFileName(parent, "Ссылки на товары Ozon", "", LINKS_FILTER)
    return path


type Exported = tuple[showcase.ShortlistRefresh | None, showcase.ShortlistExport | None]


async def _checked_export(directory: Path) -> Exported:
    """`gifts export`: the refresh first, then the two files."""
    return await cli.check_shortlist(), await showcase.export_shortlist(directory)


async def _stored_export(directory: Path) -> Exported:
    """`gifts export --no-refresh`: the two files with the values as they are stored."""
    return None, await showcase.export_shortlist(directory)


@dataclass(frozen=True)
class _WalkOrder:
    """What a walk is asked for and who hears how it goes (`gifts collect`)."""

    only: CatalogSection | None  # walk this section; ``None``: the plan
    min_priority: int  # of the plan
    on_plan: Callable[[int], None]  # how many sections the walk will ask
    on_section: Callable[[walk.SectionWalk], None]  # each walked section


async def _collect(order: _WalkOrder) -> walk.WalkResult:
    """`gifts collect`; a tree Kaspi would not give is a result with an error and no section
    it stopped at."""
    try:
        return await _walk(order)
    except walk.WALK_ERRORS as exc:
        return walk.WalkResult(error=walk.failure(exc))


async def _walk(order: _WalkOrder) -> walk.WalkResult:
    async with walk.kaspi_client() as client:
        return await cli.collect_all(
            client,
            order.only,
            min_priority=order.min_priority,
            on_plan=order.on_plan,
            on_section=order.on_section,
        )


async def _read_tree(refresh: bool) -> Sections | str:
    """`gifts sections [--refresh]`: the tree, or in a few words why Kaspi did not give it."""
    try:
        return await cli.read_tree(refresh)
    except walk.WALK_ERRORS as exc:
        return walk.failure(exc)


async def _prioritised(section_id: int, priority: int | None) -> Sections:
    """`gifts sections set`: write the priority, then read the tree as it now stands."""
    await cli.save_priority(section_id, priority)
    return await cli.stored_sections()


def _row(*widgets: QWidget) -> QHBoxLayout:
    """Controls side by side at their own width, the spare room after them."""
    row = QHBoxLayout()
    row.setSpacing(SPACE["md"])
    for widget in widgets:
        row.addWidget(widget)
    row.addStretch(1)
    return row


class _Line(Prose):
    """A status line, hidden while it has nothing to say."""

    def say(self, text: str = "", state: str = "") -> None:
        self.setText(text)
        set_state(self, "state", state)
        self.setVisible(bool(text))


@dataclass(frozen=True)
class _Task:
    """A job for a panel: the work, the line while it runs, who takes the result, the line
    when the user stops it."""

    work: Coroutine[Any, Any, Any]
    running: str
    done: Callable[[Any], None]
    stopped: str = STOPPED


class _Work(QWidget):
    """A panel that runs one job at a time: its lines, its «Отмена», who hears about it."""

    changed = Signal()  # a job ended: the store may hold other cards, prices or sections
    busy = Signal(bool)  # a job began (True) or ended

    def __init__(self, runner: CoreRunner) -> None:
        super().__init__()
        self._runner = runner
        self._job: Job | None = None
        self.status = _Line()  # what is happening or what happened
        # A path or a title is copied from here.
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.trouble = _Line()  # what went wrong, under it
        self.cancel_button = QPushButton("Отмена")
        self.cancel_button.clicked.connect(self._cancel)
        self._say()

    def _render(self) -> None:
        """Show what the panel can do now: a job runs, or none does."""
        raise NotImplementedError

    def _say(self, line: str = "", state: str = "") -> None:
        """A new line; the trouble said before it goes."""
        self.status.say(line, state)
        self.trouble.say()

    def _fail(self, trouble: str) -> None:
        self._say()
        self.trouble.say(trouble, "failed")

    def _start(self, task: _Task) -> None:
        self.cancel_button.setEnabled(True)
        self._say(task.running, "running")
        self._job = job = self._runner.submit(task.work)
        job.finished.connect(task.done)
        job.failed.connect(self._fail)
        job.cancelled.connect(lambda: self._say(task.stopped))
        for settled in (job.finished, job.failed, job.cancelled):
            settled.connect(self._settled)
        self._render()
        self.busy.emit(True)

    def _settled(self, *_: object) -> None:
        self._job = None
        self._render()
        self.busy.emit(False)
        self.changed.emit()

    def _cancel(self) -> None:
        if self._job is not None:
            self.cancel_button.setEnabled(False)  # the request under way finishes first
            self._job.cancel()


class ShortlistPanel(_Work):
    """«Шорт-лист»: check its prices at Kaspi and Ozon, write it out as CSV and Markdown."""

    def __init__(self, runner: CoreRunner, pick: PickFolder = pick_folder) -> None:
        super().__init__(runner)
        self._pick = pick
        self.refresh_button = QPushButton(REFRESH_TEXT)
        self.refresh_button.clicked.connect(self._refresh)
        self.export_button = QPushButton(EXPORT_TEXT)
        self.export_button.clicked.connect(self._export)
        self.check = QCheckBox(CHECK_TEXT)
        self.check.setChecked(True)
        box = QGroupBox("Шорт-лист")
        inside = card_body(QVBoxLayout(box))
        inside.addLayout(_row(self.refresh_button, self.export_button, self.cancel_button))
        inside.addWidget(self.check)
        inside.addWidget(self.status)
        inside.addWidget(self.trouble)
        inside.addWidget(caption(SHORTLIST_HINT))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(box)
        self._render()

    def _render(self) -> None:
        idle = self._job is None
        self.refresh_button.setEnabled(idle)
        self.export_button.setEnabled(idle)
        self.cancel_button.setVisible(not idle)

    def _refresh(self) -> None:
        self._start(_Task(cli.check_shortlist(), REFRESHING, self._refreshed))

    def _export(self) -> None:
        if not (folder := self._pick(self)):
            return
        if self.check.isChecked():
            self._start(_Task(_checked_export(Path(folder)), REFRESHING, self._exported))
        else:
            self._start(_Task(_stored_export(Path(folder)), "", self._exported))

    def _refreshed(self, checked: showcase.ShortlistRefresh) -> None:
        self._say("\n".join(cli.refresh_lines(checked)))
        if not checked.total:
            self.trouble.say(how(cli.EMPTY_SHORTLIST), "warning")
        self._say_stopped(checked)

    def _exported(self, done: Exported) -> None:
        """What the refresh found, then the two files; an empty shortlist writes none."""
        checked, exported = done
        lines = cli.refresh_lines(checked) if checked else []
        if exported is not None:
            lines.append(cli.EXPORTED.format(cards=exported.cards))
            lines += [str(exported.csv), str(exported.markdown)]
        self._say("\n".join(lines))
        if exported is None:
            self.trouble.say(how(cli.EMPTY_SHORTLIST), "warning")
        self._say_stopped(checked)

    def _say_stopped(self, checked: showcase.ShortlistRefresh | None) -> None:
        """A refresh Kaspi stopped: how far it got (the export is written all the same)."""
        if checked is not None and checked.error:
            self.trouble.say(cli.refresh_stopped(checked), "failed")


class _Tree(QTreeWidget):
    """The tree of catalog sections, as tall as its open rows: the page scrolls, not the tree."""

    priority_key = Signal(int)  # 0-3 pressed on the current section

    def __init__(self) -> None:
        super().__init__()
        self._items: dict[str, QTreeWidgetItem] = {}  # by the section's code
        self.setHeaderLabels(cli.HEADERS)
        self.setAccessibleName("Разделы каталога")
        self.setUniformRowHeights(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.header()
        header.setSectionsMovable(False)
        header.setStretchLastSection(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)  # the title: spare width
        self.expanded.connect(lambda *_: self.updateGeometry())
        self.collapsed.connect(lambda *_: self.updateGeometry())

    def show_sections(self, sections: Sections) -> None:
        """Fill the rows; a row already there stays as it is, open or shut."""
        by_code = {s.code: s for s in sections}
        planned = {s.code for s in walk.walk_plan(sections)}
        # By level: a section Kaspi moved keeps its place in the stored order, which may be
        # before its new parent's.
        for section in sorted(sections, key=lambda s: s.level):
            self._place(section)
            item = self._items[section.code]
            for column, text in enumerate(cli.section_cells(section, by_code, planned)):
                if item.text(column) != text:
                    item.setText(column, text)
        self.updateGeometry()

    def _place(self, section: CatalogSection) -> None:
        """Put the section's row under its parent's: a new row, or one Kaspi moved."""
        root = self.invisibleRootItem()
        above = self._items.get(section.parent_code or "") or root
        item = self._items.get(section.code)
        if item is None:
            item = self._items[section.code] = QTreeWidgetItem()
            item.setData(0, _CODE_ROLE, section.code)
        elif (item.parent() or root) is above:
            return
        else:
            (item.parent() or root).removeChild(item)
        above.addChild(item)
        # A title too long for its column ends in an ellipsis: the whole path is here.
        item.setToolTip(0, plain_tip(walk.PATH_SEPARATOR.join(section.path)))

    def code(self) -> str | None:
        """The current section's code."""
        item = self.currentItem()
        return None if item is None else item.data(0, _CODE_ROLE)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        rows, item = 0, self.topLevelItem(0)
        while item is not None:  # the rows on show: the top ones and those under an open one
            rows, item = rows + 1, self.itemBelow(item)
        row_px = self.rowHeight(self.model().index(0, 0)) if rows else 0
        height = self.header().sizeHint().height() + rows * row_px + 2 * self.frameWidth()
        return QSize(super().sizeHint().width(), height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        return QSize(super().minimumSizeHint().width(), self.sizeHint().height())

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt's name
        if event.key() in _PRIORITY_KEYS and self.currentItem() is not None:
            self.priority_key.emit(_PRIORITY_KEYS[event.key()])
        else:
            super().keyPressEvent(event)


class WalkPanel(_Work):
    """«Сбор» and «Разделы каталога»: the catalog walk with its progress, the tree of sections
    with their priorities."""

    sections = Signal(object)  # the stored tree, each time it is read (``Sections``)
    _planned = Signal(int)  # sections a walk will ask: the core loop thread -> the GUI thread
    _walked = Signal(object)  # a walked section (``walk.SectionWalk``), the same way

    def __init__(self, runner: CoreRunner) -> None:
        super().__init__(runner)
        self._sections: dict[str, CatalogSection] = {}  # by code
        self._priority_turn = asyncio.Lock()  # see ``_set_priority``
        self._planned.connect(self._on_planned)
        self._walked.connect(self._on_walked)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(PAGE_GAP)
        layout.addWidget(self._build_walk())
        layout.addWidget(self._build_taste())
        layout.addWidget(self._build_sections())
        self.show_sections([])

    def _build_walk(self) -> QGroupBox:
        self._build_walk_controls()
        self.plan = caption()
        box = QGroupBox("Сбор")
        inside = card_body(QVBoxLayout(box))
        inside.addLayout(_row(self.from_priority, self.collect_button, self.one_button))
        inside.addLayout(_row(self.read_button, self.rate_button))
        inside.addLayout(self._build_progress())
        inside.addWidget(self.status)
        inside.addWidget(self.trouble)
        inside.addWidget(self.plan)
        return box

    def _build_taste(self) -> QGroupBox:
        """The gift taste (`gifts taste`): a field and the button that saves it and asks Jev."""
        self.taste = QPlainTextEdit()
        self.taste.setAccessibleName(TASTE_TITLE)
        self.taste.setPlaceholderText(TASTE_PLACEHOLDER)
        self.taste.setTabChangesFocus(True)
        lines = self.taste.fontMetrics().lineSpacing() * TASTE_LINES
        self.taste.setFixedHeight(lines + 2 * (self.taste.frameWidth() + SPACE["sm"]))
        self.taste_button = QPushButton(TASTE_SAVE)
        self.taste_button.clicked.connect(self._save_taste)
        box = QGroupBox(TASTE_TITLE)
        inside = card_body(QVBoxLayout(box))
        inside.addWidget(caption(TASTE_HINT))
        inside.addWidget(self.taste)
        inside.addLayout(_row(self.taste_button))
        return box

    def _build_walk_controls(self) -> None:
        """Which sections to walk and the four jobs: the walk, one section, the tree, Jev."""
        self.from_priority = QComboBox()
        self.from_priority.setAccessibleName("Какие разделы собирать")
        for priority, label in FROM_PRIORITY.items():
            self.from_priority.addItem(label, priority)
        self.from_priority.currentIndexChanged.connect(self._render_plan)
        self.collect_button = QPushButton(COLLECT_TEXT)
        self.collect_button.clicked.connect(lambda: self._collect(None))
        self.one_button = QPushButton(ONE_TEXT)
        self.one_button.clicked.connect(lambda: self._collect(self._picked()))
        self.read_button = QPushButton(READ_TEXT)
        self.read_button.clicked.connect(self._read)
        self.rate_button = QPushButton(RATE_TEXT)
        self.rate_button.clicked.connect(self._rate)

    def _build_progress(self) -> QHBoxLayout:
        """«N из M» sections while a walk runs, with «Отмена»; hidden otherwise."""
        self.progress = QProgressBar(textVisible=False)  # the theme's bar is thin: count beside it
        self.progress.setAccessibleName("Ход сбора")
        self.progress_count = QLabel()
        set_state(self.progress_count, "role", "caption")
        row = QHBoxLayout()
        row.setSpacing(SPACE["md"])
        row.addWidget(self.progress, 1)
        row.addWidget(self.progress_count)
        row.addWidget(self.cancel_button)
        return row

    def _build_sections(self) -> QGroupBox:
        self.tree = _Tree()
        self.tree.currentItemChanged.connect(lambda *_: self._render())
        self.tree.priority_key.connect(self._set_priority)
        self.empty = QLabel(how(cli.NO_TREE), wordWrap=True)
        set_state(self.empty, "role", "muted")
        label = caption(PRIORITY_LABEL)
        legend = caption(f"{PRIORITY_HINT} {cli.LEGEND}")
        choice = QVBoxLayout()  # the label over its field, as the showcase's filters
        choice.setSpacing(SPACE["xs"])
        choice.addWidget(label)
        choice.addLayout(self._build_priority_field())
        box = QGroupBox("Разделы каталога")
        inside = card_body(QVBoxLayout(box))
        inside.addLayout(self._build_ozon_field())  # on top: the tree under it runs long
        inside.addWidget(self.empty)
        inside.addLayout(choice)
        inside.addWidget(self.tree)
        inside.addWidget(legend)
        self._tree_widgets = (label, self.priority, self.priority_said, self.tree, legend)
        return box

    def _build_priority_field(self) -> QHBoxLayout:
        """The picked section's own priority, and what the last change of it said."""
        self.priority = QComboBox()
        self.priority.setAccessibleName(PRIORITY_LABEL)
        self.priority.addItem(AUTO_PRIORITY, None)
        for priority, pages in walk.PAGES_BY_PRIORITY.items():
            text = PRIORITY.format(priority=priority, pages=pages) if pages else SKIP_PRIORITY
            self.priority.addItem(text, priority)
        # ``activated``: only the user's own pick, not the value shown for another section.
        self.priority.activated.connect(lambda *_: self._set_priority(self.priority.currentData()))
        self.priority_said = QLabel()  # beside the field: a plain label, or it stretches the field
        field = QHBoxLayout()
        field.setSpacing(SPACE["md"])
        field.addWidget(self.priority)
        field.addWidget(self.priority_said, 1)
        return field

    def _build_ozon_field(self) -> QVBoxLayout:
        """`gifts sections add`: an ozon.kz link and the button that adds it."""
        self.ozon_link = QLineEdit(placeholderText=OZON_PLACEHOLDER, clearButtonEnabled=True)
        self.ozon_link.setAccessibleName(OZON_LABEL)
        self.ozon_link.textChanged.connect(lambda *_: self._render())
        self.ozon_link.returnPressed.connect(self._add_ozon)
        self.ozon_button = QPushButton(OZON_ADD)
        self.ozon_button.clicked.connect(self._add_ozon)
        field = QHBoxLayout()
        field.setSpacing(SPACE["md"])
        field.addWidget(self.ozon_link, 1)
        field.addWidget(self.ozon_button)
        self.import_button = QPushButton(IMPORT_TEXT)  # `gifts import`
        self.import_button.clicked.connect(self._import)
        field.addWidget(self.import_button)
        column = QVBoxLayout()  # the label over its field, as the priority's
        column.setSpacing(SPACE["xs"])
        column.addWidget(caption(OZON_LABEL))
        column.addLayout(field)
        return column

    def reload(self) -> None:
        """Read the stored tree again (on show and after a job)."""
        job = self._runner.submit(cli.stored_sections())
        job.finished.connect(self.show_sections)
        # Only the trouble line: the line of the job that just ended stays.
        job.failed.connect(lambda text: self.trouble.say(text, "failed"))
        self._runner.submit(cli.stored_taste()).finished.connect(self._show_taste)

    def _show_taste(self, text: str) -> None:
        if not self.taste.document().isModified():  # what the user is typing stays
            self.taste.setPlainText(text)

    def show_sections(self, sections: Sections) -> None:
        self._sections = {s.code: s for s in sections}
        self.tree.show_sections(sections)
        for widget in self._tree_widgets:
            widget.setVisible(bool(sections))
        self.empty.setVisible(not sections)
        self._render_plan()
        self._render()
        self.sections.emit(sections)

    def _picked(self) -> CatalogSection | None:
        return self._sections.get(self.tree.code() or "")

    def _render_plan(self) -> None:
        """How much the walk would ask, as `gifts sections` says under the tree."""
        rows = list(self._sections.values())
        lowest = self.from_priority.currentData()
        self.plan.setText(cli.plan_line(rows, walk.DESCENT_THRESHOLD, lowest) if rows else "")
        self.plan.setVisible(bool(rows))

    def _render(self) -> None:
        idle, picked = self._job is None, self._picked()
        self.from_priority.setEnabled(idle)
        self.collect_button.setEnabled(idle)
        self.one_button.setEnabled(idle and picked is not None)
        self.read_button.setEnabled(idle)
        self.read_button.setText(REREAD_TEXT if self._sections else READ_TEXT)
        self.rate_button.setEnabled(idle and bool(self._sections))
        self.taste_button.setEnabled(idle)
        self.ozon_button.setEnabled(idle and bool(self.ozon_link.text().strip()))
        self.import_button.setEnabled(idle)
        for widget in (self.progress, self.progress_count, self.cancel_button):
            widget.setVisible(not idle)
        self.priority.setEnabled(picked is not None)
        own = picked.user_priority if picked else None
        self.priority.setCurrentIndex(0 if own is None else own + 1)  # after «автоматический»

    def _settled(self, *_: object) -> None:
        super()._settled()
        self.reload()  # the walked sections' dates, Jev's priorities, a tree read anew

    def _start(self, task: _Task) -> None:
        self.progress.setRange(0, 0)  # busy until a walk says how many sections it asks
        self.progress_count.setText("")
        super()._start(task)

    def _collect(self, only: CatalogSection | None) -> None:
        """Walk ``only``, or the plan from the chosen priority up."""
        order = _WalkOrder(
            only=only,
            min_priority=self.from_priority.currentData(),
            on_plan=self._planned.emit,
            on_section=self._walked.emit,
        )
        done = lambda result: self._collected(only, result)  # noqa: E731
        self._start(_Task(_collect(order), COLLECTING, done, WALK_STOPPED))

    def _on_planned(self, total: int) -> None:
        self.progress.setRange(0, max(total, 1))  # nothing to ask: a full bar, not a busy one
        self._count(0 if total else 1)

    def _on_walked(self, walked: walk.SectionWalk) -> None:
        if self._job is None:
            return  # a section that ended as the walk was stopped
        self._count(self.progress.value() + 1)
        self._say(cli.SECTION_DONE.format(**walked.model_dump()), "running")

    def _count(self, done: int) -> None:
        self.progress.setValue(done)
        self.progress_count.setText(DONE_OF.format(done=done, total=self.progress.maximum()))

    def _collected(self, only: CatalogSection | None, result: walk.WalkResult) -> None:
        if result.error and result.stopped_at is None:  # the tree itself was not read
            self._fail(cli.KASPI_DOWN.format(error=result.error))
            return
        trouble = []
        if result.unrated:
            trouble.append(how(cli.UNRATED).format(cards=result.unrated))
        if only and result.idle:
            trouble.append(how(cli.LEFT_OUT).format(title=only.title))
        if result.stopped_at:
            trouble.append(cli.STOPPED.format(error=result.error, title=result.stopped_at))
        self._say(cli.total_line(result, _HOW[cli.TOTAL]))
        self.trouble.say("\n".join(trouble), "failed" if result.stopped_at else "warning")

    def _read(self) -> None:
        work = _read_tree(refresh=bool(self._sections))
        self._start(_Task(work, READING, self._tree_read))

    def _tree_read(self, answer: Sections | str) -> None:
        if isinstance(answer, str):
            self._fail(cli.KASPI_DOWN.format(error=answer))
        else:
            self._say(TREE_READ.format(sections=len(answer)))

    def _add_ozon(self) -> None:
        if self._job is None and (link := self.ozon_link.text().strip()):
            self._start(_Task(cli.add_ozon(link), ADDING, self._ozon_added))

    def _ozon_added(self, added: CatalogSection | str) -> None:
        if isinstance(added, str):
            self._fail(added)
            return
        self.ozon_link.clear()
        line = how(cli.OZON_ADDED).format(title=added.title, priority=added.auto_priority)
        self._say(line)

    def _import(self) -> None:
        if self._job is not None or not (path := pick_links_file(self)):
            return
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        self._start(_Task(ozon_walk.import_products(text), IMPORTING, self._imported))

    def _imported(self, result: ozon_walk.ImportResult) -> None:
        lines = cli.import_lines(result, _HOW[cli.IMPORTED])
        self._say("\n".join(line for line, style in lines if not style))
        trouble = [(line, style) for line, style in lines if style]
        if trouble:
            state = "failed" if any(style == "red" for _, style in trouble) else "warning"
            self.trouble.say("\n".join(line for line, _ in trouble), state)

    def _rate(self) -> None:
        self._start(_Task(cli.rate_again(), RATING, self._rated))

    def _save_taste(self) -> None:
        self.taste.document().setModified(False)
        self._start(_Task(cli.save_taste(self.taste.toPlainText()), RATING, self._taste_rated))

    def _taste_rated(self, answers: cli.JevAnswers) -> None:
        if answers[2]:
            self._rated(answers)
        else:  # no tree yet: nothing to score
            self._say(cli.TASTE_SAVED)

    def _rated(self, answers: cli.JevAnswers) -> None:
        sections, cards, _rows = answers
        if sections.answered + cards.answered:
            self._say("\n".join(cli.rated_lines(*answers)))
        else:
            self._fail(how(cli.JEV_DOWN))

    def _set_priority(self, priority: int | None) -> None:
        """Give the picked section the user's priority (``None``: the automatic one again)."""
        if (section := self._picked()) is None:
            return
        # In turn: two keys pressed one after the other reach the store in that order.
        job = self._runner.submit(in_turn(self._priority_turn, _prioritised(section.id, priority)))
        job.finished.connect(self.show_sections)
        said = cli.priority_line(section.title, priority)
        job.finished.connect(lambda _: self.priority_said.setText(said))
        job.failed.connect(self.priority_said.setText)
        job.failed.connect(lambda _: self._render())  # the field goes back to the stored value
