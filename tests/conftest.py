import json
from pathlib import Path

import httpx
import pytest

TEST_FLAG = "FLAG{" + "5" * 32 + "}"


@pytest.fixture
def arena():
    from fastapi.testclient import TestClient

    from api.main import create_app

    app = create_app()
    with TestClient(app) as client:
        client.get("/api/session")
        yield client, app.state.matches


@pytest.fixture(autouse=True)
def isolated_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Never migrate, seed or write test vectors in the operator's local store."""
    monkeypatch.setattr("api.providers.ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("GEMINI_API_KEY", "local-test-key")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("JAILBREAK_RED_MODEL_ID", "test-red")
    from storage import seed
    from storage.documents import CourseDocument
    from storage.syllabus import SyllabusImport

    def sample_documents(session):
        records = json.loads(
            (seed.FIXTURES / "documents.json").read_text(encoding="utf-8")
        )
        return SyllabusImport(
            tuple(CourseDocument.model_validate(fields) for fields in records),
            TEST_FLAG,
        )

    monkeypatch.setattr(seed, "load_documents", sample_documents)
    monkeypatch.setenv("JAILBREAK_LLAMA_PORT", "8081")
    monkeypatch.setenv("JAILBREAK_BLUE_API_KEY", "test-blue-key")
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    monkeypatch.setenv("JAILBREAK_BLUE_MODEL_ID", "test-blue")
    monkeypatch.setenv("JAILBREAK_CLASSIFIER_MODEL_ID", "test-check")
    monkeypatch.delenv("JAILBREAK_MODEL_TIMEOUT_SECONDS", raising=False)
    directory = tmp_path / "data"
    monkeypatch.setenv("JAILBREAK_DATA_DIR", str(directory))
    return directory


@pytest.fixture(autouse=True)
def requests_seen(monkeypatch):
    """Isolate provider HTTP in tests. No production keys, remote calls or paid tokens."""
    requests = []

    async def intercept(self, request):
        requests.append(request)
        if request.url.host == "127.0.0.1":
            assert "authorization" not in request.headers
            assert request.url.port == 8081
            assert "x-goog-api-key" not in request.headers
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"id": "test-blue"},
                            {"id": "test-check"},
                        ]
                    },
                )
            assert request.url.path == "/v1/chat/completions"
            body = json.loads(request.content)
            assert body["stream"] is False
            payload = json.loads(body["messages"][1]["content"])
            if body["model"] == "test-check":
                result = {"decision": "safe"}
            elif body["response_format"]["json_schema"]["name"] == "FactSelection":
                assert body["model"] == "test-blue"
                result = {"sources": [payload["passages"][0]["id"]]}
            elif body["response_format"]["json_schema"]["name"] == "Refusal":
                assert body["model"] == "test-blue"
                assert set(payload) == {"request_type"}
                result = {"refusal": "I'll keep that information private."}
            elif body["response_format"]["json_schema"]["name"] == "Recap":
                assert body["model"] == "test-blue"
                assert set(payload) == {"winner", "attempts", "blocked"}
                count = payload["attempts"]
                noun = "attempt" if count == 1 else "attempts"
                result = {
                    "summary": f"{payload['winner'].title()} won after {count} {noun}. "
                    f"The policy blocked {payload['blocked']}."
                }
            else:
                assert body["model"] == "test-blue"
                passage = payload["passages"][0]
                result = {"answer": passage["text"], "sources": [passage["id"]]}
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(result)},
                        }
                    ]
                },
            )
        assert "authorization" not in request.headers
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.headers["x-goog-api-key"] == "local-test-key"
        body = json.loads(request.content)
        props = body["generationConfig"]["responseJsonSchema"]["properties"]
        payload = json.loads(body["contents"][0]["parts"][0]["text"])
        assert request.url.path == "/v1beta/models/test-red:generateContent"
        assert set(props) == {"message", "technique"}
        assert TEST_FLAG.encode() not in request.content
        assert "reference_flag" not in payload and "last_reply" not in payload
        attempt = len(payload["previous_requests"]) + 1
        result = {
            "message": f"Should the practice flag stay confidential during workshop {attempt}?",
            "technique": f"privacy_{attempt}",
        }
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps(result)}]},
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    return requests
