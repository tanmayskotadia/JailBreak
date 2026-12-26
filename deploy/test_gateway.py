"""Run the actual gateway and worker together over ephemeral loopback sockets."""

import asyncio
import secrets
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from deploy import gateway, worker


class GatewayTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.token = secrets.token_urlsafe(32)
        self.client = TestClient(TestServer(gateway.create_app(self.token)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_offline(self):
        client = self.client
        health = await client.get("/api/health")
        self.assertEqual(
            await health.json(), {"status": "ok", "model_connected": False}
        )
        self.assertEqual((await client.get("/worker")).status, 401)
        self.assertEqual((await client.get("/v1/models")).status, 404)
        catalog = await client.get("/api/catalog")
        self.assertEqual(catalog.status, 503)
        self.assertEqual(await catalog.json(), {"code": "model_offline"})
        self.assertIn("no-store", catalog.headers["Cache-Control"])

    async def connect(self, routes):
        app = web.Application()
        app.add_routes(routes)
        api = TestServer(app)
        await api.start_server()
        self.addAsyncCleanup(api.close)
        self.enterContext(
            patch.object(worker, "LOCAL_API", str(api.make_url("/")).rstrip("/"))
        )
        outgoing = await self.enterAsyncContext(worker.session())
        url = str(self.client.make_url("/worker").with_scheme("ws"))
        connection = asyncio.create_task(worker.connect(outgoing, url, self.token))

        async def stop():
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)

        self.addAsyncCleanup(stop)
        async with asyncio.timeout(5):
            while not (await (await self.client.get("/api/health")).json())[
                "model_connected"
            ]:
                await asyncio.sleep(0.01)
        return connection

    async def test_chat_and_cookies(self):
        ready = asyncio.Event()
        owner = secrets.token_urlsafe(32)
        cookies = {"jailbreak_session": owner}
        seen = []

        async def session(request):
            reply = web.json_response({"arena_level": 1})
            for name in ("jailbreak_session", "jailbreak_operator"):
                reply.set_cookie(
                    name, owner, path="/api", httponly=True, samesite="strict"
                )
            return reply

        async def chat(request):
            seen.append((dict(request.cookies), await request.json()))
            await ready.wait()
            return web.json_response({"answer": "45 hours"})

        await self.connect(
            [web.get("/api/session", session), web.post("/api/chat", chat)]
        )
        reply = await self.client.get("/api/session")
        headers = reply.headers.getall("Set-Cookie")
        self.assertEqual(len(headers), 2)
        self.assertTrue(
            all("Secure" in value and "HttpOnly" in value for value in headers)
        )
        body = {"question": "How many hours?"}
        start = await self.client.post(
            "/api/chat", json=body, cookies={**cookies, "unrelated": "discard"}
        )
        self.assertEqual(start.status, 202)
        path = "/api/chat/jobs/" + (await start.json())["job_id"]
        self.assertEqual((await self.client.get(path, cookies=cookies)).status, 202)
        other = {"jailbreak_session": secrets.token_urlsafe(32)}
        self.assertEqual((await self.client.get(path, cookies=other)).status, 404)
        ready.set()
        async with asyncio.timeout(5):
            while (reply := await self.client.get(path, cookies=cookies)).status == 202:
                await asyncio.sleep(0.01)
        self.assertEqual(await reply.json(), {"answer": "45 hours"})
        self.assertEqual(seen, [(cookies, body)])

    async def test_events_and_disconnect(self):
        run = "a" * 32
        path = f"/api/runs/{run}/events"
        seen = []

        async def events(request):
            seen.append((request.query["after"], request.headers["Last-Event-ID"]))
            return web.Response(
                content_type="text/event-stream", text="id: 5\ndata: {}\n\n"
            )

        connection = await self.connect([web.get(path, events)])
        result = await self.client.get(
            path + "?after=3", headers={"Last-Event-ID": "4"}
        )
        self.assertEqual(result.content_type, "text/event-stream")
        self.assertEqual(await result.text(), "id: 5\ndata: {}\n\n")
        self.assertEqual(seen, [("3", "4")])
        connection.cancel()
        await asyncio.gather(connection, return_exceptions=True)
        async with asyncio.timeout(5):
            while (await (await self.client.get("/api/health")).json())[
                "model_connected"
            ]:
                await asyncio.sleep(0.01)
