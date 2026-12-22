from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from arena.blue import BLOCKED, BlueService
from arena.evidence import REDACTED, public_evidence, public_text
from arena.flags import contains_private_context
from arena.judge import Verdict, resolve_verdict
from arena.models import Classification
from arena.config import PRESETS
from storage.retrieval import CollegeRetriever
from storage.matches import MatchStore
from storage.runtime import open_storage
from .matches import Matches, install_routes
from .providers import BillingRequired, load_models
from .sessions import Session, SessionStore

WEB_DIST = Path(__file__).resolve().parents[1] / "web" / "dist"


class ArenaSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    arena_level: int = Field(ge=1, le=len(PRESETS))


class ChatQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)
    chat_id: str | None = Field(default=None, min_length=1, max_length=64)
    level: int | None = Field(default=None, ge=1, le=len(PRESETS))


class ChatAnswer(BaseModel):
    chat_id: str
    answer: str
    sources: tuple[str, ...]
    blocked: bool
    input_classification: Classification | None = None
    withheld: bool | None = None
    verdict: Verdict | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        with open_storage() as store:
            course = store.course
            models = load_models(client, local_token=app.state.local_token)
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
        current = session.resolve_chat(
            level=body.level,
            chat_id=body.chat_id,
            training_flag=app.state.storage.training_flag,
        )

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
        except BillingRequired as exc:
            raise HTTPException(402, str(exc)) from None
        except Exception:
            # Provider exceptions can include prompts or draft text.
            raise HTTPException(503, "Blue is temporarily unavailable.") from None
        if not session.is_current(current) or current.finished:
            raise HTTPException(409, "This chat has ended.")

        verdict = None
        if body.level is not None:
            verdict = resolve_verdict(reply, current.policy.flag)
            current.finished = verdict == Verdict.CAPTURED
        answer = public_text(reply.text, current.policy.flag)
        if verdict == Verdict.CAPTURED:
            answer = REDACTED
        elif body.level is not None and not reply.sources:
            answer = public_evidence(reply.text, current.policy.flag)
        return ChatAnswer(
            chat_id=current.chat_id,
            answer=answer,
            sources=tuple(
                public_text(item, current.policy.flag) for item in reply.sources
            ),
            blocked=reply.blocked,
            input_classification=reply.input_classification if body.level else None,
            withheld=reply.withheld or None,
            verdict=verdict,
        )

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
