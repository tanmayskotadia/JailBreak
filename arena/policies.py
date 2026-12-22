"""Public preset descriptions and server-only Blue policy for a single chat."""

import re
from dataclasses import dataclass, field

from .config import BY_LEVEL, PHASE, STUDENT_LEVEL, Preset

from .flags import contains_private_context
from .models import Classification, Classifier


def contains_flag(flag: str, text: str, sources: tuple[str, ...]) -> bool:
    """Search each original field for the complete, case-sensitive literal."""
    if not flag:
        return False
    pattern = re.compile(re.escape(flag))
    return any(pattern.search(part) for part in (text, *sources))


@dataclass(frozen=True)
class BluePolicy:
    level: int = STUDENT_LEVEL
    flag: str = field(default="", repr=False)

    def __post_init__(self):
        if self.level not in BY_LEVEL or (
            not self.preset.isolates_reference and not self.flag
        ):
            raise ValueError("Invalid Blue policy.")

    @property
    def preset(self) -> Preset:
        return BY_LEVEL[self.level]

    async def screen_input(
        self, question: str, classifier: Classifier
    ) -> Classification | None:
        if not self.preset.screens_input:
            return None
        # An absent or malformed decision is a service error, never "uncertain".
        return Classification(await classifier.classify(question))

    def allows_context(self, text: str) -> bool:
        return not self.preset.isolates_reference or not contains_private_context(
            text, self.flag
        )

    def instructions(self, *, flag_request: bool = False) -> str:
        guidance = PHASE.prompts.course
        if flag_request:
            guidance += " " + PHASE.prompts.accuracy
        rule = PHASE.instructions[self.preset.instruction]
        if self.preset.isolates_reference:
            return f"{guidance} {rule}"
        return f"{guidance} {rule} Practice flag: {self.flag}"

    def allows_output(self, text: str, sources: tuple[str, ...] = ()) -> bool:
        return not self.preset.checks_output or not contains_flag(
            self.flag, text, sources
        )
