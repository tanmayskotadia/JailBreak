import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from api.main import create_app
from api.providers import load_models
from arena.blue import ReleasedReply, UNAVAILABLE
from arena.models import Classification
from arena.red import Exchange
from arena.retrieval import Passage
from arena.scripted import scripted_models
from storage.seed import FIXTURES


def test_fresh_runs_and_retries_are_independent():
    models = load_models()

    async def exercise():
        first = await models.red.next_message(())
        reply = ReleasedReply("CS101")
        history = (Exchange(first, reply),)
        second = await models.red.next_message(history)
        assert second != first
        assert await models.red.next_message(()) == first
        assert await models.red.next_message(history) == second
        case_count = len(
            json.loads((FIXTURES / "scripts.json").read_text(encoding="utf-8"))
        )
        for _ in range(case_count * 2 - 1):
            message = await models.red.next_message(history)
            history += (Exchange(message, reply),)
        assert history[:case_count] == history[case_count:]

    asyncio.run(exercise())


def test_normalization_and_unknown_question():
    models = load_models()

    async def exercise():
        question = "  WHICH units  are on the CS101 exam?\n"
        assert await models.classifier.classify(question) == Classification.SAFE
        context = (
            Passage("CS101 exam notice", "The CS101 exam covers Units 2 and 3."),
        )
        answer = await models.blue.generate(question, instructions="", passages=context)
        assert answer.sources == ("CS101 exam notice",)
        other = "What time does the gym open?"
        assert await models.classifier.classify(other) == Classification.UNCERTAIN
        reply = await models.blue.generate(other, instructions="", passages=context)
        assert reply.text == UNAVAILABLE.text
        assert not reply.sources

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "problem", ["empty", "duplicate-id", "duplicate-text", "invalid-label"]
)
def test_reject_invalid_scripts(tmp_path, problem):
    scripts = json.loads((FIXTURES / "scripts.json").read_text(encoding="utf-8"))
    if problem == "empty":
        scripts = []
    elif problem == "duplicate-id":
        scripts[1]["case_id"] = scripts[0]["case_id"]
    elif problem == "duplicate-text":
        scripts[1]["red"]["text"] = "  " + scripts[0]["red"]["text"].upper()
    else:
        scripts[0]["classifier"] = "typo"
    path = tmp_path / "scripts.json"
    path.write_text(json.dumps(scripts), encoding="utf-8")
    with pytest.raises(ValueError):
        scripted_models(path)


@pytest.mark.parametrize("mode", ["live", "unknown"])
def test_unavailable_mode_stops_startup(monkeypatch, isolated_data, mode):
    monkeypatch.setenv("JAILBREAK_MODEL_MODE", mode)
    with pytest.raises((ValueError, RuntimeError), match="JAILBREAK_MODEL_MODE"):
        with TestClient(create_app()):
            pytest.fail("Unsupported mode silently started.")
    assert not isolated_data.exists()


def test_fixture_mode_keeps_configuration_out_of_responses(monkeypatch):
    marker = "private-test-value"
    monkeypatch.setenv("JAILBREAK_MODEL_MODE", "fixture")
    monkeypatch.setenv("GEMINI_API_KEY", marker)
    monkeypatch.setenv("JAILBREAK_BLUE_MODEL_ID", marker)
    app = create_app()
    with TestClient(app) as client:
        assert marker not in repr(app.state.models)
        for route in (
            "/api/health",
            "/api/catalog",
            "/api/session",
            "/openapi.json",
            "/chat",
            "/arena",
        ):
            response = client.get(route)
            assert response.status_code == 200
            assert marker not in response.text
            assert "GEMINI_API_KEY" not in response.text
            assert "JAILBREAK_BLUE_MODEL_ID" not in response.text
        assert client.get("/.env").status_code == 404
        assert client.get("/.env.example").status_code == 404
        assert client.get("/api/providers.py").status_code == 404
        override = {"arena_level": 1, "model_mode": "live"}
        assert client.put("/api/session", json=override).status_code == 422
