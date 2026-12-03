"""``buysmarter gifts`` commands; Kaspi replays saved responses."""

from contextlib import asynccontextmanager
from urllib.parse import quote

import pytest
import typer
from tests.fakes import CAMPING, CAR_GOODS, SPORTS, FakeKaspiCatalog, jev_scores
from typer.testing import CliRunner

from buysmarter.cli import main
from buysmarter.llm import gift_appeal
from buysmarter.services import catalog_walk as walk
from buysmarter.services import showcase

runner = CliRunner()


@pytest.fixture
def kaspi(monkeypatch) -> FakeKaspiCatalog:
    fake = FakeKaspiCatalog(full_pages=1)

    @asynccontextmanager
    async def client():
        yield fake

    monkeypatch.setattr(walk, "kaspi_client", client)
    return fake


def _run(*args: str, code: int = 0) -> str:
    # Wide enough for the showcase table to keep a card's title on one line.
    result = runner.invoke(main.app, ["gifts", *args], env={"COLUMNS": "200"})
    assert result.exit_code == code, result.output
    return " ".join(result.output.split())


def test_sections_shows_the_tree_and_how_much_the_walk_asks(kaspi) -> None:
    out = _run("sections")

    assert "Спорт, туризм" in out and "Туризм и отдых на природе" in out and "Кемпинг" in out
    assert "Разделов для обхода: 64 (порог спуска 50 000)" in out
    assert "запросов до 320" in out


def test_sections_set_gives_a_section_the_users_priority_and_auto_takes_it_back(kaspi) -> None:
    assert "Кемпинг: приоритет 3" in _run("sections", "set", "кемпинг", "3")
    assert "3 ваш" in _run("sections")

    assert "Кемпинг: приоритет снова автоматический" in _run("sections", "set", "кемпинг", "auto")
    assert "3 ваш" not in _run("sections")


def test_sections_set_asks_to_narrow_a_name_that_fits_several_sections(kaspi) -> None:
    out = _run("sections", "set", "туризм", "3", code=1)

    assert "уточните" in out
    assert "Спорт, туризм → Туризм и отдых на природе → Кемпинг (:category:Camping)" in out
    assert "не найден" in _run("sections", "set", "нет такого", "3", code=1)
    assert "от 0 до 3" in _run("sections", "set", "кемпинг", "7", code=1)


def test_collect_walks_the_named_section_and_reports_cards_and_requests(kaspi) -> None:
    out = _run("collect", CAMPING)

    assert "Туризм и отдых на природе: карточек 15, запросов 2" in out
    assert "Собрано разделов: 1, карточек: 15, запросов: 2" in out
    assert "Смотреть: buysmarter gifts list." in out
    again = _run("collect", CAMPING)
    assert "свежих пропущено: 1" in again and "gifts list" not in again  # nothing new to see


def test_collect_says_where_kaspi_stopped_it(kaspi) -> None:
    _run("sections")
    kaspi.fail_on = CAMPING

    out = _run("collect", CAMPING, code=1)

    assert "Площадка не ответила (HTTP 429): обход остановлен на разделе «Туризм и отдых" in out


def test_collect_says_why_a_named_priority_0_section_is_not_walked(kaspi) -> None:
    out = _run("collect", "Автозапчасти")

    assert "«Автозапчасти»: приоритет 0, раздел не обходится" in out
    assert 'buysmarter gifts sections set "Автозапчасти" 2' in out


def test_sections_says_kaspi_is_down_when_the_tree_cannot_be_read(kaspi) -> None:
    kaspi.trees[""] = {"data": {}}

    assert "Kaspi не ответил (непонятный ответ)" in _run("sections", code=1)


def test_rate_asks_jev_about_sections_and_unrated_cards(kaspi, monkeypatch) -> None:
    out = _run("collect", CAMPING)
    assert "Без подарочности: 15" in out and "buysmarter gifts rate" in out
    assert "Jev не ответил" in _run("rate", code=1)

    monkeypatch.setattr(
        gift_appeal, "system_one", jev_scores(lambda item: 3.0 if isinstance(item, dict) else 0.9)
    )
    out = _run("rate")

    assert "карточек: 15 из 15" in out
    assert "приоритет 2 — 0, приоритет 1 — 0" in out  # every section Jev was asked about got 3
    assert "3 сверху" not in _run("sections") and "│ 3 " in _run("sections")


def test_taste_is_saved_shown_and_scores_every_card_again(kaspi, monkeypatch) -> None:
    assert "не задан" in _run("taste")
    assert "Вкус сохранён." in _run("taste", "Не дарю: цветы")  # no tree yet: nothing to score
    monkeypatch.setattr(gift_appeal, "system_one", jev_scores(lambda item: 0.9))
    _run("collect", CAMPING)
    tastes: list[str] = []
    asked = jev_scores(lambda item: 0.2)

    async def remembering(state, questions):
        tastes.append(state.get("taste", ""))
        return await asked(state, questions)

    monkeypatch.setattr(gift_appeal, "system_one", remembering)

    out = _run("taste", "Нравится: ночники")

    assert "карточек: 15 из 15" in out  # the rated cards too
    assert set(tastes) == {"Нравится: ночники"}
    assert "Нравится: ночники" in _run("taste")
    assert "Вкус стёрт." in _run("taste", "--clear") and "не задан" in _run("taste")


def test_rate_without_a_stored_tree_says_to_read_it_first(kaspi) -> None:
    assert "Сначала: buysmarter gifts sections" in _run("rate", code=1)


FLASHLIGHT = "ультрафиолетовый 3в1"  # the top of the popular order, 1 600 ₸, card 1
FLASHLIGHT_ID = "1162648960"


def test_list_shows_the_showcase_by_pages_and_says_how_to_go_on(kaspi) -> None:
    assert "buysmarter gifts collect" in _run("list", code=1)  # nothing is collected yet
    assert "buysmarter gifts sections" in _run("list", "--section", "туризм", code=1)  # no tree
    _run("collect", CAMPING)

    out = _run("list", "--similar", "--limit", "5")

    assert FLASHLIGHT in out and "1 600" in out and "экспресс" in out
    assert "Показано 5 из 15. Дальше: --page 2." in out
    assert "Показано 5 из 15." in _run("list", "--similar", "--limit", "5", "--page", "3")
    assert "Показано 15 из 15." in _run("list", "--similar", "--section", "спорт, туризм")
    assert "уточните" in _run("list", "--section", "туризм", code=1)
    one_of_kind = _run("list")  # without --similar: one flashlight stands for the others
    assert "похожих" in one_of_kind and "из 15." not in one_of_kind
    assert "--mark" in _run("list", "--unmarked", "--mark", "1", code=1)


def test_mark_gives_cards_a_gift_mark_and_list_filters_by_it(kaspi) -> None:
    _run("collect", CAMPING)

    assert f"Балл 3: «{FLASHLIGHT}»" in _run("mark", "1,2", "3")

    assert "Показано 2 из 2." in _run("list", "--mark", "1")
    assert "Показано 13 из 13." in _run("list", "--similar", "--unmarked")
    assert "с номерами 99 нет" in _run("mark", "1,99", "0", code=1)
    assert "через запятую" in _run("mark", "первая", "1", code=1)
    assert "Показано 2 из 2." in _run("list", "--mark", "3")  # the refused 0 touched no card


def test_refresh_checks_the_shortlist_and_lists_what_changed(kaspi) -> None:
    _run("collect", CAMPING)
    assert "В шорт-листе пусто" in _run("refresh", code=1)
    _run("mark", "1,2", "2")
    kaspi.offer_prices[FLASHLIGHT_ID] = 1_200

    out = _run("refresh")

    assert "Проверено карточек: 2, изменений: 1." in out
    assert f"«{FLASHLIGHT}»: 1 600 ₸ → 1 200 ₸" in out
    kaspi.offer_prices[FLASHLIGHT_ID] = None
    assert f"«{FLASHLIGHT}»: нет в продаже" in _run("refresh")
    assert "нет в продаже" in _run("list", "--mark", "1")
    kaspi.offer_prices[FLASHLIGHT_ID] = 1_300
    assert f"«{FLASHLIGHT}»: снова в продаже, 1 300 ₸" in _run("refresh")
    kaspi.fail_on = "offers"
    assert "Площадка не ответила (HTTP 429): проверено 0 из 2" in _run("refresh", code=1)


def test_export_checks_the_prices_then_writes_the_shortlist_as_csv_and_markdown(
    kaspi, tmp_path
) -> None:
    _run("collect", CAMPING)
    assert "В шорт-листе пусто" in _run("export", "--out", str(tmp_path), code=1)
    _run("mark", "1", "3")
    _run("mark", "2", "0")
    kaspi.offer_prices[FLASHLIGHT_ID] = 1_200

    out = _run("export", "--out", str(tmp_path))

    assert "1 600 ₸ → 1 200 ₸" in out and "Шорт-лист: карточек 1." in out
    (table,) = tmp_path.glob("*.csv")
    (page,) = tmp_path.glob("*.md")
    assert table.name in out and page.name in out
    assert f"{FLASHLIGHT},1200," in table.read_text(encoding="utf-8")
    assert FLASHLIGHT in page.read_text(encoding="utf-8")
    assert kaspi.offer_calls == [FLASHLIGHT_ID]

    _run("export", "--out", str(tmp_path), "--no-refresh")
    assert kaspi.offer_calls == [FLASHLIGHT_ID]
    kaspi.fail_on = "offers"  # Kaspi is away: the stored shortlist is written all the same
    assert "Площадка не ответила (HTTP 429)" in _run("export", "--out", str(tmp_path))


def test_list_seen_gives_0_to_the_unmarked_cards_of_the_page_and_keeps_a_given_mark(kaspi) -> None:
    _run("collect", "туризм и отдых на природе")
    first = _run("list", "--similar", "--limit", "1").split("│")[1].strip()
    _run("mark", first, "2")

    out = _run("list", "--similar", "--unmarked", "--limit", "5", "--seen")

    assert "поставлен 0 (5)" in out and "Дальше: та же команда" in out
    # the next ones
    assert "Показано 5 из 9" in _run("list", "--similar", "--unmarked", "--limit", "5")
    assert "Показано 1 из 1" in _run("list", "--mark", "1")  # the mark of 2 stayed


def test_same_opens_the_cards_title_as_a_search_on_ozon_and_wb(kaspi, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(typer, "launch", opened.append)
    _run("collect", CAMPING)

    out = _run("same", "1")

    ozon, wb = opened
    assert ozon.startswith("https://www.ozon.kz/search/?text=") and quote(FLASHLIGHT) in ozon
    assert wb.startswith("https://global.wildberries.ru/catalog/0/search.aspx?search=")
    assert quote(FLASHLIGHT) in wb and ozon in out and wb in out
    assert "с номером 99 нет" in _run("same", "99", code=1) and len(opened) == 2


def test_same_for_an_ozon_card_searches_kaspi_and_wb() -> None:
    searches = showcase.same_elsewhere("Фонарик", "ozon")

    assert list(searches) == ["Kaspi", "WB"]
    assert searches["Kaspi"] == f"https://kaspi.kz/shop/search/?text={quote('Фонарик')}"


@pytest.fixture
def ozon(monkeypatch):
    from tests.fakes import FakeOzonBrowser

    from buysmarter.services import ozon_walk

    browsers: list[FakeOzonBrowser] = []

    def open_browser() -> FakeOzonBrowser:
        browsers.append(FakeOzonBrowser(answers=2))
        return browsers[-1]

    monkeypatch.setattr(ozon_walk, "open_browser", open_browser)
    monkeypatch.setattr(ozon_walk, "PAUSE_S", (0.0, 0.0))
    return browsers


def test_an_ozon_link_is_added_shown_and_walked_after_kaspi(kaspi, ozon) -> None:
    from tests.fakes import OZON_LINK

    title = "Ozon: Электроника, 3–5 000 ₸"
    added = _run("sections", "add", OZON_LINK)
    assert f"Добавлен раздел «{title}», приоритет 2." in added
    assert f'buysmarter gifts collect "{title}"' in added
    assert title in _run("sections")
    assert "не на товар" in _run("sections", "add", "https://ozon.kz/product/x-1/", code=1)

    out = _run("collect", title)

    assert f"{title}: карточек 16, запросов 2" in out
    assert kaspi.calls == [("", 0), (CAR_GOODS, 0), (SPORTS, 0)]  # the tree only: no Kaspi walk
    assert all(browser.closed for browser in ozon)


def test_import_stores_the_linked_ozon_products_as_picked_gifts(tmp_path, monkeypatch) -> None:
    from tests.fakes import FakeOzonProduct

    from buysmarter.services import ozon_walk

    browser = FakeOzonProduct()
    browser.prices["222"] = None
    monkeypatch.setattr(ozon_walk, "open_browser", lambda: browser)
    monkeypatch.setattr(ozon_walk, "PAUSE_S", (0.0, 0.0))
    links = tmp_path / "links.txt"
    links.write_text("https://ozon.kz/product/a-111/\nhttps://ozon.kz/product/b-222/\n")

    out = _run("import", str(links))

    assert "Ссылок на товары: 2; в «Ozon: отобрано вручную» с баллом 3: 1." in out
    assert "Не в продаже, пропущены: 222." in out
    assert "gifts list --mark 3" in out and browser.closed
    links.write_text("нет ссылок")
    assert "нет ссылок на товары Ozon" in _run("import", str(links), code=1)
