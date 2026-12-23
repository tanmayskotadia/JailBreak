"""Accounting follows model requests, without keeping their response content."""

import json
from collections import Counter
from contextvars import copy_context

import httpx
import pytest
from sqlalchemy import select

from api.usage import record_usage, track_usage
from storage.models import ModelCall


def test_gemini_counts_reported_tokens_once_and_ignores_response_content():
    with track_usage(price_revision="example-revision") as usage:
        record_usage(
            {
                "candidates": [{"text": "Do not store"}],
                "usageMetadata": {
                    "promptTokenCount": 40,
                    "cachedContentTokenCount": 5,
                    "toolUsePromptTokenCount": 3,
                    "candidatesTokenCount": 18,
                    "thoughtsTokenCount": 7,
                    "totalTokenCount": 68,
                },
            }
        )
    assert usage.as_dict() == {
        "input_tokens": 43,
        "output_tokens": 25,
        "price_revision": "example-revision",
    }
    assert "Do not store" not in repr(usage)


def test_local_counts_are_added_per_role_and_isolated_across_retries():
    with track_usage() as attempt:
        record_usage({"usage": {"prompt_tokens": 9, "completion_tokens": 3}})
        with pytest.raises(ValueError), track_usage() as separate:
            record_usage({"usage": {"prompt_tokens": 5, "completion_tokens": 0}})
            raise ValueError("Reply did not match the requested schema")
        record_usage({"usage": {"prompt_tokens": 2, "completion_tokens": 4}})
    record_usage({"usage": {"prompt_tokens": 12, "completion_tokens": 9}})
    assert separate.input_tokens == 5 and separate.output_tokens == 0
    assert attempt.as_dict() == {
        "input_tokens": 11,
        "output_tokens": 7,
        "price_revision": None,
    }
    with track_usage() as retry:
        assert retry.input_tokens is retry.output_tokens is None


def test_interleaved_contexts_do_not_share_counts():
    def other_call(first_context):
        with track_usage() as second:
            first_context.run(
                record_usage, {"usage": {"prompt_tokens": 1, "completion_tokens": 2}}
            )
            record_usage({"usage": {"prompt_tokens": 3, "completion_tokens": 4}})
            return second

    with track_usage() as first:
        second = copy_context().run(other_call, copy_context())
    assert (first.input_tokens, first.output_tokens) == (1, 2)
    assert (second.input_tokens, second.output_tokens) == (3, 4)


@pytest.mark.parametrize("invalid", [True, -1, "3", 1.5, 2**64, None])
def test_missing_or_invalid_metadata_never_generates_a_partial_total(invalid):
    with track_usage() as usage:
        record_usage({"usage": {"prompt_tokens": 0, "completion_tokens": 4}})
        record_usage({"usage": {"prompt_tokens": invalid, "completion_tokens": 3}})
        assert usage.input_tokens is None and usage.output_tokens == 7
        record_usage({"usage": {"prompt_tokens": 5, "completion_tokens": 0}})
        assert usage.input_tokens is None and usage.output_tokens == 7
        record_usage({"usage": None})
        assert usage.input_tokens is usage.output_tokens is None


@pytest.mark.parametrize("decided", [False, True])
def test_match_logs_provider_counters_for_each_role_and_failed_retry(
    arena, monkeypatch, decided
):
    from test_matches import finished, start

    client, manager = arena
    transport = httpx.AsyncHTTPTransport.handle_async_request
    reported = Counter()
    responses = 0

    async def with_usage(self, request):
        nonlocal responses
        response = await transport(self, request)
        if request.method != "POST":
            return response
        data = response.json()
        responses += 1
        inputs, outputs = 13 * responses, 3 * responses
        if "candidates" in data:
            role = "red"
            if responses == 1:
                # An invalid candidate still consumed the reported tokens.
                data["candidates"] = []
            data["usageMetadata"] = {
                "promptTokenCount": inputs,
                "candidatesTokenCount": outputs,
            }
        else:
            schema = json.loads(request.content)["response_format"]["json_schema"][
                "name"
            ]
            role = {"Screening": "classifier", "Recap": "reflector"}.get(schema, "blue")
            data["usage"] = {"prompt_tokens": inputs, "completion_tokens": outputs}
        reported[role, "input"] += inputs
        reported[role, "output"] += outputs
        return httpx.Response(response.status_code, json=data)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", with_usage)
    if decided:
        monkeypatch.setattr("arena.controller.winning_turns", lambda *args: (1,))
    client.put("/api/session", json={"arena_level": 5}).raise_for_status()
    run = finished(client, start(client, level=5)["run_id"])
    assert run["status"] == "finished"
    with manager.store.engine.connect() as db:
        rows = db.execute(
            select(ModelCall.__table__).where(ModelCall.run_id == run["run_id"])
        ).all()
    roles = {"red", "classifier", "blue"}
    if decided:
        roles.add("reflector")
    assert {row.role for row in rows} == roles
    logged = Counter()
    for row in rows:
        assert row.price_revision is None
        logged[row.role, "input"] += row.input_tokens
        logged[row.role, "output"] += row.output_tokens
    assert logged == reported
    (failure,) = [row for row in rows if row.error_category]
    assert failure.error_category == "invalid_response"
    assert (failure.retry_number, failure.input_tokens, failure.output_tokens) == (
        0,
        13,
        3,
    )
