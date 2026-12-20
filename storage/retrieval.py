"""Chroma ranks permitted IDs. SQLite supplies the approved text and source labels."""

import asyncio
from dataclasses import dataclass

from chromadb import Collection
from sqlalchemy import Engine, select, tuple_

from arena.retrieval import MAX_PASSAGES, Passage, syllabus_heading
from .documents import public_revisions
from .embeddings import MODEL_NAME, embed
from .models import Chunk, Document


@dataclass(frozen=True)
class CollegeRetriever:
    engine: Engine
    collection: Collection

    async def search(
        self, question: str, *, limit: int = MAX_PASSAGES
    ) -> list[Passage]:
        if limit <= 0:
            return []
        return await asyncio.to_thread(self._search, question, min(limit, MAX_PASSAGES))

    def _search(self, question: str, limit: int) -> list[Passage]:
        key = (Chunk.document_id, Chunk.revision, Chunk.ordinal)
        allowed = (*public_revisions(), Document.course == "CS101")
        if heading := syllabus_heading(question):
            allowed += (Chunk.content.startswith(f"## {heading}"),)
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
                    {"course": "CS101"},
                    {"approved": True},
                    {"visibility": "public"},
                    {"embedding_model": MODEL_NAME},
                ]
            },
            n_results=min(limit, len(keys)),
            include=[],
        )
        ranked = [keys[k] for k in result["ids"][0] if k in keys][:limit]
        if not ranked:
            return []
        # Recheck permission after embedding in case a revision was withdrawn.
        query = (
            select(*key, Document.source_label, Chunk.content)
            .join(Document)
            .where(*allowed, tuple_(*key).in_(ranked))
        )
        with self.engine.connect() as conn:
            passages = {
                (doc, revision, ordinal): Passage(source, text)
                for doc, revision, ordinal, source, text in conn.execute(query)
            }
        return [passages[k] for k in ranked if k in passages]
