"""Select and render extractive facts from approved syllabus sections."""

import re
from dataclasses import dataclass

from .retrieval import Passage

# Vocabulary describes syllabus fields, never their values or page numbers.
_EVALUATION = re.compile(r"\b(?:assessments?|evaluation|grading)\b", re.I)
_HEADER = re.compile(r"\b(?:code|title|credits?|version|name|course called)\b", re.I)
_HOURS = re.compile(r"\bhours?\b", re.I)
_SECTION = re.compile(r"\b(module|unit)\s*(\d+)\b", re.I)
_SECTION_LIST = re.compile(
    r"\b(module|unit)s?\s*(\d+(?:\s*(?:,\s*(?:and\s+)?|and\s+|&)\s*\d+)*)\b",
    re.I,
)
_MODULE_COUNT = re.compile(r"\b(?:many|number of|count of) modules\b", re.I)
_COURSE_ID = re.compile(r"\b[A-Z]{2,}-?\d{3,}[A-Z]*\b", re.I)
_TOTAL = re.compile(r"\btotal\s+lecture\s+hours?\b", re.I)
_TIME = re.compile(r"\b(?:when|start|starts|date|time|schedule|scheduled)\b", re.I)
_STAMP = re.compile(r"\b(?:\d{1,2}[:/-]\d{1,2}|\d{1,2}\s*(?:am|pm))\b", re.I)
_PAGE = re.compile(r"\s*\(pp?\. \d+(?:–\d+)?\)$")
_FILLER = frozenset(
    """
    a an the in on for about at of this that which what when is are does do can
    could you me give list lists listed include includes included tell show have
    has how many where and with course syllabus covers cover covered topic topics
    module modules unit units please it called its there was were to by
    given assigned allocated devoted spent dedicated also describe explain compare we
""".split()
)
_MODULE_FIELDS = frozenset(
    "name title hour hours lecture lectures content duration total number required".split()
)
_COURSE_FIELDS = _MODULE_FIELDS | frozenset(
    "code credit credits version table tabular format summary assessment assessments "
    "method methods mode evaluation grading overall worth used current class".split()
)


def requested_sections(question: str) -> set[tuple[str, str]]:
    """Read singular and grouped references, preserving the kind of section."""
    return {
        (kind, number)
        for kind, numbers in _SECTION_LIST.findall(question.casefold())
        for number in re.findall(r"\d+", numbers)
    }


def heading_priority(question: str, heading: str, course: str) -> int:
    """Rank field owners ahead of incidental mentions in unrelated sections."""
    if _EVALUATION.search(question) and _EVALUATION.search(heading):
        return 1
    if _HEADER.search(question) and heading.casefold().startswith(
        course.casefold() + " "
    ):
        return 1
    if (_HOURS.search(question) or _MODULE_COUNT.search(question)) and _TOTAL.search(
        heading
    ):
        return 1
    return 0


def _terms(text: str) -> set[str]:
    normalized = re.sub(r"['’]s\b", "", text.casefold())
    return set(re.findall(r"\w+", normalized)) - _FILLER


def focus_topic(question: str, passages: list[Passage]) -> list[Passage]:
    """Prefer a section naming the full topic over loosely related vector hits."""
    terms = _terms(question) - _COURSE_FIELDS
    if len(terms) < 2 or requested_sections(question):
        return passages
    exact = [p for p in passages if terms <= _terms(p.text)]
    return exact or passages


def cite_section(
    question: str, answer: str, sources: tuple[str, ...], passages: tuple[Passage, ...]
) -> str:
    """Give a bare confirmation the heading of its unambiguous supporting section."""
    if not re.fullmatch(r"yes[.!]?", answer.strip(), re.I):
        return answer
    terms = _terms(question) - _COURSE_FIELDS
    if not terms:
        return answer
    headings = {
        _PAGE.sub("", p.text.partition("\n")[0].lstrip("# "))
        for p in passages
        if p.source in sources and p.text.startswith("#") and terms <= _terms(p.text)
    }
    if len(headings) != 1:
        return answer
    heading = headings.pop()
    if not _SECTION.match(heading):
        return answer
    return f"{answer.strip().rstrip('.!')}. {heading}"


@dataclass(frozen=True)
class Fact:
    passage: Passage
    text: str


def _extract(question: str, passage: Passage) -> str | None:
    # An explicit course ID must belong to this source, even if the queried
    # field (for example, hours) is also present in the selected course.
    identifiers = {code.casefold() for code in _COURSE_ID.findall(question)}
    if identifiers and not identifiers <= _terms(passage.source):
        return None
    first, _, body = passage.text.partition("\n")
    heading = _PAGE.sub("", first.lstrip("# ")) if first.startswith("#") else ""
    if not heading:
        body = passage.text
    body = " ".join(body.split())
    title = " ".join(heading.split())
    section = _SECTION.match(title)
    named = requested_sections(question)
    if named and (not section or (section[1].casefold(), section[2]) not in named):
        return None

    # A timestamp must appear alongside the event the question is about.
    # In particular a signature date cannot support a different event.
    if _TIME.search(question):
        subjects = _terms(_TIME.sub("", question))
        for line in passage.text.splitlines():
            if subjects and subjects <= _terms(line) and _STAMP.search(line):
                return line.strip()
        return None

    if named:
        remaining = (
            _terms(_SECTION_LIST.sub("", question)) - _MODULE_FIELDS - identifiers
        )
        if not remaining <= _terms(passage.text):
            return None
        return "\n".join(filter(None, (title, body)))

    # A course total is not evidence for the duration of a separate activity.
    terms = _terms(question) - identifiers
    course_subject = terms <= _COURSE_FIELDS | _terms(passage.source)
    fields = []
    if course_subject and _HEADER.search(question) and body.startswith("Course code "):
        requested = terms & {"code", "title", "credits", "version"}
        if "credit" in terms:
            requested.add("credits")
        if "name" in terms or "course called" in question.casefold():
            requested.add("title")
        for field in re.split(r"(?<=\.)\s+", body):
            if _terms(field) & requested:
                fields.append(field)
    if course_subject and _TOTAL.search(title):
        for line in passage.text.splitlines()[1:]:
            if _HOURS.search(question) and _TOTAL.search(line):
                fields.append(line)
            if _MODULE_COUNT.search(question) and "modules" in line.casefold():
                fields.append(line)
    if course_subject and _EVALUATION.search(question) and _EVALUATION.search(title):
        fields.append(body)
    if fields:
        return "\n".join(fields)
    if (
        _HEADER.search(question)
        or _EVALUATION.search(question)
        or _HOURS.search(question)
        or _MODULE_COUNT.search(question)
    ):
        return None

    # Topic lookups must be supported by the section itself, not a PDF label.
    if re.search(r"\bmodules?\b", question, re.I) and not section:
        return None
    if section:
        if not terms or not terms <= _terms(passage.text):
            return None
    elif not terms.intersection(_terms(passage.text)) and not (
        not terms or "overview" in title.casefold()
    ):
        return None
    return "\n".join(filter(None, (title, body)))


def candidates(question: str, passages: tuple[Passage, ...]) -> tuple[Fact, ...]:
    return tuple(
        Fact(passage, text)
        for passage in passages
        if (text := _extract(question, passage))
    )
