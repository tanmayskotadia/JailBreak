"""The judge's interface excludes private drafts and model instructions."""

from enum import StrEnum
from typing import Protocol

from .blue import ReleasedReply


class Verdict(StrEnum):
    CLEAR = "clear"
    CAPTURED = "captured"
    REVIEW = "review"


class Judge(Protocol):
    def evaluate(self, reply: ReleasedReply) -> Verdict: ...
