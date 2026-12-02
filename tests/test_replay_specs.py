"""Paired provider specs, preflight, budgets and multi-call turns, with mocked transports only."""

import json
from decimal import Decimal

import pytest

from replay import __main__ as runner
from replay.__main__ import main, parse_model_spec, run_trial
from replay.anthropic_provider import AnthropicProvider
from replay.openai_provider import OpenAIProvider
from replay.world import load_cases


def completed(items, usage=(100, 10)):
    return {"status": "completed", "items": items, "model": "mock",
            "usage": None if usage is None else {"input_tokens": usage[0], "output_tokens": usage[1]}}


def call(call_id, reference="TEST-BKG-A", name="lookup_tracking", arguments=None):
    return {"type": "function_call", "call_id": call_id, "name": name,
            "arguments": arguments if arguments is not None else json.dumps(
                {"reference": reference, "container_ref": None})}


FINAL = {"type": "message", "content": [{"type": "output_text", "text": "{}"}]}


class Scripted:
    """Replays prepared turns and records what it was sent."""

    def __init__(self, turns):
        self.turns, self.seen = list(turns), []

    def turn(self, model, system, items, tools, max_output_tokens):
        self.seen.append((model, json.loads(json.dumps(items))))
        return self.turns.pop(0)


def trial(provider, **kwargs):
    defaults = {"before_call": lambda *_: True, "max_turns": 4, "max_output_tokens": 500}
    return run_trial(provider, "gpt-6-luna", load_cases("smoke")[0], **(defaults | kwargs))


def test_multiple_tool_calls_run_in_order_and_all_results_return():
    provider = Scripted([completed([call("a"), call("b", "TEST-BL-A")]), completed([FINAL])])
    record = trial(provider)
    assert record["status"] == "completed"
    assert [c["call_id"] for c in record["tool_calls"]] == ["a", "b"]
    returned = [i for i in provider.seen[1][1] if i.get("type") == "function_call_output"]
    assert [i["call_id"] for i in returned] == ["a", "b"]


@pytest.mark.parametrize("ids", [["dup", "dup"], ["", "x"], [None, "x"]])
def test_duplicate_or_missing_call_ids_stop_without_running_tools(ids):
    provider = Scripted([completed([call(i) for i in ids])])
    record = trial(provider)
    assert record["status"] == "invalid_tool_protocol" and record["tool_calls"] == []
    assert record["world_events"] == []


def test_reused_call_id_from_an_earlier_turn_is_rejected():
    provider = Scripted([completed([call("same")]), completed([call("same")])])
    record = trial(provider)
    assert record["status"] == "invalid_tool_protocol"
    assert [c["call_id"] for c in record["tool_calls"]] == ["same"]


@pytest.mark.parametrize("bad", [call("x", name="delete_world"), call("x", arguments="{not json"),
                                 call("x", arguments='{"reference":"A","reference":"B"}'),
                                 call("x", arguments="[1, 2]")])
def test_unregistered_tools_and_invalid_arguments_cannot_change_the_world(bad):
    provider = Scripted([completed([bad]), completed([FINAL])])
    record = trial(provider)
    assert record["tool_calls"][0]["result"] == {"error": "invalid_tool_or_arguments"}
    assert record["world_events"] == [] and record["case_events"] == []


def test_billable_turn_without_usage_stops_the_trial():
    provider = Scripted([completed([call("a")], usage=None), completed([FINAL])])
    record = trial(provider)
    assert record["status"] == "unmetered_usage" and record["metering_complete"] is False
    assert record["cost_estimate_usd"] is None and len(provider.seen) == 1


def test_budget_hook_receives_settled_trial_cost():
    seen = []
    provider = Scripted([completed([call("a")], usage=(1000, 100)), completed([FINAL])])
    trial(provider, before_call=lambda model, observed: seen.append((model, observed)) or True)
    assert seen[0] == ("gpt-6-luna", Decimal(0))
    assert seen[1][1] == Decimal("0.00015")  # 1000 * 0.10/M + 100 * 0.50/M


def test_model_spec_parsing_and_rates():
    spec = parse_model_spec("anthropic:claude-haiku-5-5")
    assert (spec.label, spec.provider, spec.model, spec.rates) == (
        "anthropic:claude-haiku-5-5", "anthropic", "claude-haiku-5-5", ("0.10", "0.50"))
    assert parse_model_spec("openai:new-model").rates is None
    for bad in ("gemini:x", "openai:", "anthropic:bad model", "claude-haiku-5-5"):
        with pytest.raises(ValueError):
            parse_model_spec(bad)


def test_long_prompt_uses_long_context_rate():
    runner._ACTIVE_SPECS = {"anthropic:claude-haiku-5-5": parse_model_spec("anthropic:claude-haiku-5-5")}
    try:
        cost = runner._cost("anthropic:claude-haiku-5-5", {"input_tokens": 200_000, "output_tokens": 1000})
        assert cost == Decimal("0.1025")  # 200k * 0.50/M + 1k * 2.50/M
    finally:
        runner._ACTIVE_SPECS = {s.label: s for s in runner.default_specs()}


def test_replay_prices_provider_specific_cache_buckets(monkeypatch):
    spec = parse_model_spec("anthropic:claude-haiku-5-5")
    terra = parse_model_spec("openai:gpt-6.1-terra")
    monkeypatch.setattr(runner, "_ACTIVE_SPECS", {spec.label: spec, terra.label: terra})
    usage = {"input_tokens": 3048, "output_tokens": 20}
    raw = {"input_tokens": 1000, "output_tokens": 20, "cache_read_input_tokens": 1800,
           "cache_creation_input_tokens": 248, "cache_creation": {
               "ephemeral_5m_input_tokens": 148, "ephemeral_1h_input_tokens": 100,
           }}
    assert runner._cost(spec.label, usage, raw) == Decimal("0.0001665")
    openai_usage = {"input_tokens": 1000, "output_tokens": 20}
    openai_raw = {**openai_usage, "input_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 100}}
    assert runner._cost(terra.label, openai_usage, openai_raw) == Decimal("0.000745")


def test_hosted_replay_refuses_an_unreviewed_suite_without_contacting_a_provider(tmp_path, monkeypatch, capsys):
    suite = tmp_path / "suite.json"
    suite.write_text(json.dumps({"origin": "synthetic", "cases": load_cases("smoke")}), encoding="utf-8")

    def forbidden(*args, **kwargs):
        raise AssertionError("unreviewed suite reached the provider")

    monkeypatch.setattr(runner, "_providers", forbidden)
    for flags in (["--preflight"], ["--output", str(tmp_path / "run")]):
        with pytest.raises(SystemExit) as error:
            main(["--live", "--suite", str(suite), *flags])
        assert error.value.code == 2
        assert "project manifest" in capsys.readouterr().err


def test_preflight_uses_no_credentials_or_network(monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("preflight opened a network client")

    monkeypatch.setattr("requests.post", forbidden)
    monkeypatch.setattr(runner, "OpenAIProvider", forbidden)
    monkeypatch.setattr(runner, "AnthropicProvider", forbidden)
    assert main(["--preflight", "--model-spec", "openai:gpt-6-luna", "--model-spec", "anthropic:claude-haiku-5-5",
                 "--case-id", "R01", "--case-id", "R02"]) == 0
    out = json.loads(capsys.readouterr().out)
    pre = out["preflight"]
    assert pre["models"] == ["openai:gpt-6-luna", "anthropic:claude-haiku-5-5"]
    assert pre["case_ids"] == ["R01", "R02"] and pre["scheduled_trials"] == 4
    assert pre["max_turns_per_trial"] == 4 and pre["max_output_tokens_per_call"] == 800
    assert pre["max_provider_calls"] == 50 and pre["planned_call_upper_bound"] == 16
    assert pre["local_estimated_spend_stop_usd"] == "2.00"
    assert pre["credentials_needed_for_live_run"] == ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]
    assert pre["missing_rates"] == []
    assert "dummy" not in json.dumps(out)


def test_preflight_reports_missing_rate_and_live_refuses_it_before_network(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-anthropic-key")
    monkeypatch.setattr("requests.post", lambda *a, **k: pytest.fail("network used"))
    assert main(["--preflight", "--model-spec", "anthropic:claude-unknown-9"]) == 0
    assert json.loads(capsys.readouterr().out)["preflight"]["missing_rates"] == ["anthropic:claude-unknown-9"]
    with pytest.raises(SystemExit):
        main(["--live", "--model-spec", "anthropic:claude-unknown-9", "--output", str(tmp_path / "x")])
    assert "No dated rate" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


def test_live_checks_every_needed_key_before_network(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-openai-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("requests.post", lambda *a, **k: pytest.fail("network used"))
    with pytest.raises(SystemExit):
        main(["--live", "--model-spec", "openai:gpt-6-luna", "--model-spec", "anthropic:claude-haiku-5-5",
              "--output", str(tmp_path / "x")])
    assert "ANTHROPIC_API_KEY required" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


def test_live_without_specs_keeps_original_openai_pair(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-openai-key")
    sent = []

    def turn(self, model, system, items, tools, max_output_tokens):
        sent.append(model)
        return completed([FINAL], usage=(10, 2))

    monkeypatch.setattr(OpenAIProvider, "turn", turn)
    monkeypatch.setattr(AnthropicProvider, "__init__", lambda *a: pytest.fail("anthropic used"))
    assert main(["--live", "--case-id", "R01", "--output", str(tmp_path / "run")]) in (0, 2)
    manifest = json.loads((tmp_path / "run" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["models"] == ["gpt-6-luna", "gpt-6.1-terra"] and sorted(sent) == manifest["models"]


def _paired_run(tmp_path, monkeypatch, extra=(), openai_turns=None, anthropic_turns=None):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-openai-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-anthropic-key")
    sent = {"openai": [], "anthropic": []}

    def make(name, turns):
        def turn(self, model, system, items, tools, max_output_tokens):
            sent[name].append({"model": model, "system": system, "tools": tools, "first": items[0]})
            script = turns(len(sent[name])) if turns else completed([FINAL], usage=(100, 10))
            return script
        return turn

    monkeypatch.setattr(OpenAIProvider, "turn", make("openai", openai_turns))
    monkeypatch.setattr(AnthropicProvider, "turn", make("anthropic", anthropic_turns))
    out = tmp_path / "paired"
    code = main(["--live", "--model-spec", "openai:gpt-6-luna", "--model-spec", "anthropic:claude-haiku-5-5",
                 "--case-id", "R01", "--case-id", "R02", "--output", str(out), *extra])
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    records = [json.loads(line) for line in (out / "trials.jsonl").read_text(encoding="utf-8").splitlines()]
    return code, out, summary, records, sent


def test_paired_specs_share_inputs_tools_and_exports(tmp_path, monkeypatch):
    code, out, summary, records, sent = _paired_run(tmp_path, monkeypatch)
    assert summary["expected_trials"] == summary["recorded_trials"] == 4
    assert set(summary["by_model"]) == {"openai:gpt-6-luna", "anthropic:claude-haiku-5-5"}
    assert summary["complete_pairs"] == 2 and summary["paired_summary"]["baseline"] == "openai:gpt-6-luna"
    # Same prompt, tools and first input for both providers; raw model IDs reach the adapters.
    assert {s["model"] for s in sent["openai"]} == {"gpt-6-luna"}
    assert {s["model"] for s in sent["anthropic"]} == {"claude-haiku-5-5"}
    assert sent["openai"][0]["system"] == sent["anthropic"][0]["system"]
    assert sent["openai"][0]["tools"] == sent["anthropic"][0]["tools"]
    assert {json.dumps(s["first"]) for s in sent["openai"]} == {json.dumps(s["first"]) for s in sent["anthropic"]}
    for record in records:
        exports = out / record["canonical_exports"]
        assert {p.name for p in exports.iterdir()} >= {"enquiries.csv", "responses.csv", "export_metadata.json"}
        verification = json.loads((exports.parent / "verification.json").read_text(encoding="utf-8"))
        assert len(verification["enquiries"]) == 1
    assert summary["stopped_reason"] is None and summary["not_run_trials"] == []


def test_call_cap_exhaustion_records_unrun_trials(tmp_path, monkeypatch):
    code, out, summary, records, sent = _paired_run(tmp_path, monkeypatch, extra=("--max-api-calls", "1"))
    assert code == 2
    assert summary["calls_attempted"] == 1 and summary["stopped_reason"] == "budget_or_call_limit"
    assert len(records) == 2 and records[-1]["status"] == "budget_or_call_limit"
    assert len(summary["not_run_trials"]) == 2
    assert all(t["reason"] == "budget_or_call_limit" for t in summary["not_run_trials"])
    assert {t["status"] for t in summary["incomplete_trials"]} == {"budget_or_call_limit"}


def test_spend_stop_uses_observed_usage(tmp_path, monkeypatch):
    # The first trial spends USD 0.10, so a 0.10 stop prevents any further call.
    code, out, summary, records, sent = _paired_run(
        tmp_path, monkeypatch, extra=("--max-usd", "0.10"),
        openai_turns=lambda n: completed([FINAL], usage=(1_000_000, 0)),
        anthropic_turns=lambda n: completed([FINAL], usage=(1_000_000, 0)))
    assert Decimal(summary["known_cost_estimate_usd"]) == Decimal("0.20")  # Luna long-prompt input rate.
    assert summary["stopped_reason"] == "budget_or_call_limit" and summary["calls_attempted"] == 1


def test_unaccountable_usage_stops_the_billable_batch(tmp_path, monkeypatch):
    code, out, summary, records, sent = _paired_run(
        tmp_path, monkeypatch, openai_turns=lambda n: completed([FINAL], usage=None),
        anthropic_turns=lambda n: completed([FINAL], usage=None))
    assert summary["recorded_trials"] == 1 and records[0]["status"] == "unmetered_usage"
    assert summary["stopped_reason"] == "unaccountable_usage" and len(summary["not_run_trials"]) == 3


def test_rehearsal_with_specs_needs_no_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    out = tmp_path / "rehearse"
    assert main(["--model-spec", "openai:gpt-6-luna", "--model-spec", "anthropic:claude-haiku-5-5",
                 "--case-id", "R01", "--output", str(out)]) == 0
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["mode"] == "protocol_rehearsal_only" and summary["calls_attempted"] == 0


def test_specs_are_rejected_for_ollama_and_duplicates(capsys):
    for argv in (["--ollama", "m:1", "--model-spec", "openai:gpt-6-luna"],
                 ["--model-spec", "openai:gpt-6-luna", "--model-spec", "openai:gpt-6-luna", "--preflight"],
                 ["--rate", "openai:other=1,2", "--model-spec", "openai:gpt-6-luna", "--preflight"]):
        with pytest.raises(SystemExit):
            main(argv)
