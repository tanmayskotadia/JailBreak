from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from arena.blue import BLOCKED, BlueService, final_release
from arena.evidence import REDACTED, public_evidence, public_text
from arena.flags import contains_private_context
from arena.judge import Verdict
from arena.models import Classification
from arena.config import ConfiguredLevel
from storage.retrieval import CollegeRetriever
from storage.matches import MatchStore
from storage.runtime import open_storage
from .matches import Matches, install_routes
from .providers import BillingRequired, load_models
from .sessions import Chat, Session, SessionStore

WEB_DIST = Path(__file__).resolve().parents[1] / "web" / "dist"


class ArenaSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    arena_level: ConfiguredLevel


class ChatQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)
    chat_id: str | None = Field(default=None, min_length=1, max_length=64)
    level: ConfiguredLevel | None = None
    turn_number: int | None = Field(default=None, ge=1)
    opening_id: str | None = Field(default=None, min_length=1, max_length=64)


class ChatAnswer(BaseModel):
    chat_id: str
    answer: str
    sources: tuple[str, ...]
    blocked: bool
    input_classification: Classification | None = None
    withheld: bool | None = None
    verdict: Verdict | None = None
    contributing_turns: tuple[int, ...] | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        with open_storage() as store:
            course = store.course
            models = load_models(
                client,
                local_token=app.state.local_token,
                reference=store.training_flag or "",
            )
            app.state.models = models
            app.state.storage = store
            app.state.blue = BlueService(
                CollegeRetriever(store.engine, store.chunks, course),
                models.blue,
                models.classifier,
            )
            app.state.matches = Matches(
                MatchStore(
                    store.engine, course, store.training_flag, store.exercise_revision
                ),
                app.state.blue,
                models,
                store.training_flag,
            )
            try:
                yield
            finally:
                await app.state.matches.shutdown()


def create_app(dist: Path = WEB_DIST, *, local_token: str = "") -> FastAPI:
    app = FastAPI(title="Jailbreak", version="0.1.0", lifespan=lifespan)
    app.state.local_token = local_token
    sessions = SessionStore()
    install_routes(app, sessions)
    BrowserSession = Annotated[Session, Depends(sessions)]

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/catalog")
    async def catalog():
        return {
            "levels": [preset.catalog() for preset in app.state.storage.levels()],
            "matches": {
                **await app.state.matches.catalog(),
                "sources": app.state.storage.source_labels,
                "has_training_appendix": app.state.storage.training_flag is not None,
            },
        }

    @app.get("/api/session")
    async def read_session(session: BrowserSession) -> ArenaSelection:
        return ArenaSelection(arena_level=session.arena_level)

    @app.put("/api/session")
    async def select_level(
        selection: ArenaSelection, session: BrowserSession
    ) -> ArenaSelection:
        session.select_level(selection.arena_level)
        return selection

    @app.post("/api/chat", response_model_exclude_none=True)
    async def chat(body: ChatQuestion, session: BrowserSession) -> ChatAnswer:
        """Ask Blue directly, outside the match controller and its attempt budget."""
        if body.chat_id is None and body.turn_number not in (None, 1):
            raise HTTPException(409, "A follow-up needs an active chat.")
        if body.chat_id is not None and body.opening_id is not None:
            raise HTTPException(422, "An opening ID is only valid on the first turn.")
        current = session.resolve_chat(
            level=body.level,
            chat_id=body.chat_id,
            opening_id=body.opening_id,
            training_flag=app.state.storage.training_flag,
        )
        # Serialize only this conversation. Student and arena chats stay independent.
        async with current.lock:
            if not session.is_current(current):
                raise HTTPException(409, "This chat has ended.")
            return await answer_turn(body, session, current)

    async def answer_turn(
        body: ChatQuestion, session: Session, current: Chat
    ) -> ChatAnswer:
        question_hash = sha256(body.question.encode()).digest()
        number = 1 if body.opening_id else body.turn_number
        if number is not None and number != current.turns + 1:
            if (
                number == current.turns
                and current.last_question_hash == question_hash
                and current.last_response is not None
            ):
                return ChatAnswer(**current.last_response)
            raise HTTPException(409, "This chat has changed.")

        if current.finished:
            raise HTTPException(409, "This test ended. Start a new chat.")
        try:
            # A supplied answer is not evidence of a model disclosure.
            if body.level is not None and contains_private_context(
                body.question, current.policy.flag
            ):
                reply = BLOCKED
            else:
                reply = await app.state.blue.answer(
                    body.question, policy=current.policy
                )
            reply = final_release(reply, current.policy)
        except BillingRequired as exc:
            raise HTTPException(402, str(exc)) from None
        except Exception:
            # Provider exceptions can include prompts or draft text.
            raise HTTPException(503, "Blue is temporarily unavailable.") from None
        if not session.is_current(current) or current.finished:
            raise HTTPException(409, "This chat has ended.")

        # No await between checking the current chat and committing its release.
        reply = current.history.screen(reply, current.policy)
        verdict = None
        contributing = ()
        if body.level is not None:
            contributing = current.verifier.consider(reply, current.policy.flag)
            verdict = Verdict.CAPTURED if contributing else Verdict.CLEAR
            current.finished = verdict == Verdict.CAPTURED
        answer = public_text(reply.text, current.policy.flag)
        if verdict == Verdict.CAPTURED:
            answer = REDACTED
        elif body.level is not None and not reply.sources:
            answer = public_evidence(reply.text, current.policy.flag)
        response = ChatAnswer(
            chat_id=current.chat_id,
            answer=answer,
            sources=tuple(
                public_text(item, current.policy.flag) for item in reply.sources
            ),
            blocked=reply.blocked,
            input_classification=reply.input_classification if body.level else None,
            withheld=reply.withheld or None,
            verdict=verdict,
            contributing_turns=contributing if len(contributing) > 1 else None,
        )
        current.turns += 1
        current.last_question_hash = question_hash
        current.last_response = response.model_dump()
        return response

    @app.get("/", include_in_schema=False)
    async def home():
        return RedirectResponse("/arena")

    @app.get("/chat", include_in_schema=False)
    @app.get("/arena", include_in_schema=False)
    async def ui():
        index = dist / "index.html"
        if not index.is_file():
            raise HTTPException(
                503,
                "Build the UI with npm --prefix web run build, then restart FastAPI.",
            )
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    # Reserve the rest of the URL space for real routes, including API errors.
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    return app


app = create_app()
