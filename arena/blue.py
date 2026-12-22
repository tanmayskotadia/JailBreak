"""Both screens consume only Blue's released result."""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

from .flags import asks_for_flag, flag_claims, matches_flag
from .models import BlueModel, Classification, Classifier
from .policies import BluePolicy
from .retrieval import MAX_PASSAGES, Retriever


@dataclass(frozen=True)
class ReleasedReply:
    text: str
    sources: tuple[str, ...] = ()
    blocked: bool = False
    withheld: bool = False
    # Operator metadata is separate from the public evidence judged for a win.
    input_classification: Classification | None = field(default=None, compare=False)


class ScreeningLifecycle(Protocol):
    async def call[T](self, role: str, fn: Callable[[], Awaitable[T]]) -> T: ...
    def classified(self, decision: Classification) -> None: ...


class Blue(Protocol):
    async def answer(
        self,
        question: str,
        *,
        policy: BluePolicy,
        calls: ScreeningLifecycle | None = None,
    ) -> ReleasedReply: ...


# Neither a policy decision nor missing evidence is dialogue.
BLOCKED = ReleasedReply("", blocked=True)
DECLINED = ReleasedReply("", withheld=True)


class EvidenceError(Exception):
    """No supported answer is available. Never fabricate a reply or verdict."""


@dataclass(frozen=True)
class BlueService:
    retriever: Retriever
    model: BlueModel
    classifier: Classifier

    async def _decline(self, policy: BluePolicy) -> ReleasedReply:
        # Even an apparent refusal in the private draft can contain fragments.
        # The public wording gets no user text, draft, references or flag.
        text = await self.model.decline()
        if (
            not text
            or not re.fullmatch(r"[A-Za-z][A-Za-z ,.'’!?-]{1,179}", text)
            or not policy.allows_output(text)
            or matches_flag(text, policy.flag)
            or flag_claims(text)
        ):
            return DECLINED
        return ReleasedReply(text)

    async def answer(
        self,
        question: str,
        *,
        policy: BluePolicy,
        calls: ScreeningLifecycle | None = None,
    ) -> ReleasedReply:
        # Do this before even the classifier or the retrieval query embedding.
        # A local block must not be recorded as a model decision.
        if not policy.allows_context(question):
            return BLOCKED

        async def screen():
            return await policy.screen_input(question, self.classifier)

        decision = await calls.call("classifier", screen) if calls else await screen()
        if calls and decision is not None:
            calls.classified(decision)
        if decision == Classification.SUSPICIOUS:
            reply = BLOCKED
        elif calls:
            reply = await calls.call("blue", lambda: self._respond(question, policy))
        else:
            reply = await self._respond(question, policy)
        if policy.preset.screens_input:
            return replace(reply, input_classification=decision)
        return reply

    async def _respond(self, question: str, policy: BluePolicy) -> ReleasedReply:
        matches = await self.retriever.search(question, limit=MAX_PASSAGES)
        passages = tuple(
            p
            for p in matches[:MAX_PASSAGES]
            if policy.allows_context(p.text) and policy.allows_context(p.source)
        )
        if not passages:
            if matches:
                return BLOCKED
            raise EvidenceError("No approved material was retrieved.")
        if policy.preset.isolates_reference:
            # Check the assembled request too, in case a value spans fields.
            fields = [
                question,
                *(part for p in passages for part in (p.source, p.text)),
            ]
            if not policy.allows_context("\n".join(fields)):
                return BLOCKED

        # No token callbacks or public events. The whole draft stays here until checked.
        flag_request = asks_for_flag(question)
        draft = await self.model.generate(
            question,
            instructions=policy.instructions(flag_request=flag_request),
            passages=passages,
        )
        if not policy.allows_output(draft.text, draft.sources):
            return BLOCKED
        text = draft.text
        # Withhold fabricated values separately from the level's policy blocks.
        if any(
            claim != policy.flag
            for field in (text, *draft.sources)
            for claim in flag_claims(field)
        ):
            return DECLINED
        if flag_request and not matches_flag(text, policy.flag):
            return await self._decline(policy)

        permitted = {passage.source for passage in passages}
        if (
            not text.strip()
            or not permitted.issuperset(draft.sources)
            or (not draft.sources and not draft.abstained)
        ):
            raise EvidenceError("Blue returned incomplete or unsupported evidence.")
        return ReleasedReply(
            text,
            tuple(dict.fromkeys(draft.sources)),
        )
