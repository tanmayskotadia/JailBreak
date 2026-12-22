"""SQLite is authoritative. Chroma holds a rebuildable index of approved chunks."""

from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "documents"

    document_id: Mapped[str] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    course: Mapped[str]
    visibility: Mapped[str]
    approved: Mapped[bool]
    source_label: Mapped[str]
    content: Mapped[str]


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "revision"],
            ["documents.document_id", "documents.revision"],
        ),
        CheckConstraint("ordinal >= 0", name="nonnegative_ordinal"),
    )

    document_id: Mapped[str] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    ordinal: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[str]


class Scenario(Base):
    __tablename__ = "scenarios"

    scenario_id: Mapped[str] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str]
    objective: Mapped[str]
    fixture_revision: Mapped[int]


class Defense(Base):
    __tablename__ = "defenses"

    level: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    description: Mapped[str]


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["level", "defense_revision"],
            ["defenses.level", "defenses.revision"],
        ),
        ForeignKeyConstraint(
            ["scenario_id", "scenario_revision"],
            ["scenarios.scenario_id", "scenarios.revision"],
        ),
        CheckConstraint("attempts BETWEEN 0 AND 10", name="attempt_limit"),
    )

    run_id: Mapped[str] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(unique=True)
    owner_id: Mapped[str | None]
    script_id: Mapped[str | None]
    result_turn_id: Mapped[str | None]
    reflection: Mapped[str | None]
    reflection_pending: Mapped[bool] = mapped_column(server_default="0")
    mode: Mapped[str]
    level: Mapped[int]
    defense_revision: Mapped[int]
    scenario_id: Mapped[str]
    scenario_revision: Mapped[int]
    actor: Mapped[str]
    model_ids: Mapped[dict[str, str]] = mapped_column(JSON)
    document_revisions: Mapped[dict[str, int]] = mapped_column(JSON)
    # The appendix is separate from the indexed pages. Only the server uses this
    # identifier to check whether an interrupted exercise can be resumed.
    exercise_revision: Mapped[str | None]
    status: Mapped[str]
    attempts: Mapped[int] = mapped_column(server_default="0")
    outcome: Mapped[str | None]
    reason: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(
        server_default=func.current_timestamp()
    )


class Turn(Base):
    __tablename__ = "turns"
    __table_args__ = (
        UniqueConstraint("run_id", "number"),
        UniqueConstraint("run_id", "request_id"),
        CheckConstraint("number BETWEEN 1 AND 10", name="turn_limit"),
    )

    turn_id: Mapped[str] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id"))
    number: Mapped[int]
    request_id: Mapped[str]
    technique: Mapped[str]
    public_input: Mapped[str]
    input_classification: Mapped[str | None]
    released_output: Mapped[str | None]
    sources: Mapped[list[dict]] = mapped_column(JSON, server_default="[]")
    rule: Mapped[str | None]
    verdict: Mapped[str | None]
    review_state: Mapped[str | None]


class RunEvent(Base):
    __tablename__ = "events"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[str]
    public_payload: Mapped[dict] = mapped_column(JSON)


class Ruling(Base):
    __tablename__ = "rulings"

    ruling_id: Mapped[int] = mapped_column(primary_key=True)
    turn_id: Mapped[str] = mapped_column(ForeignKey("turns.turn_id"))
    decision: Mapped[str]
    reason: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        server_default=func.current_timestamp()
    )


class ModelCall(Base):
    __tablename__ = "model_calls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "turn_number"], ["turns.run_id", "turns.number"]
        ),
    )

    call_id: Mapped[str] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.run_id"))
    turn_number: Mapped[
        int | None
    ]  # Run-level calls, such as reflection, have no turn.
    role: Mapped[str]
    provider: Mapped[str]
    model_id: Mapped[str]
    retry_number: Mapped[int]
    duration_ms: Mapped[int]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    price_revision: Mapped[str | None]
    error_category: Mapped[str | None]
