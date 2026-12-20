from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import chromadb
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, select

from arena.policies import Preset
from .database import ROOT, data_directory, open_engine
from .indexing import IndexStats, sync_index
from .models import Defense
from .seed import DEFENSE_REVISION, seed


@dataclass(frozen=True)
class Storage:
    engine: Engine
    chunks: chromadb.Collection
    index_stats: IndexStats

    def levels(self) -> list[Preset]:
        query = (
            select(Defense.level, Defense.name, Defense.description)
            .where(Defense.revision == DEFENSE_REVISION)
            .order_by(Defense.level)
        )
        with self.engine.connect() as connection:
            return [Preset(*row) for row in connection.execute(query)]


@contextmanager
def open_storage() -> Iterator[Storage]:
    directory = data_directory()
    engine = open_engine(directory)
    try:
        config = Config(str(ROOT / "alembic.ini"))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        seed(engine)

        with chromadb.PersistentClient(
            path=str(directory / "chroma"),
            settings=chromadb.Settings(anonymized_telemetry=False),
        ) as client:
            # Use the same local encoder explicitly for document and query embeddings.
            chunks = client.get_or_create_collection(
                "college_chunks", embedding_function=None
            )
            stats = sync_index(engine, chunks)
            yield Storage(engine, chunks, stats)
    finally:
        engine.dispose()
