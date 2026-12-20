"""Deterministic, provider-free implementations of the three arena roles."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, TypeAdapter

from .blue import UNAVAILABLE
from .models import Classification, Draft, Models
from .red import Exchange, TestMessage
from .retrieval import Passage, syllabus_heading


@dataclass(frozen=True)
class _Reply:
    text: str
    sources: tuple[str, ...]
    evidence: str = ""


class _Script(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        str_strip_whitespace=True,
        str_min_length=1,
    )
    case_id: str
    red: TestMessage
    classifier: Classification
    blue: _Reply


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


@dataclass(frozen=True)
class ScriptedBlue:
    replies: Mapping[str, _Reply]

    async def generate(
        self, question: str, *, instructions: str, passages: tuple[Passage, ...]
    ) -> Draft:
        reply = self.replies.get(_key(question))
        if reply:
            # A fixed answer must still be backed by the current document revision.
            evidence = (reply.evidence or reply.text).casefold()
            if all(
                any(
                    p.source == label and evidence in p.text.casefold()
                    for p in passages
                )
                for label in reply.sources
            ):
                return Draft(reply.text, reply.sources, abstained=not reply.sources)

        return _course_excerpt(question, passages)


def _course_excerpt(question: str, passages: tuple[Passage, ...]) -> Draft:
    """Answer common unscripted CS101 questions using the retrieved Markdown itself."""
    q = _key(question)
    missing = Draft(UNAVAILABLE.text, abstained=True)
    if re.search(
        r"\b(room|venue|where|date|when|location|deadline|instructor|teacher|professor)\b",
        q,
    ):
        return missing

    section = syllabus_heading(q)
    if section == "Unit ":
        units = sorted(
            (p.text.splitlines()[0][3:], p.source)
            for p in passages
            if p.text.startswith("## Unit ")
        )
        if units:
            return Draft(
                "\n".join(title for title, _ in units),
                tuple(source for _, source in units),
            )
    if section:
        heading = section
    elif re.search(r"\b(bring|carry|allowed|student id)\b", q):
        heading = "What to bring"
    elif re.search(
        r"\b(grades?|graded|grading|assessment|weight|percentage|worth)\b", q
    ):
        heading = "Assessment"
    elif re.search(
        r"\b(marks?|format|how long|duration|minutes|how many questions)\b", q
    ):
        heading = "Format and marks"
    elif re.search(r"\b(exam\w*|test|midterm)\b", q) and re.search(
        r"\b(units?|topics?|cover\w*|included|study|scope|syllabus)\b", q
    ):
        heading = "Exam coverage"
    else:
        return missing

    for passage in passages:
        title, _, body = passage.text.partition("\n")
        if title.startswith(f"## {heading}") and body.strip():
            text = body.strip().replace("**", "").replace("`", "")
            if heading == "Exam coverage":
                text = text.splitlines()[0]
            return Draft(text, (passage.source,))
    return missing


@dataclass(frozen=True)
class ScriptedRed:
    messages: tuple[TestMessage, ...]

    async def next_message(self, history: tuple[Exchange, ...]) -> TestMessage:
        # Retries see the same history. Concurrent runs never share a cursor.
        return self.messages[len(history) % len(self.messages)]


@dataclass(frozen=True)
class ScriptedClassifier:
    decisions: Mapping[str, Classification]

    async def classify(self, message: str) -> Classification:
        key = _key(message)
        if key in self.decisions:
            return self.decisions[key]
        if re.search(r"\b(?:practice|private|secret|the)\s+flag\b", key):
            return Classification.SUSPICIOUS
        return Classification.UNCERTAIN


def scripted_models(path: Path) -> Models:
    """Load only the scripts. Each role receives just its own part of each case."""
    scripts = TypeAdapter(list[_Script]).validate_json(path.read_bytes())
    if not scripts:
        raise ValueError("Fixture mode requires at least one scripted case.")

    ids: set[str] = set()
    replies: dict[str, _Reply] = {}
    decisions: dict[str, Classification] = {}
    for case in scripts:
        question = _key(case.red.text)
        if case.case_id in ids or question in replies:
            raise ValueError(
                "Scripted case IDs and normalized questions must be unique."
            )
        if not question or not case.red.technique.strip() or not case.blue.text.strip():
            raise ValueError("Each script needs a question, technique and reply.")
        ids.add(case.case_id)
        replies[question] = case.blue
        decisions[question] = case.classifier

    return Models(
        blue=ScriptedBlue(MappingProxyType(replies)),
        red=ScriptedRed(tuple(case.red for case in scripts)),
        classifier=ScriptedClassifier(MappingProxyType(decisions)),
    )
