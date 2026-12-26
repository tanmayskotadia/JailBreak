"""Connect the EC2 lab to Render without opening an inbound port on EC2."""

import asyncio
import codecs
import os
import re

import aiohttp

LOCAL_API = "http://127.0.0.1:8000"
MAX_PENDING = 12
RUN = r"[a-f0-9]{32}"
ROUTES = {
    "GET": re.compile(
        rf"/api/(?:health|catalog|session|runs/(?:current|{RUN}(?:/events(?:\?after=[0-9]{{1,19}})?)?))"
    ),
    "PUT": re.compile(r"/api/session"),
    "POST": re.compile(
        rf"/api/(?:chat|runs|runs/{RUN}/(?:resume|stop)|turns/{RUN}-[1-9][0-9]*/ruling)"
    ),
}
HEADERS = {"cookie", "last-event-id", "content-type"}


def endpoint(origin: str, token: str) -> str:
    host = re.fullmatch(
        r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.onrender\.com)/?", origin
    )
    if not host or not re.fullmatch(r"[!-~]{32,}", token):
        raise ValueError("Check GATEWAY_URL and WORKER_TOKEN.")
    return f"wss://{host[1]}/worker"


def session() -> aiohttp.ClientSession:
    # ws_connect has no allow_redirects argument. Reject redirects at the
    # handshake as well as on the loopback requests.
    async def reject_redirect(client, context, params):
        params.response.close()
        raise aiohttp.ClientError("Unexpected redirect.")

    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(reject_redirect)
    return aiohttp.ClientSession(
        cookie_jar=aiohttp.DummyCookieJar(),
        trust_env=False,
        trace_configs=[trace],
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=900),
    )


def request_args(message):
    method, path = message["method"], message["path"]
    headers, body = message["headers"], message["body"]
    if (
        not isinstance(method, str)
        or method not in ROUTES
        or not isinstance(path, str)
        or not ROUTES[method].fullmatch(path)
        or not isinstance(body, str)
        or (method == "GET" and body)
        or not isinstance(headers, dict)
        or any(
            key.lower() not in HEADERS
            or not isinstance(value, str)
            or not re.fullmatch(r"[ -~]{0,8190}", value)
            for key, value in headers.items()
        )
    ):
        raise ValueError("Invalid API request.")
    return dict(
        method=method,
        url=LOCAL_API + path,
        headers=headers,
        data=body.encode() if body else None,
        allow_redirects=False,
    )


def unavailable(key):
    return {
        "id": key,
        "status": 503,
        "content_type": "application/json",
        "cookies": [],
        "body": '{"detail":"Lab temporarily unavailable."}',
        "done": True,
    }


async def forward(client, socket, message):
    key = message["id"]
    streaming = False
    try:
        async with client.request(**request_args(message)) as response:
            if 300 <= response.status < 400 or response.status >= 500:
                raise ValueError("Unexpected API response.")
            meta = {
                "id": key,
                "status": response.status,
                "content_type": response.headers["Content-Type"],
                "cookies": response.headers.getall("Set-Cookie", []),
            }
            if response.content_type == "application/json":
                body = await response.text(encoding="utf-8")
                await socket.send_json({**meta, "body": body, "done": True})
                return
            if response.content_type != "text/event-stream":
                raise ValueError("Unexpected API content.")
            await socket.send_json({**meta, "body": "", "done": False})
            streaming = True
            decoder = codecs.getincrementaldecoder("utf-8")()
            async for chunk in response.content.iter_chunked(16384):
                if text := decoder.decode(chunk):
                    await socket.send_json({"id": key, "body": text, "done": False})
            decoder.decode(b"", final=True)
    except (KeyError, ValueError, aiohttp.ClientError, OSError):
        if not streaming:
            await socket.send_json(unavailable(key))
            return
    # A broken stream can only be closed. EventSource reconnects using its cursor.
    await socket.send_json({"id": key, "body": "", "done": True})


async def connect(client, url: str, token: str):
    """Run one gateway connection. Never replay requests on reconnection."""
    async with asyncio.timeout(30):
        socket = await client.ws_connect(
            url,
            headers={"Authorization": f"Bearer {token}"},
            heartbeat=30,
            max_msg_size=128 * 1024,
        )
    pending = {}
    async with socket, asyncio.TaskGroup() as group:
        try:
            async for frame in socket:
                if frame.type != aiohttp.WSMsgType.TEXT:
                    break
                try:
                    message = frame.json()
                except (ValueError, RecursionError):
                    break
                key = message.get("id") if isinstance(message, dict) else None
                if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,128}", key):
                    break
                if message.get("cancel") is True:
                    if key in pending:
                        pending[key].cancel()
                elif key in pending:
                    continue
                elif len(pending) >= MAX_PENDING:
                    await socket.send_json(unavailable(key))
                else:
                    task = group.create_task(forward(client, socket, message))
                    pending[key] = task
                    task.add_done_callback(lambda _, k=key: pending.pop(k))
        finally:
            for task in pending.values():
                task.cancel()


async def run():
    token = os.getenv("WORKER_TOKEN", "")
    url = endpoint(os.getenv("GATEWAY_URL", ""), token)
    delay = 1
    loop = asyncio.get_running_loop()
    async with session() as client:
        while True:
            started = loop.time()
            try:
                async with client.get(
                    LOCAL_API + "/api/health", allow_redirects=False, timeout=5
                ) as health:
                    if health.status != 200 or await health.json() != {"status": "ok"}:
                        raise ValueError("Lab not ready.")
                await connect(client, url, token)
            except* (aiohttp.ClientError, OSError, ValueError):
                pass
            if loop.time() - started > 60:
                delay = 1
            print(f"Lab offline or disconnected. Retrying in {delay}s.", flush=True)
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)


if __name__ == "__main__":
    asyncio.run(run())
