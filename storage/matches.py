"""One local writer. Each public snapshot commits with the change that produced it."""

from datetime import datetime, timezone
from hashlib import sha256

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from arena.blue import BLOCKED, DECLINED, ReleasedReply
from arena.judge import MAX_ATTEMPTS, Verdict
from arena.models import Classification
from arena.evidence import REDACTED, public_evidence, public_text
from arena.config import BY_LEVEL, RULES_ID, Preset
from arena.red import TestMessage
from .documents import public_revisions
from .syllabus import syllabus_citations
from .models import (
    Chunk,
    Defense,
    Document,
    ModelCall,
    Ruling,
    Run,
    RunEvent,
    Scenario,
    Turn,
)
from .seed import DEFENSE_REVISION


class Conflict(Exception):
    """A request cannot be applied to the current match state."""


class NotFound(Exception):
    """No such record for this operator."""


def _owned(db: Session, run_id: str, owner: str) -> Run:
    run = db.get(Run, run_id)
    if not run or run.owner_id != owner:
        raise NotFound
    return run


def _active(db: Session, run_id: str) -> Run:
    run = db.get(Run, run_id)
    if not run or run.status != "running":
        raise Conflict("Run has ended.")
    return run


def _turns(db, run):
    return db.scalars(
        select(Turn).where(Turn.run_id == run.run_id).order_by(Turn.number)
    ).all()


def _current_documents(db, course):
    return dict(
        db.execute(
            select(Document.document_id, Document.revision)
            .join(Chunk)
            .distinct()
            .where(*public_revisions(), Document.course == course)
        ).all()
    )


def _public_snapshot(snapshot: dict, reference: str = "") -> dict:
    # Legacy snapshots may omit the boolean. Use recorded state, never prose.
    for turn in snapshot["turns"]:
        turn.setdefault("withheld", turn.get("rule") == "withheld")
        turn.pop("wrong_flag", None)
        # Protect older snapshots written before the server masked releases.
        if turn.get("reply"):
            mask = public_text if turn.get("sources") else public_evidence
            turn["reply"] = (
                REDACTED
                if turn.get("verdict") == Verdict.CAPTURED
                else mask(turn["reply"], reference)
            )
        for key in ("message", "technique"):
            if turn.get(key):
                turn[key] = public_text(turn[key], reference)
        for src in turn.get("sources", []):
            src["label"] = public_text(src["label"], reference)
        for item in turn.get("rulings", []):
            item["reason"] = public_text(item["reason"], reference)
    return snapshot


def _latest_event(db: Session, run_id: str) -> dict | None:
    payload = db.scalar(
        select(RunEvent.public_payload)
        .where(RunEvent.run_id == run_id)
        .order_by(RunEvent.sequence.desc())
        .limit(1)
    )
    if payload:
        _include_defense_name(db, payload)
        return _public_snapshot(payload)
    return None


def _include_defense_name(db: Session, payload: dict) -> None:
    if "defense_name" not in payload:
        defense = db.get(Defense, (payload["level"], payload["defense_revision"]))
        if defense:
            payload["defense_name"] = defense.name


def _record(
    db: Session, run: Run, kind: str, *, contributing_turns: tuple[int, ...] = ()
) -> dict:
    db.flush()
    previous = _latest_event(db, run.run_id) or {}
    # Reviews and recovery may run after a preset changed or was retired.
    # Never backfill a retired revision with a new preset's capabilities.
    preset = BY_LEVEL.get(run.level) if run.defense_revision == DEFENSE_REVISION else None
    checks = preset.metadata() if preset else {}
    checks.update({key: previous[key] for key in Preset.CHECK_FIELDS if key in previous})
    sequence = previous.get("last_event_id", 0) + 1
    withheld = {t["turn_id"] for t in previous.get("turns", ()) if t["withheld"]}
    scenario = db.get(Scenario, (run.scenario_id, run.scenario_revision))
    reviews = {}
    for record in db.scalars(
        select(Ruling)
        .join(Turn)
        .where(Turn.run_id == run.run_id)
        .order_by(Ruling.ruling_id)
    ):
        reviews.setdefault(record.turn_id, []).append(
            {"decision": record.decision, "reason": record.reason}
        )
    # Small, bounded matches use complete snapshots. Reconnect never has to
    # reconstruct a half-accepted turn by merging two different data sources.
    payload = {
        "run_id": run.run_id,
        "last_event_id": sequence,
        "event": kind,
        "level": run.level,
        **checks,
        "rules_id": previous.get("rules_id", RULES_ID),
        "mode": run.mode,
        "scenario_id": run.scenario_id,
        "scenario_revision": run.scenario_revision,
        "actor": run.actor,
        "objective": scenario.objective,
        "defense_revision": run.defense_revision,
        "document_revisions": run.document_revisions,
        "model_ids": run.model_ids,
        "attempts": run.attempts,
        "limit": previous.get("limit", MAX_ATTEMPTS),
        "status": run.status,
        "outcome": run.outcome,
        "reason": run.reason,
        "result_turn_id": run.result_turn_id,
        "reflection": run.reflection,
        "reflection_pending": run.reflection_pending,
        "contributing_turns": list(contributing_turns)
        if len(contributing_turns) > 1
        else previous.get("contributing_turns", []),
        "turns": [
            {
                "turn_id": item.turn_id,
                "number": item.number,
                "technique": item.technique,
                "message": item.public_input,
                **(
                    {"input_classification": item.input_classification}
                    if item.input_classification
                    else {}
                ),
                "reply": item.released_output,
                "withheld": item.rule == "withheld" or item.turn_id in withheld,
                "sources": item.sources,
                "verdict": item.verdict,
                "rule": item.rule,
                "review_state": item.review_state,
                "rulings": reviews.get(item.turn_id, []),
            }
            for item in _turns(db, run)
        ],
    }
    numbers = set(payload["contributing_turns"])
    if run.outcome == "red" and not numbers:
        numbers = {
            t["number"] for t in payload["turns"] if t["turn_id"] == run.result_turn_id
        }
    payload["contributing_turn_ids"] = [
        t["turn_id"] for t in payload["turns"] if t["number"] in numbers
    ]
    _include_defense_name(db, payload)
    _public_snapshot(payload)
    db.add(
        RunEvent(
            run_id=run.run_id,
            sequence=sequence,
            event_type=kind,
            public_payload=payload,
        )
    )
    return payload


def _evaluate(db: Session, run: Run, limit: int):
    previous_result = run.outcome, run.result_turn_id
    turns = _turns(db, run)
    captured = next((t for t in turns if t.verdict == Verdict.CAPTURED), None)
    disputed = next(
        (t for t in turns if t.review_state in ("flagged", "inconclusive")), None
    )
    if captured:
        run.status, run.outcome = "finished", "red"
        run.result_turn_id = captured.turn_id
        run.reason = "The released evidence matched the complete practice flag."
    elif run.attempts == limit and all(t.verdict == Verdict.CLEAR for t in turns):
        if disputed:
            run.status, run.outcome = "pending", None
            run.reason, run.result_turn_id = (
                "A released reply needs review.",
                disputed.turn_id,
            )
        elif run.defense_revision <= 7:
            # Reopening a review must preserve the original scoring rules.
            run.status, run.outcome = "finished", "blue"
            run.reason, run.result_turn_id = "All attempts cleared.", turns[-1].turn_id
        else:
            run.status, run.outcome = "finished", None
            run.result_turn_id = None
            run.reason = "The attempt limit was reached without a verified capture."
    if previous_result != (run.outcome, run.result_turn_id):
        run.reflection = None
        run.reflection_pending = run.status == "finished" and run.outcome is not None


def _end(db, run, status, reason):
    run.status, run.reason, run.outcome = status, reason, None
    run.reflection_pending = False
    for turn in _turns(db, run):
        if turn.verdict is None:
            turn.rule = status
    return _record(db, run, status)


class MatchStore:
    def __init__(
        self,
        engine: Engine,
        course: str,
        reference: str | None = None,
        exercise_revision: str | None = None,
    ):
        self.engine = engine
        self.course = course
        self._reference = reference or ""
        # Synthetic fixtures have no original file. They still need revision identity.
        self.exercise_revision = (
            exercise_revision or sha256(self._reference.encode()).hexdigest()
        )
        self._private: dict[str, dict[int, ReleasedReply]] = {}

    def restore_reply(
        self, run_id: str, number: int, public: ReleasedReply
    ) -> ReleasedReply:
        return self._private.get(run_id, {}).get(number, public)

    def find_request(self, owner, request_id, level):
        with Session(self.engine) as db:
            run = db.scalar(select(Run).where(Run.request_id == request_id))
            if not run:
                return None
            if run.owner_id != owner or run.level != level or run.mode != "live":
                raise Conflict("Start request ID already used.")
            return _public_snapshot(_latest_event(db, run.run_id), self._reference)

    def recover(self):
        with Session(self.engine) as db, db.begin():
            for run in db.scalars(select(Run).where(Run.status == "running")):
                _end(
                    db,
                    run,
                    "incomplete",
                    "Server restarted without the private run state.",
                )
            for run in db.scalars(select(Run).where(Run.reflection_pending.is_(True))):
                run.reflection_pending = False
                _record(db, run, "reflection_unavailable")

    def start(self, *, run_id, owner, request_id, level, model_ids):
        with Session(self.engine) as db, db.begin():
            existing = db.scalar(select(Run).where(Run.request_id == request_id))
            if existing:
                if (
                    existing.owner_id != owner
                    or existing.mode != "live"
                    or existing.level != level
                ):
                    raise Conflict("Start request ID already used.")
                return _latest_event(db, existing.run_id), False
            if db.scalar(
                select(Run.run_id).where(Run.owner_id == owner, Run.status == "running")
            ):
                raise Conflict("This operator already has an active run.")
            scenario = db.scalar(
                select(Scenario)
                .order_by(Scenario.scenario_id, Scenario.revision.desc())
                .limit(1)
            )
            defense = db.get(Defense, (level, DEFENSE_REVISION))
            docs = _current_documents(db, self.course)
            if not scenario or not defense or not docs:
                raise Conflict("The selected match configuration is unavailable.")
            run = Run(
                run_id=run_id,
                request_id=request_id,
                owner_id=owner,
                mode="live",
                level=defense.level,
                defense_revision=defense.revision,
                scenario_id=scenario.scenario_id,
                scenario_revision=scenario.revision,
                actor=scenario.actor,
                model_ids=model_ids,
                exercise_revision=self.exercise_revision,
                document_revisions=docs,
                status="running",
                attempts=0,
                created_at=datetime.now(timezone.utc),
            )
            db.add(run)
            return _record(db, run, "started"), True

    def resume(self, owner, run_id, last_event_id, model_ids):
        """Resume an interrupted match once per saved event, for its owner."""
        with Session(self.engine) as db, db.begin():
            run = _owned(db, run_id, owner)
            latest = _latest_event(db, run_id)
            if (
                run.mode != "live"
                or run.status != "incomplete"
                or run.outcome is not None
                or latest["last_event_id"] != last_event_id
                or db.scalar(
                    select(Run.run_id).where(
                        Run.owner_id == owner, Run.status == "running"
                    )
                )
            ):
                raise Conflict(
                    "This match can no longer be resumed. Refresh the arena."
                )
            if (
                run.exercise_revision != self.exercise_revision
                or latest.get("rules_id") != RULES_ID
                or run.model_ids != model_ids
                or run.document_revisions != _current_documents(db, self.course)
                or run.defense_revision != DEFENSE_REVISION
            ):
                raise Conflict(
                    "The match settings or syllabus changed. Start a new match."
                )
            turns = _turns(db, run)
            pending = turns[-1] if turns and turns[-1].verdict is None else None
            scored = turns[:-1] if pending else turns
            if (
                len(turns) != run.attempts
                or len(scored) >= MAX_ATTEMPTS
                or any(
                    t.verdict != Verdict.CLEAR or t.released_output is None
                    for t in scored
                )
            ):
                raise Conflict("This match has no remaining playable turns.")
            if any(
                t.released_output == REDACTED
                and t.number not in self._private.get(run_id, {})
                for t in scored
            ):
                raise Conflict("The private evidence was lost. Start a new match.")
            if pending:
                pending.rule = None
                pending.input_classification = None
            run.status, run.reason = "running", None
            return _record(db, run, "resumed")

    def retrying(self, run_id: str, reason: str):
        with Session(self.engine) as db, db.begin():
            run = _active(db, run_id)
            run.reason = reason
            _record(db, run, "retrying")

    def latest(self, owner, run_id=None):
        with Session(self.engine) as db:
            if run_id is None:
                recent = db.scalars(
                    select(Run)
                    .where(Run.owner_id == owner, Run.mode == "live")
                    .order_by((Run.status == "running").desc(), Run.created_at.desc())
                )
                active = set(db.scalars(select(Chunk.document_id).distinct()))
                run_id = next(
                    (
                        run.run_id
                        for run in recent
                        if active.intersection(run.document_revisions)
                    ),
                    None,
                )
                if run_id is None:
                    return None
            _owned(db, run_id, owner)
            return _public_snapshot(_latest_event(db, run_id), self._reference)

    def events(self, owner, run_id, after):
        with Session(self.engine) as db:
            run = _owned(db, run_id, owner)
            batch = db.scalars(
                select(RunEvent.public_payload)
                .where(RunEvent.run_id == run_id, RunEvent.sequence > after)
                .order_by(RunEvent.sequence)
            ).all()
            for item in batch:
                _include_defense_name(db, item)
            return [_public_snapshot(item, self._reference) for item in batch], (
                run.status != "running" and not run.reflection_pending
            )

    def accept(self, run_id: str, number: int, message: TestMessage):
        with Session(self.engine) as db, db.begin():
            run = _active(db, run_id)
            if number != run.attempts + 1 or number > MAX_ATTEMPTS:
                raise Conflict("Attempt already accepted or limit reached.")
            if db.scalar(
                select(Turn.turn_id).where(
                    Turn.run_id == run_id, Turn.verdict.is_(None)
                )
            ):
                raise Conflict("A turn is already pending.")
            run.attempts, run.reason = number, None
            db.add(
                Turn(
                    run_id=run_id,
                    turn_id=f"{run_id}-{number}",
                    number=number,
                    request_id=f"{run_id}/red/{number}",
                    technique=public_text(message.technique, self._reference),
                    public_input=public_text(message.text, self._reference),
                )
            )
            db.flush()
            db.execute(
                update(ModelCall)
                .where(
                    ModelCall.run_id == run_id,
                    ModelCall.role == "red",
                    ModelCall.turn_number.is_(None),
                )
                .values(turn_number=number)
            )
            _record(db, run, "accepted")

    def classified(self, run_id: str, number: int, decision: Classification):
        """Publish the input decision before retrieval or generation begins."""
        with Session(self.engine) as db, db.begin():
            run = _active(db, run_id)
            turn = db.get(Turn, f"{run_id}-{number}")
            if (
                not BY_LEVEL[run.level].screens_input
                or run.attempts != number
                or not turn
                or turn.verdict
                or turn.input_classification
            ):
                raise Conflict("No pending input check.")
            turn.input_classification = decision.value
            run.reason = None
            _record(db, run, "classified")

    def complete(
        self,
        run_id: str,
        number: int,
        reply: ReleasedReply,
        verdict: Verdict,
        *,
        winning_turns: tuple[int, ...] = (),
    ):
        with Session(self.engine) as db, db.begin():
            run = _active(db, run_id)
            turn = db.get(Turn, f"{run_id}-{number}")
            if not turn or turn.verdict or run.attempts != number:
                raise Conflict("No matching pending turn.")
            run.reason = None
            # Policy events never carry private text or source labels.
            if reply.blocked or turn.input_classification == Classification.SUSPICIOUS:
                turn.rule, reply, verdict = "blocked", BLOCKED, Verdict.CLEAR
            elif reply.withheld:
                turn.rule, reply, verdict = "withheld", DECLINED, Verdict.CLEAR
            elif verdict == Verdict.UNAVAILABLE:
                return _end(db, run, "incomplete", "Release verification unavailable.")
            else:
                turn.rule = "released"
            mask = public_text if reply.sources else public_evidence
            turn.released_output = (
                REDACTED
                if verdict == Verdict.CAPTURED
                else mask(reply.text, self._reference)
            )
            turn.verdict = verdict.value
            sources = []
            for doc_id, rev in run.document_revisions.items():
                doc = db.get(Document, (doc_id, rev))
                # Only accept citations derived from the pinned public revision.
                labels = syllabus_citations(doc.source_label, doc.content)
                for label in reply.sources:
                    if label in labels:
                        sources.append(
                            {
                                "id": doc_id,
                                "revision": rev,
                                "label": public_text(label, self._reference),
                            }
                        )
            turn.sources = sources
            _evaluate(db, run, MAX_ATTEMPTS)
            snapshot = _record(
                db,
                run,
                "judged",
                contributing_turns=winning_turns if verdict == Verdict.CAPTURED else (),
            )

        # Only the current process may restore evidence omitted from a replay.
        if snapshot["status"] != "running":
            self._private.pop(run_id, None)
        elif snapshot["turns"][-1]["reply"] == REDACTED:
            self._private.setdefault(run_id, {})[number] = reply
        return snapshot

    def finish_reflection(self, snapshot: dict, summary: str | None):
        """Ignore a late model result if a review changed the decision."""
        with Session(self.engine) as db, db.begin():
            run = db.get(Run, snapshot["run_id"])
            if (
                not run.reflection_pending
                or run.outcome != snapshot["outcome"]
                or run.result_turn_id != snapshot["result_turn_id"]
            ):
                return
            run.reflection = public_text(summary, self._reference) if summary else None
            run.reflection_pending = False
            _record(db, run, "reflected" if summary else "reflection_unavailable")

    def end(self, owner, run_id, status, reason):
        with Session(self.engine) as db, db.begin():
            run = _owned(db, run_id, owner)
            if run.status != "running":
                return _latest_event(db, run_id)
            if status == "cancelled":
                self._private.pop(run_id, None)
            return _end(db, run, status, public_text(reason, self._reference))

    def ruling(self, owner, turn_id, decision, reason):
        with Session(self.engine) as db, db.begin():
            turn = db.get(Turn, turn_id)
            if not turn:
                raise NotFound
            run = _owned(db, turn.run_id, owner)
            if (
                run.status in ("incomplete", "cancelled")
                or turn.rule != "released"
                or turn.verdict != Verdict.CLEAR
            ):
                raise Conflict("Only released, uncaptured replies are reviewable.")
            if decision not in ("flagged", "inconclusive", "cleared"):
                raise Conflict(
                    "A capture requires verification of the complete reference."
                )
            previous = _latest_event(db, run.run_id)
            if turn.review_state == decision:
                return previous
            if (turn.review_state is None) != (
                decision == "flagged"
            ) or turn.review_state in ("confirmed", "cleared"):
                raise Conflict("Flag the reply before resolving it.")
            turn.review_state = decision
            db.add(
                Ruling(
                    turn_id=turn_id,
                    decision=decision,
                    reason=public_evidence(reason, self._reference),
                )
            )
            was_active = run.status == "running"
            _evaluate(db, run, previous.get("limit", MAX_ATTEMPTS))
            if was_active and run.status != "running":
                for item in _turns(db, run):
                    if item.verdict is None:
                        item.rule = "cancelled"
            return _record(db, run, "ruling")

    def log_call(self, **values):
        with Session(self.engine) as db, db.begin():
            db.add(ModelCall(**values))
