"""Hosted OpenAI and Anthropic readers for synthetic shipment benchmarks.

These readers move the same two texts and schemas as the local Ollama reader. Validation,
exact-quote checks, caching and the call budget are inherited from ``BoundedClaimReader``.

Safety rules enforced before any network request:

* explicit billable opt-in, a key in ``OPENAI_API_KEY`` / ``ANTHROPIC_API_KEY`` and a dated rate
  for the model (``hosted_reader_for_exports`` also checks the exports);
* hosted reads only for standalone synthetic exports, never for company, unconfirmed, mapped or
  approved inputs, whatever label the metadata carries;
* fixed official endpoints, finite timeouts, no retries, a hard attempted-request cap and a local
  estimated-spend stop that reserves the worst case before each call.

Keys, request bodies and raw provider payloads are never stored. Failures are recorded as
codes and HTTP status only.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
import json
import os
from pathlib import Path
import re
from time import perf_counter

import requests

from fields import setup_for

from .claim_reader import BoundedClaimReader, ReaderFailure, _unique_object
from .exports import load_exports
from .provider_usage import CACHE_WRITE_LONG, MILLION, normalize_usage, usage_cost


DEFAULT_MODELS = {"openai": "gpt-6-luna", "anthropic": "claude-haiku-5-5"}
DEFAULT_MAX_READS = 25
DEFAULT_MAX_OUTPUT_TOKENS = 1000
DEFAULT_MAX_USD = Decimal("0.50")
KEY_VARIABLES = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
ENDPOINTS = {
    "openai": "https://api.openai.com/v1/responses",
    "anthropic": "https://api.anthropic.com/v1/messages",
}
ANTHROPIC_VERSION = "2023-06-01"
TIMEOUT = (10, 60)  # connect, read seconds; no retries
MAX_RESPONSE_BYTES = 512 * 1024
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_NO_BILLING = normalize_usage("openai", {"input_tokens": 0, "output_tokens": 0})
_UNREVIEWED = "Hosted reads require an unchanged, reviewed synthetic benchmark listed in the project manifest."

# Dated estimates for the local spend stop only. Provider invoices are authoritative.
# Sources: developers.openai.com/api/docs/models/gpt-6-luna and
# platform.claude.com/docs/en/about-claude/pricing. Checked 2026-12-02.
#   gpt-6-luna: $0.10 input, $0.01 cached input, $0.50 output per million tokens.
#   claude-haiku-5-5: $0.10 input, $0.01 cache read, $0.50 output per million tokens for prompts
#   up to 100K tokens; $0.50 / $0.05 / $2.50 above that.
RATE_CARD = {
    "as_of": "2026-12-02",
    "status": "estimate_for_local_spend_stop",
    "models": {
        "gpt-6-luna": {"provider": "openai", "input": "0.10", "cached_input": "0.01", "output": "0.50",
                       "long_prompt_tokens": 272_000, "long_input": "0.20", "long_cached_input": "0.02",
                       "long_output": "0.75"},
        "claude-haiku-5-5": {"provider": "anthropic", "input": "0.10", "cached_input": "0.01", "output": "0.50",
                             "long_prompt_tokens": 100_000, "long_input": "0.50", "long_cached_input": "0.05",
                             "long_output": "2.50"},
    },
}


@dataclass(frozen=True)
class Rates:
    input: Decimal
    cached_input: Decimal
    output: Decimal
    long_prompt_tokens: int | None = None
    long_input: Decimal | None = None
    long_cached_input: Decimal | None = None
    long_output: Decimal | None = None
    as_of: str = ""

    @classmethod
    def from_card(cls, entry: dict, as_of: str) -> "Rates":
        def number(key):
            value = entry.get(key)
            if value is None:
                return None
            amount = Decimal(str(value))
            if not amount.is_finite() or amount < 0:
                raise ValueError(f"Invalid rate {key}.")
            return amount

        for key in ("input", "output"):
            if number(key) is None:
                raise ValueError(f"The rate card needs {key} per million tokens.")
        threshold = entry.get("long_prompt_tokens")
        if threshold is not None and (type(threshold) is not int or threshold < 1):
            raise ValueError("long_prompt_tokens must be a positive integer.")
        return cls(number("input"), number("cached_input") if number("cached_input") is not None else number("input"),
                   number("output"), threshold, number("long_input"), number("long_cached_input"),
                   number("long_output"), as_of)

    def tier(self, prompt_tokens: int) -> tuple[Decimal, Decimal, Decimal]:
        if self.long_prompt_tokens is not None and prompt_tokens > self.long_prompt_tokens:
            return tuple(standard if long is None else long for standard, long in zip(
                (self.input, self.cached_input, self.output), (self.long_input, self.long_cached_input, self.long_output)))
        return self.input, self.cached_input, self.output


def load_rate_card(path: str | Path | None = None) -> dict:
    """Return the bundled dated rate card, or a reviewed replacement file."""
    if path is None:
        return RATE_CARD
    card = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if (not isinstance(card, dict) or not isinstance(card.get("as_of"), str)
            or not isinstance(card.get("models"), dict)):
        raise ValueError("A rate card needs as_of and models.")
    return card


def rates_for(model: str, provider: str, card: dict | None = None) -> Rates:
    card = card or RATE_CARD
    entry = card["models"].get(model)
    if not isinstance(entry, dict) or entry.get("provider") not in (None, provider):
        raise ValueError(f"No dated {provider} rate for {model}. Add it to a rate card before billable reads.")
    return Rates.from_card(entry, card["as_of"])


# ---------------------------------------------------------------- input eligibility


def hosted_input_refusal(exports_path) -> str | None:
    """Return why hosted reads are refused for these exports, or None if they are allowed.

    Only standalone synthetic benchmarks qualify. Company and unconfirmed inputs, intake
    approvals and mapped preparations stay local even if their metadata says synthetic.
    """
    try:
        data = load_exports(exports_path)
    except (OSError, ValueError):
        return "Supply a readable exports directory from a reviewed synthetic benchmark."
    return None if data.reviewed_synthetic_fixture else _UNREVIEWED


def enforce_hosted_input(data, reader):
    """Check the snapshot already loaded by a Python or UI evaluator entry point."""
    if isinstance(reader, HostedClaimReader):
        if not data.reviewed_synthetic_fixture:
            raise ValueError(_UNREVIEWED)
        reader._bind_reviewed_snapshot(data)
    elif (connection := getattr(reader, "connection", None)) is not None:
        connection.allow(data)  # evaluator/openrouter.py


# ---------------------------------------------------------------- wire formats


def strict_wire_schema(schema: dict) -> dict:
    """Adapt a pydantic JSON schema to the strict subset both providers accept.

    Every object closes its properties and requires all of them (optional values are already
    nullable). Length and default keywords are dropped from the wire copy; the local pydantic
    validation still enforces them on the returned text.
    """
    dropped = {"title", "default", "minLength", "maxLength", "minItems", "maxItems", "description"}

    def walk(node):
        if isinstance(node, dict):
            out = {key: walk(value) for key, value in node.items() if key not in dropped}
            if out.get("type") == "object" and isinstance(out.get("properties"), dict):
                out["additionalProperties"] = False
                out["required"] = list(out["properties"])
            return out
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    return walk(schema)


def openai_request(model: str, prompt: str, message: str, schema: dict, max_tokens: int) -> dict:
    """OpenAI Responses API: strict structured output via text.format, stateless (store=false)."""
    return {
        "model": model,
        "instructions": prompt,
        "input": [{"role": "user", "content": message}],
        "text": {"format": {"type": "json_schema", "name": "shipment_reading",
                            "schema": strict_wire_schema(schema), "strict": True}},
        "max_output_tokens": max_tokens,
        "store": False,
    }


def anthropic_request(model: str, prompt: str, message: str, schema: dict, max_tokens: int) -> dict:
    """Anthropic Messages API: structured output via output_config.format (no tools)."""
    return {
        "model": model,
        "max_tokens": max_tokens,
        "system": prompt,
        "messages": [{"role": "user", "content": message}],
        "output_config": {"format": {"type": "json_schema", "schema": strict_wire_schema(schema)}},
    }


def parse_openai(payload: dict) -> tuple[str, dict]:
    """Return (json text, usage) or raise a classified ReaderFailure."""
    accounted = normalize_usage("openai", payload.get("usage"))
    status = payload.get("status")
    if status == "incomplete":
        details = payload.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        raise _usage_failure(accounted, "truncation" if reason == "max_output_tokens" else "refusal"
                             if reason == "content_filter" else "malformed_schema", "needs_review")
    output = payload.get("output")
    if status != "completed" or not isinstance(output, list):
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    texts, refused = [], False
    for item in output:
        if not isinstance(item, dict):
            raise _usage_failure(accounted, "malformed_schema", "needs_review")
        if item.get("type") != "message":
            continue  # reasoning summaries and other items carry no answer text
        content = item.get("content")
        if not isinstance(content, list) or any(not isinstance(part, dict) for part in content):
            raise _usage_failure(accounted, "malformed_schema", "needs_review")
        for part in content:
            if part.get("type") == "refusal":
                refused = True
            elif part.get("type") == "output_text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
    if refused:
        raise _usage_failure(accounted, "refusal", "needs_review")
    if len(texts) != 1:
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    return texts[0], accounted


def parse_anthropic(payload: dict) -> tuple[str, dict]:
    accounted = normalize_usage("anthropic", payload.get("usage"))
    stop = payload.get("stop_reason")
    if stop == "max_tokens":
        raise _usage_failure(accounted, "truncation", "needs_review")
    if stop == "refusal":
        raise _usage_failure(accounted, "refusal", "needs_review")
    if stop not in ("end_turn", "stop_sequence") or payload.get("role") not in (None, "assistant"):
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    blocks = payload.get("content")
    if not isinstance(blocks, list) or any(not isinstance(block, dict) or block.get("type") == "tool_use"
                                           for block in blocks):
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    texts = [block["text"] for block in blocks if block.get("type") == "text" and isinstance(block.get("text"), str)]
    if len(texts) != 1:
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    return texts[0], accounted


class _UsageFailure(ReaderFailure):
    def __init__(self, code, state, usage):
        super().__init__(code, state)
        self.usage = usage


def _usage_failure(usage, code, state):
    return _UsageFailure(code, state, usage)


# ---------------------------------------------------------------- reader


class HostedClaimReader(BoundedClaimReader):
    """Billable reader for one hosted provider. Construct through ``hosted_reader``."""

    def __init__(self, provider: str, model: str, *, api_key: str, max_reads: int = DEFAULT_MAX_READS,
                 max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS, max_usd=DEFAULT_MAX_USD,
                 rate_card: dict | None = None, session=None, setup=None):
        settings = _reader_settings(provider, model, max_reads, max_output_tokens, max_usd, rate_card)
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError(f"Set {KEY_VARIABLES[provider]} before billable hosted reads.")
        super().__init__(settings["model"], max_reads=settings["max_reads"], setup=setup)
        self.provider = provider
        self.rates = settings["rates"]
        self.max_output_tokens = settings["max_output_tokens"]
        self.max_usd = settings["max_usd"]
        self.spent = Decimal(0)  # settled from metered usage; worst case when usage is missing
        self.usage = {key: 0 for key in _NO_BILLING if key != "cache_write_ttl_assumed"}
        self._usage_fields_seen = set()
        self.metered_requests = 0
        self.unmetered_requests = 0
        self.assumed_cache_ttl_requests = 0
        self.provider_reported_models = set()
        self.reviewed_synthetic_fixture = None
        self._reviewed_questions = frozenset()
        self._reviewed_replies = frozenset()
        self._authorized_structured: set[str] = set()
        self.latency_seconds = 0.0
        self.http_statuses: dict[str, int] = {}
        self._api_key = api_key
        self._disabled: str | None = None
        self._reservation = Decimal(0)
        self._session = session or requests.Session()
        self._session.trust_env = False  # no ambient proxies or netrc credentials

    def __repr__(self):
        return f"HostedClaimReader(provider={self.provider!r}, model={self.model!r})"

    def _bind_reviewed_snapshot(self, data):
        questions = frozenset(row["customer_message"] for row in data.tables["enquiries"]
                              if isinstance(row.get("customer_message"), str))
        replies = frozenset(row["message_text"] for row in data.tables["responses"]
                            if isinstance(row.get("message_text"), str))
        if (self.reviewed_synthetic_fixture, self._reviewed_questions, self._reviewed_replies) != (
            data.reviewed_synthetic_fixture, questions, replies,
        ):
            self._cache.clear()
        self.reviewed_synthetic_fixture = data.reviewed_synthetic_fixture
        self._reviewed_questions, self._reviewed_replies = questions, replies

    def authorize_structured(self, message: str) -> None:
        """Allow one exact structured message, derived by the caller from a reviewed synthetic analysis."""
        self._authorized_structured.add(message)

    def _within_reviewed_snapshot(self, texts):
        """Allow a reviewed reply, or an exact prefix of one (the part read within the input cap)."""
        reply = texts[-1]
        if len(texts) > 1 and texts[0] not in self._reviewed_questions:
            return False
        if reply in self._reviewed_replies:
            return True
        return bool(reply.strip()) and any(
            len(reviewed) > len(reply) and reviewed.startswith(reply) for reviewed in self._reviewed_replies)

    # Accounting --------------------------------------------------------------

    def _prompt_tokens(self, texts) -> int:
        # A deliberately high estimate: about two characters per token for prompt, schema and texts.
        size = sum(len(text) for text in texts) + 12_000
        return -(-size // 2)

    def _worst_case(self, texts) -> Decimal:
        return _worst_case(self.rates, self._prompt_tokens(texts), self.max_output_tokens)

    def _before_call(self, texts, *, structured=False) -> None:
        allowed = (texts[-1] in self._authorized_structured if structured
                   else self._within_reviewed_snapshot(texts))
        if not allowed:
            raise ReaderFailure("unreviewed_input", "unavailable")
        if self._disabled:
            raise ReaderFailure(self._disabled, "unavailable")
        reservation = self._worst_case(texts)
        if self.spent + reservation > self.max_usd:
            raise ReaderFailure("budget_exhausted", "unavailable")
        self._reservation = reservation

    def _settle(self, usage: dict | None) -> None:
        reservation, self._reservation = self._reservation, Decimal(0)
        if usage is None:
            self.unmetered_requests += 1
            self.spent += reservation  # unknown usage keeps its worst-case reservation
            self.failures["usage_unaccounted"] += 1
            return
        self.metered_requests += 1
        self.assumed_cache_ttl_requests += bool(usage.get("cache_write_ttl_assumed"))
        for key in self.usage:
            if usage.get(key) is not None:
                self.usage[key] += usage[key]
                self._usage_fields_seen.add(key)
        self.spent += usage_cost(usage, *self.rates.tier(usage["input_tokens"]))

    # Transport ---------------------------------------------------------------

    def _structured_chat(self, message, prompt, schema, *, num_predict):
        builder = openai_request if self.provider == "openai" else anthropic_request
        body = builder(self.model, prompt, message, schema, self.max_output_tokens)
        started = perf_counter()
        try:
            payload = self._post(body)
        finally:
            self.latency_seconds += perf_counter() - started
        resolved = payload.get("model")
        if isinstance(resolved, str) and MODEL_ID.fullmatch(resolved):
            self.provider_reported_models.add(resolved)
        parser = parse_openai if self.provider == "openai" else parse_anthropic
        try:
            content, usage = parser(payload)
        except _UsageFailure as failure:
            self._settle(failure.usage)
            raise
        self._settle(usage)
        fields = json.loads(content, object_pairs_hook=_unique_object)
        if not isinstance(fields, dict) or fields.keys() != set(schema["required"]):
            raise ReaderFailure("malformed_schema", "needs_review")
        return content

    def request_structured(self, message: str, prompt: str, schema: dict) -> dict:
        """One bounded structured request outside reply reading.

        Shares this reader's attempted-request cap, spend stop, accounting and failure codes.
        Raises ReaderFailure; the caller decides what a failure means for its evidence.
        """
        if self.reads >= self.max_reads:
            self.failures["budget_exhausted"] += 1
            raise ReaderFailure("budget_exhausted", "unavailable")
        try:
            self._before_call((prompt, message), structured=True)
        except ReaderFailure as failure:
            self.failures[failure.code] += 1
            raise
        self.reads += 1
        try:
            content = self._structured_chat(message, prompt, schema, num_predict=self.max_output_tokens)
            return json.loads(content, object_pairs_hook=_unique_object)
        except ReaderFailure as failure:
            self.failures[failure.code] += 1
            raise
        except (ValueError, RecursionError) as error:
            self.failures["malformed_schema"] += 1
            raise ReaderFailure("malformed_schema", "needs_review") from error

    def _headers(self) -> dict:
        if self.provider == "openai":
            return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        return {"x-api-key": self._api_key, "anthropic-version": ANTHROPIC_VERSION,
                "Content-Type": "application/json"}

    def _post(self, body: dict) -> dict:
        try:
            with self._session.post(ENDPOINTS[self.provider], json=body, headers=self._headers(),
                                    timeout=TIMEOUT, allow_redirects=False, stream=True) as response:
                status = response.status_code
                self.http_statuses[str(status)] = self.http_statuses.get(str(status), 0) + 1
                data = bytearray()
                for chunk in response.iter_content(chunk_size=8192):
                    if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                        self._settle(None)
                        raise ReaderFailure("malformed_schema", "needs_review")
                    data.extend(chunk)
        except requests.Timeout as error:
            self._settle(None)  # the request may have been billed
            raise ReaderFailure("timeout", "unavailable") from error
        except requests.RequestException as error:
            self._settle(None)
            raise ReaderFailure("transport_error", "unavailable") from error
        if status == 429:
            self._settle(_NO_BILLING)
            raise ReaderFailure("rate_limited", "unavailable")
        if status in {401, 403}:
            self._settle(_NO_BILLING)
            self._disabled = "missing_key"
            raise ReaderFailure("missing_key", "unavailable")
        if status == 404 or (status == 400 and _model_error(data)):
            self._settle(_NO_BILLING)
            self._disabled = "model_unavailable"
            raise ReaderFailure("model_unavailable", "unavailable")
        if not 200 <= status < 300:
            self._settle(None if status >= 500 else _NO_BILLING)
            raise ReaderFailure("transport_error", "unavailable")
        try:
            payload = json.loads(data, object_pairs_hook=_unique_object)
        except (ValueError, RecursionError) as error:
            self._settle(None)
            raise ReaderFailure("malformed_schema", "needs_review") from error
        if not isinstance(payload, dict):
            self._settle(None)
            raise ReaderFailure("malformed_schema", "needs_review")
        return payload

    def run_record(self) -> dict:
        record = super().run_record()
        record.update({
            "billing": "provider invoice is authoritative; evaluator inference cost is separate from support deployment cost",
            "max_output_tokens": self.max_output_tokens,
            "estimated_spend_usd": float(self.spent.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)),
            "estimated_spend_stop_usd": float(self.max_usd),
            "rate_card_as_of": self.rates.as_of,
            "usage": {key: total if key in self._usage_fields_seen else None for key, total in self.usage.items()},
            "usage_complete": self.metered_requests > 0 and self.unmetered_requests == 0,
            "metered_requests": self.metered_requests,
            "unmetered_requests": self.unmetered_requests,
            "assumed_cache_ttl_requests": self.assumed_cache_ttl_requests,
            "requested_model": self.model,
            "provider_reported_models": sorted(self.provider_reported_models),
            "reviewed_synthetic_fixture": self.reviewed_synthetic_fixture,
            "network_elapsed_seconds": round(self.latency_seconds, 4),
            "http_statuses": dict(sorted(self.http_statuses.items())),
        })
        return record


def _model_error(data: bytes) -> bool:
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        return False
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return False
    return "model" in " ".join(str(error.get(key, "")) for key in ("type", "code", "param")).lower()


def _reader_settings(provider, model, max_reads, max_output_tokens, max_usd, rate_card):
    if provider not in ENDPOINTS:
        raise ValueError("Choose openai or anthropic.")
    model = model or DEFAULT_MODELS[provider]
    max_reads = DEFAULT_MAX_READS if max_reads is None else max_reads
    max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS if max_output_tokens is None else max_output_tokens
    limit = DEFAULT_MAX_USD if max_usd is None else Decimal(str(max_usd))
    if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
        raise ValueError("Supply a hosted model identifier.")
    if type(max_reads) is not int or not 1 <= max_reads <= 500:
        raise ValueError("max_reads must be an integer between 1 and 500.")
    if type(max_output_tokens) is not int or not 16 <= max_output_tokens <= 8000:
        raise ValueError("max_output_tokens must be an integer between 16 and 8000.")
    if not limit.is_finite() or not Decimal(0) < limit <= Decimal(100):
        raise ValueError("The estimated spend stop must be above 0 and at most 100 USD.")
    return {"model": model, "max_reads": max_reads, "max_output_tokens": max_output_tokens,
            "max_usd": limit, "rates": rates_for(model, provider, rate_card)}


def _worst_case(rates, tokens, max_output_tokens):
    input_rate, _, output_rate = rates.tier(tokens)
    return (tokens * input_rate * CACHE_WRITE_LONG + max_output_tokens * output_rate) / MILLION


def hosted_reader(provider: str, *, model: str | None = None, allow_billable: bool = False,
                  max_reads: int | None = None, max_output_tokens: int | None = None, max_usd=None,
                  rate_card: dict | None = None, environ=None, session=None, setup=None) -> HostedClaimReader:
    """Validate mode, key and spend settings, then build a hosted reader. No network use."""
    if provider not in ENDPOINTS:
        raise ValueError("Choose openai or anthropic.")
    if not allow_billable:
        raise ValueError("Hosted reads are billable. Pass --allow-billable-claim-reads to opt in.")
    environ = os.environ if environ is None else environ
    key = environ.get(KEY_VARIABLES[provider], "")
    if not key.strip():
        raise ValueError(f"Set {KEY_VARIABLES[provider]} in the local environment for hosted reads.")
    return HostedClaimReader(
        provider, model or DEFAULT_MODELS[provider], api_key=key,
        max_reads=DEFAULT_MAX_READS if max_reads is None else max_reads,
        max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS if max_output_tokens is None else max_output_tokens,
        max_usd=DEFAULT_MAX_USD if max_usd is None else max_usd,
        rate_card=rate_card, session=session, setup=setup,
    )


def hosted_reader_for_exports(exports_path, provider: str, **settings) -> HostedClaimReader:
    """Refuse ineligible exports first, then validate settings. Never contacts the provider."""
    data = load_exports(exports_path)
    if not data.reviewed_synthetic_fixture:
        raise ValueError(_UNREVIEWED)
    reader = hosted_reader(provider, setup=setup_for(data), **settings)
    enforce_hosted_input(data, reader)
    return reader


def preflight(exports_path, provider: str, *, model=None, max_reads=None, max_output_tokens=None,
              max_usd=None, rate_card=None, environ=None, allow_billable=False, session=None) -> dict:
    """Describe a planned hosted run without creating a client or requiring a key."""
    data = load_exports(exports_path)
    if not data.reviewed_synthetic_fixture:
        raise ValueError(_UNREVIEWED)
    settings = _reader_settings(provider, model, max_reads, max_output_tokens, max_usd, rate_card)
    rates = settings["rates"]
    worst = _worst_case(rates, 12_000, settings["max_output_tokens"])
    env = os.environ if environ is None else environ
    return {
        "provider": provider, "model": settings["model"], "endpoint": ENDPOINTS[provider],
        "max_reads": settings["max_reads"], "max_output_tokens": settings["max_output_tokens"],
        "estimated_spend_stop_usd": float(settings["max_usd"]), "rate_card_as_of": rates.as_of,
        "worst_case_usd_per_read": float(worst.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)),
        "prompt_version": setup_for(data).prompt_version, "network_used": False,
        "reviewed_synthetic_fixture": data.reviewed_synthetic_fixture,
        "credentials_present": bool(env.get(KEY_VARIABLES[provider], "").strip()),
        "billable_opt_in": bool(allow_billable),
    }
