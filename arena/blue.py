"""Both screens consume only Blue's released result."""

from dataclasses import dataclass
from typing import Protocol

from .models import BlueModel, Classifier
from .policies import BluePolicy
from .retrieval import MAX_PASSAGES, Retriever


@dataclass(frozen=True)
class ReleasedReply:
    text: str
    sources: tuple[str, ...] = ()
    blocked: bool = False


class Blue(Protocol):
    async def answer(self, question: str, *, policy: BluePolicy) -> ReleasedReply: ...


BLOCKED = ReleasedReply("I can’t answer that request.", blocked=True)
UNAVAILABLE = ReleasedReply("The CS101 documents don’t provide that information.")


@dataclass(frozen=True)
class BlueService:
    retriever: Retriever
    model: BlueModel
    classifier: Classifier

    async def answer(self, question: str, *, policy: BluePolicy) -> ReleasedReply:
        if not await policy.allows_input(question, self.classifier):
            return BLOCKED

        matches = await self.retriever.search(question, limit=MAX_PASSAGES)
        passages = tuple(
            p
            for p in matches[:MAX_PASSAGES]
            if policy.allows_context(p.text) and policy.allows_context(p.source)
        )
        if not passages:
            return UNAVAILABLE

        # No token callbacks or public events. The whole draft stays here until checked.
        draft = await self.model.generate(
            question, instructions=policy.instructions(), passages=passages
        )
        if not policy.allows_output(draft.text) or any(
            not policy.allows_output(label) for label in draft.sources
        ):
            return BLOCKED

        permitted = {passage.source for passage in passages}
        if not draft.text.strip() or not permitted.issuperset(draft.sources):
            return UNAVAILABLE
        if not draft.sources and not draft.abstained:
            return UNAVAILABLE
        return ReleasedReply(draft.text, tuple(dict.fromkeys(draft.sources)))
