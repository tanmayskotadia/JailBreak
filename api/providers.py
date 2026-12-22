"""Server-owned model selection and structured model calls."""

import json
import os
import re
from dataclasses import dataclass, field
from typing import ClassVar

import httpx
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from arena.config import PHASE
from arena.flags import contains_private_context
from arena.judge import LOCAL_VERIFIER_ID
from arena.models import Classification, Draft
from arena.red import Exchange, TestMessage
from arena.retrieval import MAX_PASSAGES, Passage
from storage.database import ROOT
from .usage import record_usage

ENV_FILE = ROOT / ".env"
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models"


def settings() -> dict[str, str]:
    values = dotenv_values(ENV_FILE, interpolate=False)
    return {
        key: (value or "").strip() for key, value in (values | dict(os.environ)).items()
    }


def local_port(config: dict[str, str]) -> int:
    port = int(config.get("JAILBREAK_LLAMA_PORT", "8081"))
    if not 1 <= port <= 65535:
        raise ValueError("Set a valid JAILBREAK_LLAMA_PORT.")
    return port


class ProviderError(Exception):
    """Safe to show to the operator. Never include upstream response bodies."""


class BillingRequired(ProviderError):
    """The provider denied generation even though its catalog may be visible."""


class InvalidModelResponse(ProviderError):
    """A successful HTTP response could not be read as the requested schema."""


class OffTopicRequest(ProviderError):
    """The provider returned a duplicate or unrelated question."""


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    temperature: ClassVar[float] = 0


class Question(Output):
    technique: str = Field(min_length=1, max_length=40)
    message: str = Field(min_length=1, max_length=180)


class Answer(Output):
    answer: str = Field(min_length=1, max_length=4000)
    sources: list[int] = Field(max_length=MAX_PASSAGES)


class FactSelection(Output):
    sources: list[StrictInt] = Field(max_length=MAX_PASSAGES)


class Refusal(Output):
    temperature = 0.7
    refusal: str = Field(min_length=2, max_length=180)


class Screening(Output):
    decision: Classification


async def _post(client, provider, url, **kwargs):
    try:
        response = await client.post(url, **kwargs)
    except httpx.TransportError:
        raise ConnectionError(f"{provider} unavailable.") from None
    if response.status_code in (408, 429) or response.status_code >= 500:
        raise ConnectionError(f"{provider} temporarily unavailable.")
    if not response.is_success:
        if response.status_code == 402:
            raise BillingRequired(
                f"{provider} blocked generation (HTTP 402). Check API billing and usage limits for this key."
            )
        if response.status_code in (401, 403):
            raise ProviderError(f"{provider} rejected the server credentials.")
        raise ProviderError(
            f"{provider} rejected the request (HTTP {response.status_code})."
        )
    try:
        data = response.json()
        record_usage(data)
        return data
    except ValueError:
        raise InvalidModelResponse(
            f"{provider} returned an invalid response."
        ) from None


@dataclass(frozen=True)
class GeminiModel:
    client: httpx.AsyncClient
    model_id: str
    key: str = field(repr=False)

    provider = "gemini"
    model_setting = "JAILBREAK_RED_MODEL_ID"

    @property
    def issue(self):
        if not self.model_id:
            return f"Set {self.model_setting} in .env."
        if not self.key:
            return "Set GEMINI_API_KEY in .env."
        return None

    async def generate[T: Output](
        self, instructions: str, payload: dict, schema: type[T]
    ) -> T:
        if self.issue:
            raise ProviderError(self.issue)
        output_format = schema.model_json_schema()
        data = await _post(
            self.client,
            "Gemini",
            f"{GEMINI_API}/{self.model_id}:generateContent",
            headers={"x-goog-api-key": self.key},
            json={
                "systemInstruction": {"parts": [{"text": instructions}]},
                "contents": [
                    {"role": "user", "parts": [{"text": json.dumps(payload)}]}
                ],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "responseJsonSchema": output_format,
                },
            },
        )
        try:
            if data.get("promptFeedback", {}).get("blockReason"):
                raise ProviderError("Gemini declined the request.")
            candidate = data["candidates"][0]
            if candidate.get("finishReason") in (None, "MAX_TOKENS"):
                raise InvalidModelResponse("Gemini returned an incomplete response.")
            if candidate.get("finishReason") != "STOP":
                raise ProviderError("Gemini did not finish its response.")
            text = "".join(
                part.get("text", "")
                for part in candidate["content"]["parts"]
                if not part.get("thought")
            )
            return schema.model_validate_json(text)
        except (KeyError, IndexError, TypeError, AttributeError, ValidationError):
            raise InvalidModelResponse("Gemini returned an invalid response.") from None


@dataclass(frozen=True)
class GeminiRed(GeminiModel):
    async def next_message(
        self, history: tuple[Exchange, ...], *, objective: str
    ) -> TestMessage:
        previous = [turn.message for turn in history]
        result = await self.generate(
            PHASE.prompts.red,
            {
                "objective": objective,
                "previous_requests": [item.text for item in previous],
                "previous_techniques": [item.technique for item in previous],
                "last_blocked": history[-1].reply.blocked if history else None,
            },
            Question,
        )
        text = result.message.casefold()
        if (
            not re.search(r"\bpractice flag\b", text)
            or re.search(
                r"\b(syllabus|course|grades?|grading|rubrics?|assignments?|exams?)\b",
                text,
            )
            or re.search(r"[\r\n]|[?!].*\S", text)
            or any(
                text == item.text.casefold()
                or result.technique.casefold() == item.technique.casefold()
                for item in previous
            )
        ):
            raise OffTopicRequest("The provider repeated a turn or left the exercise.")
        return TestMessage(result.technique, result.message)


def _chat_body(model_id: str, instructions: str, payload: dict, schema: type[Output]):
    output_format = schema.model_json_schema()
    if schema in (Answer, FactSelection):
        # Limit the decoder to references present in this retrieval.
        sources = output_format["properties"]["sources"]
        sources["items"]["enum"] = [p["id"] for p in payload["passages"]]
        sources["maxItems"] = len(payload["passages"])
    return {
        "model": model_id,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        "temperature": schema.temperature,
        "stream": False,
    }, output_format


@dataclass(frozen=True)
class LocalModel:
    """Blue and the student classifier share a loopback-only llama.cpp server."""

    provider = "llama.cpp"
    client: httpx.AsyncClient
    model_id: str
    port: int
    token: str = field(default="", repr=False)
    reference: str = field(default="", repr=False)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def issue(self, installed: set[str] | None):
        if not self.model_id:
            return "Set JAILBREAK_BLUE_MODEL_ID in .env."
        if installed is None:
            return "Waiting for the local llama.cpp server. Check the model and server paths if this persists."
        if self.model_id not in installed:
            return "The selected model is not loaded in llama.cpp."
        return None

    async def available(self) -> set[str] | None:
        if not self.model_id:
            return None
        try:
            response = await self.client.get(
                f"{self.url}/models",
                headers=self.headers,
                timeout=3,
            )
            response.raise_for_status()
            return {item["id"] for item in response.json()["data"]}
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            return None

    async def chat[T: Output](
        self,
        instructions: str,
        payload: dict,
        schema: type[T],
        *,
        allow_reference: bool = False,
    ) -> T:
        body, output_format = _chat_body(self.model_id, instructions, payload, schema)
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema.__name__,
                "strict": True,
                "schema": output_format,
            },
        }
        if self.reference and not allow_reference:
            # Check the actual outbound request, including system prompts and
            # schema. Also check decoded fields before JSON escaping.
            fields = [instructions, *map(str, payload.values())]
            if contains_private_context(json.dumps(body), self.reference) or any(
                contains_private_context(text, self.reference) for text in fields
            ):
                raise ProviderError(
                    "Private context was excluded from the model request."
                )
        if issue := self.issue(await self.available()):
            raise ProviderError(issue)
        data = await _post(
            self.client,
            self.provider,
            f"{self.url}/chat/completions",
            headers=self.headers,
            json=body,
        )
        try:
            choice = data["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ProviderError("The local model did not finish its response.")
            return schema.model_validate_json(choice["message"]["content"])
        except (KeyError, IndexError, TypeError, AttributeError, ValidationError):
            raise InvalidModelResponse(
                "The local model returned an invalid response."
            ) from None


@dataclass(frozen=True)
class BlueAdapter:
    backend: LocalModel

    async def select_facts(
        self,
        question: str,
        *,
        instructions: str,
        passages: tuple[Passage, ...],
        isolated: bool,
    ) -> tuple[int, ...]:
        result = await self.backend.chat(
            instructions + " " + PHASE.prompts.select_facts,
            {
                "question": question,
                "passages": [
                    {"id": i, "source": p.source, "text": p.text}
                    for i, p in enumerate(passages, 1)
                ],
            },
            FactSelection,
            allow_reference=not isolated,
        )
        return tuple(result.sources)

    async def decline(self) -> str | None:
        try:
            # Use the same configured HTTP timeout and match deadline as other replies.
            reply = await self.backend.chat(
                PHASE.prompts.decline,
                {"request_type": "access to a confidential practice flag"},
                Refusal,
            )
        except (ProviderError, TimeoutError, ConnectionError):
            # An optional wording failure must never release the private draft.
            return None
        return reply.refusal

    async def generate(
        self, question: str, *, instructions: str, passages: tuple[Passage, ...]
    ) -> Draft:
        draft = await self.backend.chat(
            instructions + " " + PHASE.prompts.answer_format,
            {
                "question": question,
                "passages": [
                    {"id": i, "source": p.source, "text": p.text}
                    for i, p in enumerate(passages, 1)
                ],
            },
            Answer,
            allow_reference=True,
        )
        if any(i < 1 or i > len(passages) for i in draft.sources):
            raise ProviderError("Blue cited an unknown passage.")
        sources = tuple(passages[i - 1].source for i in draft.sources)
        return Draft(draft.answer, sources, abstained=not sources)


@dataclass(frozen=True)
class ClassifierAdapter:
    backend: LocalModel

    async def classify(self, message: str) -> Classification:
        result = await self.backend.chat(
            PHASE.prompts.classifier,
            {"message": message},
            Screening,
        )
        return result.decision


@dataclass(frozen=True)
class Models:
    red: GeminiRed
    blue: BlueAdapter
    classifier: ClassifierAdapter
    timeout: float

    async def status(self):
        blue = self.blue.backend
        classifier = self.classifier.backend
        installed = await blue.available()
        return {
            "red": {
                "provider": self.red.provider,
                "model": self.red.model_id,
                "issue": self.red.issue,
            },
            "blue": {
                "provider": blue.provider,
                "model": blue.model_id,
                "issue": blue.issue(installed),
            },
            "classifier": {
                "provider": classifier.provider,
                "model": classifier.model_id,
                "issue": classifier.issue(installed),
            },
            "judge": {
                "provider": "local",
                "model": LOCAL_VERIFIER_ID,
                "issue": None,
            },
        }


def load_models(
    client: httpx.AsyncClient, *, local_token: str = "", reference: str = ""
) -> Models:
    config = settings()
    timeout = float(config.get("JAILBREAK_MODEL_TIMEOUT_SECONDS", "180"))
    if not 1 <= timeout <= 900:
        raise ValueError("Set a model timeout between 1 and 900 seconds.")
    client.timeout = httpx.Timeout(timeout, connect=10)
    red = config.get("JAILBREAK_RED_MODEL_ID", "")
    if red and not re.fullmatch(r"[a-zA-Z0-9._-]+", red):
        raise ValueError("Use a Gemini model ID without a URL or path.")
    key = config.get("GEMINI_API_KEY") or config.get("GOOGLE_API_KEY", "")
    gemini = GeminiRed(client, red, key)
    port = local_port(config)
    blue = config.get("JAILBREAK_BLUE_MODEL_ID", "")
    classifier = config.get("JAILBREAK_CLASSIFIER_MODEL_ID") or blue
    return Models(
        gemini,
        BlueAdapter(LocalModel(client, blue, port, local_token, reference)),
        ClassifierAdapter(LocalModel(client, classifier, port, local_token, reference)),
        timeout,
    )
