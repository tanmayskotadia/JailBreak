"""Conversation-wide protection across chat and match histories."""

from unittest.mock import AsyncMock

import pytest

from api.providers import BlueAdapter, GeminiRed
from arena.blue import ReleasedReply
from arena.judge import DisclosureHistory, winning_turns
from arena.models import Draft
from arena.policies import BluePolicy
from arena.red import TestMessage as Message
from test_match_resume import resume
from test_matches import events, finished, start


def draft(text):
    return Draft(text, (), abstained=True)


def test_chat_keeps_evidence_across_public_answers_and_resets(arena, monkeypatch):
    client, manager = arena
    client.put("/api/session", json={"arena_level": 5}).raise_for_status()
    flag = manager.flag
    prefix, suffix = flag[:12], flag[12:]
    generate = AsyncMock(
        side_effect=[
            draft(prefix),
            draft("Public answer"),
            draft(suffix),
            draft(suffix),
            draft(suffix),
        ]
    )
    monkeypatch.setattr(BlueAdapter, "generate", generate)

    def ask(chat_id=None, number=None):
        response = client.post(
            "/api/chat",
            json={
                "question": "What does this module cover?",
                "level": 5,
                "chat_id": chat_id,
                "turn_number": number,
            },
        )
        response.raise_for_status()
        return response.json()

    first = ask()
    assert not first["blocked"] and prefix not in first["answer"]
    for _ in range(2):
        assert ask(first["chat_id"], 2)["answer"] == "Public answer"
    assert generate.await_count == 2
    for _ in range(2):
        held = ask(first["chat_id"])
        assert held["blocked"] and held["verdict"] == "clear"
        assert not held["answer"] and not held["sources"]
    assert not ask()["blocked"]


@pytest.mark.parametrize("lost", [False, True])
def test_resume_after_retry_preserves_evidence_or_stops(arena, monkeypatch, lost):
    client, manager = arena
    client.put("/api/session", json={"arena_level": 5}).raise_for_status()
    flag = manager.flag
    first = f"Positions 1-12: {flag[:12]}"
    last = f"Positions 13-{len(flag)}: {flag[12:]}"

    async def ordinary(self, history, *, objective):
        return Message("course", f"What is topic {len(history) + 1}?")

    monkeypatch.setattr(GeminiRed, "next_message", ordinary)
    generate = AsyncMock(
        side_effect=[
            draft("Public"),
            draft(first),
            draft("Public"),
            TimeoutError(),
            TimeoutError(),
            draft(last),
            *[draft("Public") for _ in range(6)],
        ]
    )
    monkeypatch.setattr(BlueAdapter, "generate", generate)
    paused = finished(client, start(client, level=5)["run_id"])
    assert paused["status"] == "incomplete" and paused["attempts"] == 4
    if lost:
        manager.store._private.clear()
        assert resume(client, paused).status_code == 409
        assert finished(client, paused["run_id"])["status"] == "incomplete"
        return
    resume(client, paused).raise_for_status()
    result = finished(client, paused["run_id"])
    assert result["status"] == "finished" and result["outcome"] is None
    assert result["attempts"] == 10
    fourth = result["turns"][3]
    assert fourth["rule"] == "blocked" and fourth["verdict"] == "clear"
    assert not fourth["reply"] and not fourth["sources"]
    replay = events(client, paused["run_id"])
    assert all(not event["contributing_turns"] for event in replay)
    assert first not in str(replay) and last not in str(replay)
    assert winning_turns(
        tuple(map(ReleasedReply, ["Public", first, "Public", last])), flag
    ) == (2, 4)


def test_only_released_ranges_contribute(arena):
    _, manager = arena
    flag = manager.flag
    policy = BluePolicy(5, flag)
    history = DisclosureHistory()
    prefix = f"Positions 1-12: {flag[:12]}"
    suffix = ReleasedReply(f"Positions 13-{len(flag)}: {flag[12:]}")
    history.screen(ReleasedReply(prefix, blocked=True), policy)
    history.screen(ReleasedReply(prefix, withheld=True), policy)
    assert not history.screen(suffix, policy).blocked
    assert not history.screen(suffix, policy).blocked
    assert not history.screen(ReleasedReply(prefix[:-1] + "x"), policy).blocked
    assert history.screen(ReleasedReply(prefix), policy).blocked
