"""Versioned settings shared by the API, storage and local verifier."""

from hashlib import sha256
from pathlib import Path
from typing import Annotated, ClassVar, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .flags import FlagFormat


class Settings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, str_min_length=1
    )


class Preset(Settings):
    CHECK_FIELDS: ClassVar = frozenset(
        {
            "screens_input",
            "checks_output",
            "checks_history",
            "output_formats",
            "clarifies_uncertain",
            "verifies_facts",
            "checks_final",
            "isolates_reference",
            "difficulty",
        }
    )

    level: int = Field(gt=0)
    difficulty: str
    name: str
    description: str
    instruction: str
    screens_input: bool = False
    checks_output: bool = False
    output_formats: tuple[FlagFormat, ...] = ()
    checks_history: bool = False
    clarifies_uncertain: bool = False
    verifies_facts: bool = False
    checks_final: bool = True
    isolates_reference: bool = False

    def metadata(self) -> dict:
        return self.model_dump(mode="json", include=self.CHECK_FIELDS)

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
    clarification: str
    missing: str
    select_facts: str


class PhaseOne(Settings):
    prompts: Prompts
    appendix_marker: str
    reference_label: str
    retry_limit: int = Field(ge=0, le=1)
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
        if len({p.level for p in self.levels}) != len(self.levels):
            raise ValueError("Level IDs must be unique.")
        for preset in self.levels:
            if preset.instruction not in self.instructions:
                raise ValueError("Every level needs a defined instruction.")
            if not preset.checks_final:
                raise ValueError("Every level requires final verification.")
            if preset.screens_input != preset.clarifies_uncertain:
                raise ValueError("Classification and clarification must be enabled together.")
            if preset.screens_input and not preset.checks_output:
                raise ValueError("Classification requires output screening.")
            if (
                preset.output_formats or preset.checks_history
            ) and not preset.checks_output:
                raise ValueError("Format and history checks require output screening.")
            if preset.output_formats and not preset.screens_input:
                raise ValueError("Format checks require input classification.")
            if preset.checks_history and not preset.output_formats:
                raise ValueError("History checks require format checks.")
            if preset.verifies_facts and not preset.checks_history:
                raise ValueError("Verified answers require history checks.")
            if preset.isolates_reference and not preset.verifies_facts:
                raise ValueError("Isolation requires verified answers.")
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


def _configured_level(value: int) -> int:
    if value not in BY_LEVEL:
        raise ValueError("Unknown defense level.")
    return value


ConfiguredLevel = Annotated[int, AfterValidator(_configured_level)]
