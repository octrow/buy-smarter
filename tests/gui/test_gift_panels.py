"""«Подарки», under the showcase: the shortlist, the catalog walk and the tree of sections, as
``buysmarter gifts refresh``, ``export``, ``collect``, ``rate`` and ``sections``."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTreeWidgetItem

from buysmarter.cli import gifts as gifts_cli
from buysmarter.db.base import async_session
from buysmarter.db.models import CatalogSection
from buysmarter.gui.screens import gift_panels
from buysmarter.gui.screens.gift_panels import ShortlistPanel, WalkPanel, how
from buysmarter.i18n import kzt
from buysmarter.llm import gift_appeal
from buysmarter.services import catalog_walk as walk
from buysmarter.services import showcase
from tests.fakes import CAMPING, FakeKaspiCatalog, jev_scores
from tests.gui.conftest import WAIT_MS

CAMPING_TITLE = "Туризм и отдых на природе"
PRIORITY, COLLECTED = (gifts_cli.HEADERS.index(head) for head in ("Приоритет", "Собран"))


@pytest.fixture
def kaspi(monkeypatch) -> FakeKaspiCatalog:
    fake = FakeKaspiCatalog(full_pages=1)

    @asynccontextmanager
    async def client():
        yield fake

    monkeypatch.setattr(walk, "kaspi_client", client)
    return fake


@pytest.fixture
def tree(kaspi) -> list[CatalogSection]:
    """The tree of catalog sections in the store."""
    return asyncio.run(walk.load_sections(kaspi))


@pytest.fixture
def cards(kaspi, tree) -> list[showcase.ShowcaseCard]:
    """Fifteen cards of «Туризм и отдых на природе» in the store, in the showcase order."""

    async def collect() -> list[showcase.ShowcaseCard]:
        (camping,) = [s for s in tree if s.code == CAMPING]
        await walk.collect(kaspi, section=camping)
        return (await showcase.list_cards())[0]

    return asyncio.run(collect())


def _idle(qtbot, runner) -> None:
    qtbot.waitUntil(lambda: not runner.busy(), timeout=WAIT_MS)


def _walk_panel(qtbot, runner) -> WalkPanel:
    panel = WalkPanel(runner)
    qtbot.addWidget(panel)
    panel.resize(900, 700)
    panel.show()
    panel.reload()
    _idle(qtbot, runner)
    return panel


def _row(panel: WalkPanel, title: str) -> QTreeWidgetItem:
    (item,) = panel.tree.findItems(title, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
    return item


def _click(qtbot, panel, button) -> None:
    """Press ``button`` and wait for its job to end."""
    with qtbot.waitSignal(panel.changed, timeout=WAIT_MS):
        button.click()


def _user_priority(code: str) -> int | None:
    async def read() -> int | None:
        async with async_session() as session:
            sections = await gifts_cli.repo.list_sections(session, walk.SOURCE)
        return next(s.user_priority for s in sections if s.code == code)

    return asyncio.run(read())


def test_without_a_stored_tree_the_panel_reads_it_from_kaspi(qtbot, runner, kaspi):
    panel = _walk_panel(qtbot, runner)
    assert panel.empty.isVisibleTo(panel) and not panel.tree.isVisibleTo(panel)
    assert panel.empty.text() == how(gifts_cli.NO_TREE)
    assert panel.read_button.text() == gift_panels.READ_TEXT and not panel.rate_button.isEnabled()

    _click(qtbot, panel, panel.read_button)
    _idle(qtbot, runner)

    tops = [panel.tree.topLevelItem(i).text(0) for i in range(panel.tree.topLevelItemCount())]
    assert tops == ["Автотовары", "Спорт, туризм"] and panel.tree.isVisibleTo(panel)
    assert panel.status.text().startswith("Дерево разделов прочитано: разделов ")
    assert panel.plan.text().startswith("Разделов для обхода: ")
    assert panel.read_button.text() == gift_panels.REREAD_TEXT and panel.rate_button.isEnabled()

    kaspi.trees[""] = {"data": {}}
    _click(qtbot, panel, panel.read_button)

    assert panel.trouble.text() == gifts_cli.KASPI_DOWN.format(error="непонятный ответ")
    assert panel.trouble.property("state") == "failed"


def test_a_key_or_the_field_gives_the_picked_section_its_priority(qtbot, runner, tree):
    panel = _walk_panel(qtbot, runner)
    assert not panel.priority.isEnabled() and not panel.one_button.isEnabled()
    camping = _row(panel, CAMPING_TITLE)
    panel.tree.setCurrentItem(camping)
    assert panel.priority.isEnabled() and panel.priority.currentData() is None

    qtbot.keyClick(panel.tree, Qt.Key.Key_3)

    qtbot.waitUntil(lambda: camping.text(PRIORITY) == "3 ваш", timeout=WAIT_MS)
    assert panel.priority_said.text() == f"{CAMPING_TITLE}: приоритет 3."
    assert panel.priority.currentData() == 3 and _user_priority(CAMPING) == 3

    panel.priority.setCurrentIndex(0)  # «автоматический»
    panel.priority.activated.emit(0)

    qtbot.waitUntil(lambda: camping.text(PRIORITY) == "2", timeout=WAIT_MS)
    assert panel.priority_said.text() == f"{CAMPING_TITLE}: приоритет снова автоматический."
    assert _user_priority(CAMPING) is None


def _section(code: str, parent: str | None) -> CatalogSection:
    return CatalogSection(
        source=walk.SOURCE,
        code=code,
        parent_code=parent,
        title=code,
        path=[parent, code] if parent else [code],
        level=2 if parent else 1,
        count=1,
        auto_priority=2,
    )


def test_a_section_kaspi_moved_goes_under_its_new_parent(qtbot):
    rows = gift_panels._Tree()
    qtbot.addWidget(rows)
    tops = lambda: [rows.topLevelItem(i).text(0) for i in range(rows.topLevelItemCount())]  # noqa: E731

    # The stored order keeps a moved section before its new parent.
    rows.show_sections([_section("c", "a"), _section("a", None), _section("b", None)])
    assert tops() == ["a", "b"] and rows.topLevelItem(0).child(0).text(0) == "c"

    rows.show_sections([_section("c", "b"), _section("a", None), _section("b", None)])

    assert tops() == ["a", "b"] and rows.topLevelItem(0).childCount() == 0
    assert rows.topLevelItem(1).child(0).text(0) == "c"
    assert rows.topLevelItem(1).child(0).toolTip(0).endswith("c")


def test_the_tree_is_as_tall_as_its_open_rows(qtbot, runner, tree):
    panel = _walk_panel(qtbot, runner)
    shut = panel.tree.sizeHint().height()

    panel.tree.topLevelItem(0).setExpanded(True)

    under = panel.tree.topLevelItem(0).childCount()
    row = (panel.tree.sizeHint().height() - shut) / under
    assert under > 0 and row == panel.tree.visualItemRect(panel.tree.topLevelItem(0)).height()


def test_collect_walks_the_picked_section_and_says_what_it_stored(qtbot, runner, tree):
    panel = _walk_panel(qtbot, runner)
    camping = _row(panel, CAMPING_TITLE)
    panel.tree.setCurrentItem(camping)

    _click(qtbot, panel, panel.one_button)

    total = "Собрано разделов: 1, карточек: 15, запросов: 2; свежих пропущено: 0."
    # The showcase is above the panel, out of sight: the line says where the cards went.
    assert panel.status.text() == total + " Карточки — на витрине вверху экрана."
    assert panel.trouble.text() == how(gifts_cli.UNRATED).format(cards=15)
    assert panel.progress_count.text() == "1 из 1" and not panel.progress.isVisibleTo(panel)
    _idle(qtbot, runner)
    assert camping.text(COLLECTED) != gifts_cli.NO_VALUE  # the tree was read again

    _click(qtbot, panel, panel.one_button)

    assert panel.status.text().endswith("свежих пропущено: 1.")  # nothing new: no pointer


def test_collect_walks_the_plan_from_the_chosen_priority_up(qtbot, runner, tree):
    panel = _walk_panel(qtbot, runner)
    assert not panel.plan.text().startswith("Разделов для обхода: 0 ")
    panel.from_priority.setCurrentIndex(2)  # «Только приоритет 3»: Jev is away, every section at 2
    assert panel.plan.text().startswith("Разделов для обхода: 0 ")

    _click(qtbot, panel, panel.collect_button)
    assert panel.status.text().startswith("Собрано разделов: 0,")

    panel.tree.setCurrentItem(_row(panel, CAMPING_TITLE))
    qtbot.keyClick(panel.tree, Qt.Key.Key_3)
    qtbot.waitUntil(
        lambda: panel.plan.text().startswith("Разделов для обхода: 1 "), timeout=WAIT_MS
    )
    _click(qtbot, panel, panel.collect_button)

    assert panel.status.text().startswith("Собрано разделов: 1, карточек: 15,")
    assert panel.progress_count.text() == "1 из 1"


def test_a_section_at_priority_0_and_a_refusal_of_kaspi_are_said(qtbot, runner, kaspi, tree):
    panel = _walk_panel(qtbot, runner)
    panel.tree.setCurrentItem(_row(panel, "Автозапчасти"))

    _click(qtbot, panel, panel.one_button)

    assert panel.trouble.text() == how(gifts_cli.LEFT_OUT).format(title="Автозапчасти")
    assert panel.trouble.property("state") == "warning"

    kaspi.fail_on = CAMPING
    panel.tree.setCurrentItem(_row(panel, CAMPING_TITLE))
    _click(qtbot, panel, panel.one_button)

    assert f"(HTTP 429): обход остановлен на разделе «{CAMPING_TITLE}»" in panel.trouble.text()
    assert panel.trouble.property("state") == "failed"


def test_cancel_stops_a_walk_and_frees_the_buttons(qtbot, runner, kaspi, tree):
    async def stuck(url: str, **_: object) -> None:
        await asyncio.sleep(WAIT_MS)

    kaspi.get_json = stuck
    panel = _walk_panel(qtbot, runner)
    panel.tree.setCurrentItem(_row(panel, CAMPING_TITLE))
    panel.one_button.click()
    qtbot.waitUntil(lambda: panel.progress_count.text() == "0 из 1", timeout=WAIT_MS)
    assert panel.cancel_button.isVisibleTo(panel) and not panel.collect_button.isEnabled()

    _click(qtbot, panel, panel.cancel_button)

    assert panel.status.text() == gift_panels.WALK_STOPPED
    assert panel.collect_button.isEnabled() and not panel.cancel_button.isVisibleTo(panel)


def test_rate_asks_jev_again_and_says_when_it_is_away(qtbot, runner, cards, monkeypatch):
    panel = _walk_panel(qtbot, runner)

    _click(qtbot, panel, panel.rate_button)
    assert panel.trouble.text() == how(gifts_cli.JEV_DOWN)

    monkeypatch.setattr(
        gift_appeal, "system_one", jev_scores(lambda item: 3.0 if isinstance(item, dict) else 0.9)
    )
    _click(qtbot, panel, panel.rate_button)
    _idle(qtbot, runner)

    assert "карточек: 15 из 15" in panel.status.text() and panel.trouble.text() == ""
    assert _row(panel, CAMPING_TITLE).text(PRIORITY) == "3"


def test_saving_the_taste_scores_every_card_again_and_the_field_shows_it_later(
    qtbot, runner, cards, monkeypatch
):
    monkeypatch.setattr(gift_appeal, "system_one", jev_scores(lambda item: 0.4))
    panel = _walk_panel(qtbot, runner)
    panel.taste.setPlainText("Не дарю: цветы")

    _click(qtbot, panel, panel.taste_button)

    assert "карточек: 15 из 15" in panel.status.text()  # the rated cards too
    assert asyncio.run(gifts_cli.stored_taste()) == "Не дарю: цветы"
    assert _walk_panel(qtbot, runner).taste.toPlainText() == "Не дарю: цветы"


def _shortlist_panel(qtbot, runner, folder: str = "") -> ShortlistPanel:
    panel = ShortlistPanel(runner, pick=lambda _parent: folder)
    qtbot.addWidget(panel)
    panel.show()
    return panel


def test_refresh_checks_the_shortlist_and_lists_what_changed(qtbot, runner, kaspi, cards):
    panel = _shortlist_panel(qtbot, runner)

    _click(qtbot, panel, panel.refresh_button)
    assert panel.trouble.text() == how(gifts_cli.EMPTY_SHORTLIST) and panel.status.text() == ""

    first = cards[0]
    asyncio.run(showcase.mark_cards([first.id, cards[1].id], 2))
    kaspi.offer_prices[first.product_code] = 1_200
    _click(qtbot, panel, panel.refresh_button)

    checked, changed = panel.status.text().splitlines()
    assert checked == "Проверено карточек: 2, изменений: 1."
    assert changed == f"«{first.title}»: {kzt(1_600)} → {kzt(1_200)}"
    assert panel.trouble.text() == ""

    kaspi.fail_on = "offers"
    _click(qtbot, panel, panel.refresh_button)

    assert "Площадка не ответила (HTTP 429): проверено 0 из 2" in panel.trouble.text()
    assert panel.trouble.property("state") == "failed"


def test_export_checks_the_prices_then_writes_the_two_files(qtbot, runner, kaspi, cards, tmp_path):
    panel = _shortlist_panel(qtbot, runner, str(tmp_path))

    _click(qtbot, panel, panel.export_button)
    assert panel.trouble.text() == how(gifts_cli.EMPTY_SHORTLIST) and not list(tmp_path.iterdir())

    asyncio.run(showcase.mark_cards([cards[0].id], 3))
    _click(qtbot, panel, panel.export_button)

    (table,) = tmp_path.glob("*.csv")
    (page,) = tmp_path.glob("*.md")
    lines = panel.status.text().splitlines()
    assert lines[0] == "Проверено карточек: 1, изменений: 0."
    assert lines[1:] == ["Шорт-лист: карточек 1.", str(table), str(page)]
    assert cards[0].title in table.read_text(encoding="utf-8")

    asked = len(kaspi.offer_calls)
    panel.check.setChecked(False)
    _click(qtbot, panel, panel.export_button)

    assert len(kaspi.offer_calls) == asked  # written as stored, Kaspi was not asked
    assert panel.status.text().splitlines()[0] == "Шорт-лист: карточек 1."


def test_no_folder_picked_exports_nothing(qtbot, runner, kaspi, cards):
    panel = _shortlist_panel(qtbot, runner)

    panel.export_button.click()

    assert not runner.busy() and panel.export_button.isEnabled()


def test_an_ozon_link_in_the_field_becomes_a_section_of_the_tree(qtbot, runner, monkeypatch):
    from buysmarter.services import ozon_walk
    from tests.fakes import OZON_LINK, FakeOzonBrowser

    monkeypatch.setattr(ozon_walk, "open_browser", FakeOzonBrowser)
    panel = _walk_panel(qtbot, runner)
    assert not panel.ozon_button.isEnabled()  # no link yet

    panel.ozon_link.setText("https://ozon.kz/product/x-1/")
    _click(qtbot, panel, panel.ozon_button)
    assert "не на товар" in panel.trouble.text() and panel.ozon_link.text()

    panel.ozon_link.setText(OZON_LINK)
    _click(qtbot, panel, panel.ozon_button)
    _idle(qtbot, runner)

    title = "Ozon: Электроника, 3–5 000 ₸"
    assert panel.status.text() == how(gifts_cli.OZON_ADDED).format(title=title, priority=2)
    assert panel.ozon_link.text() == "" and _row(panel, title).text(PRIORITY) == "2"


def test_a_file_of_ozon_product_links_becomes_picked_cards(qtbot, runner, monkeypatch, tmp_path):
    from buysmarter.gui.screens import gift_panels
    from buysmarter.services import ozon_walk
    from tests.fakes import FakeOzonProduct

    browser = FakeOzonProduct()
    browser.prices["222"] = None
    monkeypatch.setattr(ozon_walk, "open_browser", lambda: browser)
    monkeypatch.setattr(ozon_walk, "PAUSE_S", (0.0, 0.0))
    links = tmp_path / "links.txt"
    links.write_text("https://ozon.kz/product/a-111/ https://ozon.kz/product/b-222/")
    monkeypatch.setattr(gift_panels, "pick_links_file", lambda _parent: str(links))
    panel = _walk_panel(qtbot, runner)

    _click(qtbot, panel, panel.import_button)
    _idle(qtbot, runner)

    assert "с баллом 3: 1." in panel.status.text() and "на витрине" in panel.status.text()
    assert panel.trouble.text() == gifts_cli.NOT_ON_SALE.format(skus="222")
    assert _row(panel, ozon_walk.PICKED_TITLE).text(PRIORITY) == "0"
