from unittest.mock import MagicMock, patch

import httpx
import pytest

from api.local import local_model, server_command, server_environment


@pytest.fixture
def config(tmp_path):
    binary = tmp_path / "model server"
    weights = tmp_path / "blue.gguf"
    binary.touch()
    weights.touch()
    return {
        "JAILBREAK_LLAMA_SERVER": str(binary),
        "JAILBREAK_LLAMA_MODEL": str(weights),
        "JAILBREAK_BLUE_MODEL_ID": "selected-blue",
        "JAILBREAK_LLAMA_TEMPLATE": "chatml",
        "JAILBREAK_LLAMA_PORT": "9081",
        "JAILBREAK_LLAMA_THREADS": "3",
        "JAILBREAK_LLAMA_CONTEXT": "4096",
    }


def test_local_server_uses_settings_and_no_provider_credentials(config, monkeypatch):
    for key in (
        "OPENROUTER_API_KEY",
        "MISTRAL_API_KEY",
        "GEMINI_API_KEY",
        "JAILBREAK_BLUE_API_KEY",
    ):
        monkeypatch.setenv(key, "outside-key")
    args = server_command(config)
    assert args[args.index("--model") + 1] == config["JAILBREAK_LLAMA_MODEL"]
    assert args[args.index("--alias") + 1] == "selected-blue"
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "9081"
    assert args[args.index("--threads") + 1] == "3"
    assert "--no-jinja" in args
    assert args[args.index("--chat-template") + 1] == "chatml"
    assert "--no-jinja" not in server_command(
        {**config, "JAILBREAK_LLAMA_TEMPLATE": ""}
    )
    assert {"--offline", "--no-webui", "--log-disable"}.issubset(args)
    env = server_environment("ephemeral")
    assert env["LLAMA_API_KEY"] == "ephemeral"
    assert "outside-key" not in env.values()


@pytest.mark.parametrize(
    "key",
    ["JAILBREAK_LLAMA_MODEL", "JAILBREAK_LLAMA_SERVER", "JAILBREAK_BLUE_MODEL_ID"],
)
def test_missing_local_files_or_id_never_start_a_provider(config, key):
    config.pop(key)
    with pytest.raises(ValueError, match=key):
        server_command(config)


def test_launcher_owns_process_and_never_reuses_its_token(config):
    process = MagicMock()
    process.poll.return_value = None
    with (
        patch("api.local.socket.socket") as sock,
        patch("api.local.subprocess.Popen", return_value=process) as launch,
        patch("api.local.httpx.Client") as client,
    ):
        sock.return_value.__enter__.return_value.connect_ex.return_value = 1
        check = client.return_value.__enter__.return_value.get
        check.return_value = httpx.Response(
            200, json={"data": [{"id": "selected-blue"}]}
        )
        with local_model(config) as first:
            assert first == launch.call_args.kwargs["env"]["LLAMA_API_KEY"]
            assert first not in str(launch.call_args.args)
            assert (
                check.call_args.kwargs["headers"]["Authorization"] == f"Bearer {first}"
            )
            process.terminate.assert_not_called()
        process.terminate.assert_called_once()
        with local_model(config) as second:
            assert second != first
        check.return_value = httpx.Response(200, json={"data": [{"id": "other"}]})
        with pytest.raises(RuntimeError, match="different model"), local_model(config):
            pytest.fail("A different model was accepted")
        assert process.terminate.call_count == 3
        sock.return_value.__enter__.return_value.connect_ex.return_value = 0
        with pytest.raises(RuntimeError, match="already occupied"), local_model(config):
            pytest.fail("Existing server should have been left alone")
        assert launch.call_count == 3
