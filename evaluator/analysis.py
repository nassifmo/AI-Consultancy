"""Run the enquiry verifier, cohort comparison and economics on one export."""

from copy import deepcopy
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
from math import isfinite
from pathlib import Path
import platform

from .cohorts import ARMS, assemble_episodes, assemble_operational_roots
from .attribution import DEFAULT_SAFETY_CONFIDENCE, build_comparison_records
from .company_qa import compare_company_qa
from .comparisons import MAIN_MEASURES, apply_validated_status, compare, design_diagnostics
from .coverage import GAP_LIMIT, UNKNOWN_LIMIT
from .data_level import data_statement
from .economics import build_cost_ledger, overlapping_work_ids
from .exports import load_exports, reference
from .input_quality import assess_input_quality
from .metrics import summarize, summarize_operations
from .readiness import assess_readiness
from .verification import Verifier


DEFAULT_CONFIG = {
    "schema_version": "1.0",
    "comparison_followup_days": 7,
    # Optional first-reply target in minutes. Unset by default: no SLA is assumed.
    "first_reply_sla_minutes": None,
    "bootstrap_resamples": 2000,
    "bootstrap_seed": 20261117,
    "confidence_level": 0.95,
    # The one measure whose interval keeps this level. The others get a wider one. The criteria document names it.
    "main_measure": "verified_resolution_rate",
    # Separate from the exploratory confidence above: a proposed one-sided safety template that a
    # reviewer must confirm. Changing chart confidence never changes the safety result.
    "safety_confidence": DEFAULT_SAFETY_CONFIDENCE,
    "minimum_customers_per_arm_for_interval": 50,
    "coverage_gap_limit": GAP_LIMIT,
    "unknown_outcome_limit": UNKNOWN_LIMIT,
    "shared_fixed_cost_allocation": "ai_root_request_count",
    "comparison_pairs": [
        ["human_baseline", "agent_v1"], ["human_baseline", "agent_v2"], ["agent_v1", "agent_v2"],
    ],
}


def validate_config(analysis_config=None):
    if analysis_config is not None and not isinstance(analysis_config, dict):
        raise ValueError("The analysis configuration must be a JSON object.")
    config = deepcopy(DEFAULT_CONFIG)
    if analysis_config:
        extra = analysis_config.keys() - config.keys()
        if extra:
            raise ValueError(f"Unknown analysis settings: {', '.join(sorted(extra))}.")
        config.update(deepcopy(analysis_config))
    for key, minimum, maximum in (
        ("comparison_followup_days", 1, 365),
        ("bootstrap_resamples", 100, 10000),
        ("bootstrap_seed", 0, 2**32 - 1),
        ("minimum_customers_per_arm_for_interval", 2, 10000),
    ):
        value = config[key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{key} must be an integer from {minimum} to {maximum}.")
    sla = config["first_reply_sla_minutes"]
    if sla is not None and (type(sla) not in (int, float) or not isfinite(sla) or not 0 < sla <= 10080):
        raise ValueError("first_reply_sla_minutes must be empty or a number of minutes from 0 to 10,080.")
    for key in ("coverage_gap_limit", "unknown_outcome_limit"):
        if type(config[key]) not in (float, int) or not isfinite(config[key]) or not 0 <= config[key] <= 1:
            raise ValueError(f"{key} must be a share between zero and one.")
    value = config["confidence_level"]
    if type(value) not in (float, int) or not isfinite(value) or not 0 < value < 1:
        raise ValueError("confidence_level must be between zero and one.")
    if config["main_measure"] not in MAIN_MEASURES:
        raise ValueError(f"main_measure must be one of: {', '.join(MAIN_MEASURES)}.")
    safety = config["safety_confidence"]
    if type(safety) not in (float, int) or not isfinite(safety) or not 0.5 <= safety < 1:
        raise ValueError("safety_confidence must be at least 0.5 and below one.")
    if config["schema_version"] != "1.0" or config["shared_fixed_cost_allocation"] != "ai_root_request_count":
        raise ValueError("Unsupported analysis version or shared fixed cost allocation.")
    pairs = config["comparison_pairs"]
    if not isinstance(pairs, list) or not pairs or any(
        not isinstance(pair, list) or len(pair) != 2 or any(arm not in ARMS for arm in pair) or pair[0] == pair[1]
        for pair in pairs
    ) or len({tuple(pair) for pair in pairs}) != len(pairs):
        raise ValueError("Provide unique comparator and treatment pairs with different supported arms.")
    return config


def _with_main_measure(config, policy, given):
    """The main measure is the outcome that the company named in its criteria document, before any result."""
    outcome = (policy.get("company_criteria") or {}).get("outcome")
    if outcome is None:
        return config
    named = {"verified_resolution": "verified_resolution_rate"}.get(outcome, outcome)
    if (given or {}).get("main_measure", named) != named:
        raise ValueError(f"The criteria document names {outcome} as the result that matters most, but main_measure is {given['main_measure']}.")
    return {**config, "main_measure": named}


def _timeline(verifier, enquiry):
    enquiry_id = enquiry["enquiry_id"]
    data = verifier.data
    events = []

    def append(table, row, key, event, actor, detail):
        at = data.time(table, row.get(key))
        if at and data.cutoff and at <= data.cutoff:
            events.append({"at": at.isoformat(), "event": event, "actor_id": actor or None,
                           "detail": detail, "ref": reference(table, row)})

    append("enquiries", enquiry, "received_at", "Enquiry received", None, enquiry.get("customer_message"))
    for row in verifier.runs[enquiry_id]:
        append("agent_runs", row, "ended_at", "AI run", row.get("agent_version"),
               {"steps": [{"tool": step.get("tool_name"), "success": step.get("success")} for step in row["steps"]],
                "handoff_reported": row.get("handoff_flag")})
    for row in verifier.responses[enquiry_id]:
        append("responses", row, "sent_at", f"Sent {row['purpose']}", row.get("actor_id"), row.get("message_text"))
    for row in verifier.cases[enquiry_id]:
        append("cases", row, "opened_at", "Case opened", row.get("owner_id"), row.get("reason"))
        append("cases", row, "closed_at", "Case closure recorded", row.get("owner_id"), row.get("closure_code"))
        for entry in verifier.history[row["case_id"]]:
            append("case_history", entry, "changed_at", "Case update", entry.get("changed_by"),
                   {"field": entry["field"], "new_value": entry.get("new_value")})
    for row in verifier.work[enquiry_id]:
        append("agent_work", row, "closed_at", "Human work recorded", row.get("agent_id"),
               {"activity": row.get("activity"), "reported_active_seconds": row.get("active_seconds"),
                "measurement_method": row.get("measurement_method")})
    return sorted(events, key=lambda event: (event["at"], event["event"], event["ref"]))


def _claim_provenance(reader, latest, checkpoints):
    assessments = {
        scope: {
            key: {
                phase: {field: reply[field] for field in ("reply_claims", "eta_interpretation") if field in reply}
                for phase, reply in result.get("verification", {}).items()
                if phase in {"initial_reply", "last_reply"} and reply
            }
            for key, result in results.items()
        }
        for scope, results in (("latest", latest), ("checkpoint", checkpoints))
    }
    return {
        "provider": getattr(reader, "provider", None),
        "model": getattr(reader, "model", None),
        "max_reads": getattr(reader, "max_reads", None),
        "reads": getattr(reader, "reads", None),
        "run_record": reader.run_record() if callable(getattr(reader, "run_record", None)) else None,
        "findings_sha256": hashlib.sha256(json.dumps(assessments, sort_keys=True, allow_nan=False).encode()).hexdigest(),
    }


def _provenance(data, policy, config, claim_extraction=None, intake_audit=None, findings=None):
    package = Path(__file__).parent
    sources = hashlib.sha256()
    setups = package.parent / "fields"
    for path in [*sorted(package.glob("*.py")), *sorted(setups.rglob("*.py"))]:
        name = path.name if path.parent == package else path.relative_to(package.parent).as_posix()
        sources.update(name.encode("utf-8"))
        sources.update(path.read_bytes())
    dependencies = {}
    names = ("numpy", "scipy", "streamlit", "pydantic", "pyyaml", "tzdata")
    if claim_extraction is not None:
        names += ("requests",)
    for name in names:
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = None
    files = dict(sorted(data.files.items()))
    policy_hash = hashlib.sha256(json.dumps(policy, sort_keys=True, allow_nan=False).encode()).hexdigest()
    snapshot = {
        "input_files": files, "policy_sha256": policy_hash, "policy_version": policy["version"],
        "export_rule_version": data.metadata.get("rule_version"),
        "preparation_id": data.metadata.get("preparation_id"),
        "source_profile_id": data.metadata.get("source_profile_id"),
        "source_profile_version": data.metadata.get("source_profile_version"),
        "evaluator_sha256": sources.hexdigest(), "python_version": platform.python_version(),
        "dependencies": dependencies, "analysis_config": config,
    }
    if data.intake_approval:
        snapshot["intake_approval"] = data.intake_approval
        snapshot["intake_lineage"] = data.intake_lineage
        snapshot["intake_audit"] = intake_audit
    if claim_extraction is not None:
        snapshot["claim_extraction"] = claim_extraction
    if findings is not None:
        snapshot["findings"] = {"sheet_sha256": findings.sha256, "used": len(findings.used)}
    # Include the findings used for AI-assisted runs in the run identity.
    snapshot["run_id"] = hashlib.sha256(json.dumps(snapshot, sort_keys=True, allow_nan=False).encode()).hexdigest()[:24]
    return snapshot


def _intake_provenance(data, intake_audit):
    if data.intake_approval is None:
        if intake_audit is not None:
            raise ValueError("The intake audit does not match the exports being evaluated.")
        return None
    from pilot.approval import PREPARED_SOURCE, approval_audit_summary

    summary = approval_audit_summary(data.intake_approval)
    if intake_audit is None:
        return summary
    matching = ("approval_id", "lineage", "exports")
    valid_statuses = ({"verified", "unavailable"} if summary["lineage"] == PREPARED_SOURCE
                      else {summary["source_audit"]})
    if (not isinstance(intake_audit, dict) or any(intake_audit.get(key) != summary[key] for key in matching)
            or intake_audit.get("source_audit") not in valid_statuses):
        raise ValueError("The intake audit does not match a usable approval for these exports.")
    problems = intake_audit.get("problems")
    if not isinstance(problems, list) or not all(isinstance(problem, str) for problem in problems):
        raise ValueError("The intake audit problems have an unsupported format.")
    return summary | {"source_audit": intake_audit["source_audit"], "problems": problems.copy()}


def analyze_exports(exports_path, policy, analysis_config=None, *, claim_reader=None, intake_audit=None):
    """Return an exports-only analysis, with optional evidence from the launcher’s separate intake audit."""
    data = load_exports(exports_path, analysis=True, require_approval=True)
    return analyze_loaded(data, policy, analysis_config, claim_reader=claim_reader, intake_audit=intake_audit)


def analyze_loaded(data, policy, analysis_config=None, *, claim_reader=None, intake_audit=None, findings=None):
    """The same for an approved export that is already loaded, with the answers of a person to open checks."""
    config = _with_main_measure(validate_config(analysis_config), policy, analysis_config)
    if not data.tables["enquiries"] and data.tables.get("messages"):
        raise ValueError("This export holds conversations without enquiries. Run python -m evaluator --exports <exports> "
                         "--conversations --ollama-model <model> --output-dir <folder>.")
    intake_audit = _intake_provenance(data, intake_audit)
    overlaps = overlapping_work_ids(data)
    verifier = Verifier(data, policy, excluded_work_ids=overlaps, claim_reader=claim_reader, findings=findings)
    enquiries = sorted(verifier.enquiries, key=lambda row: row["enquiry_id"])
    latest = {row["enquiry_id"]: verifier.evaluate(row) for row in enquiries}
    episodes, checkpoints, exclusions, unlinked = assemble_episodes(
        verifier, latest, config["comparison_followup_days"], overlaps,
    )
    episodes.sort(key=lambda entry: entry["root_enquiry_id"])
    ledger = build_cost_ledger(data, episodes)
    for row in episodes:
        cost = ledger["per_episode"].get(row["root_enquiry_id"], {})
        row.update(total_cost=cost.get("total_cost"), known_cost=cost.get("known_cost"),
                   cost_estimated=cost.get("estimated"))
    currency = ledger.get("currency") or "currency/request"
    window = {"basis": "comparison_checkpoint", "comparison_followup_days": config["comparison_followup_days"],
              "repeat_window_days": verifier.settings["repeat_window_days"]}
    groups, rows = summarize(episodes, currency, window=window, sla_minutes=config["first_reply_sla_minutes"])
    diagnostics = design_diagnostics(data, episodes, unlinked)
    possible = [{"enquiry_id": row["root_enquiry_id"], "may_follow_up_on": row["may_follow_up_on"]} for row in episodes if "may_follow_up_on" in row]
    comparisons = compare(groups, rows, diagnostics["comparison_status"], config, ledger)
    comparison_records = build_comparison_records(verifier, episodes, config,
                                                  legacy_status=diagnostics["comparison_status"])
    apply_validated_status(comparisons, comparison_records)
    for row in enquiries:
        key = row["enquiry_id"]
        result = latest[key]
        received = data.time("enquiries", row["received_at"])
        result.update(customer_id=row.get("customer_id"), received_at=received.isoformat() if received else None,
                      timeline=_timeline(verifier, row), checkpoint_result=checkpoints.get(key))

    limitations = [
        "The applied service policy and comparison follow-up setting govern this analysis.",
        "Structured replies and reviewed request phrasing determine verification coverage.",
        "The valuation is limited to documented resource costs and capacity. Realized cash savings are unavailable.",
    ]
    if intake_audit is not None and intake_audit["source_audit"] in {"not_checked", "unavailable", "legacy_unverified"}:
        state = intake_audit["source_audit"].replace("_", " ")
        limitations.append(f"Approved normalized exports were verified. Retained source audit status: {state}.")
    claim_extraction = None
    if claim_reader is not None:
        claim_extraction = _claim_provenance(claim_reader, latest, checkpoints)
        limitations.append("AI-assisted reading can miss or misread questions and reply claims. Review uncertain findings and validate coverage before relying on these results for a pilot.")
        disputed = sum("disagreements" in reply for result in latest.values()
                       for reply in (result.get("verification") or {}).get("replies", ()))
        if disputed:
            limitations.append(f"The fixed rules and the AI read {disputed:,} replies differently. A person needs to decide "
                               "these; they are listed in reading_disagreements.csv.")
    if findings is not None and findings.used:
        checks = "1 check" if len(findings.used) == 1 else f"{len(findings.used):,} checks"
        limitations.append(f"A person answered {checks} that the records leave open. Each answer names who gave it "
                           "and where they looked.")
    if data.metadata.get("dataset_origin") == "synthetic":
        limitations.append("Synthetic results represent the simulated workflow.")
    if data.metadata.get("rule_version") and data.metadata["rule_version"] != policy["version"]:
        limitations.append("The historical generator labels and applied verifier policy use different rules.")
    if diagnostics["comparison_status"] != "randomized_assignment":
        limitations.append("A randomized causal comparison is unsupported for this export.")
    operational_rows, review = assemble_operational_roots(verifier, latest, overlaps,
                                                          config["comparison_followup_days"])
    operations = summarize_operations(operational_rows, currency,
                                      cutoff=data.cutoff.isoformat() if data.cutoff else None,
                                      followup_days=config["comparison_followup_days"], review=review,
                                      sla_minutes=config["first_reply_sla_minutes"])
    company_qa = compare_company_qa(data, latest.values())
    readiness = assess_readiness(data, policy, verified=latest.values(), episodes=episodes,
                                 ledger=ledger, diagnostics=diagnostics, unknown_limit=config["unknown_outcome_limit"])
    quality = assess_input_quality(data, latest.values(), overlaps, episodes)
    return {
        "schema_version": "1.0", "run_provenance": _provenance(data, policy, config, claim_extraction, intake_audit, findings),
        "analysis_config": config,
        "data_statement": data_statement(data),
        "data_readiness": {
            "dataset_origin": data.metadata.get("dataset_origin", "unconfirmed"),
            "reviewed_synthetic_fixture": data.reviewed_synthetic_fixture,
            "study_period": data.metadata.get("study_period"),
            "data_cutoff": data.cutoff.isoformat() if data.cutoff else None,
            "input_issues": data.issues, "files": list(data.files.values()),
            "eligible_roots": sum(row["eligible"] for row in episodes), "exclusion_counts": exclusions,
            "unlinked_continuations": unlinked, "overlapping_work_records": len(overlaps),
            **({"possible_follow_ups": possible} if possible else {}),
            **diagnostics,
        },
        "readiness_assessment": readiness,
        "input_quality": quality,
        "enquiries": list(latest.values()), "episodes": episodes, "group_metrics": groups,
        "operational_metrics": operations, "company_qa": company_qa,
        "cost_ledger": ledger, "comparisons": comparisons, "comparison_records": comparison_records,
        "limitations": limitations,
        **({"person_findings": findings.report()} if findings is not None else {}),
    }
