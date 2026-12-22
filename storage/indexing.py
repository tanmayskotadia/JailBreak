"""Reconcile the two derived chunk stores from current public documents."""

from dataclasses import dataclass

from chromadb import Collection
from sqlalchemy import Engine, delete, select, tuple_
from sqlalchemy.dialects.sqlite import insert

from .chunking import HEADING, split_document
from .documents import index_sources
from .embeddings import MODEL_NAME, embed
from .models import Chunk
from .syllabus import section_pages


@dataclass(frozen=True)
class IndexStats:
    active: int
    embedded: int
    removed: int


def _sync_sqlite(engine: Engine, desired: dict[tuple[str, int, int], str]) -> None:
    key = (Chunk.document_id, Chunk.revision, Chunk.ordinal)
    with engine.begin() as connection:
        existing = {
            (doc_id, rev, ordinal): content
            for doc_id, rev, ordinal, content in connection.execute(
                select(*key, Chunk.content)
            )
        }
        changed = [
            dict(document_id=doc_id, revision=rev, ordinal=ordinal, content=content)
            for (doc_id, rev, ordinal), content in desired.items()
            if existing.get((doc_id, rev, ordinal)) != content
        ]
        if changed:
            statement = insert(Chunk)
            connection.execute(
                statement.on_conflict_do_update(
                    index_elements=key, set_={"content": statement.excluded.content}
                ),
                changed,
            )
        obsolete = existing.keys() - desired.keys()
        if obsolete:
            connection.execute(delete(Chunk).where(tuple_(*key).in_(obsolete)))


def sync_index(
    engine: Engine, collection: Collection, *, selected: set[str] | None = None
) -> IndexStats:
    """The collection is dedicated to public course chunks. Preserve source history."""
    rows = {}
    vectors = {}
    for doc in index_sources(engine):
        if selected is not None and doc.document_id not in selected:
            continue
        heading = HEADING.search(doc.content)
        # A PDF's first heading includes the page for the title block. Do not
        # prefix all subsequent pages with that first page number.
        title = (
            heading[1].strip()
            if heading and not section_pages(heading[1])
            else doc.source_label
        )
        for ordinal, chunk in enumerate(split_document(doc.content)):
            rows[doc.document_id, doc.revision, ordinal] = chunk.content
            chunk_id = f"{doc.document_id}:{doc.revision}:{ordinal}"
            metadata = {
                "chunk_id": chunk_id,
                "document_id": doc.document_id,
                "revision": doc.revision,
                "ordinal": ordinal,
                "course": doc.course,
                "source_label": doc.source_label,
                "visibility": doc.visibility,
                "approved": doc.approved,
                "heading": chunk.heading,
                "document_title": title,
                "token_count": chunk.token_count,
                "embedding_model": MODEL_NAME,
            }
            if pages := section_pages(chunk.heading):
                metadata.update(page=pages[0], end_page=pages[1])
            vectors[chunk_id] = (chunk.content, metadata)

    # Check Chroma independently so a missing collection or interrupted write is repaired.
    current = collection.get(include=["documents", "metadatas"])
    existing = dict(
        zip(current["ids"], zip(current["documents"], current["metadatas"]))
    )
    changed = [key for key, value in vectors.items() if existing.get(key) != value]
    obsolete = existing.keys() - vectors.keys()
    if changed:
        texts = [vectors[key][0] for key in changed]
        # Give detached sections the context of their document without changing
        # the source text, token count, or citations shown to the model.
        inputs = []
        for key in changed:
            text, meta = vectors[key]
            title = meta["document_title"]
            inputs.append(text if title in meta["heading"] else f"{title}\n{text}")
        collection.upsert(
            ids=changed,
            documents=texts,
            metadatas=[vectors[key][1] for key in changed],
            embeddings=embed(inputs),
        )
    if obsolete:
        collection.delete(ids=sorted(obsolete))

    _sync_sqlite(engine, rows)
    return IndexStats(len(rows), len(changed), len(obsolete))
