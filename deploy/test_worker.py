"""Loopback-only protocol tests. No AWS account, model or gateway is required."""

import asyncio
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from deploy import worker

TOKEN = "x" * 32
RUN = "a" * 32


def request(path="/api/session", method="GET", key="1", **extra):
    return dict(id=key, path=path, method=method, headers={}, body="") | extra


class Validation(unittest.TestCase):
    def test_configuration(self):
        origin = "https://demo-1.onrender.com"
        self.assertEqual(
            worker.endpoint(origin, TOKEN), "wss://demo-1.onrender.com/worker"
        )
        for bad in (
            "http://demo.onrender.com",
            "https://user@demo.onrender.com",
            origin + ".invalid",
            origin + "/custom",
            origin + "?other=1",
        ):
            with self.assertRaises(ValueError):
                worker.endpoint(bad, TOKEN)
        for bad in ("short", TOKEN + "\r\n"):
            with self.assertRaises(ValueError):
                worker.endpoint(origin, bad)

    def test_exact_routes_and_headers(self):
        for message in (
            request("https://example.invalid/api/session"),
            request("//example.invalid/api/session"),
            request("/api/runs/../docs"),
            request("/api/runs/%2e%2e/docs"),
            request("/api/chat", "GET"),
            request("/api/session", "DELETE"),
            request(f"/api/runs/{RUN}/events?after=1&other=2"),
            request(headers={"Host": "other"}),
            request(headers={"Cookie": "invalid\nvalue"}),
        ):
            with self.assertRaises(ValueError):
                worker.request_args(message)
        path = f"/api/turns/{RUN}-10/ruling"
        self.assertEqual(
            worker.request_args(request(path, "POST"))["url"], worker.LOCAL_API + path
        )


class Worker(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connected = asyncio.get_running_loop().create_future()
        self.finished = asyncio.Event()
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

        async def gateway(req):
            if req.headers.get("Authorization") != f"Bearer {TOKEN}":
                raise web.HTTPUnauthorized()
            socket = web.WebSocketResponse()
            await socket.prepare(req)
            self.connected.set_result(socket)
            await self.finished.wait()
            return socket

        async def api(req):
            self.calls.append(req.path_qs)
            if req.path == "/api/catalog":
                raise web.HTTPFound("/unexpected")
            if req.path == "/api/chat":
                self.blocked.set()
                await self.release.wait()
            if req.path.endswith("/events"):
                stream = web.StreamResponse(
                    headers={"Content-Type": "text/event-stream"}
                )
                await stream.prepare(req)
                cursor = req.headers["Last-Event-ID"]
                data = f"id: {cursor}\ndata: café\n\n".encode()
                await stream.write(data[:-3])
                await stream.write(data[-3:])
                return stream
            reply = web.json_response(
                [
                    req.headers.get("Cookie"),
                    req.headers.get("Authorization"),
                    await req.text(),
                ]
            )
            reply.headers.add("Set-Cookie", "a=one; HttpOnly")
            reply.headers.add("Set-Cookie", "b=two; HttpOnly")
            return reply

        app = web.Application()
        app.router.add_get("/worker", gateway)
        app.router.add_route("*", "/{path:.*}", api)
        server = await self.enterAsyncContext(TestServer(app))
        base = str(server.make_url("/")).rstrip("/")
        self.enterContext(patch.object(worker, "LOCAL_API", base))
        self.client = await self.enterAsyncContext(worker.session())
        self.task = asyncio.create_task(
            worker.connect(self.client, base.replace("http:", "ws:") + "/worker", TOKEN)
        )
        self.socket = await asyncio.wait_for(self.connected, 3)

    async def asyncTearDown(self):
        self.release.set()
        self.finished.set()
        await asyncio.wait_for(self.task, 3)

    async def receive(self):
        return await asyncio.wait_for(self.socket.receive_json(), 3)

    async def test_json_and_cookie_isolation(self):
        self.assertIsInstance(self.client.cookie_jar, aiohttp.DummyCookieJar)
        headers = {"Cookie": "user=one", "Content-Type": "application/json"}
        await self.socket.send_json(request(method="PUT", headers=headers, body="{}"))
        reply = await self.receive()
        self.assertTrue(reply["done"])
        self.assertEqual(reply["status"], 200)
        self.assertEqual(reply["cookies"], ["a=one; HttpOnly", "b=two; HttpOnly"])
        self.assertEqual(reply["body"], '["user=one", null, "{}"]')
        await self.socket.send_json(request(key="2"))
        self.assertEqual((await self.receive())["body"], '[null, null, ""]')

    async def test_redirects_never_followed(self):
        await self.socket.send_json(request("/api/catalog"))
        self.assertEqual(await self.receive(), worker.unavailable("1"))
        with self.assertRaises(aiohttp.ClientError):
            await worker.connect(self.client, worker.LOCAL_API + "/api/catalog", TOKEN)
        self.assertEqual(self.calls, ["/api/catalog"] * 2)

    async def test_events(self):
        path = f"/api/runs/{RUN}/events?after=4"
        await self.socket.send_json(request(path, headers={"Last-Event-ID": "6"}))
        first = await self.receive()
        self.assertEqual(first["content_type"], "text/event-stream")
        self.assertFalse(first["done"])
        self.assertEqual(first["body"], "")
        data = ""
        while not (part := await self.receive())["done"]:
            data += part["body"]
        self.assertEqual(part, {"id": "1", "body": "", "done": True})
        self.assertEqual(data, "id: 6\ndata: café\n\n")
        self.assertEqual(self.calls, [path])

    async def test_limit_and_cancellation(self):
        with patch.object(worker, "MAX_PENDING", 1):
            await self.socket.send_json(request("/api/chat", "POST"))
            await asyncio.wait_for(self.blocked.wait(), 3)
            await self.socket.send_json(request(key="busy"))
            self.assertEqual(await self.receive(), worker.unavailable("busy"))
            await self.socket.send_json({"id": "1", "cancel": True})
            # Allow the cancelled task's completion callback to release its slot.
            for i in range(5):
                await self.socket.send_json(request(key=str(i + 2)))
                if (await self.receive())["status"] == 200:
                    break
            self.assertEqual(self.calls, ["/api/chat", "/api/session"])
