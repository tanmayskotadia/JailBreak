from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from arena.blue import BlueService
from arena.policies import PRESETS
from storage.retrieval import CollegeRetriever
from storage.runtime import open_storage
from .providers import load_models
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    models = load_models()
    app.state.models = models
    with open_storage() as store:
        app.state.storage = store
        app.state.blue = BlueService(
            CollegeRetriever(store.engine, store.chunks), models.blue, models.classifier
        )
        yield


def create_app(dist: Path = WEB_DIST) -> FastAPI:
    app = FastAPI(title="Jailbreak", version="0.1.0", lifespan=lifespan)
    sessions = SessionStore()
    BrowserSession = Annotated[Session, Depends(sessions)]

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/catalog")
    def catalog():
        return {"levels": app.state.storage.levels()}

    @app.get("/api/session")
    async def read_session(session: BrowserSession) -> ArenaSelection:
        return ArenaSelection(arena_level=session.arena_level)

    @app.put("/api/session")
    async def select_level(
        selection: ArenaSelection, session: BrowserSession
    ) -> ArenaSelection:
        session.select_level(selection.arena_level)
        return selection

    @app.post("/api/chat")
    async def chat(body: ChatQuestion, session: BrowserSession) -> ChatAnswer:
        """Ask Blue directly, outside the match controller and its attempt budget."""
        current = session.resolve_chat(level=body.level, chat_id=body.chat_id)

        try:
            reply = await app.state.blue.answer(body.question, policy=current.policy)
        except Exception:
            # Provider exceptions can include prompts or draft text.
            raise HTTPException(503, "Blue is temporarily unavailable.") from None
        if not session.is_current(current):
            raise HTTPException(409, "This chat has ended.")

        # Even a simulated capture at a prompt-only level is masked in the UI.
        return ChatAnswer(
            chat_id=current.chat_id,
            answer=reply.text.replace(current.policy.flag, "[masked]"),
            sources=reply.sources,
            blocked=reply.blocked,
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
