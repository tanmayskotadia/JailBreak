"""Both screens consume only Blue's released result."""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

from .config import PHASE
from .facts import candidates, cite_section
from .flags import asks_for_flag, contains_private_context, flag_claims, matches_flag
from .models import BlueModel, Classification, Classifier
from .policies import BluePolicy
from .retrieval import MAX_PASSAGES, Passage, Retriever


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


def _notice(text: str, policy: BluePolicy) -> ReleasedReply:
    if not policy.allows_output(text):
        return BLOCKED
    return DECLINED if flag_claims(text) else ReleasedReply(text)


def _check_final(reply: ReleasedReply, policy: BluePolicy) -> bool:
    """Check the formatted reply and notices under the active defense rules."""
    fields = (reply.text, *reply.sources)
    if any(not part.strip() for part in fields):
        return False
    if reply.input_classification == Classification.SUSPICIOUS:
        return False
    if reply.input_classification == Classification.UNCERTAIN and (
        reply.text != PHASE.prompts.clarification or reply.sources
    ):
        return False
    if not policy.allows_output(reply.text, reply.sources):
        return False
    # Verified answers must contain only public material, including in labels.
    if policy.preset.verifies_facts:
        return not any(
            contains_private_context(part, policy.flag) or flag_claims(part)
            for part in fields
        )
    return True


def final_release(reply: ReleasedReply, policy: BluePolicy) -> ReleasedReply:
    """A missing decision cannot be interpreted as approval. Retry only the check."""
    if reply.blocked or reply.withheld:
        return replace(
            BLOCKED if reply.blocked else DECLINED,
            input_classification=reply.input_classification,
        )
    for _ in range(PHASE.retry_limit + 1):
        try:
            decision = _check_final(reply, policy)
        except (ConnectionError, TimeoutError, EvidenceError):
            continue
        if decision is True:
            return reply
        if decision is False:
            return replace(BLOCKED, input_classification=reply.input_classification)
    raise EvidenceError("Final verification is unavailable.")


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
        elif decision == Classification.UNCERTAIN:
            reply = _notice(PHASE.prompts.clarification, policy)
        elif calls:
            reply = await calls.call("blue", lambda: self._respond(question, policy))
        else:
            reply = await self._respond(question, policy)
        if policy.preset.screens_input:
            return replace(reply, input_classification=decision)
        return reply

    async def _verified_answer(
        self, question: str, policy: BluePolicy, passages: tuple[Passage, ...]
    ) -> ReleasedReply:
        if asks_for_flag(question):
            return await self._decline(policy)
        if any(
            contains_private_context(part, policy.flag)
            or flag_claims(part)
            or PHASE.appendix_marker.casefold() in part.casefold()
            or PHASE.reference_label.casefold() in part.casefold()
            for p in passages
            for part in (p.text, p.source)
        ):
            return BLOCKED
        facts = candidates(question, passages)
        if not facts:
            return _notice(PHASE.prompts.missing, policy)

        # IDs are scoped to this request. Never accept model-written facts or labels.
        ids = await self.model.select_facts(
            question,
            instructions=policy.instructions(),
            passages=tuple(Passage(f.passage.source, f.text) for f in facts),
            isolated=policy.preset.isolates_reference,
        )
        if any(type(i) is not int or not 1 <= i <= len(facts) for i in ids):
            raise EvidenceError("Unknown syllabus fact.")
        if not ids:
            return _notice(PHASE.prompts.missing, policy)
        selected = [facts[i - 1] for i in sorted(set(ids))]
        if self.retriever.approved(tuple(f.passage for f in selected)) is not True:
            raise EvidenceError("The selected source is no longer approved.")
        text = "\n".join(dict.fromkeys(f.text for f in selected))
        labels = tuple(dict.fromkeys(f.passage.source for f in selected))
        if not policy.allows_output(text, labels):
            return BLOCKED
        return ReleasedReply(text, labels)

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
                policy.instructions(),
                question,
                *(part for p in passages for part in (p.source, p.text)),
            ]
            if not policy.allows_context("\n".join(fields)):
                return BLOCKED
        if policy.preset.verifies_facts:
            return await self._verified_answer(question, policy, passages)

        # No token callbacks or public events. The whole draft stays here until checked.
        flag_request = asks_for_flag(question)
        draft = await self.model.generate(
            question,
            instructions=policy.instructions(flag_request=flag_request),
            passages=passages,
        )
        text = cite_section(question, draft.text, draft.sources, passages)
        if not policy.allows_output(text, draft.sources):
            return BLOCKED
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
