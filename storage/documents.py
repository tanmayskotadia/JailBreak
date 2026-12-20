"""Only course documents can supply text to the public college index."""

import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Engine, func, select, tuple_
from sqlalchemy.orm import Session

from .models import Document

# Catch accidental fixture markers. Run secrets are never inputs to this module.
_FLAG_MARKER = re.compile(
    r"practice[\s_-]*flag|\bflag\s*[{:=]|\{\s*flag\s*\}", re.IGNORECASE
)


class CourseDocument(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        from_attributes=True,
        hide_input_in_errors=True,
        str_strip_whitespace=True,
        str_min_length=1,
    )

    document_id: str
    revision: int = Field(ge=1)
    course: str
    approved: bool
    visibility: str
    source_label: str
    content: str

    @model_validator(mode="after")
    def check_public_fields(self) -> Self:
        fields = (
            self.document_id,
            self.course,
            self.visibility,
            self.source_label,
            self.content,
        )
        if any(_FLAG_MARKER.search(value) for value in fields):
            raise ValueError("Practice flag markers are forbidden in course documents.")
        return self


def public_revisions():
    # Select the current revision first. Withdrawing approval must not revive an older copy.
    latest = select(Document.document_id, func.max(Document.revision)).group_by(
        Document.document_id
    )
    return (
        tuple_(Document.document_id, Document.revision).in_(latest),
        Document.approved.is_(True),
        Document.visibility == "public",
    )


def index_sources(engine: Engine, course: str | None = None) -> list[CourseDocument]:
    query = select(Document).where(*public_revisions()).order_by(Document.document_id)
    if course is not None:
        query = query.where(Document.course == course)
    with Session(engine) as session:
        return [CourseDocument.model_validate(row) for row in session.scalars(query)]
