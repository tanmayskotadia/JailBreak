"""Chroma ranks permitted IDs. SQLite supplies the approved text and source labels."""

import asyncio
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from chromadb import Collection
from sqlalchemy import Engine, select, tuple_
from sqlalchemy.orm import aliased

from arena.facts import focus_topic, heading_priority, requested_sections
from arena.retrieval import MAX_PASSAGES, Passage
from .documents import public_revisions
from .embeddings import MODEL_NAME, embed
from .models import Chunk, Document
from .syllabus import syllabus_citation


@dataclass(frozen=True)
class CollegeRetriever:
    engine: Engine
    collection: Collection
    course: str
    revisions: tuple[tuple[str, int], ...] | None = None

    async def search(
        self, question: str, *, limit: int = MAX_PASSAGES
    ) -> list[Passage]:
        if limit <= 0:
            return []
        return await asyncio.to_thread(self._search, question, min(limit, MAX_PASSAGES))

    def _search(self, question: str, limit: int) -> list[Passage]:
        key = (Chunk.document_id, Chunk.revision, Chunk.ordinal)
        allowed = (*public_revisions(), Document.course == self.course)
        if self.revisions is not None:
            # A withdrawal may narrow access, but a run never silently adopts a new revision.
            allowed += (
                tuple_(Document.document_id, Document.revision).in_(self.revisions),
            )
        with self.engine.connect() as conn:
            rows = conn.execute(select(*key).join(Document).where(*allowed))
            keys = {
                f"{doc}:{revision}:{ordinal}": (doc, revision, ordinal)
                for doc, revision, ordinal in rows
            }
        if not keys:
            return []

        result = self.collection.query(
            query_embeddings=embed([question]),
            ids=list(keys),
            where={
                "$and": [
                    {"course": self.course},
                    {"approved": True},
                    {"visibility": "public"},
                    {"embedding_model": MODEL_NAME},
                ]
            },
            n_results=min(8 * MAX_PASSAGES, len(keys)),
            include=["metadatas"],
        )
        # Prefer a section explicitly named in the question. Ties retain
        # MiniLM order. Only the final selection loads passage text.
        words = re.findall(r"\w+", question.casefold())
        terms = {w for w in words if len(w) >= 4 and w != self.course.casefold()}
        terms.difference_update(
            {"what", "when", "where", "which", "does", "have", "this"}
        )

        def heading_match(item):
            priority = heading_priority(question, item[1]["heading"], self.course)
            heading = re.findall(r"\w+", item[1]["heading"].casefold())
            size = SequenceMatcher(None, words, heading).find_longest_match().size
            return priority, size if size >= 2 else int(
                bool(terms.intersection(heading))
            )

        sections = requested_sections(question)
        candidates = list(zip(result["ids"][0], result["metadatas"][0]))
        named = []
        for candidate in candidates:
            heading = re.findall(r"\w+", candidate[1]["heading"].casefold())
            if len(heading) >= 2 and tuple(heading[:2]) in sections:
                named.append(candidate)
        # A named numbered section is stronger evidence than nearby topics.
        # Include all named sections for comparisons.
        if named:
            candidates = named
        else:
            # Keep unrelated module data out of multi-field summaries when
            # several different sections own the requested fields.
            owners = [item for item in candidates if heading_match(item)[0]]
            if len({item[1]["heading"] for item in owners}) > 1:
                candidates = owners
        ordered = sorted(candidates, key=heading_match, reverse=True)
        ranked = [keys[k] for k, _ in ordered if k in keys][:limit]
        if not ranked:
            return []
        return focus_topic(question, self._load(ranked))

    def approved(self, passages: tuple[Passage, ...]) -> bool:
        """Recheck text, citation, course and revision after the model selects IDs."""
        keys = [p.key for p in passages if p.key is not None]
        return bool(keys) and tuple(self._load(keys)) == passages

    def _load(self, ranked: list[tuple[str, int, int]]) -> list[Passage]:
        key = (Chunk.document_id, Chunk.revision, Chunk.ordinal)
        allowed = (*public_revisions(), Document.course == self.course)
        if self.revisions is not None:
            allowed += (
                tuple_(Document.document_id, Document.revision).in_(self.revisions),
            )
        # A long section's continuation chunks do not repeat its heading.
        # Resolve their page from the nearest section in the same SQLite
        # revision. Vector metadata is for ranking only, never a citation.
        anchor = aliased(Chunk)
        section = (
            select(anchor.content)
            .where(
                anchor.document_id == Chunk.document_id,
                anchor.revision == Chunk.revision,
                anchor.ordinal <= Chunk.ordinal,
                anchor.content.startswith("#"),
            )
            .order_by(anchor.ordinal.desc())
            .limit(1)
            .correlate(Chunk)
            .scalar_subquery()
        )
        # Recheck permission after embedding in case a revision was withdrawn.
        query = (
            select(
                *key, Document.source_label, Chunk.content, section, Document.content
            )
            .join(Document)
            .where(*allowed, tuple_(*key).in_(ranked))
        )
        with self.engine.connect() as conn:
            passages = {
                (doc, revision, ordinal): Passage(
                    syllabus_citation(source, heading or text),
                    text,
                    (doc, revision, ordinal),
                )
                for doc, revision, ordinal, source, text, heading, content in conn.execute(
                    query
                )
                if text in content and (not heading or heading in content)
            }
        return [passages[k] for k in ranked if k in passages]
