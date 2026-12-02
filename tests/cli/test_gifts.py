"""``buysmarter gifts sections`` and ``gifts collect``; Kaspi replays saved responses."""

from contextlib import asynccontextmanager

import pytest
from tests.fakes import CAMPING, FakeKaspiCatalog, jev_scores
from typer.testing import CliRunner

from buysmarter.cli import main
from buysmarter.llm import gift_appeal
from buysmarter.services import catalog_walk as walk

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
    result = runner.invoke(main.app, ["gifts", *args])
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
    assert "свежих пропущено: 1" in _run("collect", CAMPING)


def test_collect_says_where_kaspi_stopped_it(kaspi) -> None:
    _run("sections")
    kaspi.fail_on = CAMPING

    out = _run("collect", CAMPING, code=1)

    assert "Kaspi не ответил (HTTP 429): обход остановлен на разделе «Туризм и отдых" in out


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


def test_rate_without_a_stored_tree_says_to_read_it_first(kaspi) -> None:
    assert "Сначала: buysmarter gifts sections" in _run("rate", code=1)
