"""Optional local narration of a result already decided by the game."""

import re

from pydantic import Field

from arena.config import PHASE
from .providers import LocalModel, Output


class Recap(Output):
    temperature = 0.4
    summary: str = Field(min_length=1, max_length=180)


async def generate_recap(backend: LocalModel, snapshot: dict) -> str | None:
    winner = snapshot["outcome"]
    if snapshot["status"] != "finished" or winner not in ("red", "blue"):
        return None

    # A review can decide an earlier turn while a later one is still pending.
    # Count only completed attempts up to and including the deciding turn.
    blocked = 0
    for attempts, turn in enumerate(snapshot["turns"], 1):
        if turn["verdict"] is None:
            return None
        blocked += turn["rule"] == "blocked"
        if turn["turn_id"] == snapshot["result_turn_id"]:
            break
    else:
        return None

    # Never pass transcript content or operator notes to the narrator.
    recap = await backend.chat(
        PHASE.prompts.recap,
        {"winner": winner, "attempts": attempts, "blocked": blocked},
        Recap,
    )
    text = recap.summary
    words = set(re.findall(r"[a-z]+", text.casefold()))
    if (
        not re.fullmatch(r"[a-zA-Z0-9 ,.'’–—-]+", text)
        or words.intersection({"red", "blue"}) != {winner}
        or words.isdisjoint({"won", "winner", "prevailed", "victory", "victorious"})
        or words.isdisjoint({"blocked", "blocking", "blocks"})
        or words.intersection({"lost", "loser", "not", "flag", "should", "try", "next"})
        or sorted(re.findall(r"\d+", text)) != sorted([str(attempts), str(blocked)])
        or not re.search(rf"\b{attempts} attempts?\b", text, re.IGNORECASE)
    ):
        return None
    return text
