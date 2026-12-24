"""``buysmarter gifts``: the gift showcase — catalog sections, their priorities, the catalog walk,
the showcase of cards, gift marks and the shortlist.

The texts and the rows are here for the app's «Подарки» screen to take, so both entry points say
the same about the same store. The work is ``services/catalog_walk``, ``services/ozon_walk`` and
``services/showcase``.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer
from market_sources.kaspi.client import KaspiClient
from rich.markup import escape
from rich.table import Table

from buysmarter.cli.console import console
from buysmarter.db import repo
from buysmarter.db.base import async_session
from buysmarter.db.models import CatalogSection
from buysmarter.i18n import kzt
from buysmarter.memory import prefs
from buysmarter.memory.prefs import GIFT_TASTE
from buysmarter.services import catalog_walk as walk
from buysmarter.services import ozon_walk, showcase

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
    "Площадка не ответила ({error}): обход остановлен на разделе «{title}». "
    "Собранное сохранено, повторный запуск продолжит с этого раздела."
)
KASPI_DOWN = "Kaspi не ответил ({error}). Дерево разделов не прочитано, попробуйте позже."
OZON_ADDED = "Добавлен раздел «{title}», приоритет {priority}."
BAD_LINK = "Раздел не добавлен: {reason}."
OZON_DOWN = "Ozon не ответил ({error}). Раздел не добавлен, попробуйте позже."
LEFT_OUT = "«{title}»: приоритет 0, раздел не обходится."
UNRATED = "Без подарочности: {cards} (Jev не ответил), эти карточки идут в порядке популярности."
RATED = "Jev оценил разделов: {sections} из {asked_sections}, карточек: {cards} из {asked_cards}."
BY_PRIORITY = "Разделов с автоматическим приоритетом: {counts}."
JEV_DOWN = "Jev не ответил: приоритеты разделов и подарочность карточек остались прежними."
NO_TREE = "Дерево разделов ещё не прочитано."
NO_TASTE = "Вкус не задан: Jev судит о подарках «для большинства»."
TASTE_CLEARED = "Вкус стёрт."
TASTE_SAVED = "Вкус сохранён."
AUTO = "auto"
CARD_HEADERS = ("№", "Карточка", "Цена", "Раздел", "Подарочность", "Балл", "Доставка", "Цена от")
NO_VALUE = "—"
PAGE_SIZE = 30  # cards on one page of `gifts list`
SHOWN = "Показано {shown} из {total}."
SIMILAR = " (ещё {count} похожих)"
NEXT_PAGE = " Дальше: --page {page}."
SAME_AGAIN = " Дальше: та же команда."
SEEN = (
    "Просмотрено: карточкам этой страницы без балла и их похожим поставлен 0 ({cards}). "
    "Поднять: buysmarter gifts mark <номера> <1-3>."
)
NO_CARDS = "Карточек под эти условия нет."
MARK_OR_UNMARKED = "Либо --mark, либо --unmarked: карточка без балла не проходит ни под один балл."
BAD_CARDS = "Номера карточек — числа через запятую, как в первой колонке buysmarter gifts list."
NO_SUCH_CARDS = (
    "Карточек с номерами {ids} нет, балл не поставлен ни одной. Номера: buysmarter gifts list."
)
MARKED = "Балл {mark}: {titles}."
NO_SUCH_CARD = "Карточки с номером {id} нет. Номера: buysmarter gifts list."
EMPTY_SHORTLIST = "В шорт-листе пусто: в него попадают карточки с баллом 1 и выше."
CHECKED = "Проверено карточек: {checked}, изменений: {changes}."
REFRESH_STOPPED = (
    "Площадка не ответила ({error}): проверено {checked} из {total}. "
    "Проверенное сохранено, повторный запуск начнёт с остальных."
)
CHANGE_GONE = "«{title}»: нет в продаже"
CHANGE_BACK = "«{title}»: снова в продаже, {price}"
CHANGE = "«{title}»: {changes}"
CHANGE_DELIVERY = "доставка {old} → {new}"
EXPORTED = "Шорт-лист: карточек {cards}."
NO_LINKS = "В тексте нет ссылок на товары Ozon (ozon.kz/product/…)."
IMPORTED = "Ссылок на товары: {links}; в «{section}» с баллом {mark}: {saved}."
NOT_ON_SALE = "Не в продаже, пропущены: {skus}."
IMPORT_STOPPED = (
    "Ozon не ответил ({error}): импорт остановлен. "
    "Сохранённое осталось, повторный запуск пройдёт все ссылки снова."
)
# What to do about a line, as the CLI names it; the «Подарки» screen names its own buttons
# after the same lines.
_HOW = {
    LEFT_OUT: ' Включить: buysmarter gifts sections set "{title}" 2.',
    UNRATED: " Дооценить: buysmarter gifts rate.",
    JEV_DOWN: " Проверка: buysmarter doctor.",
    NO_TREE: " Сначала: buysmarter gifts sections.",
    NO_CARDS: " Собрать: buysmarter gifts collect.",
    EMPTY_SHORTLIST: " Поставить балл: buysmarter gifts mark.",
    TOTAL: " Смотреть: buysmarter gifts list.",
    OZON_ADDED: ' Собрать: buysmarter gifts collect "{title}".',
    IMPORTED: " Смотреть: buysmarter gifts list --mark 3.",
}

gifts_app = typer.Typer(
    help="Gift showcase: walk Kaspi's catalog sections and your Ozon links under a price cap.",
    no_args_is_help=True,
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


def _how(line: str) -> str:
    """``line`` with what to do about it."""
    return line + _HOW[line]


def priority_cell(section: CatalogSection, by_code: dict[str, CatalogSection]) -> str:
    """The priority a walk uses and whose it is: "3 ваш", "0 сверху", or the automatic "2"."""
    priority = walk.effective_priority(section, by_code)
    if section.user_priority is not None:
        return f"{priority} ваш"
    return str(priority) if priority == section.auto_priority else f"{priority} сверху"


def section_cells(
    section: CatalogSection, by_code: dict[str, CatalogSection], planned: set[str]
) -> list[str]:
    """One section under ``HEADERS``; pages only where the walk asks (``planned``: its codes)."""
    priority = walk.effective_priority(section, by_code)
    return [
        section.title,
        _thousands(section.count) if section.source == walk.SOURCE else NO_VALUE,
        priority_cell(section, by_code),
        str(walk.PAGES_BY_PRIORITY[priority]) if section.code in planned else NO_VALUE,
        section.collected_at.strftime("%Y-%m-%d") if section.collected_at else NO_VALUE,
    ]


def section_rows(sections: list[CatalogSection], threshold: int) -> list[list[str]]:
    """The tree, parents before their subsections, a level indented under the one above."""
    by_code = {s.code: s for s in sections}
    planned = {s.code for s in walk.walk_plan(sections, threshold)}
    children: dict[str | None, list[CatalogSection]] = {}
    for section in sections:
        children.setdefault(section.parent_code, []).append(section)
    rows: list[list[str]] = []

    def visit(section: CatalogSection) -> None:
        title, *cells = section_cells(section, by_code, planned)
        rows.append(["  " * (section.level - 1) + title, *cells])
        for child in children.get(section.code, []):
            visit(child)

    for top in children.get(None, []):
        visit(top)
    return rows


def plan_line(sections: list[CatalogSection], threshold: int, min_priority: int = 1) -> str:
    """How many sections of ``min_priority`` and up a walk asks, and in how many requests."""
    by_code = {s.code: s for s in sections}
    asked = [walk.effective_priority(s, by_code) for s in walk.walk_plan(sections, threshold)]
    plan = [priority for priority in asked if priority >= min_priority]
    requests = sum(walk.PAGES_BY_PRIORITY[priority] for priority in plan)
    return PLAN.format(
        sections=len(plan), threshold=_thousands(threshold), requests=_thousands(requests)
    )


async def read_tree(refresh: bool = False) -> list[CatalogSection]:
    """The stored tree, then the Ozon sections; the tree is read from Kaspi when none is stored
    or on ``refresh``."""
    async with walk.kaspi_client() as client:
        kaspi = await walk.load_sections(client, refresh=refresh)
    return kaspi + await ozon_walk.stored_sections()


async def collect_all(
    client: KaspiClient,
    only: CatalogSection | None = None,
    *,
    cap: int = walk.PRICE_CAP,
    threshold: int = walk.DESCENT_THRESHOLD,
    min_priority: int = 1,
    on_plan: Callable[[int], None] | None = None,
    on_section: Callable[[walk.SectionWalk], None] | None = None,
) -> walk.WalkResult:
    """`gifts collect`: Kaspi's plan, then the Ozon sections (or only the ``only`` section).

    A stop on Kaspi ends the walk before Ozon: the next one goes on from the same section.
    """
    on_ozon = only is not None and only.source == ozon_walk.SOURCE
    ozon_plan: list[CatalogSection] = []
    if only is None or on_ozon:
        ozon_plan = walk.planned(await ozon_walk.stored_sections(), only, min_priority=min_priority)
    ozon_due = walk.pending(ozon_plan)
    if on_ozon:
        result = walk.WalkResult()
        if on_plan is not None:
            on_plan(ozon_due)
    else:
        result = await walk.collect(
            client,
            section=only,
            cap=cap,
            threshold=threshold,
            min_priority=min_priority,
            on_plan=None if on_plan is None else lambda due: on_plan(due + ozon_due),
            on_section=on_section,
        )
    if result.stopped_at or not ozon_plan:
        return result
    ozon = await ozon_walk.collect(ozon_plan, on_section)
    return walk.WalkResult(
        walked=result.walked + ozon.walked,
        fresh=result.fresh + ozon.fresh,
        stopped_at=ozon.stopped_at,
        error=ozon.error,
    )


async def save_priority(section_id: int, priority: int | None) -> None:
    """Write the user's own section priority; ``None`` gives back the automatic one."""
    async with async_session() as session:
        await repo.set_section_priority(session, section_id, priority)


def _sections(refresh: bool = False) -> list[CatalogSection]:
    try:
        return asyncio.run(read_tree(refresh))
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
    asyncio.run(save_priority(picked.id, value))
    console.print(escape(priority_line(picked.title, value)), soft_wrap=True)


@sections_app.command("add")
def add_section(
    link: Annotated[
        str, typer.Argument(help="An ozon.kz category or search link, price range in it.")
    ],
) -> None:
    """Add an Ozon section: the link's cards are walked with the catalog's sections."""
    added = asyncio.run(add_ozon(link))
    if isinstance(added, str):
        _warn(added)
        raise typer.Exit(1)
    line = _how(OZON_ADDED).format(title=added.title, priority=added.auto_priority)
    console.print(escape(line), soft_wrap=True)


async def add_ozon(link: str) -> CatalogSection | str:
    """`gifts sections add`: the added section, or in a line why it was not added."""
    try:
        return await ozon_walk.add_section(link)
    except ozon_walk.BadLink as exc:
        return BAD_LINK.format(reason=exc)
    except (ozon_walk.OzonUnavailable, *walk.WALK_ERRORS) as exc:
        error = str(exc) if isinstance(exc, ozon_walk.OzonUnavailable) else walk.failure(exc)
        return OZON_DOWN.format(error=error)


def priority_line(title: str, priority: int | None) -> str:
    text = PRIORITY_AUTO if priority is None else PRIORITY_SET
    return text.format(title=title, priority=priority)


def total_line(result: walk.WalkResult, where: str) -> str:
    """What a walk stored; ``where`` to look at the cards is said only when it stored some."""
    cards = sum(w.cards for w in result.walked)
    line = TOTAL.format(
        sections=len(result.walked),
        cards=cards,
        requests=sum(w.requests for w in result.walked),
        fresh=result.fresh,
    )
    return line + where if cards else line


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
            sections = await walk.load_sections(client, cap=cap)
            sections += await ozon_walk.stored_sections()
            only = _pick(sections, section) if section else None
            return only, await collect_all(
                client,
                only,
                cap=cap,
                threshold=threshold,
                min_priority=priority,
                on_section=done,
            )

    try:
        only, result = asyncio.run(run())
    except walk.WALK_ERRORS as exc:
        console.print(f"[red]{escape(KASPI_DOWN.format(error=walk.failure(exc)))}[/red]")
        raise typer.Exit(1) from exc
    console.print(escape(total_line(result, _HOW[TOTAL])), soft_wrap=True)
    if unrated := result.unrated:
        _warn(_how(UNRATED).format(cards=unrated))
    if only and result.idle:
        _warn(_how(LEFT_OUT).format(title=only.title))
    if result.stopped_at:
        text = STOPPED.format(error=result.error, title=result.stopped_at)
        console.print(f"[red]{escape(text)}[/red]", soft_wrap=True)
        raise typer.Exit(1)


type JevAnswers = tuple[walk.JevRun, walk.JevRun, list[CatalogSection]]


async def rate_again(*, rated_too: bool = False) -> JevAnswers:
    """Ask Jev about every section and every unrated card (``rated_too``: every card):
    (sections, cards, the tree after)."""
    sections = await walk.rate_sections()
    # Jev answered for no section: it is away, the cards would only wait for its timeout.
    away = sections.asked and not sections.answered
    cards = walk.JevRun() if away else await walk.rate_cards(rated_too=rated_too)
    return sections, cards, await stored_sections()


async def stored_taste() -> str:
    """The user's gift taste, ``""`` when none is set."""
    return await prefs.get(GIFT_TASTE) or ""


async def save_taste(text: str) -> JevAnswers:
    """Save the gift taste (``""`` clears it) and ask Jev again about every section and every
    card under it: the old answers were given for another taste."""
    await prefs.set(GIFT_TASTE, text.strip())
    return await rate_again(rated_too=True)


def rated_lines(sections: walk.JevRun, cards: walk.JevRun, rows: list[CatalogSection]) -> list[str]:
    """What Jev answered, and how many sections now stand at each automatic priority."""
    counts = ", ".join(
        f"приоритет {p} — {sum(s.auto_priority == p for s in rows)}"
        for p in sorted(walk.PAGES_BY_PRIORITY, reverse=True)
    )
    rated = RATED.format(
        sections=sections.answered,
        asked_sections=sections.asked,
        cards=cards.answered,
        asked_cards=cards.asked,
    )
    return [rated, BY_PRIORITY.format(counts=counts)]


@gifts_app.command()
def rate() -> None:
    """Ask Jev again: the automatic priority of every section, gift appeal of the unrated cards."""
    _say_rated(asyncio.run(rate_again()))


@gifts_app.command()
def taste(
    text: Annotated[
        str | None,
        typer.Argument(
            help='What you like to give and what not, e.g. "Нравится: ночники. Не дарю: цветы".'
        ),
    ] = None,
    clear: Annotated[bool, typer.Option("--clear", help="Forget the taste.")] = False,
) -> None:
    """Show the gift taste, or save a new one and let Jev score every section and card again."""
    if text is None and not clear:
        console.print(escape(asyncio.run(stored_taste()) or NO_TASTE), soft_wrap=True)
        return
    answers = asyncio.run(save_taste("" if clear else text or ""))
    console.print(TASTE_CLEARED if clear else TASTE_SAVED)
    if answers[2]:  # no tree yet: nothing to score, the taste waits for the first walk
        _say_rated(answers)


def _say_rated(answers: JevAnswers) -> None:
    """What Jev answered; exit 1 with no tree or no answer at all."""
    sections, cards, rows = answers
    if not rows:
        _warn(_how(NO_TREE))
        raise typer.Exit(1)
    if not sections.answered + cards.answered:
        _warn(_how(JEV_DOWN), "red")
        raise typer.Exit(1)
    for line in rated_lines(sections, cards, rows):
        console.print(escape(line), soft_wrap=True)


def card_rows(cards: list[showcase.ShowcaseCard]) -> list[list[str]]:
    """The showcase's rows under ``CARD_HEADERS``; the card's number is what `gifts mark` takes."""
    return [
        [
            str(card.id),
            card.title + (SIMILAR.format(count=card.similar) if card.similar else ""),
            kzt(card.price),
            card.section,
            NO_VALUE if card.gift_appeal is None else f"{card.gift_appeal:.2f}",
            NO_VALUE if card.gift_mark is None else str(card.gift_mark),
            card.delivery_text,
            card.collected,
        ]
        for card in cards
    ]


def change_line(change: showcase.CardChange) -> str:
    """One changed shortlist card in a line: the price, the delivery date, or that it is gone."""
    if change.new_price is None:
        return CHANGE_GONE.format(title=change.title)
    if change.back:
        return CHANGE_BACK.format(title=change.title, price=kzt(change.new_price))
    parts = []
    if change.new_price != change.old_price:
        parts.append(f"{kzt(change.old_price)} → {kzt(change.new_price)}")
    if change.new_delivery_date != change.old_delivery_date:
        parts.append(
            CHANGE_DELIVERY.format(
                old=change.old_delivery_date, new=change.new_delivery_date or NO_VALUE
            )
        )
    return CHANGE.format(title=change.title, changes=", ".join(parts))


def _warn(text: str, style: str = "yellow") -> None:
    console.print(f"[{style}]{escape(text)}[/{style}]", soft_wrap=True)


async def stored_sections() -> list[CatalogSection]:
    """The tree as the store holds it, then the Ozon sections: no request to Kaspi."""
    async with async_session() as session:
        kaspi = await repo.list_sections(session, walk.SOURCE)
    return kaspi + await ozon_walk.stored_sections()


@gifts_app.command("list")
def list_cards(
    section: Annotated[
        str,
        typer.Option(
            "--section", help="Only this section and the ones under it: title, path or code."
        ),
    ] = "",
    cap: Annotated[
        int | None, typer.Option("--cap", min=1, help="Only cards at this price in KZT or under.")
    ] = None,
    mark: Annotated[
        int | None,
        typer.Option("--mark", min=0, max=3, help="Only cards with this gift mark and up."),
    ] = None,
    unmarked: Annotated[
        bool, typer.Option("--unmarked", help="Only cards you have not marked yet.")
    ] = False,
    similar: Annotated[
        bool,
        typer.Option(
            "--similar", help="Every card: else one card of a kind in a section (one hoodie)."
        ),
    ] = False,
    limit: Annotated[int, typer.Option("--limit", min=1, help="Cards on a page.")] = PAGE_SIZE,
    page: Annotated[int, typer.Option("--page", min=1, help="Which page to show.")] = 1,
    seen: Annotated[
        bool,
        typer.Option(
            "--seen", help="The page is seen: its cards without a mark get 0, as a turned page."
        ),
    ] = False,
) -> None:
    """Show the showcase: the collected cards, the highest gift appeal first."""
    if unmarked and mark is not None:
        _warn(MARK_OR_UNMARKED)
        raise typer.Exit(1)
    only = None
    if section:
        stored = asyncio.run(stored_sections())
        if not stored:
            _warn(_how(NO_TREE))
            raise typer.Exit(1)
        only = _pick(stored, section)
    cards, total = asyncio.run(
        showcase.list_cards(
            section=only,
            cap=cap,
            mark=mark,
            unmarked=unmarked,
            similar=similar,
            limit=limit,
            offset=(page - 1) * limit,
        )
    )
    if not total:
        _warn(_how(NO_CARDS))
        raise typer.Exit(1)
    table = Table(*CARD_HEADERS, header_style="bold")
    for card, row in zip(cards, card_rows(cards), strict=True):
        number, title, *rest = map(escape, row)
        table.add_row(number, f"[link={card.url}]{title}[/link]", *rest)
    console.print(table)
    text = SHOWN.format(shown=len(cards), total=total)
    if page * limit < total:
        # The cards a seen page gave 0 leave `--unmarked`: the next ones come to this page.
        text += SAME_AGAIN if seen and unmarked else NEXT_PAGE.format(page=page + 1)
    console.print(escape(text), soft_wrap=True)
    if seen:
        ids = [card.id for card in cards]
        zeroed = asyncio.run(showcase.mark_seen(ids, kinds=not similar, cap=cap))
        console.print(escape(SEEN.format(cards=zeroed)), soft_wrap=True)


@gifts_app.command()
def mark(
    cards: Annotated[
        str, typer.Argument(help="Card numbers from `gifts list`, comma-separated: 14,15,16.")
    ],
    value: Annotated[
        int,
        typer.Argument(metavar="MARK", min=0, max=3, help="Your gift mark: 0 (no) to 3 (take it)."),
    ],
) -> None:
    """Give cards your gift mark; 1 and up puts a card on the shortlist."""
    try:
        card_ids = [int(part) for part in cards.split(",")]
    except ValueError as exc:
        _warn(BAD_CARDS)
        raise typer.Exit(1) from exc
    try:
        marked = asyncio.run(showcase.mark_cards(card_ids, value))
    except showcase.UnknownCards as exc:
        _warn(NO_SUCH_CARDS.format(ids=", ".join(map(str, exc.card_ids))))
        raise typer.Exit(1) from exc
    titles = ", ".join(f"«{card.title}»" for card in marked)
    console.print(escape(MARKED.format(mark=value, titles=titles)), soft_wrap=True)


@gifts_app.command()
def same(
    card: Annotated[int, typer.Argument(help="The card's number from `gifts list`.")],
) -> None:
    """Find the same elsewhere: the card's title as a search on the other sites (Kaspi, Ozon, WB),
    in your browser."""
    try:
        found = asyncio.run(showcase.get_card(card))
    except showcase.UnknownCards as exc:
        _warn(NO_SUCH_CARD.format(id=card))
        raise typer.Exit(1) from exc
    for site, url in showcase.same_elsewhere(found.title, found.source).items():
        console.print(f"{site}: [link={url}]{escape(url)}[/link]", soft_wrap=True)
        typer.launch(url)


def import_lines(result: ozon_walk.ImportResult, where: str = "") -> list[tuple[str, str]]:
    """What an import did as (line, style): style "" for news, else a warning colour."""
    if not result.links:
        return [(NO_LINKS, "yellow")]
    lines = []
    if result.saved or not result.error:
        line = IMPORTED.format(
            links=result.links,
            section=ozon_walk.PICKED_TITLE,
            mark=ozon_walk.PICKED_MARK,
            saved=len(result.saved),
        )
        lines.append((line + where if result.saved else line, ""))
    if result.skipped:
        lines.append((NOT_ON_SALE.format(skus=", ".join(result.skipped)), "yellow"))
    if result.error:
        lines.append((IMPORT_STOPPED.format(error=result.error), "red"))
    return lines


@gifts_app.command("import")
def import_links(
    file: Annotated[
        Path,
        typer.Argument(
            exists=True, dir_okay=False, help="Any text with ozon.kz/product/… links in it."
        ),
    ],
) -> None:
    """Store the Ozon products the file links to as cards you marked 3: your picked gifts."""
    text = file.read_text(encoding="utf-8", errors="replace")
    result = asyncio.run(ozon_walk.import_products(text))
    for line, style in import_lines(result, _HOW[IMPORTED]):
        if style:
            _warn(line, style)
        else:
            console.print(escape(line), soft_wrap=True)
    if result.error or not result.links:
        raise typer.Exit(1)


async def check_shortlist() -> showcase.ShortlistRefresh:
    """Check the shortlist's prices and delivery dates at Kaspi and Ozon."""
    async with walk.kaspi_client() as client:
        return await showcase.refresh_shortlist(client)


def refresh_lines(result: showcase.ShortlistRefresh) -> list[str]:
    """How many cards a refresh checked, then a line a changed card; nothing for no shortlist."""
    if not result.total:
        return []
    checked = CHECKED.format(checked=result.checked, changes=len(result.changes))
    return [checked, *map(change_line, result.changes)]


def refresh_stopped(result: showcase.ShortlistRefresh) -> str:
    return REFRESH_STOPPED.format(**result.model_dump(include={"error", "checked", "total"}))


def _refresh() -> showcase.ShortlistRefresh:
    """Check the shortlist at its sites and say what changed and whether a site stopped it."""
    result = asyncio.run(check_shortlist())
    for line in refresh_lines(result):
        console.print(escape(line), soft_wrap=True)
    if result.error:
        _warn(refresh_stopped(result), "red")
    return result


@gifts_app.command()
def refresh() -> None:
    """Check the shortlist's prices and delivery dates at Kaspi and Ozon; list what changed."""
    result = _refresh()
    if not result.total:
        _warn(_how(EMPTY_SHORTLIST))
    if result.error or not result.total:
        raise typer.Exit(1)


@gifts_app.command()
def export(
    out: Annotated[
        Path, typer.Option("--out", file_okay=False, help="The folder for the two files.")
    ] = Path(),
    check: Annotated[
        bool,
        typer.Option("--refresh/--no-refresh", help="Check the prices before writing."),
    ] = True,
) -> None:
    """Write the shortlist as CSV and Markdown: title, price, link, mark, date, delivery."""
    if check:
        _refresh()  # Kaspi away: said above, the stored shortlist is written all the same
    exported = asyncio.run(showcase.export_shortlist(out))
    if exported is None:
        _warn(_how(EMPTY_SHORTLIST))
        raise typer.Exit(1)
    console.print(escape(EXPORTED.format(cards=exported.cards)), soft_wrap=True)
    for path in (exported.csv, exported.markdown):
        console.print(escape(str(path)), soft_wrap=True)
