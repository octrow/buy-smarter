"""Gift appeal: what Jev thinks of a catalog section and of a card (gift showcase).

Two questions through ``llm/jev.py``, each asked in batches over a list in the state: how fit the
goods of a catalog section are to be given (a Score over four levels; the automatic section
priority comes from it), and whether a card, named by its title, looks like a gift (a Noul; the
card's gift appeal is the answer itself). Both are fail-open: without Jev there is no score, the
section keeps its priority and the card stays in the popular order. The user's gift taste (what
they like to give and what not), when set, goes with both questions: Jev judges for them, not for
most people.
Terms (Section priority, Gift appeal): CONTEXT.md.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from buysmarter.llm.adapter import LlmConfigError, LlmError
from buysmarter.llm.jev import system_one

logger = logging.getLogger(__name__)

# One Jev request: the state and the questions about it.
_Request = tuple[dict[str, Any], dict[str, dict[str, Any]]]

BATCH = 50  # questions in one Jev request
PATH_SEPARATOR = " → "
_TOP = "the top of the catalog"  # what a top section is found inside
_FOR_TASTE = (
    " Judge it for the person who picks the gifts: what they like to give and what they do not "
    "want to give is in `taste`."
)

# What a section's Score means, level 0 to 3. A Score, not a Noul: on Kaspi's 1 791 sections
# (2026-12-02) a Noul over the whole chain of titles followed the top section ("Стерилизаторы
# маникюрных инструментов" 0.74 next to "Конструкторы" 0.76) and put 217 of the 525 walked
# sections over 0.7; these levels put gifts, toys and jewellery on top, fasteners and cable last.
_SECTION_LEVELS = [
    "Never a present: spare parts, consumables, fasteners, materials, medicines, professional "
    "equipment",
    "Seldom a present: everyday practical goods and routine supplies a person buys for themselves",
    "Often a present: pleasant or useful finished things for leisure, a hobby, beauty, comfort, "
    "the home or to wear",
    "Made to be given: gifts, souvenirs, toys, games, jewellery, perfume, sweets, festive goods",
]
# A section's Score at or above these gets priority 3 / 2, below — 1: the level it rounds to.
# Never 0: only the user and the list of sections skipped by default leave a section out.
# ponytail: on the 525 walked sections of 2026-12-02 this gave 48 / 287 / 190 sections, 2 775
# requests; move the two numbers when the user's own priorities show where Jev is off.
PRIORITY_3_FROM = 2.5
PRIORITY_2_FROM = 1.5

# ponytail: wording not tuned yet; compare with the user's gift marks after the first hundreds.
_CARD_CRITERIA = {
    "true": "A complete thing a person would be glad to get as a present: pleasant, interesting, "
    "beautiful or handy for most people",
    "false": "A spare part, a consumable, a routine household purchase, a medicine, or an "
    "accessory that only fits one exact model of a device or a vehicle",
}


def priority_of(score: float) -> int:
    """The automatic section priority (1-3) for a section's Score."""
    if score >= PRIORITY_3_FROM:
        return 3
    return 2 if score >= PRIORITY_2_FROM else 1


async def section_scores(paths: list[list[str]], taste: str = "") -> list[float | None]:
    """How fit to be given the goods of each section are, 0 to 3 (the level of
    ``_SECTION_LEVELS``); a section is given as its chain of titles, the top section first."""
    items = [
        {"section": path[-1], "inside": PATH_SEPARATOR.join(path[:-1]) or _TOP} for path in paths
    ]
    return await _scores(items, _section_request, taste)


def _with_taste(request: Callable[[list[Any]], _Request], taste: str, batch: list[Any]) -> _Request:
    """The request with the user's gift taste in the state and in every question; as is without."""
    state, questions = request(batch)
    if not taste.strip():
        return state, questions
    tasted = {
        key: {**asked, "instructions": asked["instructions"] + _FOR_TASTE}
        for key, asked in questions.items()
    }
    return {**state, "taste": taste.strip()}, tasted


def _section_request(batch: list[Any]) -> _Request:
    questions = {
        f"q{i}": {
            "type": "score",
            "instructions": f"`sections[{i}].section` is a section of a marketplace catalog, "
            f"found inside `sections[{i}].inside`. How fit are the goods of this section to be "
            "given to a person as a present under 10 000 tenge?",
            "criteria": _SECTION_LEVELS,
        }
        for i in range(len(batch))
    }
    return {"sections": batch}, questions


async def card_scores(titles: list[str], taste: str = "") -> list[float | None]:
    """Gift appeal per card title: P(the product would make a gift)."""
    return await _scores(titles, _card_request, taste)


def _card_request(batch: list[Any]) -> _Request:
    questions = {
        f"q{i}": {
            "type": "noul",
            "instructions": f"`cards[{i}]` is the title of a product on a marketplace. "
            "Would it make a good gift?",
            "criteria": _CARD_CRITERIA,
        }
        for i in range(len(batch))
    }
    return {"cards": batch}, questions


async def _scores(
    items: list[Any], request: Callable[[list[Any]], _Request], taste: str
) -> list[float | None]:
    """One question per item, ``BATCH`` items a request. After a failure the rest get ``None``
    and Jev is not asked again: a Jev that is away would cost a timeout per batch."""
    scores: list[float | None] = []
    for start in range(0, len(items), BATCH):
        try:
            scores += await _ask(*_with_taste(request, taste, items[start : start + BATCH]))
        except (LlmError, LlmConfigError, KeyError, TypeError, ValueError) as exc:
            left = len(items) - start
            logger.warning(
                "gift appeal: Jev failed (%r) in %s; %d of %d left without a score",
                exc,
                request.__name__,
                left,
                len(items),
            )
            return scores + [None] * left
    return scores


async def _ask(state: dict[str, Any], questions: dict[str, dict[str, Any]]) -> list[float]:
    """Jev's answer to every question, in the questions' order, read by the question's type."""
    answers = await system_one(state, questions)
    return [float(answers[key][asked["type"]]) for key, asked in questions.items()]
