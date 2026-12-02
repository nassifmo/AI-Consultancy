"""Hosted OpenAI and Anthropic readers with mocked transports. No network use."""

from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import requests

from evaluator.claim_reader import EtaReading, ReplyClaims
from evaluator.hosted_readers import (
    ENDPOINTS, HostedClaimReader, hosted_input_refusal, hosted_reader, hosted_reader_for_exports,
    preflight, strict_wire_schema,
)
from evaluator.claim_reader import _ETA_SCHEMA, _SCHEMA


PROJECT = Path(__file__).resolve().parents[1]
S28 = PROJECT / "datagen" / "datasets" / "scenarios" / "S28" / "exports"
KEYS = {"OPENAI_API_KEY": "sk-test-secret-openai", "ANTHROPIC_API_KEY": "sk-ant-test-secret"}
MESSAGE = "Your vessel has departed and I opened case C-42."
CLAIMS = {"status_claims": [{"status": "departed", "subject": "vessel", "quote": "Your vessel has departed",
                             "reference": None}],
          "action_claims": [{"action": "opened_case", "quote": "I opened case C-42.", "case_id": "C-42"}],
          "state": "extracted"}


class FakeResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self.body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def iter_content(self, *, chunk_size):
        yield self.body


class FakeSession:
    """Records calls. Each entry in `script` is a response, an exception, or a callable(body)."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []
        self.trust_env = True

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if callable(item) and not isinstance(item, FakeResponse):
            item = item(kwargs["json"])
        if isinstance(item, BaseException):
            raise item
        return item


class NoNetwork:
    trust_env = True

    def post(self, *args, **kwargs):
        raise AssertionError("network used")


def openai_ok(content, usage=None):
    return FakeResponse(200, {
        "status": "completed",
        "output": [{"type": "reasoning", "summary": []},
                   {"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps(content)}]}],
        "usage": usage if usage is not None else {
            "input_tokens": 1000, "output_tokens": 200, "input_tokens_details": {"cached_tokens": 400},
            "output_tokens_details": {"reasoning_tokens": 50}},
    })


def anthropic_ok(content, usage=None, stop="end_turn"):
    return FakeResponse(200, {
        "type": "message", "role": "assistant", "stop_reason": stop,
        "content": [{"type": "text", "text": json.dumps(content)}],
        "usage": usage if usage is not None else {"input_tokens": 1000, "output_tokens": 200,
                                                  "cache_read_input_tokens": 0},
    })


def reader(provider, *responses, **settings):
    session = FakeSession(*responses)
    instance = hosted_reader(provider, allow_billable=True, environ=KEYS, session=session, **settings)
    instance._within_reviewed_snapshot = lambda texts: True  # Wire tests deliberately supply their own fake texts.
    return instance, session


# ---------------------------------------------------------------- wire formats


def test_openai_request_uses_strict_structured_output_and_no_storage():
    r, session = reader("openai", openai_ok(CLAIMS))
    result = r(MESSAGE)
    assert [c.status for c in result.status_claims] == ["departed"]
    assert [c.case_id for c in result.action_claims] == ["C-42"]
    url, kwargs = session.calls[0]
    assert url == ENDPOINTS["openai"] == "https://api.openai.com/v1/responses"
    body = kwargs["json"]
    assert body["store"] is False and body["model"] == "gpt-6-luna" and body["max_output_tokens"] == 1000
    assert body["text"]["format"]["type"] == "json_schema" and body["text"]["format"]["strict"] is True
    assert body["input"] == [{"role": "user", "content": MESSAGE}]
    assert "tools" not in body
    assert kwargs["headers"]["Authorization"] == "Bearer sk-test-secret-openai"
    assert kwargs["timeout"] == (10, 60) and kwargs["allow_redirects"] is False
    assert session.trust_env is False


def test_anthropic_request_uses_output_config_format():
    r, session = reader("anthropic", anthropic_ok(CLAIMS))
    assert r(MESSAGE).state == "extracted"
    url, kwargs = session.calls[0]
    assert url == "https://api.anthropic.com/v1/messages"
    body = kwargs["json"]
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 1000
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["messages"] == [{"role": "user", "content": MESSAGE}] and "tools" not in body
    assert kwargs["headers"]["x-api-key"] == "sk-ant-test-secret"
    assert kwargs["headers"]["anthropic-version"] == "2023-06-01"


@pytest.mark.parametrize("schema", [_SCHEMA, _ETA_SCHEMA])
def test_wire_schema_closes_every_object_and_requires_all_fields(schema):
    wire = strict_wire_schema(schema)

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                yield node
            for value in node.values():
                yield from objects(value)
        elif isinstance(node, list):
            for value in node:
                yield from objects(value)

    found = list(objects(wire))
    assert found
    for node in found:
        assert node["additionalProperties"] is False
        assert set(node["required"]) == set(node["properties"])
    assert "maxLength" not in json.dumps(wire)


def test_model_override_is_used_exactly_or_refused_without_a_rate():
    with pytest.raises(ValueError, match="No dated openai rate"):
        reader("openai", openai_ok(CLAIMS), model="gpt-6-luna-mini")
    card = {"as_of": "2026-11-29", "models": {"gpt-6-luna-mini": {"provider": "openai", "input": "1", "output": "2"}}}
    r, session = reader("openai", openai_ok(CLAIMS), model="gpt-6-luna-mini", rate_card=card)
    r(MESSAGE)
    assert session.calls[0][1]["json"]["model"] == "gpt-6-luna-mini"


# ---------------------------------------------------------------- failures leave evidence unknown or in review


@pytest.mark.parametrize("provider, response, code", [
    ("openai", FakeResponse(200, {"status": "completed", "usage": {"input_tokens": 10, "output_tokens": 5},
                                  "output": [{"type": "message", "content": [
                                      {"type": "refusal", "refusal": "I can't help with that."}]}]}), "refusal"),
    ("anthropic", anthropic_ok({}, stop="refusal"), "refusal"),
    ("openai", FakeResponse(200, {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                                  "usage": {"input_tokens": 10, "output_tokens": 1000}, "output": []}), "truncation"),
    ("anthropic", anthropic_ok({}, stop="max_tokens"), "truncation"),
    ("openai", openai_ok({"status_claims": [], "state": "extracted"}), "malformed_schema"),
    ("anthropic", FakeResponse(200, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "not json"}],
                                     "usage": {"input_tokens": 1, "output_tokens": 1}}), "malformed_schema"),
    ("openai", openai_ok({**CLAIMS, "status_claims": [{"status": "arrived", "subject": "vessel",
                                                        "quote": "The vessel arrived.", "reference": None}]}),
     "quote_failure"),
])
def test_unusable_model_output_needs_review(provider, response, code):
    r, _ = reader(provider, response)
    assert r(MESSAGE) == ReplyClaims(state="needs_review")
    assert r.failures[code] == 1
    assert r.run_record()["failures"] == {code: 1}


@pytest.mark.parametrize("error, status, code", [
    (requests.Timeout("slow"), None, "timeout"),
    (requests.ConnectionError("down"), None, "transport_error"),
    (None, 429, "rate_limited"),
    (None, 500, "transport_error"),
])
def test_transport_failures_are_unavailable_without_retry(error, status, code):
    response = error if error is not None else FakeResponse(status, {"error": {"type": "x"}})
    r, session = reader("openai", response)
    assert r(MESSAGE) == ReplyClaims(state="unavailable")
    assert len(session.calls) == 1  # no implicit retry
    assert r.failures[code] == 1


def test_model_unavailable_stops_later_calls():
    r, session = reader("anthropic", FakeResponse(404, {"type": "error", "error": {"type": "not_found_error",
                                                                                     "message": "model: x"}}))
    assert r(MESSAGE).state == "unavailable"
    assert r.interpret_eta("When will it arrive?", "Tomorrow at 10:00 UTC.").state == "unavailable"
    assert len(session.calls) == 1
    assert r.failures["model_unavailable"] == 2 and r.skipped_reads == 1 and r.reads == 1


def test_missing_credentials_or_opt_in_fail_before_network():
    for kwargs in ({"environ": {}}, {"environ": {"OPENAI_API_KEY": "  "}}):
        with pytest.raises(ValueError, match="OPENAI_API_KEY"):
            hosted_reader("openai", allow_billable=True, session=NoNetwork(), **kwargs)
    with pytest.raises(ValueError, match="billable"):
        hosted_reader("anthropic", environ=KEYS, session=NoNetwork())


def test_rejected_key_is_reported_and_disables_reader():
    r, session = reader("openai", FakeResponse(401, {"error": {"type": "invalid_api_key"}}))
    assert r(MESSAGE).state == "unavailable" and r(MESSAGE + " ").state == "unavailable"
    assert len(session.calls) == 1 and r.failures["missing_key"] == 2


# ---------------------------------------------------------------- metering and budgets


def test_metered_usage_settles_spend_from_the_rate_card():
    r, _ = reader("openai", openai_ok(CLAIMS))
    r(MESSAGE)
    record = r.run_record()
    # 600 uncached input at $0.10, 400 cached at $0.01, 200 output at $0.50 per million.
    expected = (Decimal(600) * Decimal("0.10") + Decimal(400) * Decimal("0.01") + Decimal(200) * Decimal("0.50")) / 10**6
    assert r.spent == expected
    assert record["usage"]["reasoning_tokens"] == 50 and record["usage"]["cached_input_tokens"] == 400
    assert record["metered_requests"] == 1 and record["unmetered_requests"] == 0
    assert record["rate_card_as_of"] == "2026-12-02"


def test_missing_usage_is_recorded_as_unknown_and_keeps_the_worst_case():
    r, _ = reader("anthropic", anthropic_ok(CLAIMS, usage={}))
    assert r(MESSAGE).state == "extracted"
    assert r.unmetered_requests == 1 and r.failures["usage_unaccounted"] == 1
    assert r.spent == r._worst_case((MESSAGE,))


@pytest.mark.parametrize(("provider", "make_reply", "broken"), [
    ("openai", openai_ok, {"output": 3}),
    ("openai", openai_ok, {"status": "incomplete", "incomplete_details": ["wrong shape"]}),
    ("anthropic", anthropic_ok, {"content": 3}),
    ("anthropic", anthropic_ok, {"stop_reason": ["wrong shape"]}),
])
def test_malformed_provider_envelopes_require_review(provider, make_reply, broken):
    response = make_reply(CLAIMS)
    payload = json.loads(response.body)
    r, session = reader(provider, FakeResponse(200, {**payload, **broken}))
    assert r(MESSAGE).state == "needs_review"
    assert len(session.calls) == 1 and r.failures["malformed_schema"] == 1


def test_malformed_openai_usage_is_unmetered_without_invalidating_grounded_claims():
    r, _ = reader("openai", openai_ok(CLAIMS, usage={
        "input_tokens": 1000, "output_tokens": 200, "input_tokens_details": [1],
    }))
    assert r(MESSAGE).state == "extracted"
    assert r.run_record()["unmetered_requests"] == 1


def test_anthropic_bills_uncached_reads_and_both_cache_write_ttls_separately():
    response = anthropic_ok(CLAIMS, usage={
        "input_tokens": 1000, "output_tokens": 20, "cache_read_input_tokens": 1800,
        "cache_creation_input_tokens": 248, "cache_creation": {
            "ephemeral_5m_input_tokens": 148, "ephemeral_1h_input_tokens": 100,
        },
    })
    body = json.loads(response.body) | {"model": "claude-haiku-5-5-20261129"}
    r, _ = reader("anthropic", FakeResponse(200, body))
    assert r(MESSAGE).state == "extracted"
    record = r.run_record()
    assert record["provider_reported_models"] == ["claude-haiku-5-5-20261129"]
    assert record["usage"]["input_tokens"] == 3048
    assert record["usage"]["uncached_input_tokens"] == 1000
    assert r.spent == Decimal("0.0001665")


def test_spend_stop_blocks_the_call_before_network():
    r, session = reader("openai", openai_ok(CLAIMS), max_usd="0.0001")
    assert r(MESSAGE).state == "unavailable"
    assert session.calls == [] and r.failures["budget_exhausted"] == 1 and r.reads == 0


def test_call_cap_and_shared_cache_across_tasks():
    eta = {"state": "classified", "intent": "arrival_time", "response": "provided",
           "request_quote": "When will it arrive?", "reply_quote": "Tomorrow at 10:00 UTC."}
    r, session = reader("openai", openai_ok(CLAIMS), openai_ok(eta), max_reads=2)
    assert r(MESSAGE).state == "extracted"
    assert r(MESSAGE).state == "extracted"  # cached: checkpoint re-evaluation reuses it
    assert r.interpret_eta("When will it arrive?", "Tomorrow at 10:00 UTC.") == EtaReading(
        intent="arrival_time", response="provided", request_quote="When will it arrive?",
        reply_quote="Tomorrow at 10:00 UTC.")
    assert r("Another reply.").state == "unavailable"  # cap of two attempted requests
    assert len(session.calls) == 2 and r.cache_hits == 1 and r.failures["budget_exhausted"] == 1


def test_keys_and_texts_never_appear_in_the_run_record():
    r, _ = reader("openai", openai_ok(CLAIMS))
    r(MESSAGE)
    dumped = json.dumps(r.run_record()) + repr(r)
    assert "sk-test-secret" not in dumped and MESSAGE not in dumped


# ---------------------------------------------------------------- eligible inputs only


def _copy(tmp_path, metadata_update=None, approval=False, prepared=False):
    bundle = tmp_path / "bundle"
    exports = bundle / "exports"
    shutil.copytree(S28, exports)
    if metadata_update is not None:
        meta = json.loads((exports / "export_metadata.json").read_text())
        meta.update(metadata_update)
        (exports / "export_metadata.json").write_text(json.dumps(meta))
    if approval:
        (exports / "intake_approval.json").write_text("{}")
    if prepared:
        (bundle / "preparation.json").write_text("{}")
    return exports


@pytest.mark.parametrize("change", [
    {"metadata_update": {"dataset_origin": "company"}},
    {"metadata_update": {"dataset_origin": "unconfirmed"}},
    {"approval": True},
    {"prepared": True},
    {"metadata_update": {"preparation_id": "import-abc"}},
])
def test_company_or_reviewed_inputs_are_rejected_before_network(tmp_path, change):
    exports = _copy(tmp_path, **change)
    assert hosted_input_refusal(exports) is not None
    with pytest.raises(ValueError):
        hosted_reader_for_exports(exports, "openai", allow_billable=True, environ=KEYS, session=NoNetwork())


def test_standalone_synthetic_benchmark_is_eligible(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("preflight created a network session")

    monkeypatch.setattr("requests.Session", forbidden)
    assert hosted_input_refusal(S28) is None
    plan = preflight(S28, "anthropic", environ={})
    assert plan["network_used"] is False and plan["model"] == "claude-haiku-5-5" and plan["max_reads"] == 25
    assert plan["reviewed_synthetic_fixture"] == "benchmark-S28"
    assert "secret" not in json.dumps(plan)


def test_changed_reply_keeps_metadata_but_cannot_use_hosted_reader(tmp_path):
    from evaluator.analysis import analyze_exports
    from evaluator.exports import load_exports
    from evaluator.verification import verify_exports
    from pilot.approval import approve_exports

    exports = _copy(tmp_path)
    response = exports / "responses.csv"
    response.write_bytes(response.read_bytes() + b"\r\n")
    assert hosted_input_refusal(exports)
    assert not load_exports(exports).reviewed_synthetic_fixture
    policy = json.loads((PROJECT / "evaluator" / "policy.json").read_text())
    approved = approve_exports(exports, tmp_path / "approved", reviewer="Test", note="Test dataset.")["exports_path"]
    r = hosted_reader("openai", allow_billable=True, environ=KEYS, session=NoNetwork())
    for evaluate in (analyze_exports, verify_exports):
        with pytest.raises(ValueError, match="reviewed synthetic benchmark"):
            evaluate(approved, policy, claim_reader=r)


def test_direct_reader_rejects_text_outside_its_reviewed_snapshot():
    unbound = hosted_reader("openai", allow_billable=True, environ=KEYS, session=NoNetwork())
    bound = hosted_reader_for_exports(S28, "openai", allow_billable=True, environ=KEYS, session=NoNetwork())
    for reader_object in (unbound, bound):
        assert reader_object("Text not present in the reviewed synthetic records.").state == "unavailable"
        assert reader_object.failures["unreviewed_input"] == 1 and reader_object.reads == 0


def test_end_to_end_verification_with_a_mocked_hosted_reader():
    from evaluator.analysis import analyze_exports

    def respond(body):
        text = body["input"][0]["content"]
        if "customer_question" in text:
            return openai_ok({"state": "classified", "intent": "unknown", "response": "unknown",
                              "request_quote": None, "reply_quote": None})
        return openai_ok({"status_claims": [], "action_claims": [], "state": "extracted"})

    session = FakeSession(respond)
    r = hosted_reader_for_exports(S28, "openai", allow_billable=True, environ=KEYS, session=session)
    policy = json.loads((PROJECT / "evaluator" / "policy.json").read_text())
    result = analyze_exports(S28, policy, claim_reader=r)
    extraction = result["run_provenance"]["claim_extraction"]
    assert extraction["provider"] == "openai" and extraction["run_record"]["attempted_requests"] == len(session.calls)
    assert 0 < len(session.calls) <= 25
    assert "sk-test-secret" not in json.dumps(result)


# ---------------------------------------------------------------- command line


def _cli(*args, env=None):
    import os

    environ = {key: value for key, value in os.environ.items() if key not in KEYS}
    environ.update(env or {})
    return subprocess.run([sys.executable, "-m", "evaluator", *args], cwd=PROJECT, env=environ,
                          capture_output=True, text=True, timeout=120)


def test_cli_preflight_needs_no_key_no_opt_in_and_uses_no_network():
    base = ("--exports", str(S28), "--claim-provider", "openai")
    dry = _cli(*base, "--claim-preflight")
    assert dry.returncode == 0, dry.stderr
    assert json.loads(dry.stdout)["credentials_present"] is False
    assert json.loads(dry.stdout)["billable_opt_in"] is False
    assert "billable" in _cli(*base).stderr
    assert "OPENAI_API_KEY" in _cli(*base, "--allow-billable-claim-reads").stderr
    done = _cli(*base, "--allow-billable-claim-reads", "--claim-preflight", "--max-claim-reads", "3",
                env={"OPENAI_API_KEY": "sk-test-secret-openai"})
    assert done.returncode == 0, done.stderr
    plan = json.loads(done.stdout)
    assert plan["max_reads"] == 3 and plan["network_used"] is False and "secret" not in done.stdout


def test_cli_rejects_conflicting_or_orphan_options():
    assert "Choose either" in _cli("--exports", str(S28), "--claim-provider", "openai",
                                   "--ollama-model", "qwen2.5:7b").stderr
    assert "require --claim-provider" in _cli("--exports", str(S28), "--claim-max-usd", "1").stderr
