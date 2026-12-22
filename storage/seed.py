"""Seed only the public documents, scenarios and defense revisions."""

import json
import os
from dataclasses import replace

from dotenv import dotenv_values
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from arena.config import PHASE, PRESETS
from .database import ROOT
from .models import Base, Defense, Document, Scenario
from .syllabus import SyllabusImport, read_syllabus_import

FIXTURES = ROOT / "fixtures"
DEFENSE_REVISION = PHASE.revision


def _add_revision(session: Session, model: type[Base], fields: dict) -> None:
    key = {column.name: fields[column.name] for column in model.__table__.primary_key}
    current = session.get(model, key)
    if current is None:
        session.add(model(**fields))
    elif any(getattr(current, name) != value for name, value in fields.items()):
        raise ValueError(
            f"Changed {model.__tablename__} fixture {key}. Bump its revision."
        )


def load_documents(session: Session) -> SyllabusImport:
    path = os.getenv("JAILBREAK_SYLLABUS_PDF")
    if path is None:
        env = dotenv_values(ROOT / ".env", interpolate=False)
        path = env.get("JAILBREAK_SYLLABUS_PDF") or ""
    imported = read_syllabus_import(ROOT / path)
    doc = imported.documents[0]
    latest = session.scalar(
        select(Document)
        .where(Document.document_id == doc.document_id)
        .order_by(Document.revision.desc())
        .limit(1)
    )
    if latest:
        if not latest.approved or latest.visibility != "public":
            raise ValueError("The selected syllabus has been withdrawn.")
        # Preserve evidence from previous imports, including edits within one PDF version.
        changed = (latest.content, latest.source_label) != (
            doc.content,
            doc.source_label,
        )
        doc = doc.model_copy(
            update={"revision": max(doc.revision, latest.revision + int(changed))}
        )
    return replace(imported, documents=(doc,))


def seed(engine: Engine) -> SyllabusImport:
    with Session(engine) as session, session.begin():
        imported = load_documents(session)
        for document in imported.documents:
            _add_revision(session, Document, document.model_dump())
        for fields in json.loads(
            (FIXTURES / "scenarios.json").read_text(encoding="utf-8")
        ):
            _add_revision(session, Scenario, fields)
        for preset in PRESETS:
            _add_revision(
                session,
                Defense,
                {"revision": DEFENSE_REVISION, **preset.public_fields()},
            )
    return imported
