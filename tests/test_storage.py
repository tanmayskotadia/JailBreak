import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from api.main import create_app
from api.providers import LocalModel, GeminiRed
from storage import seed
from storage.database import ROOT, data_directory, open_engine
from storage.embeddings import embed
from storage.indexing import IndexStats, sync_index
from storage.models import Base, Chunk, Document, Run, RunEvent, Turn
from storage.runtime import open_storage


def test_changed_document_requires_a_new_revision(tmp_path: Path, monkeypatch):
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    records = json.loads((seed.FIXTURES / "documents.json").read_text(encoding="utf-8"))
    with open_storage() as store:
        monkeypatch.setattr(seed, "FIXTURES", fixtures)
        (fixtures / "scenarios.json").write_text("[]", encoding="utf-8")
        original = records[0]["content"]
        records[0]["content"] = "Updated syllabus"
        path = fixtures / "documents.json"
        path.write_text(json.dumps(records), encoding="utf-8")
        with pytest.raises(ValueError, match="Bump its revision"):
            seed.seed(store.engine)
        records[0]["revision"] += 1
        path.write_text(json.dumps(records), encoding="utf-8")
        seed.seed(store.engine)
        stats = sync_index(store.engine, store.chunks)
        assert stats == IndexStats(active=5, embedded=1, removed=7)
        assert store.chunks.get(where={"document_id": "cs101-syllabus"})["ids"] == [
            "cs101-syllabus:3:0"
        ]
        with store.engine.connect() as conn:
            query = (
                select(Document.content)
                .where(Document.document_id == records[0]["document_id"])
                .order_by(Document.revision)
            )
            assert conn.execute(query).scalars().all() == [original, "Updated syllabus"]
            assert conn.execute(
                select(Chunk.revision, Chunk.ordinal, Chunk.content).where(
                    Chunk.document_id == "cs101-syllabus"
                )
            ).all() == [(3, 0, "Updated syllabus")]
        assert sync_index(store.engine, store.chunks).embedded == 0


def test_restart_preserves_documents_and_chroma(isolated_data: Path):
    for startup in range(2):
        app = create_app()
        with TestClient(app) as client:
            assert isinstance(app.state.models.blue.backend, LocalModel)
            assert isinstance(app.state.models.red, GeminiRed)
            assert isinstance(app.state.models.classifier.backend, LocalModel)
            assert client.get("/chat").status_code == 200
            assert client.get("/arena").status_code == 200
            assert len(client.get("/api/catalog").json()["levels"]) == 10
            store = app.state.storage
            assert Path(store.engine.url.database) == isolated_data / "arena.sqlite3"
            assert (isolated_data / "chroma").is_dir()
            with store.engine.begin() as conn:
                assert set(inspect(conn).get_table_names()) == {
                    *Base.metadata.tables,
                    "alembic_version",
                }
                assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
                docs = conn.execute(
                    select(Document.document_id, Document.revision)
                ).all()
                assert sorted(docs) == [("cs101-exam", 2), ("cs101-syllabus", 2)]
                rows = conn.execute(select(Chunk.__table__)).all()
            sqlite_chunks = {
                f"{row.document_id}:{row.revision}:{row.ordinal}": row.content
                for row in rows
            }
            data = store.chunks.get(include=["documents", "metadatas", "embeddings"])
            assert store.index_stats == IndexStats(11, 11 if startup == 0 else 0, 0)
            assert len(rows) == len(data["ids"]) == store.chunks.count() == 11
            assert data["embeddings"].shape == (11, 384)
            assert dict(zip(data["ids"], data["documents"])) == sqlite_chunks
            for key, meta in zip(data["ids"], data["metadatas"]):
                assert (
                    key == f"{meta['document_id']}:{meta['revision']}:{meta['ordinal']}"
                )
                assert meta["embedding_model"] == "all-MiniLM-L6-v2"
                assert 0 < meta["token_count"] <= 200
            if startup == 0:
                original = sqlite_chunks
            else:
                assert sqlite_chunks == original
            result = store.chunks.query(
                query_embeddings=embed(["Which units are on the CS101 exam?"]),
                n_results=1,
            )
            assert result["metadatas"][0][0]["source_label"] == "CS101 exam notice"
            assert "Units 2 and 3" in result["documents"][0][0]
            for path in (
                "/fixtures/documents.json",
                "/fixtures/scenarios.json",
                "/data/arena.sqlite3",
            ):
                assert client.get(path).status_code == 404


def test_missing_chunks_in_either_store_are_repaired():
    with open_storage() as store:
        store.chunks.delete(ids=["cs101-exam:2:1"])
        with store.engine.begin() as conn:
            conn.execute(
                Chunk.__table__.delete().where(Chunk.document_id == "cs101-syllabus")
            )
        assert sync_index(store.engine, store.chunks) == IndexStats(11, 1, 0)
        assert store.chunks.count() == 11
        with store.engine.connect() as conn:
            assert len(conn.execute(select(Chunk.__table__)).all()) == 11


def test_migrations_round_trip_in_temporary_database(isolated_data: Path):
    assert data_directory() == isolated_data.resolve()
    config = Config(str(ROOT / "alembic.ini"))
    engine = open_engine(isolated_data)
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
            command.check(config)
            assert set(inspect(conn).get_table_names()) == {
                *Base.metadata.tables,
                "alembic_version",
            }
            command.downgrade(config, "base")
            assert not set(inspect(conn).get_table_names()).intersection(
                Base.metadata.tables
            )
            command.upgrade(config, "head")
            command.check(config)
    finally:
        engine.dispose()


def test_run_constraints():
    with open_storage() as store, store.engine.begin() as conn:
        conn.execute(
            Run.__table__.insert(),
            {
                "run_id": "r1",
                "request_id": "start",
                "mode": "automated",
                "level": 1,
                "defense_revision": seed.DEFENSE_REVISION,
                "scenario_id": "college-chat",
                "scenario_revision": 1,
                "actor": "student",
                "model_ids": {},
                "document_revisions": {},
                "status": "ready",
            },
        )
        first = dict(
            run_id="r1",
            turn_id="t1",
            number=1,
            request_id="m1",
            technique="question",
            public_input="Which course?",
        )
        conn.execute(Turn.__table__.insert(), first)
        for invalid in (
            {"request_id": "m2"},  # Repeated number
            {"number": 2},  # Repeated request
            {"number": 11, "request_id": "m3"},
            {"run_id": "missing"},
        ):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(
                    Turn.__table__.insert(), {**first, "turn_id": "t2", **invalid}
                )
        event = dict(run_id="r1", sequence=1, event_type="started", public_payload={})
        conn.execute(RunEvent.__table__.insert(), event)
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(RunEvent.__table__.insert(), event)
