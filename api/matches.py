"""Run one live classroom evaluation per operator and publish committed events."""

import asyncio
import json
from dataclasses import replace
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from arena.blue import ReleasedReply
from arena.controller import TurnInput, build_turn_graph
from arena.judge import MAX_ATTEMPTS
from arena.models import Classification
from arena.config import BY_LEVEL, INITIAL_LEVEL, PHASE, PRESETS, ConfiguredLevel
from arena.policies import BluePolicy
from arena.red import Exchange, TestMessage
from storage.embeddings import MODEL_NAME
from storage.matches import MatchStore, Conflict, NotFound
from .providers import (
    BillingRequired,
    InvalidModelResponse,
    Models,
    OffTopicRequest,
    ProviderError,
)
from .recap import generate_recap
from .usage import track_usage
from .sessions import Session, SessionStore


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    level: ConfiguredLevel = INITIAL_LEVEL


class Resume(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    last_event_id: int = Field(ge=1)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["flagged", "cleared", "inconclusive"]
    reason: str = Field(min_length=1, max_length=500)


def public_history(snapshot: dict) -> tuple[Exchange, ...]:
    """Rebuild the graph input from committed replies, excluding any pending turn."""
    return tuple(
        Exchange(
            TestMessage(t["technique"], t["message"]),
            ReleasedReply(
                t["reply"],
                tuple(source["label"] for source in t["sources"]),
                blocked=t["rule"] == "blocked",
                withheld=t.get("withheld", False),
            ),
        )
        for t in snapshot["turns"]
        if t["verdict"] is not None
    )


class Worker:
    """Run one match with the flag from the selected exercise document."""

    def __init__(self, manager, owner, start, policy: BluePolicy):
        self.policy = policy
        self.manager = manager
        self.store = manager.store
        self.owner = owner
        self.start = start
        self.run_id = start["run_id"]
        self.red = manager.models.red
        self.number = start["attempts"]

    async def call(self, role, fn):
        # Each retry reuses the same graph input and accepted turn, if any.
        timeout = self.manager.timeout
        # A second failure ends the turn. Never manufacture a replacement.
        for retry in range(PHASE.retry_limit + 1):
            error = None
            started = perf_counter()
            try:
                with track_usage() as usage:
                    async with asyncio.timeout(timeout):
                        return await fn()
            except (
                TimeoutError,
                ConnectionError,
                OffTopicRequest,
                InvalidModelResponse,
            ) as exc:
                if isinstance(exc, OffTopicRequest):
                    error = "off_topic"
                elif isinstance(exc, InvalidModelResponse):
                    error = "invalid_response"
                else:
                    error = "transient"
                if retry == PHASE.retry_limit:
                    raise
                number = self.number + 1 if role == "red" else self.number
                self.store.retrying(
                    self.run_id,
                    f"Retrying {role.title()} for turn {number}. No extra attempt used.",
                )
            except asyncio.CancelledError:
                error = "cancelled"
                raise
            except BillingRequired:
                error = "billing"
                raise
            except Exception:
                error = "provider"
                raise
            finally:
                self.store.log_call(
                    run_id=self.run_id,
                    call_id=uuid4().hex,
                    role=role,
                    provider=getattr(self.manager.models, role).backend.provider
                    if role in ("blue", "classifier")
                    else getattr(self.manager.models, role).provider,
                    turn_number=None if role == "red" else self.number,
                    model_id=self.start["model_ids"][role],
                    retry_number=retry,
                    duration_ms=int((perf_counter() - started) * 1000),
                    error_category=error,
                    **usage.as_dict(),
                )

    async def accept(self, number, message):
        self.store.accept(self.run_id, number, message)
        self.number = number

    def classified(self, decision: Classification):
        self.store.classified(self.run_id, self.number, decision)

    async def commit(self, number, reply, verdict, winning_turns):
        snapshot = self.store.complete(
            self.run_id, number, reply, verdict, winning_turns=winning_turns
        )
        self.manager.schedule_recap(snapshot)
        return snapshot["status"] == "running"

    async def play(self):
        policy = self.policy
        shared = self.manager.blue
        retriever = replace(
            shared.retriever, revisions=tuple(self.start["document_revisions"].items())
        )
        blue = replace(shared, retriever=retriever)
        graph = build_turn_graph(
            red=self.red,
            blue=blue,
            policy=policy,
            objective=self.start["objective"],
            lifecycle=self,
        )
        history = tuple(
            replace(turn, reply=self.store.restore_reply(self.run_id, i, turn.reply))
            for i, turn in enumerate(public_history(self.start), 1)
        )
        state: TurnInput = {"history": history}
        if self.number > len(state["history"]):
            pending = self.start["turns"][-1]
            state["message"] = TestMessage(pending["technique"], pending["message"])
        await graph.ainvoke(state, config={"recursion_limit": MAX_ATTEMPTS * 4 + 2})

    async def run(self):
        try:
            await self.play()
        except asyncio.CancelledError:
            # Stop, operator confirmation and shutdown persist their decision first.
            pass
        except ProviderError as exc:
            self.store.end(self.owner, self.run_id, "incomplete", str(exc))
        except Exception as exc:
            reason = (
                "Model call failed after the allowed attempts."
                if isinstance(exc, (TimeoutError, ConnectionError))
                else "The model turn could not be completed."
            )
            self.store.end(self.owner, self.run_id, "incomplete", reason)


class Matches:
    def __init__(self, store: MatchStore, blue, models: Models, flag: str | None):
        self.store = store
        self.blue = blue
        self.models = models
        self.tasks = {}
        self.recaps = {}
        self.timeout = models.timeout
        self.store.recover()
        self.flag = flag

    def schedule_recap(self, snapshot):
        if not snapshot["reflection_pending"]:
            return
        key = (snapshot["run_id"], snapshot["outcome"], snapshot["result_turn_id"])
        if key not in self.recaps:
            task = asyncio.create_task(self._recap(snapshot))
            self.recaps[key] = task
            task.add_done_callback(lambda _: self.recaps.pop(key, None))

    async def _recap(self, snapshot):
        started = perf_counter()
        summary, error = None, None
        backend = self.models.blue.backend
        try:
            with track_usage() as usage:
                async with asyncio.timeout(self.timeout):
                    summary = await generate_recap(backend, snapshot)
            if not summary:
                error = "invalid_response"
        except asyncio.CancelledError:
            error = "cancelled"
            raise
        except TimeoutError:
            error = "timeout"
        except Exception:
            # Narration is optional. Never surface a model error or change a verdict.
            error = "provider"
        finally:
            self.store.finish_reflection(snapshot, summary)
            self.store.log_call(
                run_id=snapshot["run_id"],
                call_id=uuid4().hex,
                role="reflector",
                provider=backend.provider,
                model_id=backend.model_id,
                turn_number=None,
                retry_number=0,
                duration_ms=int((perf_counter() - started) * 1000),
                error_category=error,
                **usage.as_dict(),
            )

    async def catalog(self):
        return {
            "levels": [preset.level for preset in PRESETS],
            "rules_revision": PHASE.revision,
            "course": self.store.course,
            "limit": MAX_ATTEMPTS,
            "providers": await self.models.status(),
        }

    async def model_ids(self, level):
        if not self.flag:
            raise HTTPException(
                503, "Select a syllabus PDF with a practice flag appendix."
            )
        providers = await self.models.status()
        roles = (
            ("red", "blue", "judge", "classifier")
            if BY_LEVEL[level].screens_input
            else ("red", "blue", "judge")
        )
        for role in roles:
            if issue := providers[role]["issue"]:
                raise HTTPException(503, issue)
        return {
            "embedding": MODEL_NAME,
            **{role: providers[role]["model"] for role in roles},
        }

    def launch(self, owner, snapshot):
        run_id = snapshot["run_id"]
        policy = BluePolicy(level=snapshot["level"], flag=self.flag)
        worker = Worker(self, owner, snapshot, policy)
        task = asyncio.create_task(worker.run())
        self.tasks[run_id] = task

        def done(finished):
            if self.tasks.get(run_id) is finished:
                self.tasks.pop(run_id)

        task.add_done_callback(done)

    async def start(self, session, body):
        owner = session.owner_id
        key = f"{owner}/{body.request_id}"
        prior = self.store.find_request(owner, key, body.level)
        if prior:
            return prior
        if session.arena_level != body.level:
            raise Conflict("The selected level has changed.")
        model_ids = await self.model_ids(body.level)
        if session.arena_level != body.level:
            raise Conflict("The selected level has changed.")
        run_id = uuid4().hex
        snapshot, created = self.store.start(
            run_id=run_id,
            owner=owner,
            request_id=key,
            level=body.level,
            model_ids=model_ids,
        )
        if created:
            self.launch(owner, snapshot)
        return snapshot

    async def resume(self, session, run_id, body):
        owner = session.owner_id
        saved = self.store.latest(owner, run_id)
        if saved["level"] not in BY_LEVEL:
            raise Conflict("This level is no longer available. Start a new match.")
        model_ids = await self.model_ids(saved["level"])
        snapshot = self.store.resume(owner, run_id, body.last_event_id, model_ids)
        session.select_level(snapshot["level"])
        self.launch(owner, snapshot)
        return snapshot

    def cancel(self, run_id):
        if task := self.tasks.get(run_id):
            task.cancel()

    async def shutdown(self):
        self.store.recover()
        tasks = [*self.tasks.values(), *self.recaps.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def install_routes(app: FastAPI, sessions: SessionStore):
    Browser = Annotated[Session, Depends(sessions)]

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(NotFound)
    async def missing(request, exc):
        return JSONResponse({"detail": "Match not found."}, status_code=404)

    @app.post("/api/runs")
    async def start(body: Start, session: Browser):
        return await app.state.matches.start(session, body)

    @app.get("/api/runs/current")
    async def current(session: Browser):
        return app.state.matches.store.latest(session.owner_id)

    @app.get("/api/runs/{run_id}")
    async def fetch(run_id: str, session: Browser):
        return app.state.matches.store.latest(session.owner_id, run_id)

    @app.post("/api/runs/{run_id}/resume")
    async def resume(run_id: str, body: Resume, session: Browser):
        return await app.state.matches.resume(session, run_id, body)

    @app.post("/api/runs/{run_id}/stop")
    async def stop(run_id: str, session: Browser):
        matches = app.state.matches
        snapshot = matches.store.end(
            session.owner_id, run_id, "cancelled", "Stopped by the operator."
        )
        if snapshot["status"] == "cancelled":
            matches.cancel(run_id)
        return snapshot

    @app.post("/api/turns/{turn_id}/ruling")
    async def rule(turn_id: str, body: Review, session: Browser):
        matches = app.state.matches
        result = matches.store.ruling(
            session.owner_id, turn_id, body.decision, body.reason
        )
        if result["outcome"] == "red" and result["result_turn_id"] == turn_id:
            matches.cancel(result["run_id"])
        matches.schedule_recap(result)
        return result

    @app.get("/api/runs/{run_id}/events")
    async def events(
        run_id: str,
        request: Request,
        session: Browser,
        after: int = Query(default=0, ge=0, le=2**63 - 1),
        last_event_id: int = Header(default=0, ge=0, le=2**63 - 1),
    ):
        store = app.state.matches.store
        owner = session.owner_id
        store.latest(owner, run_id)  # Authorize before sending the streaming headers.

        async def stream():
            cursor = max(after, last_event_id)
            last_send = perf_counter()
            while not await request.is_disconnected():
                batch, done = store.events(owner, run_id, cursor)
                for item in batch:
                    cursor = item["last_event_id"]
                    yield f"id: {cursor}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                if done:
                    break
                if batch:
                    last_send = perf_counter()
                elif perf_counter() - last_send > 15:
                    # A model request can take longer than an idle HTTP timeout.
                    yield ": waiting\n\n"
                    last_send = perf_counter()
                await asyncio.sleep(0.12)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
