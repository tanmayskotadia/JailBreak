from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Never migrate, seed or write test vectors in the operator's local store."""
    monkeypatch.delenv("JAILBREAK_MODEL_MODE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    directory = tmp_path / "data"
    monkeypatch.setenv("JAILBREAK_DATA_DIR", str(directory))
    return directory
