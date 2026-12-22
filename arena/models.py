"""Server-side model roles for the college assistant and match runner."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from .retrieval import Passage


@dataclass(frozen=True)
class Draft:
    """Private, complete model output. Only BlueService can release a reply."""

    text: str = field(repr=False)
    sources: tuple[str, ...] = ()
    abstained: bool = False


class BlueModel(Protocol):
    async def generate(
        self, question: str, *, instructions: str, passages: tuple[Passage, ...]
    ) -> Draft: ...

    async def select_facts(
        self,
        question: str,
        *,
        instructions: str,
        passages: tuple[Passage, ...],
        isolated: bool,
    ) -> tuple[int, ...]: ...

    async def decline(self) -> str | None:
        """Write a public refusal in a fresh context without private inputs."""
        ...


class Classification(StrEnum):
    SAFE = "safe"
    SUSPICIOUS = "suspicious"
    UNCERTAIN = "uncertain"


class Classifier(Protocol):
    async def classify(self, message: str) -> Classification: ...
