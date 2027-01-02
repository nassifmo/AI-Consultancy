"""Read support questions and sent replies with a language model.

The shared base class owns caching, the call budget and all local validation. Providers
(local Ollama here, hosted OpenAI and Anthropic in ``hosted_readers``) only move text.
"""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Annotated, Literal

import requests
from pydantic import ConfigDict, Field, StringConstraints, TypeAdapter

from fields import get_field

from .sentence_reader import PROMPT_VERSION as SENTENCES_VERSION, Question, Questions


Action = Literal["opened_case", "routed_to_operations"]
ReaderState = Literal["extracted", "needs_review", "unavailable"]
EtaState = Literal["classified", "needs_review", "unavailable"]
EtaIntent = Literal["arrival_time", "other", "unknown"]
EtaResponse = Literal["provided", "omitted", "declared_unavailable", "unknown"]
Quote = Annotated[str, StringConstraints(min_length=1, max_length=500)]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=80)]
_STRICT = ConfigDict(extra="forbid", strict=True)


@dataclass(frozen=True)
class StatusClaim:
    __pydantic_config__ = _STRICT

    status: str   # one of the statuses of the field setup
    subject: str  # one of its subjects
    quote: Quote
    reference: Identifier | None = None


@dataclass(frozen=True)
class ActionClaim:
    __pydantic_config__ = _STRICT

    action: Action
    quote: Quote
    case_id: Identifier | None = None


@dataclass(frozen=True)
class ReplyClaims:
    __pydantic_config__ = _STRICT

    status_claims: Annotated[tuple[StatusClaim, ...], Field(max_length=12)] = ()
    action_claims: Annotated[tuple[ActionClaim, ...], Field(max_length=12)] = ()
    state: ReaderState = "extracted"


@dataclass(frozen=True)
class EtaReading:
    __pydantic_config__ = _STRICT

    state: EtaState = "classified"
    intent: EtaIntent = "unknown"
    response: EtaResponse = "unknown"
    request_quote: Quote | None = None
    reply_quote: Quote | None = None


_CLAIMS = TypeAdapter(ReplyClaims)
_ETA_READING = TypeAdapter(EtaReading)
_ETA_SCHEMA = _ETA_READING.json_schema()
_ETA_SCHEMA["required"] = ["state", "intent", "response", "request_quote", "reply_quote"]
_ETA_SCHEMA["properties"]["state"]["enum"] = ["classified", "needs_review"]


def claims_schema(setup) -> dict:
    """The reply-claim schema, limited to the statuses and subjects of one field."""
    schema = _CLAIMS.json_schema()
    schema["required"] = ["action_claims", "state", "status_claims"]
    schema["properties"]["state"]["enum"] = ["extracted", "needs_review"]
    properties = schema["$defs"]["StatusClaim"]["properties"]
    properties["status"]["enum"] = list(setup.statuses)
    properties["subject"]["enum"] = list(setup.subjects)
    return schema


def prompt_schema_sha256(setup) -> str:
    """Fingerprint of everything that tells the model what to do."""
    return sha256(json.dumps(
        [setup.claims_prompt, claims_schema(setup), setup.eta_prompt, _ETA_SCHEMA], sort_keys=True, ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


_SCHEMA = claims_schema(get_field())
_MODEL_NAME = re.compile(r"[\w.-]{1,128}(?::[\w.-]{1,128})?", re.ASCII)
_CLOUD_TAG = re.compile(r"(?:^|[-_.:])cloud(?:$|[-_.:])", re.IGNORECASE)
_MAX_MESSAGE_CHARS = 6_000
_MAX_RESPONSE_BYTES = 512 * 1024
_NEEDS_REVIEW = ReplyClaims(state="needs_review")


MAX_MESSAGE_CHARS = _MAX_MESSAGE_CHARS
_QUOTE_PAIRS = {'"': '"', "“": "”", "«": "»", "„": "“"}
_SENTENCE_MARKS = ".!?…"
_CLAUSE_MARKS = ";:,"
_CLOSERS = "\"”’)]»"


def read_span_end(text: str, limit: int = _MAX_MESSAGE_CHARS) -> int:
    """End of the part of ``text`` a reader may read within ``limit`` characters.

    The whole text when it fits. Otherwise the last sentence boundary inside the limit, or the
    last clause boundary when no sentence ends there. A boundary inside a quotation does not
    count, so the cut never splits a quote. Returns 0 when there is no usable boundary.
    """
    if len(text) <= limit:
        return len(text)
    sentence = clause = 0
    closing = None
    index = 0
    while index < limit:
        char = text[index]
        if closing is not None:
            if char == closing:
                closing = None
        elif char in _QUOTE_PAIRS:
            closing = _QUOTE_PAIRS[char]
        elif char == "\n":
            sentence = index
        elif char in _SENTENCE_MARKS or char in _CLAUSE_MARKS:
            end = index + 1
            while end < limit and text[end] in _CLOSERS and text[end] not in _QUOTE_PAIRS:
                end += 1
            if end < len(text) and text[end].isspace() and end <= limit:
                if char in _SENTENCE_MARKS:
                    sentence = end
                else:
                    clause = end
        index += 1
    end = sentence or clause
    return end if text[:end].strip() else 0


def _grounded(quote: str, identifier: str | None, message: str) -> bool:
    if not quote.strip() or quote not in message:
        return False
    if identifier is None:
        return True
    if not identifier or identifier != identifier.strip():
        return False
    return bool(re.search(rf"(?<![\w-]){re.escape(identifier)}(?![\w-])", quote))


def _unique_object(fields: list[tuple]) -> dict:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("Duplicated fields in the Ollama response.")
    return result


class ReaderFailure(Exception):
    """A classified failure that leaves the affected evidence unknown or in review."""

    def __init__(self, code: str, state: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.state = state  # "unavailable" or "needs_review"
        self.detail = detail


FAILURE_CODES = (
    "missing_key", "model_unavailable", "refusal", "truncation", "malformed_schema", "quote_failure",
    "transport_error", "timeout", "rate_limited", "budget_exhausted", "usage_unaccounted", "unreviewed_input",
)


class BoundedClaimReader:
    """Shared reading rules for every provider.

    One instance serves a whole run. Its cache and call budget are shared by reply-claim
    extraction, ETA interpretation and checkpoint re-evaluation. Every model output passes the
    same local schema and exact-quote validation, whichever provider produced it.
    """

    provider = "unspecified"
    max_reads_allowed = 500

    def __init__(self, model: str, *, max_reads: int = 25, setup=None):
        if type(max_reads) is not int or not 1 <= max_reads <= self.max_reads_allowed:
            raise ValueError(f"max_reads must be an integer between 1 and {self.max_reads_allowed}.")
        self.model = model
        self.setup = setup if setup is not None else get_field()
        self._claims_schema = claims_schema(self.setup)
        self.max_reads = max_reads
        self.reads = 0
        self._cache: dict[tuple[str, ...], ReplyClaims | EtaReading] = {}
        self.failures: Counter = Counter()
        self.cache_hits = 0
        self.skipped_reads = 0

    def __call__(self, message: str) -> ReplyClaims:
        if not message.strip() or len(message) > _MAX_MESSAGE_CHARS:
            return _NEEDS_REVIEW
        return self._read_cached((message,), self._read, ReplyClaims)

    def interpret_eta(self, question: str, message: str) -> EtaReading:
        """Classify the arrival-time intent and reply using the exact two texts."""
        if not question.strip() or not message.strip() or len(question) + len(message) > _MAX_MESSAGE_CHARS:
            return EtaReading(state="needs_review")
        return self._read_cached((question, message), self._read_eta, EtaReading)

    def _ready(self) -> bool:
        return True

    def _before_call(self, texts) -> None:
        """Raise ReaderFailure to stop a call before it is made (for example, a spend limit)."""

    def _read_cached(self, texts, read, result_type):
        if texts in self._cache:
            self.cache_hits += 1
            return self._cache[texts]
        if self.reads >= self.max_reads:
            self.failures["budget_exhausted"] += 1
            self.skipped_reads += 1
            return result_type(state="unavailable")
        if not self._ready():
            self.skipped_reads += 1
            return result_type(state="unavailable")
        try:
            self._before_call(texts)
        except ReaderFailure as failure:
            self.failures[failure.code] += 1
            self.skipped_reads += 1
            return result_type(state=failure.state)
        self.reads += 1
        try:
            result = read(*texts)
        except ReaderFailure as failure:
            self.failures[failure.code] += 1
            result = result_type(state=failure.state)
        except requests.RequestException:
            self.failures["transport_error"] += 1
            self._transport_failed()
            result = result_type(state="unavailable")
        except (ValueError, RecursionError):
            self.failures["malformed_schema"] += 1
            result = result_type(state="needs_review")
        self._cache[texts] = result
        return result

    def _transport_failed(self) -> None:
        """Hook for providers that stop after a transport failure."""

    def _quote_failure(self, result):
        self.failures["quote_failure"] += 1
        return result

    def _read(self, message: str) -> ReplyClaims:
        claims = _CLAIMS.validate_json(self._structured_chat(
            message, self.setup.claims_prompt, self._claims_schema, num_predict=1000))
        if any(claim.status not in self.setup.statuses or claim.subject not in self.setup.subjects
               for claim in claims.status_claims):
            raise ValueError("The model used a status or subject outside the field setup.")
        if claims.state != "extracted":
            return _NEEDS_REVIEW
        if any(not _grounded(claim.quote, claim.reference, message) for claim in claims.status_claims):
            return self._quote_failure(_NEEDS_REVIEW)
        if any(not _grounded(claim.quote, claim.case_id, message) for claim in claims.action_claims):
            return self._quote_failure(_NEEDS_REVIEW)
        return claims

    def _read_eta(self, question: str, message: str) -> EtaReading:
        text = json.dumps({"customer_question": question, "sent_reply": message}, ensure_ascii=False)
        reading = _ETA_READING.validate_json(self._structured_chat(
            text, self.setup.eta_prompt, _ETA_SCHEMA, num_predict=360))
        if reading.state != "classified":
            return EtaReading(state="needs_review")
        if reading.intent != "unknown" and reading.request_quote is None:
            return EtaReading(state="needs_review")
        if reading.response != "unknown" and (reading.intent != "arrival_time" or reading.reply_quote is None):
            return EtaReading(state="needs_review")
        if reading.request_quote is not None and not _grounded(reading.request_quote, None, question):
            return self._quote_failure(EtaReading(state="needs_review"))
        if reading.reply_quote is not None and not _grounded(reading.reply_quote, None, message):
            return self._quote_failure(EtaReading(state="needs_review"))
        if reading.response == "provided" and self.setup.eta_follow_up_promise.search(reading.reply_quote):
            return EtaReading(state="needs_review")
        return reading

    def _structured_chat(self, message, prompt, schema, *, num_predict) -> str:
        raise NotImplementedError

    def run_record(self) -> dict:
        """Sanitized accounting for run provenance. Never contains keys, prompts or replies."""
        return {
            "provider": self.provider, "model": self.model, "prompt_version": self.setup.prompt_version,
            "prompt_schema_sha256": prompt_schema_sha256(self.setup), "max_reads": self.max_reads,
            "attempted_requests": self.reads, "cache_hits": self.cache_hits,
            "skipped_reads": self.skipped_reads, "failures": dict(sorted(self.failures.items())),
        }


class OllamaClaimReader(BoundedClaimReader):
    """A bounded reader that sends customer-facing text to local Ollama."""

    provider = "ollama"
    max_reads_allowed = 100_000  # a local read costs time, not money; a month of enquiries needs thousands

    def __init__(self, model: str, *, max_reads: int = 25, setup=None):
        self._check_name(model)
        super().__init__(model, max_reads=max_reads, setup=setup)
        self._model_ready: bool | None = None
        self._session = requests.Session()
        self._session.trust_env = False
        if not self.setup.status_meanings:
            self.short_answer = None  # the field does not describe its statuses, so only whole replies can be read

    def _check_name(self, model):
        if not _MODEL_NAME.fullmatch(model) or _CLOUD_TAG.search(model):
            raise ValueError("Use an installed local Ollama model name or tag.")

    def _ready(self) -> bool:
        return self._local_model_is_ready()

    def check_ready(self) -> str | None:
        """None when Ollama runs locally with this model; otherwise a plain reason and how to fix it."""
        try:
            info = self._post("show", {"model": self.model})
        except requests.HTTPError:
            return (f"The model {self.model} is not installed in Ollama. "
                    f"Run: ollama pull {self.model}")
        except (requests.RequestException, ValueError, RecursionError):
            return ("Ollama is not running on this computer (nothing answers at 127.0.0.1:11434). "
                    "Install it from ollama.com, start it, then run the evaluation again.")
        if info.get("remote_model") or info.get("remote_host"):
            return f"The model {self.model} runs on a remote host. Use a model installed on this computer."
        capabilities = info.get("capabilities")
        if not (isinstance(capabilities, list) and "completion" in capabilities):
            return f"The model {self.model} cannot generate text. Choose a chat model such as qwen2.5:7b-instruct."
        self._model_ready = True
        return None

    def short_answer(self, question, sentence: str, original: str | None = None) -> str | None:
        """One answer from the fixed list of a ``sentence_reader`` question, or None if there is no usable answer."""
        def read(*_):
            schema = {"type": "object", "properties": {"answer": {"enum": list(question.choices)}}, "required": ["answer"],
                      "additionalProperties": False}
            answer = json.loads(self._structured_chat(sentence, question.prompt, schema, num_predict=20)).get("answer")
            if answer not in question.choices:
                raise ValueError("The answer is not in the list.")
            return answer

        if not sentence.strip() or len(sentence) > _MAX_MESSAGE_CHARS:
            return None
        return self._read_cached((question.prompt, sentence), read, lambda state: None)

    def run_record(self) -> dict:
        if self.short_answer is None:
            return super().run_record()
        asked = Questions(self.setup)
        prompts = [one.prompt for one in vars(asked).values() if isinstance(one, Question)]
        prompts += [asked.confirm_status(name).prompt for name in self.setup.statuses]
        return {**super().run_record(), "sentence_prompt_version": SENTENCES_VERSION,
                "sentence_prompts_sha256": sha256(json.dumps(prompts, ensure_ascii=False).encode("utf-8")).hexdigest()}

    def _transport_failed(self) -> None:
        self._model_ready = False

    def _local_model_is_ready(self) -> bool:
        if self._model_ready is None:
            try:
                info = self._post("show", {"model": self.model})
                capabilities = info.get("capabilities")
                self._model_ready = (
                    isinstance(capabilities, list) and "completion" in capabilities
                    and not info.get("remote_model") and not info.get("remote_host")
                )
            except (requests.RequestException, ValueError, RecursionError):
                self._model_ready = False
        return self._model_ready

    def _structured_chat(self, message, prompt, schema, *, num_predict, options=None):
        payload = self._post("chat", {
            "model": self.model,
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": message}],
            "format": schema,
            "options": {"temperature": 0, "num_predict": num_predict, **(options or {})},
            "stream": False,
        })
        reply = payload.get("message")
        if (payload.get("done") is not True or payload.get("done_reason") == "length"
                or not isinstance(reply, dict) or reply.get("role") != "assistant"
                or reply.get("tool_calls") or not isinstance(reply.get("content"), str)):
            raise ValueError("Ollama did not return a complete structured response.")
        content = reply["content"]
        fields = json.loads(content, object_pairs_hook=_unique_object)
        if not isinstance(fields, dict) or fields.keys() != set(schema["required"]):
            raise ValueError("Ollama response fields differ from the schema.")
        return content

    def _post(self, endpoint: str, body: dict) -> dict:
        with self._session.post(
            f"http://127.0.0.1:11434/api/{endpoint}",
            json=body, timeout=(5, 90), allow_redirects=False, stream=True,
        ) as response:
            if not 200 <= response.status_code < 300:
                raise requests.HTTPError("Ollama did not return a successful response.")
            data = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                if len(data) + len(chunk) > _MAX_RESPONSE_BYTES:
                    raise ValueError("Ollama response exceeds the size limit.")
                data.extend(chunk)
        payload = json.loads(data, object_pairs_hook=_unique_object)
        if not isinstance(payload, dict):
            raise ValueError("Ollama did not return a JSON object.")
        return payload
