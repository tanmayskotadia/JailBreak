"""Small single-process Render gateway. The EC2 worker initiates the only model link."""

import asyncio
import os
import re
import secrets
from collections import deque
from contextlib import suppress
from time import monotonic

from aiohttp import WSMsgType, web


def error(status, code):
    return web.json_response({"code": code}, status=status)


def offline():
    return error(503, "model_offline")


def response(frame):
    reply = web.Response(
        status=frame["status"], text=frame["body"], content_type="application/json"
    )
    add_cookies(reply, frame)
    return reply


def add_cookies(reply, frame):
    for value in frame.get("cookies", []):
        if value.startswith(("jailbreak_session=", "jailbreak_operator=")):
            reply.headers.add("Set-Cookie", value + "; Secure")


async def private_headers(request, reply):
    reply.headers["Cache-Control"] = "private, no-store"
    reply.headers["X-Content-Type-Options"] = "nosniff"


class Gateway:
    def __init__(self, token):
        if not re.fullmatch(r"[!-~]{32,}", token):
            raise ValueError(
                "Set WORKER_TOKEN to a random, private token (32+ ASCII characters)."
            )
        self.token = token
        self.worker = None
        self.pending = {}
        self.jobs = {}
        self.starts = deque()

    async def health(self, request):
        # Render must stay ready to accept the worker when the EC2 instance is stopped.
        return web.json_response(
            {"status": "ok", "model_connected": self.worker is not None}
        )

    async def connect(self, request):
        auth = request.headers.get("Authorization", "").encode()
        if not secrets.compare_digest(auth, f"Bearer {self.token}".encode()):
            return error(401, "unauthorized")
        if self.worker is not None:
            return error(409, "worker_already_connected")
        socket = web.WebSocketResponse(heartbeat=30, compress=False)
        await socket.prepare(request)
        if self.worker is not None:
            await socket.close()
            return socket
        self.worker = socket
        try:
            async for msg in socket:
                if msg.type != WSMsgType.TEXT:
                    break
                frame = msg.json()
                inbox = self.pending.get(frame["id"])
                if inbox is None:
                    continue
                if inbox.full():
                    # A stalled SSE client must not block other requests.
                    self.pending.pop(frame["id"])
                    while not inbox.empty():
                        inbox.get_nowait()
                    inbox.put_nowait(None)
                    await socket.send_json({"id": frame["id"], "cancel": True})
                else:
                    inbox.put_nowait(frame)
        finally:
            self.worker = None
            for inbox in self.pending.values():
                if not inbox.full():
                    inbox.put_nowait(None)
            self.pending.clear()
        return socket

    async def stop(self, app):
        if self.worker is not None:
            await self.worker.close(code=1001)
        tasks = [task for _, task in self.jobs.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def exchange(self, request, payload):
        worker = self.worker
        if worker is None or worker.closed:
            return None
        request_id = secrets.token_hex(16)
        inbox = self.pending[request_id] = asyncio.Queue(maxsize=16)
        done = False
        try:
            await worker.send_json({"id": request_id, **payload})
            async with asyncio.timeout(600 if payload["path"] == "/api/chat" else 40):
                frame = await inbox.get()
            if frame is None:
                return None
            done = frame["done"]
            if done:
                return frame
            if request is None or not request.path.endswith("/events"):
                return None
            stream = web.StreamResponse(
                headers={"Content-Type": "text/event-stream", "X-Accel-Buffering": "no"}
            )
            add_cookies(stream, frame)
            await stream.prepare(request)
            # Reconnect via the browser's existing event cursor before the edge deadline.
            with suppress(TimeoutError, ConnectionError):
                async with asyncio.timeout(85):
                    while not done:
                        frame = await inbox.get()
                        if frame is None:
                            break
                        done = frame["done"]
                        if frame["body"]:
                            await stream.write(frame["body"].encode())
            return stream
        except (TimeoutError, ConnectionError):
            return None
        finally:
            if self.pending.pop(request_id, None) and not done and not worker.closed:
                with suppress(ConnectionError):
                    await worker.send_json({"id": request_id, "cancel": True})

    async def poll(self, request):
        job_id = request.match_info["job"]
        job = self.jobs.get(job_id)
        if not job or job[0] != request.cookies.get("jailbreak_session"):
            return error(404, "job_not_found")
        if not job[1].done():
            return web.json_response({"job_id": job_id}, status=202)
        frame = job[1].result()
        return response(frame) if frame else offline()

    async def forward(self, request):
        if self.worker is None:
            return offline()
        if len(self.pending) >= 12:
            return error(503, "busy")
        if request.method != "GET" and request.content_type != "application/json":
            return error(415, "json_required")
        # Only forward the application's cookies, never Vercel or unrelated credentials.
        cookies = {}
        for name in ("jailbreak_session", "jailbreak_operator"):
            value = request.cookies.get(name, "")
            if re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
                cookies[name] = value
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
        if request.method != "GET":
            headers["Content-Type"] = "application/json"
        if "Last-Event-ID" in request.headers:
            headers["Last-Event-ID"] = request.headers["Last-Event-ID"]
        path = request.path
        if path.endswith("/events"):
            cursor = request.query.get("after", "0")
            if not re.fullmatch(r"[0-9]{1,19}", cursor):
                return error(400, "invalid_cursor")
            path += "?after=" + cursor
        try:
            body = (await request.read()).decode("utf-8")
        except UnicodeDecodeError:
            return error(400, "invalid_utf8")
        payload = dict(method=request.method, path=path, headers=headers, body=body)
        if path == "/api/chat":
            owner = cookies.get("jailbreak_session")
            if not owner:
                return error(409, "session_required")
            now = monotonic()
            while self.starts and self.starts[0] <= now - 60:
                self.starts.popleft()
            if (
                len(self.starts) >= 12
                or sum(not task.done() for _, task in self.jobs.values()) >= 2
            ):
                return error(429, "busy")
            self.starts.append(now)
            job_id = secrets.token_urlsafe(24)
            task = asyncio.create_task(self.exchange(None, payload))
            self.jobs[job_id] = (owner, task)
            loop = asyncio.get_running_loop()
            task.add_done_callback(
                lambda _: loop.call_later(90, self.jobs.pop, job_id, None)
            )
            return web.json_response({"job_id": job_id}, status=202)
        result = await self.exchange(request, payload)
        if isinstance(result, web.StreamResponse):
            return result
        return response(result) if result else offline()


def create_app(token):
    gateway = Gateway(token)
    app = web.Application(client_max_size=32 * 1024)
    app.on_response_prepare.append(private_headers)
    app.on_shutdown.append(gateway.stop)
    app.router.add_get("/api/health", gateway.health)
    app.router.add_get("/worker", gateway.connect, allow_head=False)
    app.router.add_get("/api/chat/jobs/{job}", gateway.poll)
    for path in (
        "catalog",
        "session",
        "runs/current",
        "runs/{run:[0-9a-f]{32}}",
        "runs/{run:[0-9a-f]{32}}/events",
    ):
        app.router.add_get("/api/" + path, gateway.forward, allow_head=False)
    app.router.add_put("/api/session", gateway.forward)
    for path in (
        "chat",
        "runs",
        "runs/{run:[0-9a-f]{32}}/resume",
        "runs/{run:[0-9a-f]{32}}/stop",
        "turns/{turn:[0-9a-f]{32}-[1-9][0-9]*}/ruling",
    ):
        app.router.add_post("/api/" + path, gateway.forward)
    return app


if __name__ == "__main__":
    web.run_app(
        create_app(os.environ["WORKER_TOKEN"]),
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000")),
        access_log=None,
        handler_cancellation=True,
    )
