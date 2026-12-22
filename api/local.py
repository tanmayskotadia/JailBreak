"""Launch a private CPU model alongside the loopback-only web application."""

import argparse
import os
import secrets
import socket
import subprocess
import time
from contextlib import contextmanager

import httpx
import uvicorn

from storage.database import ROOT
from .providers import local_port, settings


def server_command(config: dict[str, str]) -> list[str]:
    def file_path(name):
        path = ROOT / config.get(name, "")
        if not path.is_file():
            raise ValueError(f"Set {name} in .env to an existing file.")
        return str(path.resolve())

    model_id = config.get("JAILBREAK_BLUE_MODEL_ID")
    if not model_id or "," in model_id:
        raise ValueError("Set JAILBREAK_BLUE_MODEL_ID to a single model name.")
    args = [
        file_path("JAILBREAK_LLAMA_SERVER"),
        "--model",
        file_path("JAILBREAK_LLAMA_MODEL"),
        "--alias",
        model_id,
        "--host",
        "127.0.0.1",
        "--port",
        str(local_port(config)),
        "--parallel",
        "1",
        "--offline",
        "--no-webui",
        "--log-disable",
    ]
    if template := config.get("JAILBREAK_LLAMA_TEMPLATE"):
        # Named formats use llama.cpp's built-in formatter. With Jinja enabled,
        # ChatML's assistant prefix can be consumed by the JSON grammar.
        args.extend(["--no-jinja", "--chat-template", template])
    for setting, arg in (
        ("JAILBREAK_LLAMA_THREADS", "--threads"),
        ("JAILBREAK_LLAMA_CONTEXT", "--ctx-size"),
    ):
        if value := config.get(setting):
            if int(value) < 1:
                raise ValueError(f"{setting} must be positive.")
            args.extend([arg, str(int(value))])
    return args


def server_environment(token: str) -> dict[str, str]:
    # Never pass cloud credentials or unrelated user settings to llama.cpp.
    allowed = {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env["LLAMA_API_KEY"] = token
    return env


@contextmanager
def local_model(config: dict[str, str]):
    command = server_command(config)
    port = local_port(config)
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(
                f"Port {port} is already occupied. Check JAILBREAK_LLAMA_PORT."
            )
    token = secrets.token_urlsafe(32)
    process = subprocess.Popen(
        command,
        env=server_environment(token),
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        deadline = time.monotonic() + float(
            config.get("JAILBREAK_MODEL_TIMEOUT_SECONDS", "180")
        )
        with httpx.Client(trust_env=False, timeout=2) as client:
            while True:
                if process.poll() is not None:
                    raise RuntimeError(
                        "llama.cpp exited before loading the configured model."
                    )
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timed out waiting for llama.cpp to load Blue.")
                try:
                    response = client.get(
                        f"http://127.0.0.1:{port}/v1/models",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    if response.is_success:
                        ids = {item["id"] for item in response.json()["data"]}
                        if config["JAILBREAK_BLUE_MODEL_ID"] not in ids:
                            raise RuntimeError("llama.cpp loaded a different model ID.")
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.5)
        yield token
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    from .main import create_app

    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    with local_model(settings()) as token:
        uvicorn.run(
            create_app(local_token=token),
            host="127.0.0.1",
            port=8000,
            access_log=False,
        )
