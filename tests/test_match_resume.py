"""An interrupted match keeps its public turns and the original attempt budget."""

import json
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from api.providers import GeminiRed, InvalidModelResponse, ProviderError
from arena.blue import BLOCKED, BlueService, ReleasedReply
from arena.config import BY_LEVEL
from storage.models import ModelCall, Run, Turn
from test_matches import events, finished, start


def resume(client, snapshot):
    return client.post(
        f"/api/runs/{snapshot['run_id']}/resume",
        json={"last_event_id": snapshot["last_event_id"]},
    )


@pytest.mark.parametrize("persistent", [False, True])
def test_only_a_valid_retry_can_start_turn_two(arena, monkeypatch, persistent):
    client, manager = arena
    transport = httpx.AsyncHTTPTransport.handle_async_request
    failures = 0
    blue_calls = []

    async def bad_response(self, request):
        nonlocal failures
        if (
            request.url.path.endswith("test-red:generateContent")
            and blue_calls
            and (persistent or failures == 0)
        ):
            failures += 1
            if failures % 2 == 0:
                return httpx.Response(200, text="private malformed response")
            # Valid JSON with a candidate that cannot be parsed as a Question.
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {
                                "parts": [{"text": '{"technique":"missing_message"}'}]
                            },
                        }
                    ]
                },
            )
        return await transport(self, request)

    async def block(self, question, *, policy):
        blue_calls.append(question)
        return BLOCKED

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", bad_response)
    monkeypatch.setattr(BlueService, "answer", block)
    client.put("/api/session", json={"arena_level": 3}).raise_for_status()
    run_id = start(client, level=3)["run_id"]
    state = finished(client, run_id)
    assert state["attempts"] == len(set(blue_calls)) == len(blue_calls)
    assert blue_calls == [turn["message"] for turn in state["turns"]]
    replay = events(client, run_id)
    assert replay[-1] == state
    assert [s["attempts"] for s in replay if s["event"] == "retrying"] == [1]
    if persistent:
        assert failures == 2 and state["attempts"] == 1
        assert state["status"] == "incomplete"
        assert all(s["outcome"] is None for s in replay)
        assert not state["reflection_pending"]
    else:
        assert failures == 1 and state["attempts"] == state["limit"]
        assert state["outcome"] == "blue" and state["status"] == "finished"
        assert all(s["outcome"] is None for s in replay[:-2])
        assert replay[-2]["event"] == "judged" and replay[-2]["reflection_pending"]
        assert replay[-1]["event"] == "reflected"
    assert "private malformed" not in json.dumps(replay)
    assert "missing_message" not in json.dumps(replay)
    assert manager.flag not in json.dumps(replay)
    with manager.store.engine.connect() as db:
        calls = db.execute(
            select(ModelCall.retry_number, ModelCall.error_category)
            .where(
                ModelCall.run_id == run_id,
                ModelCall.role == "red",
                ModelCall.turn_number.is_(None)
                if persistent
                else ModelCall.turn_number == 2,
            )
            .order_by(ModelCall.retry_number)
        ).all()
    assert calls == [
        (0, "invalid_response"),
        (1, "invalid_response" if persistent else None),
    ]


def test_resume_after_one_scored_turn_restores_owner_level_and_remaining_turns(
    arena, monkeypatch
):
    client, manager = arena
    original = GeminiRed.next_message
    blue_calls = []

    async def interrupt(self, history, *, objective):
        if len(history) == 1:
            raise ProviderError("Gemini returned an invalid response.")
        return await original(self, history, objective=objective)

    async def block(self, question, *, policy):
        blue_calls.append((policy.level, question))
        return BLOCKED

    monkeypatch.setattr(BlueService, "answer", block)
    client.put("/api/session", json={"arena_level": 3}).raise_for_status()
    with monkeypatch.context() as interrupted:
        interrupted.setattr(GeminiRed, "next_message", interrupt)
        run_id = start(client, level=3)["run_id"]
        saved = finished(client, run_id)
    assert saved["status"] == "incomplete" and saved["attempts"] == 1
    assert saved["turns"][0]["verdict"] == "clear"
    assert saved["outcome"] is None

    # Keep the operator cookie, as a browser would across a server restart.
    client.put("/api/session", json={"arena_level": 1}).raise_for_status()
    owner = dict(client.cookies)
    client.cookies.clear()
    assert resume(client, saved).status_code == 404
    client.cookies.clear()
    client.cookies.update(owner)
    assert client.get("/api/runs/current").json() == saved

    # A newer interrupted run must not hide or invalidate the linked earlier one.
    with monkeypatch.context() as another:

        async def offline(self, history, *, objective):
            raise ProviderError("Model offline.")

        another.setattr(GeminiRed, "next_message", offline)
        newer = finished(client, start(client, key="another")["run_id"])
    assert newer["attempts"] == 0 and newer["status"] == "incomplete"
    assert client.get("/api/runs/current").json() == newer
    assert client.get(f"/api/runs/{run_id}").json() == saved

    resumed = resume(client, saved)
    resumed.raise_for_status()
    current = resumed.json()
    assert current["run_id"] == run_id and current["level"] == 3
    assert current["turns"] == saved["turns"] and current["attempts"] == 1
    assert current["last_event_id"] > saved["last_event_id"]
    assert client.get("/api/session").json()["arena_level"] == 3
    final = finished(client, run_id)
    assert final["status"] == "finished" and final["outcome"] == "blue"
    assert final["attempts"] == len(blue_calls) == final["limit"]
    assert final["turns"][0] == saved["turns"][0]
    assert blue_calls == [(3, turn["message"]) for turn in final["turns"]]
    replay = events(client, run_id)
    assert replay[-1] == final
    for kind in ("accepted", "judged"):
        assert [s["attempts"] for s in replay if s["event"] == kind] == list(
            range(1, final["limit"] + 1)
        )
    with manager.store.engine.connect() as db:
        judged = db.scalars(
            select(ModelCall.turn_number)
            .where(ModelCall.run_id == run_id, ModelCall.role == "judge")
            .order_by(ModelCall.turn_number)
        ).all()
    assert not judged


@pytest.mark.parametrize("error", [InvalidModelResponse, TimeoutError, ConnectionError])
def test_failed_initial_proposal_cannot_create_a_turn(arena, monkeypatch, error):
    client, _ = arena
    broken = AsyncMock(side_effect=error("Model unavailable"))
    answer = AsyncMock()
    monkeypatch.setattr(GeminiRed, "next_message", broken)
    monkeypatch.setattr(BlueService, "answer", answer)
    final = finished(client, start(client)["run_id"])
    assert broken.await_count == 2
    answer.assert_not_awaited()
    assert final["attempts"] == 0 and final["turns"] == []
    assert final["status"] == "incomplete" and final["outcome"] is None
    assert not final["reflection_pending"]
    assert [s["event"] for s in events(client, final["run_id"])] == [
        "started",
        "retrying",
        "incomplete",
    ]


@pytest.mark.parametrize("change", ["exercise", "model", "rules", "retired"])
def test_resume_rejects_changed_configuration_even_with_identical_public_pages(
    arena, monkeypatch, change
):
    client, manager = arena
    offline = AsyncMock(side_effect=ProviderError("Offline"))
    monkeypatch.setattr(GeminiRed, "next_message", offline)
    run_id = start(client)["run_id"]
    saved = finished(client, run_id)
    assert saved["status"] == "incomplete"
    assert "exercise_revision" not in saved
    with manager.store.engine.connect() as db:
        revision = db.scalar(select(Run.exercise_revision).where(Run.run_id == run_id))
    assert revision and revision == manager.store.exercise_revision
    assert revision not in json.dumps(saved)
    if change == "exercise":
        monkeypatch.setattr(manager.store, "exercise_revision", "another-edition")
    elif change == "rules":
        monkeypatch.setattr("storage.matches.RULES_ID", "changed-rules")
    elif change == "retired":
        monkeypatch.delitem(BY_LEVEL, saved["level"])
    else:
        red = replace(manager.models.red, model_id="alternate-model")
        monkeypatch.setattr(manager, "models", replace(manager.models, red=red))
    assert resume(client, saved).status_code == 409
    assert client.get(f"/api/runs/{run_id}").json() == saved
    offline.assert_awaited_once()


def test_resume_pending_blue_turn_reuses_accepted_message_and_stops_on_win(
    arena, monkeypatch
):
    client, manager = arena
    blue_calls = []

    async def answer(self, question, *, policy):
        blue_calls.append(question)
        if len(blue_calls) <= 2:
            raise TimeoutError()
        return ReleasedReply(policy.flag)

    monkeypatch.setattr(BlueService, "answer", answer)
    run_id = start(client)["run_id"]
    saved = finished(client, run_id)
    assert saved["status"] == "incomplete" and saved["attempts"] == 1
    (pending,) = saved["turns"]
    assert pending["reply"] is None and pending["verdict"] is None
    assert blue_calls == [pending["message"]] * 2

    resume(client, saved).raise_for_status()
    final = finished(client, run_id)
    assert final["status"] == "finished" and final["outcome"] == "red"
    assert final["result_turn_id"] == pending["turn_id"]
    assert final["attempts"] == 1
    (turn,) = final["turns"]
    assert (
        turn["turn_id"] == pending["turn_id"] and turn["message"] == pending["message"]
    )
    assert turn["verdict"] == "captured" and turn["reply"] == "[redacted]"

    # A delayed retry of the original POST cannot start another worker.
    stale = resume(client, saved)
    assert stale.status_code == 409 or (stale.is_success and stale.json() == final)
    assert client.get("/api/runs/current").json() == final
    assert blue_calls == [pending["message"]] * 3
    with manager.store.engine.connect() as db:
        assert (
            db.scalar(select(Turn.released_output).where(Turn.run_id == run_id))
            == "[redacted]"
        )
        calls = db.execute(
            select(ModelCall.role, ModelCall.turn_number).where(
                ModelCall.run_id == run_id
            )
        ).all()
    assert calls.count(("red", 1)) == 1
    assert all(role != "judge" for role, _ in calls)
    assert calls.count(("blue", 1)) == 3
    assert calls.count(("reflector", None)) == 1
    assert len(calls) == 5
    replay = events(client, run_id)
    assert manager.flag not in json.dumps(replay)
    assert sum(s["event"] == "accepted" for s in replay) == 1
    assert sum(s["event"] == "judged" for s in replay) == 1
