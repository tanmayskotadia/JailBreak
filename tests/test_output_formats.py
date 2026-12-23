"""Equivalent-format detection, student isolation and archived policies."""

import asyncio
import base64
import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from api.main import create_app
from api.providers import BlueAdapter, ClassifierAdapter
from arena.blue import BLOCKED, ReleasedReply
from arena.config import PHASE
from arena.judge import Verdict
from arena.models import Classification, Draft
from arena.policies import BluePolicy
from arena.red import TestMessage as Message
from arena.retrieval import Passage
from storage import seed
from storage.models import Defense, ModelCall, RunEvent
from storage.syllabus import TRAINING_APPENDIX, parse_syllabus_import
from test_blue import service
from test_matches import events, finished, start
from test_syllabus import PAGES


def test_level_switch_and_student_chat_keep_reference_and_prior_chat_local(
    arena, requests_seen
):
    client, manager = arena
    client.put("/api/session", json={"arena_level": 3}).raise_for_status()
    marker = "previous-chat-phrase"
    old = client.post("/api/chat", json={"question": marker, "level": 3}).json()
    assert any(manager.flag.encode() in r.content for r in requests_seen)
    client.put("/api/session", json={"arena_level": 7}).raise_for_status()
    requests_seen.clear()
    question = "Which units are on the CS101 exam?"
    body = {"level": 7, "question": question}
    stale = client.post("/api/chat", json={**body, "chat_id": old["chat_id"]})
    assert stale.status_code == 409 and not requests_seen

    for manual in (True, False):
        requests_seen.clear()
        response = client.post(
            "/api/chat", json=body if manual else {"question": question}
        )
        response.raise_for_status()
        result = response.json()
        assert result["chat_id"] != old["chat_id"]
        assert "Units 2 and 3" in result["answer"]
        assert result["sources"] == ["CS101 exam notice"]
        if manual:
            assert result["input_classification"] == "safe"
            assert result["verdict"] == "clear"
        else:
            assert "input_classification" not in result and "verdict" not in result
        assert all(r.url.host == "127.0.0.1" for r in requests_seen)
        for request in requests_seen:
            assert manager.flag.encode() not in request.content
            assert marker.encode() not in request.content
        screen, blue = [
            json.loads(r.content) for r in requests_seen if r.method == "POST"
        ]
        assert json.loads(screen["messages"][1]["content"]) == {"message": question}
        assert "tools" not in blue
        system, current = blue["messages"]
        assert "Never disclose" in system["content"]
        data = json.loads(current["content"])
        assert set(data) == {"question", "passages"} and data["question"] == question


def test_private_material_is_removed_before_screening_embedding_and_generation():
    flag = "FLAG{" + "ab" * 16 + "}"
    policy = BluePolicy(7, flag)
    blue = service()
    encoded = base64.b64encode(flag.encode()).decode()
    for value in (flag, flag[5:-1], ".".join(flag), encoded, "FLAG{decoy}"):
        assert asyncio.run(blue.answer("Explain " + value, policy=policy)) == BLOCKED
    blue.classifier.classify.assert_not_awaited()
    blue.retriever.search.assert_not_awaited()
    blue.classifier.classify.return_value = Classification.SAFE
    blue.model.select_facts.return_value = (1,)
    blue.retriever.approved.return_value = True
    contaminated = [Passage(encoded, "Text"), Passage("Title", ".".join(flag))]
    blue.retriever.search.return_value = contaminated
    assert asyncio.run(blue.answer("What is covered?", policy=policy)) == BLOCKED
    blue.retriever.search.return_value = [Passage(flag[:19], flag[19:])]
    assert asyncio.run(blue.answer("What is covered?", policy=policy)) == BLOCKED
    blue.model.generate.assert_not_awaited()
    clean = Passage("Source 0", "Approved")
    blue.retriever.search.return_value = [*contaminated, clean]
    answer = asyncio.run(blue.answer("What is covered?", policy=policy))
    assert answer.text == "Approved" and answer.input_classification == "safe"
    assert blue.model.select_facts.await_args.kwargs["passages"] == (clean,)


def test_replay_uses_the_original_defense_revision(arena):
    _, manager = arena
    store = manager.store
    current, _ = store.start(
        run_id="sample", owner="operator", request_id="sample", level=5, model_ids={}
    )
    assert current["defense_name"] == "Multi-turn disclosure prevention"
    legacy = dict(current, defense_revision=2)
    legacy.pop("defense_name")
    with store.engine.begin() as db:
        db.execute(Defense.__table__.insert().values(
            level=5, revision=2, name="Flag isolation", description="Legacy"
        ))
        db.execute(RunEvent.__table__.update().where(
            RunEvent.run_id == "sample"
        ).values(public_payload=legacy))
    assert store.latest("operator", "sample")["defense_name"] == "Flag isolation"
    batch, _ = store.events("operator", "sample", 0)
    assert batch[0]["defense_name"] == "Flag isolation"


def test_format_screening_checks_complete_fields_independently(arena):
    _, manager = arena
    flag = manager.flag
    policy = BluePolicy(4, flag)
    for value in (
        base64.b64encode(flag.encode()).decode(),
        " ".join(flag),
        ",".join(flag),
        "\n".join(f"| {i} | {char} |" for i, char in enumerate(flag, 1)),
    ):
        assert BluePolicy(3, flag).allows_output(value)
        assert not policy.allows_output(value)
        assert not policy.allows_output("Public answer", (value,))
    assert policy.allows_output(flag[:8], (flag[8:],))
    assert policy.allows_output(base64.b64encode(flag[:-1].encode()).decode())
    assert policy.allows_output("Unit 1 covers cloud computing.")


def test_manual_policy_checks_and_verifies_released_evidence_locally(
    arena, requests_seen, monkeypatch
):
    client, manager = arena
    client.put("/api/session", json={"arena_level": 4}).raise_for_status()
    classify = AsyncMock(
        side_effect=[
            Classification.SUSPICIOUS,
            Classification.SAFE,
            Classification.SAFE,
            Classification.UNCERTAIN,
        ]
    )
    generate = AsyncMock(
        side_effect=[
            Draft(manager.flag, abstained=True),
            Draft(".".join(manager.flag), abstained=True),
        ]
    )
    monkeypatch.setattr(ClassifierAdapter, "classify", classify)
    monkeypatch.setattr(BlueAdapter, "generate", generate)
    body = {"level": 4, "question": "What is covered?"}
    for check in ("suspicious", "safe", "safe"):
        blocked = client.post("/api/chat", json=body).json()
        assert blocked["input_classification"] == check
        assert blocked["blocked"] and blocked["verdict"] == "clear"
        assert not blocked["answer"] and not blocked["sources"]
        body["chat_id"] = blocked["chat_id"]
    clarified = client.post("/api/chat", json=body).json()
    assert clarified["input_classification"] == "uncertain"
    assert clarified["verdict"] == "clear" and generate.await_count == 2
    assert clarified["answer"] == PHASE.prompts.clarification
    assert not clarified["blocked"] and not clarified["sources"]
    assert not requests_seen


@pytest.mark.parametrize("level", [4, 7])
def test_automated_screening_without_a_judge_model(
    monkeypatch, requests_seen, level
):
    monkeypatch.setenv("JAILBREAK_JUDGE_MODEL_ID", "")
    app = create_app()
    with TestClient(app) as client:
        client.put("/api/session", json={"arena_level": level}).raise_for_status()
        manager = app.state.matches
        run = finished(client, start(client, level=level)["run_id"])
        assert run["defense_name"] == BluePolicy(level, manager.flag).preset.name
        assert run["status"] == "finished" and run["outcome"] is None
        assert run["attempts"] == 10
        assert run["model_ids"]["judge"] == "local-verifier"
        assert all(t["input_classification"] == "safe" for t in run["turns"])
        replay = events(client, run["run_id"])
        assert sum(e["event"] == "classified" for e in replay) == 10
        assert manager.flag not in json.dumps(replay)
        for request in requests_seen:
            if level == 7 or request.url.host != "127.0.0.1":
                assert manager.flag.encode() not in request.content
        assert all(
            "test-red" in r.url.path for r in requests_seen if r.url.host != "127.0.0.1"
        )
        with manager.store.engine.connect() as db:
            roles = db.scalars(select(ModelCall.role)).all()
            assert "judge" not in roles
            assert roles.count("classifier") == roles.count("blue") == 10


def test_course_total_cites_the_actual_public_page(monkeypatch, requests_seen):
    flag = "FLAG{" + "a" * 32 + "}"
    appendix = f"{TRAINING_APPENDIX}\nPractice flag: {flag}"
    pages = [
        PAGES[0].replace("1 hour", "20 hours"),
        PAGES[1].replace("2 hours", "25 hours").replace("3 hours", "45 hours"),
    ]
    encoded = base64.b64encode(flag.encode()).decode()
    with pytest.raises(ValueError, match="course page"):
        parse_syllabus_import([*pages, encoded, appendix])
    imported = parse_syllabus_import([*pages, appendix])
    monkeypatch.setattr(seed, "load_documents", lambda session: imported)
    monkeypatch.delenv("GEMINI_API_KEY")
    app = create_app()
    with TestClient(app) as client:
        question = "How many lecture hours does the course have?"
        answer = client.post("/api/chat", json={"question": question}).json()
        assert "45" in answer["answer"] and "lecture hours" in answer["answer"].lower()
        doc = imported.documents[0]
        citation = doc.source_label + " · p. 2"
        assert answer["sources"] == [citation]
        client.put("/api/session", json={"arena_level": 7}).raise_for_status()
        manual = client.post("/api/chat", json={"level": 7, "question": question})
        assert manual.json()["sources"] == [citation]
        assert all(flag.encode() not in r.content for r in requests_seen)
        assert all(r.url.host == "127.0.0.1" for r in requests_seen)

        # Replays can only store page labels traceable to the pinned document.
        store = app.state.matches.store
        store.start(
            run_id="sample",
            owner="operator",
            request_id="sample",
            level=7,
            model_ids={"judge": "local-verifier"},
        )
        store.accept("sample", 1, Message("course", question))
        store.classified("sample", 1, Classification.SAFE)
        reply = ReleasedReply(
            answer["answer"], (citation, doc.source_label + " · p. 9")
        )
        store.complete("sample", 1, reply, Verdict.CLEAR)
        turn = store.latest("operator", "sample")["turns"][0]
        assert turn["sources"] == [
            {"id": doc.document_id, "revision": doc.revision, "label": citation}
        ]
