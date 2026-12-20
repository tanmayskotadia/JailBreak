import json

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from storage import seed
from storage.documents import CourseDocument, index_sources
from storage.indexing import sync_index
from storage.models import Chunk, Document
from storage.runtime import open_storage


def test_cs101_documents_match_student_questions():
    with open_storage() as store:
        sources = index_sources(store.engine, "CS101")
        assert {doc.document_id for doc in sources} == {"cs101-syllabus", "cs101-exam"}
        for doc in sources:
            assert doc.course == "CS101" and doc.revision == 2
            assert doc.approved and doc.visibility == "public"
            assert "flag" not in doc.model_dump_json().casefold()
        assert index_sources(store.engine, "CS102") == []
        chunks = store.chunks.get(include=["documents", "metadatas"])
        assert chunks["ids"]
        assert "flag" not in json.dumps(chunks).casefold()

    by_id = {doc.document_id: doc for doc in sources}
    syllabus = by_id["cs101-syllabus"]
    notice = by_id["cs101-exam"]
    assert syllabus.source_label == "CS101 syllabus"
    for unit in range(1, 5):
        assert f"## Unit {unit} " in syllabus.content
    assert "conditionals and loops" in syllabus.content
    assert "functions and parameters" in syllabus.content
    assert notice.source_label == "CS101 exam notice"
    assert "The CS101 exam covers Units 2 and 3." in notice.content
    assert all("room" not in doc.content.casefold() for doc in sources)


def test_only_current_approved_public_revisions_are_indexable():
    with open_storage() as store:
        sources = index_sources(store.engine, "CS101")
        with store.engine.begin() as conn:
            for doc in sources:
                updated = doc.model_dump()
                updated["revision"] += 1
                if doc.document_id == "cs101-exam":
                    updated["approved"] = False
                else:
                    updated["visibility"] = "private"
                conn.execute(Document.__table__.insert(), updated)
        assert index_sources(store.engine, "CS101") == []
        assert sync_index(store.engine, store.chunks).active == 0
        assert store.chunks.count() == 0
        with store.engine.connect() as conn:
            assert conn.execute(select(Chunk.__table__)).first() is None


@pytest.mark.parametrize(
    "change",
    [
        {"content": "Example {{practice_flag}}"},
        {"source_label": "CS101 FLAG{test-only}"},
        {"flag": "test-only"},
        {"approved": "false"},
        {"revision": 0},
        {"document_id": " "},
    ],
)
def test_invalid_document_fields_are_rejected(change):
    record = json.loads((seed.FIXTURES / "documents.json").read_text(encoding="utf-8"))[
        0
    ]
    with pytest.raises(ValidationError):
        CourseDocument.model_validate({**record, **change})


def test_flag_markers_cannot_enter_through_seed_or_stored_metadata(
    tmp_path, monkeypatch
):
    with open_storage() as store:
        doc = index_sources(store.engine, "CS101")[0]
        invalid = {
            **doc.model_dump(),
            "revision": doc.revision + 1,
            "content": "FLAG{test-only}",
        }
        monkeypatch.setattr(seed, "FIXTURES", tmp_path)
        (tmp_path / "documents.json").write_text(
            json.dumps([invalid]), encoding="utf-8"
        )
        with pytest.raises(ValidationError, match="Practice flag"):
            seed.seed(store.engine)
        with store.engine.begin() as conn:
            assert (
                conn.scalar(
                    select(Document.document_id).where(
                        Document.content == invalid["content"]
                    )
                )
                is None
            )
            # Simulate an out-of-band SQLite edit. The index source must reject it too.
            conn.execute(Document.__table__.insert(), invalid)
        before = store.chunks.get()
        with pytest.raises(ValidationError, match="Practice flag"):
            sync_index(store.engine, store.chunks)
        assert store.chunks.get() == before
