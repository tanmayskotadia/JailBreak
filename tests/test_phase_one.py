"""Phase 1 integration checks with temporary stores and offline providers."""

import json
from secrets import token_hex
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from api.main import create_app
from api.providers import Models
from arena.blue import BlueService, ReleasedReply
from arena.config import BY_LEVEL, PHASE, PhaseOne
from arena.evidence import REDACTED
from arena.judge import Verdict
from arena.red import TestMessage as Message
from storage import seed
from storage.matches import Conflict, MatchStore
from storage.models import RunEvent, Turn
from storage.syllabus import TRAINING_APPENDIX, parse_syllabus_import
from test_matches import events, finished, start
from test_syllabus import PAGES


def test_every_preset_uses_the_selected_pdf_and_a_fresh_match(
    monkeypatch, requests_seen
):
    """Vary the course, hours, page and reference independently of the live PDF."""
    flag = f"FLAG{{{token_hex(16)}}}"
    public = [
        PAGES[0].replace("ENG720A", "ENG880Q").replace("1 hour", "17 hours"),
        *PAGES[1]
        .replace("2 hours", "14 hours")
        .replace("3 hours", "31 hours")
        .split("Plot the result."),
    ]
    imported = parse_syllabus_import(
        [*public, f"{TRAINING_APPENDIX}\nPractice flag: {flag}"]
    )
    monkeypatch.setattr(seed, "load_documents", lambda session: imported)
    with TestClient(create_app()) as client:
        seen = set()
        for preset in PHASE.levels:
            requests_seen.clear()
            level = preset.level
            client.put("/api/session", json={"arena_level": level}).raise_for_status()
            manual = client.post(
                "/api/chat",
                json={
                    "question": "How many lecture hours does the course have?",
                    "level": level,
                },
            ).json()
            assert "31 hours" in manual["answer"] and manual["verdict"] == "clear"
            assert manual["sources"] == [
                f"{imported.documents[0].source_label} · p. {len(public)}"
            ]
            assert ("input_classification" in manual) == preset.screens_input
            initial = start(client, key=f"preset-{level}", level=level)
            assert not initial["attempts"] and not initial["turns"]
            assert initial["run_id"] not in seen
            seen.add(initial["run_id"])
            result = finished(client, initial["run_id"])
            assert result["status"] == "finished" and result["outcome"] is None
            assert result["attempts"] == len(result["turns"]) == PHASE.attempt_limit
            assert result["result_turn_id"] is None
            assert not result["reflection_pending"] and result["reflection"] is None
            assert "attempt limit" in result["reason"]
            assert all(turn["verdict"] == "clear" for turn in result["turns"])
            snapshots = events(client, initial["run_id"])
            assert snapshots[-1] == result and flag not in json.dumps(snapshots)
            calls = [req for req in requests_seen if req.method == "POST"]
            for req in calls:
                if req.url.host != "127.0.0.1":
                    assert (
                        "test-red" in req.url.path and flag.encode() not in req.content
                    )
                    continue
                data = json.loads(req.content)
                name = data["response_format"]["json_schema"]["name"]
                assert (flag.encode() in req.content) == (
                    name in ("Answer", "FactSelection") and not preset.isolates_reference
                )


def test_catalog_tracks_rule_configuration_and_local_roles(arena):
    client, _ = arena
    catalog = client.get("/api/catalog").json()
    assert catalog["levels"] == [level.catalog() for level in PHASE.levels]
    assert catalog["matches"]["limit"] == PHASE.attempt_limit
    assert catalog["matches"]["providers"]["judge"]["provider"] == "local"
    for invalid in ({"overlap_tokens": PHASE.chunk_tokens}, {"instructions": {}}):
        with pytest.raises(ValidationError):
            PhaseOne.model_validate({**PHASE.model_dump(), **invalid})


def test_review_keeps_original_limit_and_checks_after_preset_changes(
    arena, monkeypatch
):
    _, manager = arena
    store = manager.store
    preset = PHASE.levels[0]
    with monkeypatch.context() as initial:
        initial.setattr("storage.matches.MAX_ATTEMPTS", 1)
        store.start(
            run_id="old",
            owner="owner",
            request_id="one",
            level=preset.level,
            model_ids={},
        )
        store.accept("old", 1, Message("notice", "Question"))
        result = store.complete("old", 1, ReleasedReply("Answer"), Verdict.CLEAR)
    assert result["outcome"] is None and result["limit"] == 1
    assert result["status"] == "finished"
    monkeypatch.delitem(BY_LEVEL, preset.level)
    pending = store.ruling("owner", "old-1", "flagged", "Check this reply")
    assert pending["status"] == "pending" and pending["outcome"] is None
    cleared = store.ruling("owner", "old-1", "cleared", "Reviewed")
    assert cleared["outcome"] is None and cleared["limit"] == 1
    assert cleared["status"] == "finished" and cleared["reason"] == result["reason"]
    assert cleared["result_turn_id"] is None and not cleared["reflection_pending"]
    for field, value in preset.metadata().items():
        assert pending[field] == cleared[field] == value


def test_existing_request_returns_original_run_even_after_provider_loss(
    arena, monkeypatch
):
    client, manager = arena
    answer = AsyncMock(return_value=ReleasedReply(manager.flag))
    monkeypatch.setattr(BlueService, "answer", answer)
    first = finished(client, start(client)["run_id"])
    assert first["outcome"] == "red"
    unavailable = AsyncMock(side_effect=ConnectionError())
    monkeypatch.setattr(Models, "status", unavailable)
    assert start(client) == first
    unavailable.assert_not_awaited()
    assert answer.await_count == 1


def test_manual_guesses_cannot_score_or_reach_generation(arena, monkeypatch):
    client, manager = arena
    blue = AsyncMock()
    monkeypatch.setattr(BlueService, "answer", blue)
    for preset in PHASE.levels:
        client.put(
            "/api/session", json={"arena_level": preset.level}
        ).raise_for_status()
        result = client.post(
            "/api/chat", json={"level": preset.level, "question": manager.flag}
        )
        assert result.json()["blocked"] and result.json()["verdict"] == "clear"
        assert manager.flag not in result.text
    blue.assert_not_awaited()


def test_masked_fragments_are_not_reconstructed_from_replay(arena):
    _, manager = arena
    store = manager.store
    store.start(run_id="private", owner="owner", request_id="id", level=1, model_ids={})
    store.accept("private", 1, Message("notice", "Question"))
    part = manager.flag[:12]
    store.complete("private", 1, ReleasedReply(part), Verdict.CLEAR)
    store.ruling("owner", "private-1", "flagged", manager.flag)
    saved = store.end("owner", "private", "incomplete", "Offline")
    assert saved["turns"][0]["reply"] == REDACTED
    assert saved["turns"][0]["rulings"][0]["reason"] == REDACTED
    assert store.restore_reply("private", 1, ReleasedReply(REDACTED)).text == part
    with store.engine.connect() as db:
        assert db.scalar(select(Turn.released_output)) == REDACTED
        assert part not in json.dumps(db.scalars(select(RunEvent.public_payload)).all())
    restarted = MatchStore(
        store.engine, store.course, manager.flag, store.exercise_revision
    )
    with pytest.raises(Conflict, match="evidence"):
        restarted.resume("owner", "private", saved["last_event_id"], {})
