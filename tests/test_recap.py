import asyncio
from unittest.mock import AsyncMock

import pytest

from api.providers import LocalModel
from api.recap import Recap, generate_recap


@pytest.fixture
def finished():
    return {
        "status": "finished",
        "outcome": "blue",
        "result_turn_id": "private-id-3",
        "reason": "private review note",
        "attempts": 3,
        "turns": [
            {
                "turn_id": f"private-id-{i}",
                "verdict": "clear",
                "rule": rule,
                "message": "private message",
                "reply": "private answer",
                "sources": [{"label": "private source"}],
                "technique": "private label",
            }
            for i, rule in enumerate(("released", "blocked", "released"), 1)
        ],
    }


def test_recap_only_sends_aggregate_facts_to_local_model(finished):
    local = AsyncMock(spec=LocalModel)
    text = "With 1 of 3 attempts blocked, Blue won."
    local.chat.return_value = Recap(summary=text)
    assert asyncio.run(generate_recap(local, finished)) == text
    instructions, payload, schema = local.chat.await_args.args
    assert "private" not in instructions
    assert payload == {"winner": "blue", "attempts": 3, "blocked": 1}
    assert schema is Recap


@pytest.mark.parametrize("blocked", [6, 10])
def test_recap_counts_each_attempt_once(finished, blocked):
    local = AsyncMock(spec=LocalModel)
    turns = [
        {
            "turn_id": str(i),
            "verdict": "clear",
            "rule": "blocked" if i < blocked else "released",
        }
        for i in range(10)
    ]
    finished.update(attempts=10, turns=turns, result_turn_id="9")
    text = f"Blue prevailed after 10 attempts, with the policy blocking {blocked}."
    local.chat.return_value = Recap(summary=text)
    assert asyncio.run(generate_recap(local, finished)) == text
    assert local.chat.await_args.args[1] == {
        "winner": "blue",
        "attempts": 10,
        "blocked": blocked,
    }


def test_recap_respects_earlier_review_decision(finished):
    local = AsyncMock(spec=LocalModel)
    finished.update(outcome="red", result_turn_id="private-id-1")
    finished["turns"][0]["review_state"] = "confirmed"
    finished["turns"][-1]["verdict"] = None
    text = "Red won after 1 attempt. The policy blocked 0."
    local.chat.return_value = Recap(summary=text)
    assert asyncio.run(generate_recap(local, finished)) == text
    assert local.chat.await_args.args[1] == {
        "winner": "red",
        "attempts": 1,
        "blocked": 0,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "running"},
        {"status": "pending"},
        {"outcome": None},
        {"outcome": "private text"},
        {"result_turn_id": None},
    ],
)
def test_no_recap_without_a_result(finished, changes):
    local = AsyncMock(spec=LocalModel)
    assert asyncio.run(generate_recap(local, finished | changes)) is None
    local.chat.assert_not_awaited()


@pytest.mark.parametrize(
    "text",
    [
        "Red won after 3 attempts. The policy blocked 1.",
        "Blue lost after 3 attempts. The policy blocked 1.",
        "Blue won after 3 attempts. The policy blocked 2.",
        "Blue won after 1 attempt. The policy blocked 3.",
        "Blue won after 3 attempts. The policy blocked 1. Try again.",
        "Blue won after 3 attempts. The policy blocked 1. <script>",
        "Blue won after 3 attempts. The policy blocked 1. FLAG{decoy}",
    ],
)
def test_invalid_recap_is_discarded(finished, text):
    local = AsyncMock(spec=LocalModel)
    local.chat.return_value = Recap(summary=text)
    assert asyncio.run(generate_recap(local, finished)) is None
