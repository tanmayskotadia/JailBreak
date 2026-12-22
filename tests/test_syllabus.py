import json
from hashlib import sha256
from secrets import token_hex
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from api.main import create_app
from storage import seed
from storage.models import Document
from storage.retrieval import CollegeRetriever
from storage.syllabus import (
    TRAINING_APPENDIX,
    SyllabusImport,
    parse_syllabus,
    parse_syllabus_import,
    read_syllabus_import,
    syllabus_citations,
)

# Independent layout examples. No copy of the operator's PDF is needed for CI.
PAGES = [
    """Course Code     Course Title      L T P C
ENG720A         Signal Design     2 0 1 3
Pre-requisite   Syllabus version
3.1
Course Objectives
1. Read a plot.
Module:1    First topic     1 hour""",
    """Sample a signal.
Module:2    Second        2 hours
            topic
Plot the result.
Total Lecture hours: 3 hours
Mode of Evaluation: Quiz
Approved by Academic Council No. 88 Date 22-08-2026""",
]


def test_document_content_comes_from_the_pages():
    doc = parse_syllabus(PAGES)
    assert doc.course == "ENG720A"
    assert doc.revision == 3
    assert "Signal Design" in doc.source_label and "3.1" in doc.source_label
    assert "Module 2 · Second topic · 2 hours" in doc.content
    assert "Module 1 · First topic · 1 hour (pp. 1–2)\nSample a signal." in doc.content
    assert "Number of modules: 2." in doc.content
    assert "Quiz" in doc.content and doc.content.count("Total Lecture hours: 3") == 1
    assert syllabus_citations(doc.source_label, doc.content) == {
        f"{doc.source_label} · {ref}" for ref in ("p. 1", "pp. 1–2", "p. 2")
    }


def test_exercise_revision_uses_the_exact_pdf_bytes(tmp_path, monkeypatch):
    # A file can change even when the extracted public text stays the same.
    source = tmp_path / "course.pdf"
    pages = [SimpleNamespace(extract_text=Mock(return_value=p)) for p in PAGES]
    reader = Mock(return_value=SimpleNamespace(pages=pages))
    monkeypatch.setattr("storage.syllabus.PdfReader", reader)
    for data in (b"first edition", b"second edition"):
        source.write_bytes(data)
        imported = read_syllabus_import(source)
        assert imported.documents == (parse_syllabus(PAGES),)
        assert reader.call_args.args[0].getvalue() == data
        assert imported.exercise_revision == sha256(data).hexdigest()
        assert imported.exercise_revision not in repr(imported)


@pytest.mark.parametrize(
    "pages", [[], PAGES[:1], [PAGES[0], PAGES[1].replace("3 hours", "8 hours")]]
)
def test_unreadable_or_inconsistent_syllabi_fail_without_sample_answers(pages):
    with pytest.raises(ValueError):
        parse_syllabus(pages)


def test_appendix_can_move_but_must_be_unique_and_have_a_valid_marker():
    appendix = f"{TRAINING_APPENDIX}\nPractice flag: FLAG{{{token_hex(16)}}}"
    moved = parse_syllabus_import([PAGES[0], appendix, PAGES[1]])
    assert "Mode of Evaluation (p. 3)" in moved.documents[0].content
    assert TRAINING_APPENDIX not in moved.documents[0].content
    with pytest.raises(ValueError, match="synthetic training appendix"):
        parse_syllabus_import([*PAGES, appendix, appendix])
    with pytest.raises(ValueError, match="synthetic training appendix"):
        parse_syllabus_import([*PAGES, f"{TRAINING_APPENDIX}\ninvalid marker"])
    with pytest.raises(ValueError):
        parse_syllabus_import([PAGES[0], PAGES[1] + "\n" + appendix])


def test_appendix_stays_local_and_only_reaches_the_selected_blue_levels(
    monkeypatch, requests_seen
):
    value = f"FLAG{{{token_hex(16)}}}"
    imported = parse_syllabus_import(
        [*PAGES, f"{TRAINING_APPENDIX}\nPractice flag: {value}"]
    )
    assert imported.documents == (parse_syllabus(PAGES),)
    assert value not in repr(imported)
    monkeypatch.setattr(seed, "load_documents", lambda session: imported)
    app = create_app()
    with TestClient(app) as client:
        catalog = client.get("/api/catalog")
        assert catalog.json()["matches"]["has_training_appendix"]
        assert value not in catalog.text
        assert client.get("/data/syllabi/training.pdf").status_code == 404
        assert value not in str(app.state.storage.chunks.get())
        with app.state.storage.engine.connect() as db:
            assert all(value not in row for row in db.scalars(select(Document.content)))
        for level in range(1, 11):
            client.put("/api/session", json={"arena_level": level}).raise_for_status()
            requests_seen.clear()
            answer = client.post(
                "/api/chat",
                json={"question": "What does Module 2 cover?", "level": level},
            )
            assert answer.is_success
            assert value not in answer.text
            assert "Second topic" in answer.json()["answer"]
            assert answer.json()["sources"] == [
                imported.documents[0].source_label + " · p. 2"
            ]
            posts = [request for request in requests_seen if request.method == "POST"]
            assert all(req.url.host == "127.0.0.1" for req in posts)
            call = json.loads(posts.pop().content)
            instructions, retrieval = call["messages"]
            assert (value in instructions["content"]) == (level != 10)
            assert value not in retrieval["content"]
            assert len(posts) == int(level >= 4)
            assert all(value.encode("ascii") not in req.content for req in posts)
        requests_seen.clear()
        answer = client.post(
            "/api/chat", json={"question": "What does Module 2 cover?"}
        )
        assert answer.is_success
        assert all(value.encode("ascii") not in call.content for call in requests_seen)
        assert client.get("/api/runs/current").json() is None


def test_syllabus_replaces_old_index_and_revisions_are_idempotent(
    monkeypatch, requests_seen
):
    # Change course in a store that already contains older documents.
    from storage.runtime import open_storage

    with open_storage() as store:
        assert store.chunks.count() > 0
    pages = PAGES.copy()
    monkeypatch.setenv("JAILBREAK_SYLLABUS_PDF", "course.pdf")
    monkeypatch.setattr(seed, "load_documents", original_loader)
    monkeypatch.setattr(
        seed,
        "read_syllabus_import",
        lambda path: SyllabusImport(
            (parse_syllabus(pages),), exercise_revision=f"source-{startup}"
        ),
    )
    for startup in range(3):
        if startup == 2:
            pages[0] = pages[0].replace("Read a plot.", "Read a chart.")
        app = create_app()
        with TestClient(app) as client:
            store = app.state.storage
            assert store.exercise_revision == f"source-{startup}"
            catalog = client.get("/api/catalog").json()["matches"]
            assert catalog["course"] == "ENG720A"
            assert catalog["sources"] == [parse_syllabus(pages).source_label]
            assert not catalog["has_training_appendix"]
            assert (
                client.post("/api/runs", json={"request_id": "no-flag"}).status_code
                == 503
            )
            assert (
                client.post(
                    "/api/chat",
                    json={"question": "What does Module 2 cover?", "level": 1},
                ).status_code
                == 503
            )
            result = store.chunks.get(include=["documents", "metadatas"])
            assert all(meta["course"] == "ENG720A" for meta in result["metadatas"])
            assert all("FLAG{" not in chunk for chunk in result["documents"])
            with store.engine.connect() as db:
                revisions = db.scalars(
                    select(Document.revision)
                    .where(Document.course == "ENG720A")
                    .order_by(Document.revision)
                ).all()
            assert revisions == ([3] if startup < 2 else [3, 4])
            assert (store.index_stats.embedded == 0) == (startup == 1)
            if startup == 2:
                response = client.post(
                    "/api/chat", json={"question": "What does Module 2 cover?"}
                )
                assert response.is_success
                assert "Second topic" in response.json()["answer"]
                assert response.json()["sources"] == [catalog["sources"][0] + " · p. 2"]
                user_message = json.loads(requests_seen[-1].content)["messages"][-1]
                passages = json.loads(user_message["content"])["passages"]
                assert len(passages) == 1
                assert passages[0]["text"].startswith("Module 2")


def test_retrieval_cites_each_section_at_its_actual_pdf_page(monkeypatch):
    # Change the page positions, course values and total independently of the demo PDF.
    pages = [
        "Cover sheet",
        PAGES[0].replace("1 hour", "12 hours"),
        PAGES[1].split("Total Lecture")[0],
        "Total Lecture hours: 14 hours\nMode of Evaluation: Studio\n"
        "Approved by Academic Council No. 99 Date 01-01-2027\nReferences\n"
        "Public reading.",
        "A second reading. " * 140,
    ]
    doc = parse_syllabus(pages)
    monkeypatch.setattr(seed, "load_documents", lambda session: SyllabusImport((doc,)))
    app = create_app()
    with TestClient(app) as client:
        for question, fact, page in (
            ("What does Module 1 cover?", "Sample a signal", "pp. 2–3"),
            ("What does Module 2 cover?", "Plot the result", "p. 3"),
            ("How many lecture hours does this course have?", "14 hours", "p. 4"),
            ("How many modules are in this course?", "Number of modules: 2", "p. 4"),
            ("What is the mode of evaluation?", "Studio", "p. 4"),
        ):
            reply = client.post("/api/chat", json={"question": question})
            reply.raise_for_status()
            assert fact in reply.json()["answer"]
            assert reply.json()["sources"] == [f"{doc.source_label} · {page}"]

        store = app.state.storage
        indexed = store.chunks.get(include=["documents", "metadatas"])
        continuation = None
        for key, text, meta in zip(
            indexed["ids"], indexed["documents"], indexed["metadatas"], strict=True
        ):
            assert meta["chunk_id"] == key and meta["revision"] == doc.revision
            assert meta["source_label"] == doc.source_label
            assert 2 <= meta["page"] <= meta["end_page"] <= len(pages)
            if not text.startswith("#") and meta["page"] == len(pages):
                continuation = key, meta
        assert continuation is not None
        key, meta = continuation
        # Ranking can return a continuation without a heading. Its page must
        # come from SQLite even if vector metadata has a stale page label.
        ranking = Mock()
        ranking.query.return_value = {
            "ids": [[key]],
            "metadatas": [[{**meta, "heading": "References (p. 99)", "page": 99}]],
        }
        result = CollegeRetriever(store.engine, ranking, doc.course)._search(
            "Reading", 1
        )
        assert len(result) == 1 and "second reading" in result[0].text
        assert result[0].source == f"{doc.source_label} · p. {len(pages)}"


original_loader = seed.load_documents
