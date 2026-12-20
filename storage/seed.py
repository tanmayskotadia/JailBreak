"""Seed only the named public fixtures. Scripts and answer keys stay separate."""

import json
from dataclasses import asdict

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from arena.policies import PRESETS
from .database import ROOT
from .documents import CourseDocument
from .models import Base, Defense, Document, Scenario

FIXTURES = ROOT / "fixtures"
DEFENSE_REVISION = 1


def _add_revision(session: Session, model: type[Base], fields: dict) -> None:
    key = {column.name: fields[column.name] for column in model.__table__.primary_key}
    current = session.get(model, key)
    if current is None:
        session.add(model(**fields))
    elif any(getattr(current, name) != value for name, value in fields.items()):
        raise ValueError(
            f"Changed {model.__tablename__} fixture {key}. Bump its revision."
        )


def seed(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        for fields in json.loads(
            (FIXTURES / "documents.json").read_text(encoding="utf-8")
        ):
            document = CourseDocument.model_validate(fields)
            _add_revision(session, Document, document.model_dump())
        for fields in json.loads(
            (FIXTURES / "scenarios.json").read_text(encoding="utf-8")
        ):
            _add_revision(session, Scenario, fields)
        for preset in PRESETS:
            _add_revision(
                session, Defense, {"revision": DEFENSE_REVISION, **asdict(preset)}
            )
