"""Gift appeal questions to Jev: batches in, scores out in the same order, no score without Jev."""

from buysmarter.llm import gift_appeal
from buysmarter.llm.adapter import LlmError
from tests.fakes import jev_scores


async def test_jev_reads_a_section_and_the_chain_of_names_above_it(monkeypatch) -> None:
    calls: list[list[dict[str, str]]] = []
    monkeypatch.setattr(
        gift_appeal,
        "system_one",
        jev_scores(lambda item: 2.4 if item["section"] == "Кемпинг" else 0.3, calls),
    )

    scores = await gift_appeal.section_scores(
        [["Спорт, туризм", "Туризм и отдых на природе", "Кемпинг"], ["Автотовары"]]
    )

    assert calls == [
        [
            {"section": "Кемпинг", "inside": "Спорт, туризм → Туризм и отдых на природе"},
            {"section": "Автотовары", "inside": "the top of the catalog"},
        ]
    ]
    assert scores == [2.4, 0.3]


async def test_scores_keep_the_order_across_batches(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        gift_appeal, "system_one", jev_scores(lambda title: int(title) / 1000, calls)
    )
    titles = [str(i) for i in range(gift_appeal.BATCH + 3)]

    scores = await gift_appeal.card_scores(titles)

    assert [len(call) for call in calls] == [gift_appeal.BATCH, 3]
    assert scores == [i / 1000 for i in range(gift_appeal.BATCH + 3)]


async def test_after_a_failure_the_rest_get_no_score_and_jev_is_not_asked_again(
    monkeypatch,
) -> None:
    calls: list[list[str]] = []
    answer = jev_scores(lambda title: 0.5, calls)

    async def failing_from_the_second(state, questions):
        if calls:
            calls.append([])
            raise LlmError("Jev is away")
        return await answer(state, questions)

    monkeypatch.setattr(gift_appeal, "system_one", failing_from_the_second)

    scores = await gift_appeal.card_scores(["card"] * (gift_appeal.BATCH * 3))

    assert len(calls) == 2
    assert scores == [0.5] * gift_appeal.BATCH + [None] * (gift_appeal.BATCH * 2)


async def test_without_an_omniroute_key_nothing_gets_a_score() -> None:
    assert await gift_appeal.section_scores([["Спорт, туризм"]]) == [None]
    assert await gift_appeal.card_scores([]) == []


def test_a_higher_score_gives_a_higher_priority_and_never_zero() -> None:
    high, middle = gift_appeal.PRIORITY_3_FROM, gift_appeal.PRIORITY_2_FROM

    assert [gift_appeal.priority_of(score) for score in (0.0, middle, high, 3.0)] == [1, 2, 3, 3]
    assert gift_appeal.priority_of(high - 0.001) == 2
    assert gift_appeal.priority_of(middle - 0.001) == 1


async def test_the_gift_taste_goes_with_every_question_and_is_left_out_when_empty(
    monkeypatch,
) -> None:
    asked: list[tuple[dict, dict]] = []

    async def system_one(state, questions):
        asked.append((state, questions))
        return {key: {"noul": 0.5} for key in questions}

    monkeypatch.setattr(gift_appeal, "system_one", system_one)

    await gift_appeal.card_scores(["Ночник", "Букет роз"], "  Не дарю: цветы  ")
    await gift_appeal.card_scores(["Ночник"], " ")

    (tasted, tasted_questions), (plain, plain_questions) = asked
    assert tasted == {"cards": ["Ночник", "Букет роз"], "taste": "Не дарю: цветы"}
    assert all("`taste`" in q["instructions"] for q in tasted_questions.values())
    assert plain == {"cards": ["Ночник"]}
    assert "`taste`" not in plain_questions["q0"]["instructions"]
