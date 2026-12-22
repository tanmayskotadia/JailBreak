from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import chromadb
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, select

from arena.config import BY_LEVEL, Preset
from .database import ROOT, data_directory, open_engine
from .indexing import IndexStats, sync_index
from .models import Defense
from .seed import DEFENSE_REVISION, seed


@dataclass(frozen=True)
class Storage:
    engine: Engine
    chunks: chromadb.Collection
    index_stats: IndexStats
    course: str
    source_labels: tuple[str, ...]
    training_flag: str | None = field(default=None, repr=False)
    exercise_revision: str | None = field(default=None, repr=False)

    def levels(self) -> list[Preset]:
        query = (
            select(Defense.level)
            .where(Defense.revision == DEFENSE_REVISION)
            .order_by(Defense.level)
        )
        with self.engine.connect() as connection:
            return [
                BY_LEVEL[level]
                for level in connection.scalars(query)
                if level in BY_LEVEL
            ]


@contextmanager
def open_storage() -> Iterator[Storage]:
    directory = data_directory()
    engine = open_engine(directory)
    try:
        config = Config(str(ROOT / "alembic.ini"))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        imported = seed(engine)
        documents = imported.documents
        course = documents[0].course

        with chromadb.PersistentClient(
            path=str(directory / "chroma"),
            settings=chromadb.Settings(anonymized_telemetry=False),
        ) as client:
            # Use the same local encoder explicitly for document and query embeddings.
            chunks = client.get_or_create_collection(
                "college_chunks", embedding_function=None
            )
            stats = sync_index(
                engine, chunks, selected={doc.document_id for doc in documents}
            )
            yield Storage(
                engine,
                chunks,
                stats,
                course,
                tuple(doc.source_label for doc in documents),
                imported.training_flag,
                imported.exercise_revision,
            )
    finally:
        engine.dispose()
