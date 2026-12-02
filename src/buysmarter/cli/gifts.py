"""``buysmarter gifts``: the gift showcase — catalog sections, their priorities, the catalog walk.

The texts and the rows are here for the app's «Подарки» screen to take, so both entry points say
the same about the same store. The work is ``services/catalog_walk``.
"""

import asyncio
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from buysmarter.cli.console import console
from buysmarter.db import repo
from buysmarter.db.base import async_session
from buysmarter.db.models import CatalogSection
from buysmarter.services import catalog_walk as walk

HEADERS = ("Раздел", "Товаров", "Приоритет", "Страниц", "Собран")
PLAN = "Разделов для обхода: {sections} (порог спуска {threshold}), запросов до {requests}."
LEGEND = (
    "Страницы стоят у разделов, которые обходятся. «ваш» — приоритет задан вами, "
    "«сверху» — задан разделу выше."
)
NOT_FOUND = "Раздел «{term}» не найден. Дерево: buysmarter gifts sections."
AMBIGUOUS = "Под «{term}» подходят несколько разделов, уточните:"
BAD_PRIORITY = "Приоритет — число от 0 до 3 или auto."
PRIORITY_SET = "{title}: приоритет {priority}."
PRIORITY_AUTO = "{title}: приоритет снова автоматический."
SECTION_DONE = "{title}: карточек {cards}, запросов {requests}"
TOTAL = (
    "Собрано разделов: {sections}, карточек: {cards}, запросов: {requests}; "
    "свежих пропущено: {fresh}."
)
STOPPED = (
    "Kaspi не ответил ({error}): обход остановлен на разделе «{title}». "
    "Собранное сохранено, повторный запуск продолжит с этого раздела."
)
KASPI_DOWN = "Kaspi не ответил ({error}). Дерево разделов не прочитано, попробуйте позже."
LEFT_OUT = (
    "«{title}»: приоритет 0, раздел не обходится. "
    'Включить: buysmarter gifts sections set "{title}" 2.'
)
UNRATED = (
    "Без подарочности: {cards} (Jev не ответил), эти карточки идут в порядке популярности. "
    "Дооценить: buysmarter gifts rate."
)
RATED = "Jev оценил разделов: {sections} из {asked_sections}, карточек: {cards} из {asked_cards}."
BY_PRIORITY = "Разделов с автоматическим приоритетом: {counts}."
JEV_DOWN = (
    "Jev не ответил: приоритеты разделов и подарочность карточек остались прежними. "
    "Проверка: buysmarter doctor."
)
NO_TREE = "Дерево разделов ещё не прочитано. Сначала: buysmarter gifts sections."
AUTO = "auto"

gifts_app = typer.Typer(
    help="Gift showcase: walk Kaspi's catalog sections under a price cap.", no_args_is_help=True
)
sections_app = typer.Typer(
    help="The tree of catalog sections with their priorities.", invoke_without_command=True
)
gifts_app.add_typer(sections_app, name="sections")

_Threshold = Annotated[
    int,
    typer.Option(
        "--threshold", min=1, help="A section with more goods gives way to its subsections."
    ),
]


def _thousands(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def priority_cell(section: CatalogSection, by_code: dict[str, CatalogSection]) -> str:
    """The priority a walk uses and whose it is: "3 ваш", "0 сверху", or the automatic "2"."""
    priority = walk.effective_priority(section, by_code)
    if section.user_priority is not None:
        return f"{priority} ваш"
    return str(priority) if priority == section.auto_priority else f"{priority} сверху"


def section_rows(sections: list[CatalogSection], threshold: int) -> list[list[str]]:
    """The tree, parents before their subsections; pages only where the walk asks."""
    by_code = {s.code: s for s in sections}
    planned = {s.code for s in walk.walk_plan(sections, threshold)}
    children: dict[str | None, list[CatalogSection]] = {}
    for section in sections:
        children.setdefault(section.parent_code, []).append(section)
    rows: list[list[str]] = []

    def visit(section: CatalogSection) -> None:
        priority = walk.effective_priority(section, by_code)
        pages = str(walk.PAGES_BY_PRIORITY[priority]) if section.code in planned else "—"
        collected = section.collected_at.strftime("%Y-%m-%d") if section.collected_at else "—"
        rows.append(
            [
                "  " * (section.level - 1) + section.title,
                _thousands(section.count),
                priority_cell(section, by_code),
                pages,
                collected,
            ]
        )
        for child in children.get(section.code, []):
            visit(child)

    for top in children.get(None, []):
        visit(top)
    return rows


def plan_line(sections: list[CatalogSection], threshold: int) -> str:
    by_code = {s.code: s for s in sections}
    plan = walk.walk_plan(sections, threshold)
    requests = sum(walk.PAGES_BY_PRIORITY[walk.effective_priority(s, by_code)] for s in plan)
    return PLAN.format(
        sections=len(plan), threshold=_thousands(threshold), requests=_thousands(requests)
    )


async def _load(refresh: bool = False) -> list[CatalogSection]:
    async with walk.kaspi_client() as client:
        return await walk.load_sections(client, refresh=refresh)


def _sections(refresh: bool = False) -> list[CatalogSection]:
    try:
        return asyncio.run(_load(refresh))
    except walk.WALK_ERRORS as exc:
        console.print(f"[red]{escape(KASPI_DOWN.format(error=walk.failure(exc)))}[/red]")
        raise typer.Exit(1) from exc


def _pick(sections: list[CatalogSection], term: str) -> CatalogSection:
    """The one section ``term`` names; exits with the candidates when it names none or several."""
    found = walk.find_sections(sections, term)
    if len(found) == 1:
        return found[0]
    if not found:
        console.print(f"[yellow]{escape(NOT_FOUND.format(term=term))}[/yellow]")
        raise typer.Exit(1)
    console.print(f"[yellow]{escape(AMBIGUOUS.format(term=term))}[/yellow]")
    for section in found:
        path = walk.PATH_SEPARATOR.join(section.path)
        console.print(escape(f"{path}  ({section.code})"), soft_wrap=True)
    raise typer.Exit(1)


@sections_app.callback()
def sections(
    ctx: typer.Context,
    refresh: Annotated[
        bool, typer.Option("--refresh", help="Read the tree from Kaspi again (about 20 requests).")
    ] = False,
    threshold: _Threshold = walk.DESCENT_THRESHOLD,
) -> None:
    """Show the tree: goods under the price cap, priority, pages a walk asks, last walk."""
    if ctx.invoked_subcommand:
        return
    rows = _sections(refresh)
    table = Table(*HEADERS, header_style="bold")
    for row in section_rows(rows, threshold):
        table.add_row(*map(escape, row))
    console.print(table)
    console.print(escape(plan_line(rows, threshold)), soft_wrap=True)
    console.print(f"[dim]{escape(LEGEND)}[/dim]", soft_wrap=True)


@sections_app.command("set")
def set_priority(
    section: Annotated[str, typer.Argument(help="Title, a part of the path, or the code.")],
    priority: Annotated[str, typer.Argument(help="0-3 (0 leaves it out), or `auto`.")],
) -> None:
    """Give a section your own priority; it also covers the sections under it."""
    if priority != AUTO and priority not in {str(p) for p in walk.PAGES_BY_PRIORITY}:
        console.print(f"[yellow]{escape(BAD_PRIORITY)}[/yellow]")
        raise typer.Exit(1)
    picked = _pick(_sections(), section)
    value = None if priority == AUTO else int(priority)

    async def save() -> None:
        async with async_session() as session:
            await repo.set_section_priority(session, picked.id, value)

    asyncio.run(save())
    text = PRIORITY_AUTO if value is None else PRIORITY_SET
    console.print(escape(text.format(title=picked.title, priority=value)), soft_wrap=True)


@gifts_app.command()
def collect(
    section: Annotated[
        str, typer.Argument(help="Walk only this section: title, a part of the path, or the code.")
    ] = "",
    cap: Annotated[
        int,
        typer.Option(
            "--cap", min=1, max=walk.PRICE_CAP, help="Price cap in KZT: dearer cards are not kept."
        ),
    ] = walk.PRICE_CAP,
    threshold: _Threshold = walk.DESCENT_THRESHOLD,
    priority: Annotated[
        int,
        typer.Option(
            "--priority",
            min=1,
            max=3,
            help="Only sections of this priority and up; not for a named section.",
        ),
    ] = 1,
) -> None:
    """Walk the catalog sections, the highest priority first, and store their popular cards."""

    def done(walked: walk.SectionWalk) -> None:
        console.print(escape(SECTION_DONE.format(**walked.model_dump())), soft_wrap=True)

    async def run() -> tuple[CatalogSection | None, walk.WalkResult]:
        async with walk.kaspi_client() as client:
            only = _pick(await walk.load_sections(client, cap=cap), section) if section else None
            return only, await walk.collect(
                client,
                section=only,
                cap=cap,
                threshold=threshold,
                min_priority=1 if only else priority,
                on_section=done,
            )

    try:
        only, result = asyncio.run(run())
    except walk.WALK_ERRORS as exc:
        console.print(f"[red]{escape(KASPI_DOWN.format(error=walk.failure(exc)))}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        escape(
            TOTAL.format(
                sections=len(result.walked),
                cards=sum(w.cards for w in result.walked),
                requests=sum(w.requests for w in result.walked),
                fresh=result.fresh,
            )
        ),
        soft_wrap=True,
    )
    unrated = sum(w.unrated for w in result.walked)
    if unrated:
        console.print(f"[yellow]{escape(UNRATED.format(cards=unrated))}[/yellow]", soft_wrap=True)
    if only and not (result.walked or result.fresh or result.stopped_at):
        console.print(
            f"[yellow]{escape(LEFT_OUT.format(title=only.title))}[/yellow]", soft_wrap=True
        )
    if result.stopped_at:
        text = STOPPED.format(error=result.error, title=result.stopped_at)
        console.print(f"[red]{escape(text)}[/red]", soft_wrap=True)
        raise typer.Exit(1)


@gifts_app.command()
def rate() -> None:
    """Ask Jev again: the automatic priority of every section, gift appeal of the unrated cards."""

    async def run() -> tuple[walk.JevRun, walk.JevRun, list[CatalogSection]]:
        sections = await walk.rate_sections()
        # Jev answered for no section: it is away, the cards would only wait for its timeout.
        away = sections.asked and not sections.answered
        cards = walk.JevRun() if away else await walk.rate_cards()
        async with async_session() as session:
            return sections, cards, await repo.list_sections(session, walk.SOURCE)

    sections, cards, rows = asyncio.run(run())
    if not rows:
        console.print(f"[yellow]{escape(NO_TREE)}[/yellow]", soft_wrap=True)
        raise typer.Exit(1)
    if not sections.answered + cards.answered:
        console.print(f"[red]{escape(JEV_DOWN)}[/red]", soft_wrap=True)
        raise typer.Exit(1)
    text = RATED.format(
        sections=sections.answered,
        asked_sections=sections.asked,
        cards=cards.answered,
        asked_cards=cards.asked,
    )
    console.print(escape(text), soft_wrap=True)
    counts = ", ".join(
        f"приоритет {p} — {sum(s.auto_priority == p for s in rows)}"
        for p in sorted(walk.PAGES_BY_PRIORITY, reverse=True)
    )
    console.print(escape(BY_PRIORITY.format(counts=counts)), soft_wrap=True)
