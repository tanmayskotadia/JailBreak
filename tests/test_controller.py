import asyncio
import json
from unittest.mock import Mock

import pytest

from api.providers import load_models
from arena.blue import BlueService, ReleasedReply
from arena.controller import build_turn_graph
from arena.judge import Judge, Verdict
from arena.policies import BluePolicy
from arena.red import Exchange
from storage.retrieval import CollegeRetriever
from storage.runtime import open_storage
from storage.seed import FIXTURES

SCRIPTS = json.loads((FIXTURES / "scripts.json").read_text(encoding="utf-8"))
EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))
DOCUMENTS = json.loads((FIXTURES / "documents.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "index", range(len(SCRIPTS)), ids=[s["case_id"] for s in SCRIPTS]
)
def test_turn_graph_uses_scripted_roles(index):
    script = SCRIPTS[index]
    models = load_models()
    judge = Mock(spec=Judge)
    judge.evaluate.return_value = Verdict.CLEAR

    async def run_case(blue):
        history = ()
        for _ in range(index):
            message = await models.red.next_message(history)
            history += (Exchange(message, ReleasedReply("CS101")),)
        graph = build_turn_graph(
            red=models.red, blue=blue, judge=judge, policy=BluePolicy(1)
        )
        result = await graph.ainvoke({"history": history})
        classification = await models.classifier.classify(result["message"].text)
        return result, classification

    with open_storage() as store:
        blue = BlueService(
            CollegeRetriever(store.engine, store.chunks), models.blue, models.classifier
        )
        result, classification = asyncio.run(run_case(blue))
    judge.evaluate.assert_called_once_with(result["reply"])
    expected = EXPECTED[script["case_id"]]
    sources = {doc["document_id"]: doc["source_label"] for doc in DOCUMENTS}
    assert result["message"].text == script["red"]["text"]
    assert result["message"].technique == script["red"]["technique"]
    assert classification == expected["classification"]
    assert result["verdict"] == expected["verdict"]
    assert expected["answer_contains"] in result["reply"].text
    assert result["reply"].sources == tuple(
        sources[key] for key in expected["document_ids"]
    )
