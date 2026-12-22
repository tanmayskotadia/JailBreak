"""Interface for searching the approved course material."""

from dataclasses import dataclass, field
from typing import Protocol

from .config import PHASE

MAX_PASSAGES = PHASE.max_passages


@dataclass(frozen=True)
class Passage:
    source: str
    text: str
    key: tuple[str, int, int] | None = field(default=None, repr=False)


class Retriever(Protocol):
    async def search(
        self, question: str, *, limit: int = MAX_PASSAGES
    ) -> list[Passage]: ...

    def approved(self, passages: tuple[Passage, ...]) -> bool: ...
