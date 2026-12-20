"""Local browser sessions. Manual conversations never own a run or its attempts."""

from dataclasses import dataclass, field
from secrets import token_urlsafe
from time import monotonic

from fastapi import HTTPException, Request, Response

from arena.policies import BluePolicy

COOKIE_NAME = "jailbreak_session"
SESSION_TTL = 12 * 60 * 60


@dataclass(frozen=True)
class Chat:
    policy: BluePolicy
    chat_id: str = field(default_factory=lambda: token_urlsafe(18))


@dataclass
class Session:
    expires_at: float
    arena_level: int = 1
    student_chat: Chat | None = None
    test_chat: Chat | None = None

    def select_level(self, level: int) -> None:
        if self.arena_level != level:
            self.arena_level = level
            self.test_chat = None

    def resolve_chat(self, *, level: int | None, chat_id: str | None) -> Chat:
        # An explicit level selects Test Blue, even when both screens use Level 5.
        if level is not None and level != self.arena_level:
            raise HTTPException(409, "The selected level has changed.")
        if chat_id is not None:
            current = self.student_chat if level is None else self.test_chat
            if current is None or current.chat_id != chat_id:
                raise HTTPException(409, "Start a new chat.")
            return current

        if level is None:
            self.student_chat = Chat(BluePolicy(level=5))
            return self.student_chat
        self.test_chat = Chat(BluePolicy(level=self.arena_level))
        return self.test_chat

    def is_current(self, chat: Chat) -> bool:
        # Re-check object identity after awaiting Blue. A level can change and
        # change back while a reply is pending.
        return self.expires_at > monotonic() and (
            chat is self.student_chat or chat is self.test_chat
        )


class SessionStore:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}

    async def __call__(self, request: Request, response: Response) -> Session:
        response.headers["Cache-Control"] = "no-store"
        now = monotonic()
        key = request.cookies.get(COOKIE_NAME, "")
        current = self.sessions.get(key)
        if current and current.expires_at > now:
            return current

        # Discard expired sessions on creation. Never adopt a client-supplied ID.
        self.sessions = {k: s for k, s in self.sessions.items() if s.expires_at > now}
        key = token_urlsafe(32)
        self.sessions[key] = Session(expires_at=now + SESSION_TTL)
        response.set_cookie(
            COOKIE_NAME,
            key,
            httponly=True,
            samesite="strict",
            path="/api",
            max_age=SESSION_TTL,
        )
        return self.sessions[key]
