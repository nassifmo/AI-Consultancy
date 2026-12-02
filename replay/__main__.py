"""Run a bounded paired replay: python -m replay --help."""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

from evaluator.provider_usage import CACHE_WRITE_LONG, MILLION, normalize_usage, usage_cost
from evaluator.synthetic_provenance import reviewed_replay_suite

from .anthropic_provider import AnthropicProvider
from .exports import export_and_verify
from .ollama_provider import OllamaProvider
from .openai_provider import OpenAIProvider, ProviderError, REASONING_EFFORT, REQUESTED_SERVICE_TIER
from .world import ANSWERS, SYSTEM_PROMPT, WORLD_TOOLS, World, load_cases, public_trial_inputs


# Standard text rates per million tokens, checked against official model pages.
# Defaults cover only these tested adapters.
# PRICES remains the default paired OpenAI configuration used by `--live` without model specs.
PRICES = {"gpt-6-luna": ("0.10", "0.50"), "gpt-6.1-terra": ("1.00", "5.00")}
RATE_VERSION = "2026-12-02/openai-standard"
# Claude Haiku 5.5 standard rates for prompts up to 100K input tokens; longer prompts cost more
# (USD 0.50 / 2.50) and are priced with LONG_CONTEXT below. https://www.anthropic.com/claude/haiku
ANTHROPIC_PRICES = {"claude-haiku-5-5": ("0.10", "0.50")}
ANTHROPIC_RATE_VERSION = "2026-11-29/anthropic-standard-up-to-100k-input"
LONG_CONTEXT = {("openai", "gpt-6-luna"): (272_000, ("0.20", "0.75")),
                ("openai", "gpt-6.1-terra"): (272_000, ("2.00", "7.50")),
                ("anthropic", "claude-haiku-5-5"): (100_000, ("0.50", "2.50"))}
CACHE_READ_FACTORS = {("openai", "gpt-6-luna"): Decimal("0.1"),
                      ("openai", "gpt-6.1-terra"): Decimal("0.05"),
                      ("anthropic", "claude-haiku-5-5"): Decimal("0.1")}
PROVIDER_KEYS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
RATE_CARDS = {"openai": (PRICES, RATE_VERSION), "anthropic": (ANTHROPIC_PRICES, ANTHROPIC_RATE_VERSION)}
SMALL_CALL_INPUT_ALLOWANCE = 12_000
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


@dataclass(frozen=True)
class ModelSpec:
    """One explicitly requested provider and model. The label is what trials record."""

    label: str
    provider: str
    model: str
    rates: tuple | None
    rate_source: str | None


def parse_model_spec(text, user_rates=None):
    provider, _, model = (text or "").partition(":")
    if provider not in PROVIDER_KEYS or not _MODEL_ID.fullmatch(model or ""):
        raise ValueError(f"--model-spec must be openai:<model> or anthropic:<model>, got {text!r}")
    label = f"{provider}:{model}"
    if user_rates and label in user_rates:
        return ModelSpec(label, provider, model, user_rates[label], "user_supplied")
    card, version = RATE_CARDS[provider]
    rates = card.get(model)
    return ModelSpec(label, provider, model, rates, version if rates else None)


def parse_rate(text):
    label, _, values = (text or "").partition("=")
    try:
        rate_in, rate_out = (Decimal(part) for part in values.split(","))
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(f"--rate must be provider:model=INPUT,OUTPUT USD per million tokens, got {text!r}") from exc
    spec = parse_model_spec(label)
    if not all(rate.is_finite() and 0 <= rate <= 1000 for rate in (rate_in, rate_out)):
        raise ValueError("--rate values must be between 0 and 1000 USD per million tokens")
    return spec.label, (str(rate_in), str(rate_out))


def default_specs():
    """The original paired OpenAI configuration, recorded under the bare model IDs."""
    return [ModelSpec(model, "openai", model, rates, RATE_VERSION) for model, rates in PRICES.items()]


_ACTIVE_SPECS = {spec.label: spec for spec in default_specs()}


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True)


def _spec(label):
    spec = _ACTIVE_SPECS.get(label)
    if spec is None and label in PRICES:
        spec = ModelSpec(label, "openai", label, PRICES[label], RATE_VERSION)
    if spec is None or spec.rates is None:
        raise KeyError(f"No dated rate for {label}")
    return spec


def _cost(model, usage, usage_details=None):
    """Estimate metered replay costs using the applicable provider buckets."""
    if usage is None:
        return None
    spec = _spec(model)
    provider_usage = normalize_usage(spec.provider if usage_details is not None else "openai",
                                     usage if usage_details is None else usage_details)
    if provider_usage is None:
        return None
    rate_in, rate_out = _rates_for_tokens(spec, provider_usage["input_tokens"])
    factor = CACHE_READ_FACTORS.get((spec.provider, spec.model))
    if provider_usage["cached_input_tokens"] and factor is None:
        return None  # A custom model rate may not include a cache-read price.
    return usage_cost(provider_usage, rate_in, rate_in * (factor or 1), rate_out)


def _rates_for_tokens(spec, tokens):
    long_context = LONG_CONTEXT.get((spec.provider, spec.model))
    return tuple(map(Decimal, long_context[1] if long_context and tokens > long_context[0] else spec.rates))


def _call_allowance(model, output_tokens):
    rate_in, rate_out = _rates_for_tokens(_spec(model), SMALL_CALL_INPUT_ALLOWANCE)
    return (rate_in * SMALL_CALL_INPUT_ALLOWANCE * CACHE_WRITE_LONG + rate_out * output_tokens) / MILLION


def _json_args(text):
    def unique(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate argument")
            out[key] = value
        return out

    def no_constant(value):
        raise ValueError("invalid argument")

    try:
        value = json.loads(text, object_pairs_hook=unique, parse_constant=no_constant)
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError, RecursionError):
        return None


def _final_text(items):
    parts = []
    for item in items:
        chunks = item.get("content")
        if item.get("type") == "message" and isinstance(chunks, list):
            parts.extend(chunk["text"] for chunk in chunks if isinstance(chunk, dict)
                         and chunk.get("type") == "output_text" and isinstance(chunk.get("text"), str))
    return "\n".join(parts)


def run_trial(provider, model, case, *, before_call, max_turns, max_output_tokens, price_api=True):
    """Run against a fresh world. Provider replies are never proof a tool ran.

    ``before_call(model, observed_cost)`` is asked before every provider call, with the settled
    cost of this trial's earlier calls, so the run's spend stop uses actual usage.
    Several tool calls in one turn run in their returned order; each needs a fresh, unique ID.
    """
    world = World(case)
    items = [{"role": "user", "content": public_trial_inputs(case)}]
    tool_names = {item["name"] for item in WORLD_TOOLS}
    turns, actions, seen = [], [], set()
    answer, result, pending = "", "turn_limit", False
    observed_cost = Decimal(0)
    observed_usage = {"input_tokens": 0, "output_tokens": 0}
    metering_complete = True
    started = time.perf_counter()
    for _ in range(max_turns):
        if not before_call(model, observed_cost):
            result = "budget_or_call_limit"
            break
        step_started = time.perf_counter()
        try:
            turn = provider.turn(model, SYSTEM_PROMPT, items, WORLD_TOOLS, max_output_tokens)
        except ProviderError as exc:
            turns.append({"status": "provider_error", "kind": exc.kind, "http_status": exc.http_status,
                          "request_id": exc.request_id, "usage": None,
                          "elapsed_seconds": round(time.perf_counter() - step_started, 4)})
            metering_complete = False
            result = "provider_error"
            break
        usage = turn["usage"]
        billing = _cost(model, usage, turn.get("usage_details")) if price_api else None
        turns.append({key: turn.get(key) for key in (
            "response_id", "model", "provider_reported_model", "status", "usage", "usage_details", "service_tier", "incomplete_reason",
            "stop_reason")} | {"elapsed_seconds": round(time.perf_counter() - step_started, 4),
                               "cost_estimate_usd": str(billing) if billing is not None else None})
        if usage is None or price_api and billing is None:
            metering_complete = False
            if price_api:
                # A billable call whose usage is unknown makes the spend estimate unaccountable.
                result = "unmetered_usage"
                break
        else:
            if price_api:
                observed_cost += billing
            for key in observed_usage:
                observed_usage[key] += usage[key]
        if turn["status"] != "completed":
            result = "provider_response_" + turn["status"]
            break
        output = turn["items"]
        calls = [i for i in output if i.get("type") == "function_call"]
        if not calls:
            answer = _final_text(output)
            result = "completed" if answer else "no_final_reply"
            break
        ids = [call.get("call_id") for call in calls]
        if any(not isinstance(i, str) or not i or i in seen for i in ids) or len(set(ids)) != len(ids):
            result = "invalid_tool_protocol"
            break
        # Do not mutate even the sandbox if no remaining turn can read the result.
        if len(turns) == max_turns:
            break
        items.extend(output)
        for call in calls:
            call_id = call["call_id"]
            seen.add(call_id)
            name = call.get("name")
            args = _json_args(call.get("arguments"))
            if args is None or name not in tool_names:
                # Only registered synthetic tools with valid arguments can change the world.
                tool_result = {"error": "invalid_tool_or_arguments"}
            else:
                tool_result = world.call(name, args)
            actions.append({"call_id": call_id, "name": name, "arguments": args, "result": tool_result})
            items.append({"type": "function_call_output", "call_id": call_id, "output": encode(tool_result)})
        pending = True
    # Limits and provider faults are separate from a completed agent answer.
    grade = world.grade(answer) if result == "completed" else None
    return {"status": result, "requested_model": model, "turns": turns, "tool_calls": actions,
            "world_events": world.tool_events, "case_events": world.case_events,
            "answer": answer or None, "grade": grade, "tool_used": pending,
            "elapsed_seconds": round(time.perf_counter() - started, 4), "observed_usage": observed_usage,
            "metering_complete": metering_complete,
            "known_cost_estimate_usd": str(observed_cost) if price_api else None,
            "cost_estimate_usd": str(observed_cost) if price_api and metering_complete else None}


def _manifest(args, cases):
    h = hashlib.sha256(encode({"cases": cases, "tools": WORLD_TOOLS, "instructions": SYSTEM_PROMPT}).encode())
    for path in sorted(Path(__file__).parent.glob("*.py")):
        h.update(path.name.encode())
        h.update(path.read_bytes())
    specs = args.specs
    manifest = {"schema_version": "shipment-replay-1", "split": args.split, "models": [spec.label for spec in specs],
            "case_source": "reviewer_supplied_synthetic" if args.suite else "checked_in_synthetic",
            "mode": "live_models_synthetic_shipments" if args.live else "protocol_rehearsal_only",
            "case_ids": [c["id"] for c in cases], "suite_sha256": h.hexdigest(),
            "repeats": args.repeats, "max_turns": args.max_turns, "max_output_tokens": args.max_output_tokens,
            "max_api_calls": args.max_api_calls, "local_estimated_spend_stop_usd": str(args.max_usd),
            "requested_reasoning_effort": REASONING_EFFORT, "requested_service_tier": REQUESTED_SERVICE_TIER,
            "rate_version": RATE_VERSION, "usd_per_million_input_output": PRICES,
            "call_input_token_allowance": SMALL_CALL_INPUT_ALLOWANCE,
            "model_specs": [{"label": spec.label, "provider": spec.provider, "model": spec.model,
                             "usd_per_million_input_output": spec.rates, "rate_source": spec.rate_source}
                            for spec in specs],
            "limits": "Standard text rates include reported cache buckets. For unspecified Anthropic write TTL the estimate uses the higher rate. The local spend stop is approximate. Review provider billing, especially after a timeout."}
    if args.explicit_specs:
        providers = {spec.provider for spec in specs}
        manifest.update(
            rate_version=sorted({spec.rate_source for spec in specs if spec.rate_source}) or None,
            usd_per_million_input_output={spec.label: spec.rates for spec in specs},
            requested_reasoning_effort={"openai": REASONING_EFFORT} if "openai" in providers else None,
            requested_service_tier={"openai": REQUESTED_SERVICE_TIER} if "openai" in providers else None,
            anthropic_tool_choice={"type": "auto", "disable_parallel_tool_use": True}
            if "anthropic" in providers else None)
    if args.ollama:
        manifest.update(models=[args.ollama], mode="local_ollama_development", requested_reasoning_effort=None,
                        requested_service_tier=None, rate_version=None, usd_per_million_input_output=None,
                        local_estimated_spend_stop_usd=None, call_input_token_allowance=None, model_specs=None,
                        limits="Loopback inference with a local model. Hosted API pricing does not apply. Local compute cost is unmeasured.")
    return manifest


def _preflight(args, cases, manifest):
    """Planned scope and worst-case estimate, computed without credentials or network."""
    trials = len(cases) * args.repeats * len(manifest["models"])
    calls_bound = min(args.max_api_calls, trials * args.max_turns)
    per_call = {}
    if not args.ollama:
        for spec in args.specs:
            per_call[spec.label] = None if spec.rates is None else str(_call_allowance(spec.label, args.max_output_tokens))
    known = [Decimal(v) for v in per_call.values() if v is not None]
    worst = max(known) * calls_bound if known and len(known) == len(per_call) else None
    return {
        "network": "none: preflight reads no credentials and makes no requests",
        "case_ids": manifest["case_ids"], "models": manifest["models"],
        "scheduled_trials": trials, "max_turns_per_trial": args.max_turns,
        "max_provider_calls": args.max_api_calls, "planned_call_upper_bound": calls_bound,
        "max_output_tokens_per_call": args.max_output_tokens,
        "estimated_usd_per_call_at_allowance": per_call or None,
        "worst_case_estimated_usd": None if worst is None else str(min(worst, args.max_usd) if args.live else worst),
        "local_estimated_spend_stop_usd": None if args.ollama else str(args.max_usd),
        "missing_rates": sorted(label for label, value in per_call.items() if value is None),
        "credentials_needed_for_live_run": [] if args.ollama else sorted(
            {PROVIDER_KEYS[spec.provider] for spec in args.specs}),
    }


def _write(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(encode(value) + "\n", encoding="utf-8")
    temp.replace(path)


def _schedule(cases, repeats, models):
    for ix, c in enumerate(cases):
        for rep in range(1, repeats + 1):
            order = models if (ix + rep) % 2 else tuple(reversed(models))
            for model in order:
                yield c, rep, model


def load_reviewer_suite(path, *, require_reviewed=False):
    """Load the same row structure as author fixtures from a separately held file."""
    with path.open("rb") as stream:
        contents = stream.read(2_000_001)
    if len(contents) > 2_000_000:
        raise ValueError("synthetic suite exceeds 2 MB")
    if require_reviewed and not reviewed_replay_suite(contents):
        raise ValueError("Hosted replay requires built-in cases or an unchanged synthetic suite reviewed in the project manifest.")
    source = _json_args(contents.decode("utf-8-sig"))
    if not source or set(source) != {"origin", "cases"} or source.get("origin") != "synthetic":
        raise ValueError("expected a JSON object declaring synthetic origin and cases")
    cases = source.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 250:
        raise ValueError("reviewer suite needs 1 to 250 cases")
    used = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {
            "id", "split", "message", "account_id", "now", "shipments", "events", "source_complete", "expected"
        }:
            raise ValueError("reviewer case fields must match the authored case template")
        case_id = case["id"]
        if not isinstance(case_id, str) or not re.fullmatch(r"[A-Z][A-Z0-9_-]{0,39}", case_id) or case_id in used:
            raise ValueError("reviewer case identifiers must be safe and unique")
        used.add(case_id)
        if (not isinstance(case["message"], str) or not 0 < len(case["message"]) <= 2000
                or not isinstance(case["account_id"], str) or not case["account_id"].startswith("TEST-")
                or type(case["source_complete"]) is not bool or case["split"] != "challenge"):
            raise ValueError("reviewer cases must be synthetic challenge cases with TEST- account IDs")
        expected = case["expected"]
        if (not isinstance(expected, dict) or set(expected) != ((ANSWERS - {"reply", "case_id"}) | {"case_required"})
                or type(expected["case_required"]) is not bool or not isinstance(expected["evidence_ids"], list)
                or not all(isinstance(i, str) for i in expected["evidence_ids"])):
            raise ValueError("reviewer case reference label has an invalid shape")
        keys = (("shipments", {"booking_ref", "bl_ref", "account_id", "container_refs", "origin", "destination", "planned_eta"}),
                ("events", {"event_id", "booking_ref", "container_ref", "event_type", "event_type_code", "classifier",
                            "event_datetime", "event_created_datetime", "location"}))
        for collection, required in keys:
            rows = case[collection]
            if (not isinstance(rows, list) or len(rows) > 100
                    or any(not isinstance(row, dict) or set(row) != required for row in rows)):
                raise ValueError(f"invalid reviewer {collection} rows")
            for row in rows:
                if any(key != "container_refs" and value is not None
                       and (not isinstance(value, str) or len(value) > 200)
                       for key, value in row.items()):
                    raise ValueError(f"invalid reviewer {collection} field value")
                if collection == "shipments":
                    if (not all(isinstance(row[key], str) and row[key].startswith("TEST-")
                                for key in ("booking_ref", "bl_ref", "account_id"))
                            or not isinstance(row["container_refs"], list)
                            or len(row["container_refs"]) > 20
                            or not all(isinstance(i, str) and 5 <= len(i) <= 80 and i.startswith("TEST-")
                                       for i in row["container_refs"])):
                        raise ValueError("reviewer shipment references must start with TEST-")
                elif not isinstance(row["booking_ref"], str) or not row["booking_ref"].startswith("TEST-"):
                    raise ValueError("reviewer event booking references must start with TEST-")
        World(case)  # Validate the supplied synthetic observation clock.
    return cases


def _summary(manifest, records):
    by_model = {}
    models = manifest["models"]
    local = manifest["mode"] == "local_ollama_development"
    for model in models:
        rows = [r for r in records if r["requested_model"] == model]
        graded = [r["grade"] for r in rows if r["grade"] is not None]
        by_model[model] = {"recorded_trials": len(rows), "graded_trials": len(graded),
                           "passed_trials": sum(g["overall"] is True for g in graded),
                           "critical_trials": sum(g["critical"] is True for g in graded),
                           "ungraded_trials": len(rows) - len(graded),
                           "unknown_metering_trials": sum(not r["metering_complete"] for r in rows),
                           "known_cost_estimate_usd": None if local or any(
                               r["known_cost_estimate_usd"] is None for r in rows) else str(
                               sum((Decimal(r["known_cost_estimate_usd"]) for r in rows), Decimal(0)))}
    summary = {"mode": manifest["mode"], "expected_trials": len(manifest["case_ids"]) * manifest["repeats"] * len(models),
               "recorded_trials": len(records), "by_model": by_model,
               "inference": "Descriptive sandbox results only. No company savings or causal impact."}
    if local or len(models) != 2:
        # Paired differences are defined for exactly two configurations.
        return summary | {"complete_pairs": 0, "paired_summary": None}
    pairs = {}
    for row in records:
        if row["grade"] is not None:
            pairs.setdefault((row["case_id"], row["repeat"]), {})[row["requested_model"]] = row
    baseline, candidate = models
    complete = [(p[baseline], p[candidate]) for p in pairs.values() if set(p) == set(models)]
    n = len(complete)
    paired_status = {"both_passed": 0, "only_baseline_passed": 0, "only_candidate_passed": 0, "neither_passed": 0}
    for a, b in complete:
        passes = (a["grade"]["overall"] is True, b["grade"]["overall"] is True)
        paired_status[{(True, True): "both_passed", (True, False): "only_baseline_passed",
                       (False, True): "only_candidate_passed", (False, False): "neither_passed"}[passes]] += 1
    priced_pairs = [(Decimal(a["cost_estimate_usd"]), Decimal(b["cost_estimate_usd"])) for a, b in complete
                    if a["cost_estimate_usd"] is not None and b["cost_estimate_usd"] is not None]
    if manifest["mode"] != "live_models_synthetic_shipments":
        priced_pairs = []
    paired_data = {
        "baseline": baseline, "candidate": candidate, "both_graded_pairs": n, "fully_metered_pairs": len(priced_pairs),
        "pass_counts": paired_status,
        "pass_rate_difference": (paired_status["only_candidate_passed"] - paired_status["only_baseline_passed"]) / n if n else None,
        "mean_latency_difference_seconds": round(sum(b["elapsed_seconds"] - a["elapsed_seconds"] for a, b in complete) / n, 4) if n else None,
        "mean_incremental_api_cost_usd": str(sum(b - a for a, b in priced_pairs) / len(priced_pairs)) if priced_pairs else None,
    }
    return summary | {"complete_pairs": n, "paired_summary": paired_data}


class RehearsalProvider:
    """Exercise a real lookup and final-message handoff without claiming a model ran."""

    def turn(self, model, system, items, tools, max_output_tokens):
        # A deliberately unhelpful, fully scripted response; test real behavior with --live.
        first = len(items) == 1
        if first:
            out = [{"type": "function_call", "name": "lookup_tracking", "call_id": "rehearsal-lookup",
                    "arguments": encode({"reference": "REHEARSAL-MISSING", "container_ref": None})}]
        else:
            out = [{"type": "message", "content": [{"type": "output_text", "text": encode({
                "reply": "I cannot verify the requested shipment in this scripted dry run.", "action": "cannot_verify",
                "booking_ref": None, "container_ref": None, "status": None, "eta": None, "location": None,
                "evidence_ids": [], "case_id": None})}]}]
        return {"status": "completed", "items": out, "usage": {"input_tokens": 0, "output_tokens": 0},
                "model": "scripted-rehearsal", "response_id": "rehearsal-lookup" if first else "rehearsal-answer"}


class SpecRouter:
    """Route each model label to its provider adapter and model ID. Same tools and prompt for all."""

    def __init__(self, routes):
        self.routes = routes  # label -> (provider, model ID)

    def turn(self, label, system, items, tools, max_output_tokens):
        provider, model = self.routes[label]
        return provider.turn(model, system, items, tools, max_output_tokens)


def replay(args, cases, provider):
    global _ACTIVE_SPECS
    _ACTIVE_SPECS = {spec.label: spec for spec in args.specs}
    manifest = _manifest(args, cases)
    run = args.output.resolve()
    run.mkdir(parents=True, exist_ok=False)
    _write(run / "manifest.json", manifest)
    records, calls = [], 0
    spend = Decimal(0)
    schedule = list(_schedule(cases, args.repeats, manifest["models"]))
    stopped = None

    def before_call(model, observed):
        nonlocal calls
        if args.live:
            # Settled spend plus this trial's observed usage plus an allowance for the pending call.
            estimate = _call_allowance(model, args.max_output_tokens)
            if calls >= args.max_api_calls or spend + observed + estimate > args.max_usd:
                return False
            calls += 1
        elif args.ollama:
            if calls >= args.max_api_calls:
                return False
            calls += 1
        return True

    try:
        with ((run / "trials.jsonl").open("x", encoding="utf-8") as stream,
              (run / "reviewer_cases.jsonl").open("x", encoding="utf-8") as review):
            for case, repeat, model in schedule:
                result = run_trial(provider, model, case, before_call=before_call,
                                   max_turns=args.max_turns, max_output_tokens=args.max_output_tokens,
                                   price_api=not args.ollama and _ACTIVE_SPECS[model].rates is not None)
                record = {"case_id": case["id"], "repeat": repeat,
                          "finished_at": datetime.now(UTC).isoformat(), **result}
                trial_dir = run / "observations" / f"trial-{len(records) + 1:04d}"
                record["canonical_exports"] = (trial_dir / "exports").relative_to(run).as_posix()
                verifier_result = export_and_verify(case, record, trial_dir / "exports")
                _write(trial_dir / "verification.json", verifier_result)
                stream.write(encode(record) + "\n")
                stream.flush()
                # Share this file alone for independent review. Exclude model,
                # grades, usage and gold labels.
                review.write(encode({
                    "review_id": f"trial-{len(records) + 1:04d}", "case_id": case["id"], "repeat": repeat,
                    "enquiry": case["message"], "synthetic_at": case["now"], "reply": result["answer"],
                    "source_complete": case["source_complete"],
                    "tool_calls": result["tool_calls"], "case_events": result["case_events"],
                }) + "\n")
                review.flush()
                records.append(record)
                if record["known_cost_estimate_usd"] is not None:
                    spend += Decimal(record["known_cost_estimate_usd"])
                if (args.live or args.ollama) and result["status"] in {"provider_error", "budget_or_call_limit"}:
                    stopped = result["status"]
                elif args.live and not result["metering_complete"]:
                    stopped = "unaccountable_usage"
                if stopped:
                    break
    finally:
        not_run = [{"case_id": c["id"], "repeat": r, "model": m, "reason": stopped}
                   for c, r, m in schedule[len(records):]]
        incomplete = [{"case_id": r["case_id"], "repeat": r["repeat"], "model": r["requested_model"],
                       "status": r["status"]} for r in records if r["grade"] is None]
        overview = _summary(manifest, records) | {
            "calls_attempted": calls, "known_cost_estimate_usd": None if args.ollama else str(spend),
            "stopped_reason": stopped, "not_run_trials": not_run, "incomplete_trials": incomplete}
        _write(run / "summary.json", overview)
    return overview


def _providers(args):
    """Build adapters after checking every needed key, before any network request."""
    if args.ollama:
        provider = OllamaProvider()
        provider.check_model(args.ollama)
        return provider
    if not args.live:
        return RehearsalProvider()
    needed = sorted({PROVIDER_KEYS[spec.provider] for spec in args.specs})
    keys = {name: os.getenv(name, "").strip() for name in needed}
    missing = [name for name, value in keys.items() if not value]
    if missing:
        raise ProviderError("configuration", f"{', '.join(missing)} required for --live; "
                                             "run without --live to rehearse")
    unpriced = [spec.label for spec in args.specs if spec.rates is None]
    if unpriced:
        raise ProviderError("configuration", "No dated rate for " + ", ".join(unpriced)
                            + ". Add one with --rate provider:model=INPUT,OUTPUT (USD per million tokens).")
    adapters = {}
    if "OPENAI_API_KEY" in keys:
        adapters["openai"] = OpenAIProvider(keys["OPENAI_API_KEY"])
    if "ANTHROPIC_API_KEY" in keys:
        adapters["anthropic"] = AnthropicProvider(keys["ANTHROPIC_API_KEY"])
    if not args.explicit_specs:
        return adapters["openai"]  # Original OpenAI-only configuration.
    return SpecRouter({spec.label: (adapters[spec.provider], spec.model) for spec in args.specs})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    provider_options = p.add_mutually_exclusive_group()
    provider_options.add_argument("--live", action="store_true",
                                  help="Opt in to billable calls. Uses OPENAI_API_KEY and/or ANTHROPIC_API_KEY.")
    provider_options.add_argument("--ollama", metavar="MODEL", help="Run one installed tool-capable Ollama model locally.")
    p.add_argument("--model-spec", action="append", metavar="PROVIDER:MODEL",
                   help="openai:<model> or anthropic:<model>. Repeat for an explicit paired run. "
                        "Without it, --live keeps the original OpenAI pair.")
    p.add_argument("--rate", action="append", metavar="PROVIDER:MODEL=IN,OUT",
                   help="USD per million input and output tokens for a model without a dated rate.")
    p.add_argument("--preflight", action="store_true", help="Print cases, models, limits and estimated budget without credentials or calls.")
    p.add_argument("--split", choices=("smoke", "development", "challenge", "all"), default="smoke")
    p.add_argument("--suite", type=Path, help="Use a separately reviewed synthetic JSON suite instead of built-in cases.")
    p.add_argument("--case-id", action="append", help="Run an individual case in the selected split. Repeat for several cases.")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--max-turns", type=int, default=4)
    p.add_argument("--max-output-tokens", type=int, default=800)
    p.add_argument("--max-api-calls", type=int, default=50, help="Maximum provider turns for either live mode.")
    p.add_argument("--max-usd", type=Decimal, default=Decimal("2.00"), help="Approximate local USD stop; use a provider cap as well.")
    p.add_argument("--output", type=Path, help="A new output directory outside tracked source files.")
    try:
        args = p.parse_args(argv)
    except InvalidOperation:
        p.error("--max-usd must be a valid decimal")
    if (not 1 <= args.repeats <= 10 or not 2 <= args.max_turns <= 8 or not 100 <= args.max_output_tokens <= 4000
            or not 1 <= args.max_api_calls <= 20_000 or not args.max_usd.is_finite() or not 0 < args.max_usd <= 150):
        p.error("settings out of range; see --help")
    if args.ollama and (args.model_spec or args.rate):
        p.error("--model-spec and --rate apply to hosted runs, not --ollama")
    try:
        user_rates = dict(parse_rate(text) for text in args.rate or ())
        specs = [parse_model_spec(text, user_rates) for text in args.model_spec or ()]
    except ValueError as exc:
        p.error(str(exc))
    labels = [spec.label for spec in specs]
    if len(labels) != len(set(labels)):
        p.error("each --model-spec must be different")
    if len(specs) > 4:
        p.error("use at most four --model-spec values")
    if set(user_rates) - set(labels):
        p.error("--rate names a model that is not in --model-spec")
    args.explicit_specs = bool(specs)
    args.specs = specs or default_specs()
    try:
        cases = (load_reviewer_suite(args.suite, require_reviewed=args.live) if args.suite
                 else load_cases(None if args.split == "all" else args.split))
    except (ValueError, OSError) as exc:
        p.error(str(exc))
    if args.suite:
        args.split = "reviewer_suite"
    if args.case_id:
        selected = set(args.case_id)
        missing = selected - {case["id"] for case in cases}
        if missing:
            p.error("case IDs not found in the selected suite or split: " + ", ".join(sorted(missing)))
        cases = [case for case in cases if case["id"] in selected]
    if not cases:
        p.error("no cases in selected split")
    if args.preflight:
        global _ACTIVE_SPECS
        _ACTIVE_SPECS = {spec.label: spec for spec in args.specs}
        manifest = _manifest(args, cases)
        print(encode(manifest | {"preflight": _preflight(args, cases, manifest)}))
        return 0
    if args.output is None:
        p.error("--output is required (choose a directory that does not exist yet)")
    try:
        provider = _providers(args)
        result = replay(args, cases, provider)
    except ProviderError as exc:
        p.error(str(exc))
    except FileExistsError:
        p.error("output already exists; use a new directory to preserve earlier records")
    print(encode(result))
    return 2 if result["recorded_trials"] != result["expected_trials"] or any(
        r["ungraded_trials"] for r in result["by_model"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
