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

import requests

from .claim_reader import BoundedClaimReader, ReaderFailure, _unique_object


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
MILLION = Decimal(1_000_000)

# Dated estimates for the local spend stop only. Provider invoices are authoritative.
# Sources (retrieved 2026-11-29, secondary trackers citing the official pricing pages; verify
# against developers.openai.com/api/docs/pricing and platform.claude.com/docs/en/about-claude/pricing):
#   gpt-6-luna: $0.10 input, $0.01 cached input, $0.50 output per million tokens.
#   claude-haiku-5-5: $0.10 input, $0.01 cache read, $0.50 output per million tokens for prompts
#   up to 100K tokens; $0.50 / $0.05 / $2.50 above that.
RATE_CARD = {
    "as_of": "2026-11-29",
    "status": "estimate_for_local_spend_stop",
    "models": {
        "gpt-6-luna": {"provider": "openai", "input": "0.10", "cached_input": "0.01", "output": "0.50"},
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
            return (self.long_input or self.input, self.long_cached_input or self.cached_input,
                    self.long_output or self.output)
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
    path = Path(exports_path)
    try:
        root = path.resolve(strict=True)
    except OSError:
        return "The exports directory is unavailable."
    if root.name.casefold() != "exports" or not root.is_dir():
        return "Supply an exports directory."
    if (root / "intake_approval.json").exists():
        return "Approved intakes stay local. Hosted reads are limited to standalone synthetic benchmarks."
    bundle = root.parent
    if any((bundle / name).exists() for name in ("preparation.json", "profile.json", "raw")):
        return "Mapped company preparations stay local. Hosted reads are limited to standalone synthetic benchmarks."
    try:
        metadata = json.loads((root / "export_metadata.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return "Hosted reads need readable export metadata identifying a synthetic benchmark."
    if not isinstance(metadata, dict) or metadata.get("dataset_origin") != "synthetic":
        return "Hosted reads are limited to exports explicitly labelled synthetic."
    if any(metadata.get(key) for key in ("preparation_id", "source_profile_id", "source_profile_version",
                                         "declared_source_completeness", "quality_preparation")):
        return "Mapped company preparations stay local. Hosted reads are limited to standalone synthetic benchmarks."
    return None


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


def _count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def parse_openai(payload: dict) -> tuple[str, dict]:
    """Return (json text, usage) or raise a classified ReaderFailure."""
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    accounted = {
        "input_tokens": _count(usage.get("input_tokens")),
        "output_tokens": _count(usage.get("output_tokens")),
        "cached_input_tokens": _count((usage.get("input_tokens_details") or {}).get("cached_tokens")),
        "reasoning_tokens": _count((usage.get("output_tokens_details") or {}).get("reasoning_tokens")),
    }
    status = payload.get("status")
    if status == "incomplete":
        reason = (payload.get("incomplete_details") or {}).get("reason")
        raise _usage_failure(accounted, "truncation" if reason == "max_output_tokens" else "refusal"
                             if reason == "content_filter" else "malformed_schema", "needs_review")
    if status != "completed":
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    texts, refused = [], False
    for item in payload.get("output") or ():
        if not isinstance(item, dict) or item.get("type") != "message":
            continue  # reasoning summaries and other items carry no answer text
        for part in item.get("content") or ():
            if isinstance(part, dict) and part.get("type") == "refusal":
                refused = True
            elif isinstance(part, dict) and part.get("type") == "output_text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
    if refused:
        raise _usage_failure(accounted, "refusal", "needs_review")
    if len(texts) != 1:
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    return texts[0], accounted


def parse_anthropic(payload: dict) -> tuple[str, dict]:
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    accounted = {
        "input_tokens": _count(usage.get("input_tokens")),
        "output_tokens": _count(usage.get("output_tokens")),
        "cached_input_tokens": _count(usage.get("cache_read_input_tokens")),
        "cache_creation_input_tokens": _count(usage.get("cache_creation_input_tokens")),
    }
    stop = payload.get("stop_reason")
    if stop == "max_tokens":
        raise _usage_failure(accounted, "truncation", "needs_review")
    if stop == "refusal":
        raise _usage_failure(accounted, "refusal", "needs_review")
    if stop not in {"end_turn", "stop_sequence"} or payload.get("role") not in (None, "assistant"):
        raise _usage_failure(accounted, "malformed_schema", "needs_review")
    blocks = [block for block in payload.get("content") or () if isinstance(block, dict)]
    if any(block.get("type") == "tool_use" for block in blocks):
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
                 rate_card: dict | None = None, session=None):
        if provider not in ENDPOINTS:
            raise ValueError("Choose openai or anthropic.")
        if not isinstance(model, str) or not model.strip() or len(model) > 128:
            raise ValueError("Supply a hosted model identifier.")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError(f"Set {KEY_VARIABLES[provider]} before billable hosted reads.")
        if type(max_output_tokens) is not int or not 16 <= max_output_tokens <= 8000:
            raise ValueError("max_output_tokens must be an integer between 16 and 8000.")
        limit = Decimal(str(max_usd))
        if not limit.is_finite() or not Decimal(0) < limit <= Decimal(100):
            raise ValueError("The estimated spend stop must be above 0 and at most 100 USD.")
        super().__init__(model, max_reads=max_reads)
        self.provider = provider
        self.rates = rates_for(model, provider, rate_card)
        self.max_output_tokens = max_output_tokens
        self.max_usd = limit
        self.spent = Decimal(0)  # settled from metered usage; worst case when usage is missing
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0,
                      "reasoning_tokens": 0, "cache_creation_input_tokens": 0}
        self.metered_requests = 0
        self.unmetered_requests = 0
        self.latency_seconds = 0.0
        self.http_statuses: dict[str, int] = {}
        self._api_key = api_key
        self._disabled: str | None = None
        self._reservation = Decimal(0)
        self._session = session or requests.Session()
        self._session.trust_env = False  # no ambient proxies or netrc credentials

    def __repr__(self):
        return f"HostedClaimReader(provider={self.provider!r}, model={self.model!r})"

    # Accounting --------------------------------------------------------------

    def _prompt_tokens(self, texts) -> int:
        # A deliberately high estimate: about two characters per token for prompt, schema and texts.
        size = sum(len(text) for text in texts) + 12_000
        return -(-size // 2)

    def _worst_case(self, texts) -> Decimal:
        tokens = self._prompt_tokens(texts)
        input_rate, _, output_rate = self.rates.tier(tokens)
        return (tokens * input_rate + self.max_output_tokens * output_rate) / MILLION

    def _before_call(self, texts) -> None:
        if self._disabled:
            raise ReaderFailure(self._disabled, "unavailable")
        reservation = self._worst_case(texts)
        if self.spent + reservation > self.max_usd:
            raise ReaderFailure("budget_exhausted", "unavailable")
        self._reservation = reservation

    def _settle(self, usage: dict | None) -> None:
        reservation, self._reservation = self._reservation, Decimal(0)
        if not usage or usage.get("input_tokens") is None or usage.get("output_tokens") is None:
            self.unmetered_requests += 1
            self.spent += reservation  # unknown usage keeps its worst-case reservation
            self.failures["usage_unaccounted"] += 1
            return
        self.metered_requests += 1
        for key in self.usage:
            if usage.get(key) is not None:
                self.usage[key] += usage[key]
        cached = usage.get("cached_input_tokens") or 0
        uncached = max(usage["input_tokens"] - cached, 0)
        input_rate, cached_rate, output_rate = self.rates.tier(usage["input_tokens"])
        self.spent += (uncached * input_rate + cached * cached_rate + usage["output_tokens"] * output_rate) / MILLION

    # Transport ---------------------------------------------------------------

    def _structured_chat(self, message, prompt, schema, *, num_predict):
        builder = openai_request if self.provider == "openai" else anthropic_request
        body = builder(self.model, prompt, message, schema, self.max_output_tokens)
        payload = self._post(body)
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
            self._before_call((prompt, message))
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
            self._settle({"input_tokens": 0, "output_tokens": 0})
            raise ReaderFailure("rate_limited", "unavailable")
        if status in {401, 403}:
            self._settle({"input_tokens": 0, "output_tokens": 0})
            self._disabled = "missing_key"
            raise ReaderFailure("missing_key", "unavailable")
        if status == 404 or (status == 400 and _model_error(data)):
            self._settle({"input_tokens": 0, "output_tokens": 0})
            self._disabled = "model_unavailable"
            raise ReaderFailure("model_unavailable", "unavailable")
        if not 200 <= status < 300:
            self._settle(None if status >= 500 else {"input_tokens": 0, "output_tokens": 0})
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
            "usage": dict(self.usage),
            "metered_requests": self.metered_requests,
            "unmetered_requests": self.unmetered_requests,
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


def hosted_reader(provider: str, *, model: str | None = None, allow_billable: bool = False,
                  max_reads: int | None = None, max_output_tokens: int | None = None, max_usd=None,
                  rate_card: dict | None = None, environ=None, session=None) -> HostedClaimReader:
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
        rate_card=rate_card, session=session,
    )


def hosted_reader_for_exports(exports_path, provider: str, **settings) -> HostedClaimReader:
    """Refuse ineligible exports first, then validate settings. Never contacts the provider."""
    refusal = hosted_input_refusal(exports_path)
    if refusal:
        raise ValueError(refusal)
    return hosted_reader(provider, **settings)


def preflight(exports_path, provider: str, **settings) -> dict:
    """Describe a planned hosted run without credentials in the output and without network use."""
    reader = hosted_reader_for_exports(exports_path, provider, **settings)
    worst = reader._worst_case(("x" * 6000,))
    return {
        "provider": reader.provider, "model": reader.model, "endpoint": ENDPOINTS[reader.provider],
        "max_reads": reader.max_reads, "max_output_tokens": reader.max_output_tokens,
        "estimated_spend_stop_usd": float(reader.max_usd), "rate_card_as_of": reader.rates.as_of,
        "worst_case_usd_per_read": float(worst.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)),
        "prompt_version": reader.run_record()["prompt_version"], "network_used": False,
    }
