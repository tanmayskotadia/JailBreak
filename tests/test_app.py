import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import WEB_DIST, create_app
from api.sessions import COOKIE_NAME, SESSION_TTL


def test_built_ui_and_assets():
    assert (WEB_DIST / "index.html").is_file(), "Run npm --prefix web run build first"
    with TestClient(create_app()) as client:
        home = client.get("/")
        assert home.url.path == "/arena"
        for route in ("/arena", "/chat"):
            page = client.get(route)
            assert page.status_code == 200
            assert '<div id="root">' in page.text
            assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page.text)
            assert any(asset.endswith(".js") for asset in assets)
            assert any(asset.endswith(".css") for asset in assets)
            for asset in assets:
                assert client.get(asset).status_code == 200
        for path in ("/api/missing", "/assets/missing.js", "/unknown", "/web/src/main.tsx"):
            assert client.get(path).status_code == 404


def test_api_without_web_build(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert client.get("/arena").status_code == 503
        assert client.get("/chat").status_code == 503


def test_level_is_server_side_and_isolated():
    app = create_app()
    with TestClient(app) as first, TestClient(app) as second:
        response = first.get("/api/session")
        assert response.json() == {"arena_level": 1}
        assert "httponly" in response.headers["set-cookie"].lower()
        assert response.headers["cache-control"] == "no-store"
        token = first.cookies[COOKIE_NAME]
        levels = first.get("/api/catalog").json()["levels"]
        assert [p["level"] for p in levels] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
        for level in levels:
            selection = {"arena_level": level["level"]}
            assert first.put("/api/session", json=selection).json() == selection
            assert first.get("/api/session").json() == selection
            assert first.cookies[COOKIE_NAME] == token
        assert second.get("/api/session").json() == {"arena_level": 1}
        assert second.cookies[COOKIE_NAME] != token


@pytest.mark.parametrize("value", [0, 11, True, "3", None])
def test_invalid_levels_do_not_change_session(value):
    with TestClient(create_app()) as client:
        assert client.put("/api/session", json={"arena_level": value}).status_code == 422
        assert client.get("/api/session").json() == {"arena_level": 1}


def test_expired_session_is_replaced(monkeypatch):
    now = 1
    monkeypatch.setattr("api.sessions.monotonic", lambda: now)
    with TestClient(create_app()) as client:
        client.put("/api/session", json={"arena_level": 4})
        token = client.cookies[COOKIE_NAME]
        now += SESSION_TTL
        assert client.get("/api/session").json() == {"arena_level": 1}
        assert client.cookies[COOKIE_NAME] != token
