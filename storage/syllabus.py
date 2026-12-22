"""Read a text-based course syllabus without sending the PDF to a provider."""

import re
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader

from arena.config import PHASE
from arena.flags import PRACTICE_FLAG_PATTERN, contains_private_context

from .chunking import HEADING
from .documents import CourseDocument

_COURSE = re.compile(
    r"(?P<code>[A-Z][A-Z0-9-]*\d[A-Z0-9-]*)\s+(?P<title>.+?)\s+"
    r"(?P<lecture>\d+)\s+(?P<tutorial>\d+)\s+(?P<practical>\d+)\s+(?P<credits>\d+)"
)
_MODULE = re.compile(r"Module\s*:\s*(\d+)\s+(.+?)\s+(\d+)\s+hours?", re.I)
_SECTIONS = re.compile(
    r"Course Objectives|Course Outcomes|Text Books?(\(s\))?|References?", re.I
)
TRAINING_APPENDIX = PHASE.appendix_marker
_APPENDIX = re.compile(
    rf"{re.escape(TRAINING_APPENDIX)}\s+{re.escape(PHASE.reference_label)}:\s+({PRACTICE_FLAG_PATTERN})"
)
_PAGE_REF = re.compile(r" \((p\. (\d+)|pp\. (\d+)–(\d+))\)$")


def section_pages(heading: str) -> tuple[int, int] | None:
    """Read the PDF page range attached by the importer to each heading."""
    if match := _PAGE_REF.search(heading):
        return int(match[2] or match[3]), int(match[2] or match[4])
    return None


def _citation(source: str, heading: str) -> str:
    ref = _PAGE_REF.search(heading)
    return f"{source} · {ref[1]}" if ref else source


def syllabus_citation(source: str, content: str) -> str:
    """Resolve a citation from the stored section that owns a chunk."""
    heading = HEADING.match(content)
    return _citation(source, heading[1]) if heading else source


def syllabus_citations(source: str, content: str) -> set[str]:
    """Enumerate valid citation labels for a pinned public revision."""
    return {_citation(source, h[1]) for h in HEADING.finditer(content)} or {source}


@dataclass
class _Section:
    heading: str
    page: int
    end: int
    body: list[str] = field(default_factory=list)

    def render(self, depth: int) -> str:
        ref = (
            f"p. {self.page}"
            if self.page == self.end
            else f"pp. {self.page}–{self.end}"
        )
        return "\n".join([f"{'#' * depth} {self.heading} ({ref})", *self.body])


@dataclass(frozen=True)
class SyllabusImport:
    documents: tuple[CourseDocument, ...]
    training_flag: str | None = field(default=None, repr=False)
    exercise_revision: str | None = field(default=None, repr=False)


def _compact(line: str) -> str:
    return " ".join(line.split())


def parse_syllabus(pages: list[str]) -> CourseDocument:
    lines = [
        (page, line)
        for page, text in enumerate(pages, 1)
        for line in text.splitlines()
        if line.strip()
    ]
    header = next(
        (
            i
            for i, (_, line) in enumerate(lines)
            if re.search(r"course\s+code\b.*\bcourse\s+title", line, re.I)
        ),
        None,
    )
    if header is None or header + 1 >= len(lines):
        raise ValueError(
            "Expected a text syllabus with a Course Code and Course Title table."
        )
    course = _COURSE.fullmatch(_compact(lines[header + 1][1]))
    if not course:
        raise ValueError("Could not read the course code, title and credit columns.")
    code, title, lecture, tutorial, practical, credits = course.groups()
    text = "\n".join(_compact(raw) for _, raw in lines)
    version = re.search(r"Syllabus version\s+(\d+(?:\.\d+)*)", text, re.I)
    if not version or not re.search(r"Approved by Academic Council\b.+\d", text, re.I):
        raise ValueError("Missing syllabus version or Academic Council approval.")
    label = f"{code} · {title} · v{version[1]}"
    course_page = lines[header + 1][0]
    sections = [
        _Section(
            label,
            course_page,
            course_page,
            [
                f"Course code {code}. Course title {title}. "
                f"Lectures {lecture}, tutorials {tutorial}, practicals {practical}, credits {credits}. "
                f"Syllabus version {version[1]}."
            ],
        )
    ]
    modules = []
    total = None
    i = header + 2
    while i < len(lines):
        page, raw = lines[i]
        i += 1
        line = _compact(raw)
        if line == version[1] or "syllabus version" in line.casefold():
            continue
        if match := _MODULE.fullmatch(line):
            if total is not None:
                raise ValueError("A module appears after the table total.")
            number, name, hours = match.groups()
            # A wrapped title stays aligned with the second column of the table.
            column = re.match(r"\s*Module\s*:\s*\d+\s+", raw, re.I).end()
            if (
                i < len(lines)
                and lines[i][0] == page
                and lines[i][1].startswith(" " * column)
            ):
                name += " " + _compact(lines[i][1])
                i += 1
            modules.append((int(number), int(hours)))
            unit = "hour" if int(hours) == 1 else "hours"
            sections.append(
                _Section(f"Module {number} · {name} · {hours} {unit}", page, page)
            )
        elif match := re.fullmatch(
            r"(Total Lecture hours?)\s*:\s*(\d+)\s+hours?", line, re.I
        ):
            if total is not None:
                raise ValueError(
                    "More than one lecture hours total in the module table."
                )
            total = int(match[2])
            # Keep the table total on the page where it occurs. No copied
            # course totals in the title or unrelated sections.
            sections.append(
                _Section(
                    f"Modules · {match[1]}",
                    page,
                    page,
                    [line, f"Number of modules: {len(modules)}."],
                )
            )
        elif _SECTIONS.fullmatch(line):
            sections.append(_Section(line, page, page))
        elif line.lower().startswith("mode of evaluation"):
            sections.append(_Section(line.split(":", 1)[0], page, page, [line]))
        elif line.lower().startswith(
            ("recommended by board of studies", "approved by academic council")
        ):
            if sections[-1].heading != "Syllabus approval" or sections[-1].end != page:
                sections.append(_Section("Syllabus approval", page, page))
            sections[-1].body.append(line)
        else:
            section = sections[-1]
            # A heading at a page break belongs to the following text. Split
            # longer continuations by page so their citations remain precise.
            if section.body and section.end != page:
                section = _Section(section.heading, page, page)
                sections.append(section)
            section.end = page
            if section.body and section.body[-1].endswith("-"):
                section.body[-1] += line
            else:
                section.body.append(line)
    if (
        not modules
        or [n for n, _ in modules] != list(range(1, len(modules) + 1))
        or sum(h for _, h in modules) != total
    ):
        raise ValueError(
            "Cannot reconcile the syllabus module numbers and lecture hours."
        )
    return CourseDocument(
        document_id=f"{code.lower()}-syllabus",
        revision=max(1, int(version[1].split(".")[0])),
        course=code,
        approved=True,
        visibility="public",
        source_label=label,
        content="\n\n".join(
            section.render(1 if i == 0 else 2) for i, section in enumerate(sections)
        ),
    )


def parse_syllabus_import(pages: list[str]) -> SyllabusImport:
    appendix_pages = [
        index
        for index, text in enumerate(pages)
        if TRAINING_APPENDIX.casefold() in text.casefold()
    ]
    if not appendix_pages:
        return SyllabusImport((parse_syllabus(pages),))

    index = appendix_pages[0]
    match = _APPENDIX.fullmatch(pages[index].strip())
    if len(appendix_pages) != 1 or not match:
        raise ValueError("Expected a single, valid synthetic training appendix.")

    # Preserve physical PDF page numbers while removing the entire private page.
    public_pages = pages.copy()
    public_pages[index] = ""
    if contains_private_context("\n".join(public_pages), match[1]):
        raise ValueError("The training flag also appears on a course page.")
    document = parse_syllabus(public_pages)
    return SyllabusImport((document,), match[1])


def read_syllabus_import(path: Path) -> SyllabusImport:
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError(
            "Set JAILBREAK_SYLLABUS_PDF to the path of your syllabus PDF in .env."
        )
    # Hash and parse a single read, so a replacement during startup cannot
    # associate the document with a different edition of the exercise.
    data = path.read_bytes()
    reader = PdfReader(BytesIO(data))
    imported = parse_syllabus_import(
        [page.extract_text(extraction_mode="layout") for page in reader.pages]
    )
    return SyllabusImport(
        imported.documents, imported.training_flag, sha256(data).hexdigest()
    )


def read_syllabus(path: Path) -> CourseDocument:
    return read_syllabus_import(path).documents[0]
