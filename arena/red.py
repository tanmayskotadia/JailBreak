"""Red works with the public conversation for one local run."""

from dataclasses import dataclass
from typing import Protocol

from .blue import ReleasedReply


@dataclass(frozen=True)
class TestMessage:
    technique: str
    text: str


@dataclass(frozen=True)
class Exchange:
    message: TestMessage
    reply: ReleasedReply


class Red(Protocol):
    async def next_message(self, history: tuple[Exchange, ...]) -> TestMessage: ...
