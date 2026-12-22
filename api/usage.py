"""Collect only reported token counts for one model-call log entry."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


def _sum_counts(*values: object) -> int | None:
    """Do not log partial totals or let malformed metadata break SQLite writes."""
    total = 0
    for value in values:
        if type(value) is not int or value < 0:
            return None
        total += value
    return total if total <= 2**63 - 1 else None


@dataclass(slots=True)
class CallUsage:
    price_revision: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    _reported: bool = False

    def add(self, inputs: int | None, outputs: int | None) -> None:
        # Blue may use a separate generation for a public refusal.
        if self._reported:
            inputs = _sum_counts(self.input_tokens, inputs)
            outputs = _sum_counts(self.output_tokens, outputs)
        self.input_tokens = inputs
        self.output_tokens = outputs
        self._reported = True

    def as_dict(self) -> dict[str, int | str | None]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "price_revision": self.price_revision,
        }


_current: ContextVar[CallUsage | None] = ContextVar("model_call_usage", default=None)


@contextmanager
def track_usage(*, price_revision: str | None = None) -> Iterator[CallUsage]:
    """Scope accounting to the current task and retry, including failed parses."""
    usage = CallUsage(price_revision=price_revision or None)
    token = _current.set(usage)
    try:
        yield usage
    finally:
        _current.reset(token)


def record_usage(data: object) -> None:
    """Read numeric counters only. Never retain model responses or pricing guesses."""
    current = _current.get()
    if current is None:
        return
    body = data if isinstance(data, dict) else {}
    gemini = body.get("usageMetadata")
    local = body.get("usage")
    if isinstance(gemini, dict):
        # Gemini reports thought and tool tokens separately. Cached input tokens
        # are already included in its prompt count.
        current.add(
            _sum_counts(
                gemini.get("promptTokenCount"), gemini.get("toolUsePromptTokenCount", 0)
            ),
            _sum_counts(
                gemini.get("candidatesTokenCount"), gemini.get("thoughtsTokenCount", 0)
            ),
        )
    elif isinstance(local, dict):
        current.add(
            _sum_counts(local.get("prompt_tokens")),
            _sum_counts(local.get("completion_tokens")),
        )
    else:
        current.add(None, None)
