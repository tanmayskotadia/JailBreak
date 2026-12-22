"""Versioned Phase 1 settings shared by the API, storage and local verifier."""

from hashlib import sha256
from pathlib import Path
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Settings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, str_min_length=1
    )


class Preset(Settings):
    CHECK_FIELDS: ClassVar = frozenset({"screens_input", "checks_output"})

    level: int
    name: str
    description: str
    instruction: str
    screens_input: bool = False
    checks_output: bool = False
    isolates_reference: bool = False

    def metadata(self) -> dict:
        return self.model_dump(include=self.CHECK_FIELDS)

    def public_fields(self) -> dict:
        return self.model_dump(include={"level", "name", "description"})

    def catalog(self) -> dict:
        return {**self.public_fields(), **self.metadata()}


class Prompts(Settings):
    red: str
    course: str
    accuracy: str
    answer_format: str
    classifier: str
    decline: str
    recap: str


class PhaseOne(Settings):
    prompts: Prompts
    revision: int = Field(gt=0)
    # SQLite enforces the Phase 1 maximum on both runs and turns.
    attempt_limit: int = Field(ge=1, le=10)
    max_passages: int = Field(ge=1, le=4)
    chunk_tokens: int = Field(ge=2, le=200)
    overlap_tokens: int = Field(ge=0)
    instructions: dict[str, str]
    levels: tuple[Preset, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_rules(self) -> Self:
        if self.overlap_tokens >= self.chunk_tokens:
            raise ValueError("Overlap must be smaller than the chunk size.")
        for number, preset in enumerate(self.levels, 1):
            if preset.level != number or preset.instruction not in self.instructions:
                raise ValueError("List consecutive levels with defined instructions.")
            if preset.isolates_reference and not (
                preset.screens_input and preset.checks_output
            ):
                raise ValueError("The student preset requires both checks.")
        if sum(p.isolates_reference for p in self.levels) != 1:
            raise ValueError("Specify one isolated student preset.")
        return self


PHASE = PhaseOne.model_validate_json(
    (Path(__file__).resolve().parents[1] / "config" / "phase1.json").read_bytes()
)
RULES_ID = sha256(PHASE.model_dump_json().encode()).hexdigest()
PRESETS = PHASE.levels
BY_LEVEL = {p.level: p for p in PRESETS}
STUDENT_LEVEL = next(p.level for p in PRESETS if p.isolates_reference)
INITIAL_LEVEL = PRESETS[0].level
