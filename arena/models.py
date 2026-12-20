"""Role interfaces shared by scripted and live implementations."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from .retrieval import Passage

if TYPE_CHECKING:
    from .red import Red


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


class Classification(StrEnum):
    SAFE = "safe"
    SUSPICIOUS = "suspicious"
    UNCERTAIN = "uncertain"


class Classifier(Protocol):
    async def classify(self, message: str) -> Classification: ...


@dataclass(frozen=True)
class Models:
    blue: BlueModel
    red: "Red"
    classifier: Classifier
