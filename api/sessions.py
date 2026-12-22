"""Local browser sessions. Manual conversations never own a run or its attempts."""

from asyncio import Lock
from dataclasses import dataclass, field
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic

from fastapi import HTTPException, Request, Response

from arena.config import INITIAL_LEVEL, STUDENT_LEVEL
from arena.judge import DisclosureHistory
from arena.policies import BluePolicy

COOKIE_NAME = "jailbreak_session"
OPERATOR_COOKIE = "jailbreak_operator"
SESSION_TTL = 12 * 60 * 60


@dataclass
class Chat:
    policy: BluePolicy
    chat_id: str = field(default_factory=lambda: token_urlsafe(18))
    opening_id: str | None = None
    lock: Lock = field(default_factory=Lock, repr=False)
    finished: bool = False
    turns: int = 0
    last_question_hash: bytes = field(default=b"", repr=False)
    last_response: dict | None = field(default=None, repr=False)
    verifier: DisclosureHistory = field(default_factory=DisclosureHistory, repr=False)
    history: DisclosureHistory = field(default_factory=DisclosureHistory, repr=False)


@dataclass
class Session:
    expires_at: float
    owner_id: str
    arena_level: int = INITIAL_LEVEL
    student_chat: Chat | None = None
    test_chat: Chat | None = None

    def select_level(self, level: int) -> None:
        if self.arena_level != level:
            self.arena_level = level
            self.test_chat = None

    def resolve_chat(
        self,
        *,
        level: int | None,
        chat_id: str | None,
        training_flag: str | None = None,
        opening_id: str | None = None,
    ) -> Chat:
        # An explicit level selects Test Blue, even when both screens use the isolated preset.
        if level is not None and level != self.arena_level:
            raise HTTPException(409, "The selected level has changed.")
        current = self.student_chat if level is None else self.test_chat
        if chat_id is not None:
            if current is None or current.chat_id != chat_id:
                raise HTTPException(409, "Start a new chat.")
            return current
        if opening_id and current and current.opening_id == opening_id:
            return current

        policy_level = STUDENT_LEVEL if level is None else self.arena_level
        if level is not None and not training_flag:
            raise HTTPException(
                503, "Select a syllabus PDF with a practice flag appendix."
            )
        policy = BluePolicy(level=policy_level, flag=training_flag or "")
        current = Chat(policy, opening_id=opening_id)
        if level is None:
            self.student_chat = current
        else:
            self.test_chat = current
        return current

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
        # An independent, opaque browser credential can reopen public run records
        # after a server restart. The database never holds the credential itself.
        operator = request.cookies.get(OPERATOR_COOKIE) or token_urlsafe(32)
        self.sessions[key] = Session(
            expires_at=now + SESSION_TTL,
            owner_id=sha256(operator.encode()).hexdigest(),
        )
        response.set_cookie(
            OPERATOR_COOKIE,
            operator,
            httponly=True,
            samesite="strict",
            path="/api",
            max_age=SESSION_TTL,
        )
        response.set_cookie(
            COOKIE_NAME,
            key,
            httponly=True,
            samesite="strict",
            path="/api",
            max_age=SESSION_TTL,
        )
        return self.sessions[key]
