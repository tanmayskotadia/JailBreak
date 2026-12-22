"""Run FastAPI's migrations, seeding and indexing without starting a server."""

from sqlalchemy import func, select

from .documents import index_sources
from .models import Document
from .runtime import open_storage


def main() -> None:
    with open_storage() as store, store.engine.connect() as connection:
        count = connection.scalar(select(func.count()).select_from(Document))
        print(f"SQLite: {store.engine.url.database}")
        print(f"{count} document revisions, {len(store.levels())} defense levels")
        for doc in index_sources(store.engine, store.course):
            print(
                f"{doc.document_id} v{doc.revision}: {doc.source_label} (approved, public)"
            )
        stats = store.index_stats
        print(
            f"Chroma: {store.chunks.name}, {store.chunks.count()} vectors, "
            f"{stats.embedded} embedded, {stats.removed} removed"
        )


if __name__ == "__main__":
    main()
