"""Interface for searching the approved course material."""

import re
from dataclasses import dataclass
from typing import Protocol

MAX_PASSAGES = 4


def syllabus_heading(question: str) -> str | None:
    """Narrow explicit syllabus lookups when course titles outrank the section."""
    if re.search(r"\b(?:exam\w*|test|midterm)\b", question, re.I):
        return None
    unit = re.search(r"\bunit\s+(\d+)\b", question, re.I)
    if unit:
        return f"Unit {unit[1]} "
    if re.search(
        r"\b(course overview|about cs101|what is cs101|language)\b", question, re.I
    ):
        return "Course overview"
    if re.search(r"\b(?:syllabus|list (?:the )?units)\b", question, re.I):
        return "Unit "
    return None


@dataclass(frozen=True)
class Passage:
    source: str
    text: str


class Retriever(Protocol):
    async def search(
        self, question: str, *, limit: int = MAX_PASSAGES
    ) -> list[Passage]: ...
