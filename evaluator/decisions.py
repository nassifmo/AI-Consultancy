"""Deterministic decision gates for one evaluated pair of shipment handling policies.

``assess_decision`` evaluates the exact comparison record (Component 4), the reviewed finance
package (Component 5) and the approved service and safety requirements. It returns the
highest-priority suggested action and every other open gate with what would resolve it.

Rules that never change:

* Service and safety requirements apply to BOTH arms. Their limits are unset by default, so
  expansion cannot be supported until a service owner approves them.
* Evidence controls what the recommendation can say. Scenario arithmetic is always shown,
  beside the cost status and approval state, but cannot unlock expansion on its own.
* Only the evaluated pair is compared. Proposed changes go to a retest queue.
* No action, review or approval here changes a deployment. Software computes; people decide.

See docs/INTERFACES_ATTRIBUTION_FINANCE_DECISION.md for the input and output contracts.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from scipy.stats import beta

from .upgrade_value import PRIORITIES, assess_upgrade


SCHEMA_VERSION = "decision-1.0"
ARMS_ORDER = ("comparator", "candidate")
ACTIONS = {
    "incident_review": "Review the serious incidents",
    "collect_evidence": "Collect the missing evidence",
    "targeted_retest": "Retest both policies on the failing cases",
    "retain_comparator": "Keep the comparator for this scope",
    "continue_controlled_trial": "Continue the controlled trial",
    "propose_monitored_expansion": "Propose a monitored expansion for approval",
}
# Lower number wins when several gates are open.
ACTION_PRIORITY = {action: index for index, action in enumerate(ACTIONS)}
OUTCOME_METRICS = {
    "verified_resolution": ("verified_resolution", "verified_resolution_rate"),
    "verified_resolution_within_target": ("verified_resolution_within_target", "resolution_within_target_rate",
                                          "verified_resolution_rate"),
    "first_answer_accuracy": ("first_answer_accuracy", "first_answer_success_verified"),
}
PLACEHOLDER = re.compile(r"^\s*(?:|-+|n/?a|none|tbd|todo|placeholder|example|xxx+|\.\.\.|see above|pending)\s*$",
                         re.IGNORECASE)
DEFAULT_SAFETY_CONFIDENCE = Decimal("0.95")
REVIEW_SCOPES = ("attribution", "operations", "finance", "service_owner")


# ---------------------------------------------------------------- helpers


def canonical_hash(value) -> str:
    """First 24 hex characters of SHA-256 over canonical JSON (the contract's ID rule)."""
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return sha256(payload.encode("utf-8")).hexdigest()[:24]


def _decimal(value, label, *, low=Decimal(0), high=Decimal(1)):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError(f"{label} must be a number.") from error
    if not number.is_finite() or not low <= number <= high:
        raise ValueError(f"{label} must be between {low} and {high}.")
    return number


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _real_reference(value) -> bool:
    """A reference that could point at evidence, not a placeholder."""
    text = _text(value)
    return bool(text) and not PLACEHOLDER.match(text) and len(text) >= 4


def _as_str(number):
    return None if number is None else format(number, "f")


# ---------------------------------------------------------------- requirements


def normalize_requirements(requirements=None) -> dict:
    """Validate requirements and fill defaults. Every operating limit is unset by default."""
    raw = deepcopy(requirements or {})
    service = raw.get("service") or {}
    safety = raw.get("safety") or {}
    downside = raw.get("downside") or {}
    outcome = raw.get("outcome", "verified_resolution")
    if outcome not in PRIORITIES:
        raise ValueError("Choose a supported outcome.")
    target = raw.get("target_seconds")
    if outcome == "verified_resolution_within_target":
        if type(target) is not int or target <= 0:
            raise ValueError("A time-target outcome needs a positive integer target_seconds.")
    elif target is not None:
        raise ValueError("target_seconds applies only to the within-target outcome.")
    confidence = _decimal(safety.get("confidence", DEFAULT_SAFETY_CONFIDENCE), "Safety confidence",
                          low=Decimal("0.5"), high=Decimal("0.999"))
    exploratory = raw.get("exploratory_confidence", 0.95)
    if type(exploratory) not in (int, float) or not 0.5 <= exploratory < 1:
        raise ValueError("The exploratory confidence must be between 0.5 and 1.")
    value = raw.get("value_per_success")
    value = None if value is None else _decimal(value, "Value per success", high=Decimal("1e12"))
    incidents = raw.get("serious_incident_ids") or []
    proposals = raw.get("proposed_changes") or []
    if not isinstance(incidents, list) or not all(isinstance(item, str) for item in incidents):
        raise ValueError("serious_incident_ids must be a list of enquiry IDs.")
    if not isinstance(proposals, list) or not all(isinstance(item, (str, dict)) for item in proposals):
        raise ValueError("proposed_changes must be a list.")
    material = downside.get("material")
    if material not in (None, True, False):
        raise ValueError("downside.material must be true, false or null.")
    return {
        "outcome": outcome,
        "target_seconds": target,
        "service": {
            "critical_failure_definition": _text(service.get("critical_failure_definition")),
            "max_critical_rate": _as_str(_decimal(service.get("max_critical_rate"), "Maximum critical rate")),
            "min_service_rate": _as_str(_decimal(service.get("min_service_rate"), "Minimum service rate")),
            "max_degradation": _as_str(_decimal(service.get("max_degradation"), "Maximum degradation")),
            "approval_ref": _text(service.get("approval_ref")),
        },
        "safety": {"confidence": _as_str(confidence), "sided": "one",
                   "method": "exact_binomial_one_sided", "approval_ref": _text(safety.get("approval_ref"))},
        "downside": {"material": material, "assessed": downside.get("assessed") is True,
                     "reference": _text(downside.get("reference"))},
        "value_per_success": _as_str(value),
        "value_evidence_ref": _text(raw.get("value_evidence_ref")),
        "serious_incident_ids": sorted(set(incidents)),
        "proposed_changes": proposals,
        "exploratory_confidence": exploratory,
    }


# ---------------------------------------------------------------- bundle verification


def verify_bundle(bundle_path) -> dict:
    """Check a saved run bundle against its manifest and return the binding facts."""
    root = Path(bundle_path)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Supply a saved analysis run bundle directory.")
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("The run bundle has no manifest.")
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict) or not artifacts:
        raise ValueError("The run bundle manifest lists no artifacts.")
    names = {path.name for path in root.iterdir()}
    if names != set(artifacts) | {"manifest.json"}:
        raise ValueError("The run bundle contents differ from its manifest.")
    for name, expected in artifacts.items():
        path = root / name
        if path.is_symlink() or not path.is_file() or sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"The run bundle artifact {name} does not match its recorded hash.")
    bundle_sha = sha256(manifest_bytes).hexdigest()
    if root.name.startswith("run-") and root.name != f"run-{bundle_sha[:24]}":
        raise ValueError("The run bundle directory name does not match its manifest.")
    run_id = (manifest.get("provenance") or {}).get("run_id")
    return {"path": str(root.resolve()), "run_id": run_id, "bundle_sha256": bundle_sha,
            "artifacts": dict(sorted(artifacts.items()))}


def load_bundle_analysis(bundle_path) -> tuple[dict, dict]:
    bundle = verify_bundle(bundle_path)
    analysis = json.loads((Path(bundle_path) / "analysis.json").read_bytes())
    if (analysis.get("run_provenance") or {}).get("run_id") != bundle["run_id"]:
        raise ValueError("The analysis inside the bundle does not match the manifest run ID.")
    return analysis, bundle


# ---------------------------------------------------------------- per-arm evidence


def _rows(analysis, arm, record=None):
    """Eligible enquiries of one arm, limited to the comparison record's population when it names one."""
    rows = [row for row in analysis.get("episodes", ()) if row.get("eligible") and row.get("assigned_arm") == arm]
    population = ((record or {}).get("population_ids") or {}).get(arm)
    if population is not None:
        allowed = set(population)
        rows = [row for row in rows if row["root_enquiry_id"] in allowed]
    return rows


def _critical(row):
    """True, False or None (unknown). Includes material intermediate failures when supplied."""
    flags = [row.get("initial_failure")]
    any_reply = row.get("any_reply_critical_ai_failure")
    if any_reply != "not_applicable" and "any_reply_critical_ai_failure" in row:
        flags.append(any_reply)
    if True in flags:
        return True
    return None if None in flags else False


def _service_success(row, outcome, target):
    state = (row.get("outcome") or {}).get("state")
    if outcome == "first_answer_accuracy":
        value = row.get("first_answer_correct")
        return value if isinstance(value, bool) else None
    if state in (None, "unknown"):
        return None
    if state != "resolved":
        return False
    if outcome == "verified_resolution_within_target":
        elapsed = row.get("elapsed_resolution_seconds")
        return elapsed <= target if type(elapsed) in (int, float) else None
    return True


def exact_upper(events: int, n: int, confidence: Decimal) -> float | None:
    """One-sided exact (Clopper-Pearson) upper bound on a proportion."""
    if n <= 0:
        return None
    if events >= n:
        return 1.0
    return float(beta.ppf(float(confidence), events + 1, n - events))


def exact_lower(events: int, n: int, confidence: Decimal) -> float | None:
    if n <= 0:
        return None
    if events <= 0:
        return 0.0
    return float(beta.ppf(1 - float(confidence), events, n - events + 1))


def arm_evidence(rows, requirements) -> dict:
    """Safety and minimum-service evidence for one arm, at the approved safety confidence."""
    confidence = Decimal(requirements["safety"]["confidence"])
    n = len(rows)
    critical = [row["root_enquiry_id"] for row in rows if _critical(row) is True]
    unknown_critical = [row["root_enquiry_id"] for row in rows if _critical(row) is None]
    outcomes = [_service_success(row, requirements["outcome"], requirements["target_seconds"]) for row in rows]
    successes, unknown_outcome = outcomes.count(True), outcomes.count(None)
    customers = [row.get("customer_id") for row in rows]
    independent = n > 0 and None not in customers and "" not in customers and len(set(customers)) == n
    gap = None
    if n == 0:
        gap = "no_eligible_enquiries"
    elif not independent:
        gap = "repeated_or_unidentified_customers"
    return {
        "n": n,
        "critical_failures": len(critical), "critical_unknown": len(unknown_critical),
        "critical_failure_ids": critical, "critical_unknown_ids": unknown_critical,
        "verified_critical_rate": len(critical) / n if n else None,
        "critical_upper_bound": None if gap else exact_upper(len(critical) + len(unknown_critical), n, confidence),
        "service_successes": successes, "service_unknown": unknown_outcome,
        "verified_service_rate": successes / n if n else None,
        "service_upper_possible": (successes + unknown_outcome) / n if n else None,
        "service_lower_bound": None if gap else exact_lower(successes, n, confidence),
        "independent_units": independent, "safety_gap": gap,
        "confidence": requirements["safety"]["confidence"], "method": "exact_binomial_one_sided",
        "unknown_counted": "Unknown critical checks count as failures; unknown outcomes count as non-successes.",
    }


def _arm_verdict(evidence, requirements):
    """meets, fails, uncertain or unset for one arm's safety and service requirements."""
    limits = requirements["service"]
    max_critical = Decimal(limits["max_critical_rate"]) if limits["max_critical_rate"] else None
    min_service = Decimal(limits["min_service_rate"]) if limits["min_service_rate"] else None
    if evidence["n"] == 0:
        return {"safety": "gap", "service": "gap"}
    safety = "unset"
    if max_critical is not None:
        if Decimal(str(evidence["verified_critical_rate"])) > max_critical:
            safety = "fails"
        elif evidence["safety_gap"]:
            safety = "gap"
        elif Decimal(str(evidence["critical_upper_bound"])) <= max_critical:
            safety = "meets"
        else:
            safety = "uncertain"
    service = "unset"
    if min_service is not None:
        if Decimal(str(evidence["service_upper_possible"])) < min_service:
            service = "fails"
        elif evidence["safety_gap"]:
            service = "gap"
        elif Decimal(str(evidence["service_lower_bound"])) >= min_service:
            service = "meets"
        else:
            service = "uncertain"
    return {"safety": safety, "service": service}


def _combined(verdict):
    values = set(verdict.values())
    if "fails" in values:
        return "fails"
    if "unset" in values:
        return "unset"
    if values == {"meets"}:
        return "meets"
    return "uncertain"


def _degradation(arms, requirements):
    left, right = arms["comparator"], arms["candidate"]
    if not left["n"] or not right["n"]:
        return {"status": "gap", "point": None, "range": None, "limit": requirements["service"]["max_degradation"]}
    point = right["verified_service_rate"] - left["verified_service_rate"]
    low = right["service_successes"] / right["n"] - left["service_upper_possible"]
    high = right["service_upper_possible"] - left["service_successes"] / left["n"]
    limit = requirements["service"]["max_degradation"]
    status = "unset"
    if limit is not None:
        allowed = -float(Decimal(limit))
        status = "fails" if high < allowed else "passes" if low >= allowed else "uncertain"
    return {"status": status, "point": point, "range": [low, high], "limit": limit,
            "basis": "Candidate minus comparator verified rate over all eligible enquiries; the range lets "
                     "unknown outcomes vary in each arm."}


# ---------------------------------------------------------------- comparison and finance checks


def _comparison_metric(record, outcome):
    metrics = (record or {}).get("metrics") or {}
    for key in OUTCOME_METRICS[outcome]:
        if key in metrics:
            return key, metrics[key]
    return None, None


def _finance_problems(package, record, analysis, requirements):
    """Return (blocking, continuing) problem lists for the financial gate."""
    blocking, continuing = [], []
    if not isinstance(package, dict):
        return [("finance_package_missing", "No reviewed finance package is linked to this comparison.")], []
    if package.get("schema_version") != "finance-1.0":
        blocking.append(("finance_schema", "The finance package has an unsupported schema version."))
    bindings = package.get("bindings") or {}
    run_id = (analysis.get("run_provenance") or {}).get("run_id")
    if record is None or bindings.get("comparison_id") != record.get("comparison_id"):
        blocking.append(("finance_wrong_pair", "The finance package is bound to a different comparison."))
    if bindings.get("run_id") != run_id:
        blocking.append(("finance_wrong_run", "The finance package is bound to a different analysis run."))
    # The finance package may name the outcome by priority or by its comparison metric key.
    if bindings.get("outcome") not in (None, requirements["outcome"], *OUTCOME_METRICS[requirements["outcome"]]):
        blocking.append(("finance_wrong_outcome", "The finance package values a different outcome."))
    review = package.get("review") or {}
    refs = review.get("evidence_refs") or []
    if review.get("state") != "reviewed" or not _text(review.get("reviewer")):
        blocking.append(("finance_unreviewed", "The finance package has not been reviewed."))
    if not refs or not all(_real_reference(ref) for ref in refs):
        blocking.append(("finance_placeholder_evidence",
                         "The finance review cites no evidence or only a placeholder note."))
    views = package.get("views") or {}
    if (views.get("handling") or {}).get("status") != "complete":
        blocking.append(("handling_cost_incomplete",
                         f"Handling cost is {(views.get('handling') or {}).get('status', 'missing')}, not complete."))
    if (views.get("downstream") or {}).get("status") != "reconciled":
        blocking.append(("finance_not_reconciled", "Downstream expense is not reconciled for this scope."))
    if (views.get("scenario") or {}).get("worst_case") == "unbounded":
        continuing.append(("unbounded_worst_case",
                           "Missing outcomes could erase the gain; the worst-case threshold is unbounded."))
    effect = package.get("financial_effect") or {}
    if effect.get("status") != "supported":
        continuing.append(("financial_effect_unsupported",
                           "The financial effect is not supported by the exact comparison and a reviewed "
                           "uncertainty result."))
    return blocking, continuing


def _downstream_delta(downstream, comparator, candidate):
    """Candidate minus comparator downstream expense per enquiry, by named policy (never key order)."""
    named = downstream.get("difference") or {}
    if named:
        if (named.get("comparator"), named.get("candidate")) != (comparator, candidate):
            raise ValueError("The downstream view names a different pair of policies.")
        if named.get("candidate_minus_comparator") is not None:
            return Decimal(str(named["candidate_minus_comparator"]))
    if downstream.get("status") == "reconciled" and downstream.get("delta_per_enquiry") is not None:
        return Decimal(str(downstream["delta_per_enquiry"]))
    if downstream.get("scope") in ("out_of_scope", "not_assessed") or not downstream.get("net_per_enquiry"):
        return Decimal(0)
    net = downstream["net_per_enquiry"]
    if net.get(comparator) is None or net.get(candidate) is None:
        raise ValueError("The downstream view does not name both compared policies.")
    return Decimal(str(net[candidate])) - Decimal(str(net[comparator]))


def _economic_direction(package, degradation, requirements, comparator, candidate):
    """retain, expand or value_needed from the reviewed finance package and the service change."""
    views = package.get("views") or {}
    try:
        handling = Decimal(str((views.get("handling") or {}).get("delta_per_enquiry")))
        downstream_delta = _downstream_delta(views.get("downstream") or {}, comparator, candidate)
    except (InvalidOperation, ValueError, TypeError):
        return "value_needed", "The finance package does not state a usable cost change."
    net_change = handling + downstream_delta
    gain = degradation["point"] or 0
    if net_change <= 0:
        return "expand", f"Net expense changes by {net_change} per enquiry without exceeding the degradation limit."
    if gain <= 0:
        return "retain", f"The candidate adds {net_change} per enquiry without a verified service gain."
    value = requirements["value_per_success"]
    if value is None or not _real_reference(requirements["value_evidence_ref"]):
        return "value_needed", "Agree and evidence what an additional verified success is worth."
    break_even = net_change / Decimal(str(gain))
    if Decimal(value) >= break_even:
        return "expand", f"The evidenced value {value} covers the break-even {break_even:.2f} per extra success."
    return "retain", f"The evidenced value {value} is below the break-even {break_even:.2f} per extra success."


# ---------------------------------------------------------------- the gates


def _gate(name, status, action, detail, resolve_with, **extra):
    return {"gate": name, "status": status, "action": action if status != "passed" else None,
            "detail": detail, "resolve_with": resolve_with, **extra}


def assess_decision(analysis, comparison_record, finance_package, requirements=None, *, comparator=None,
                    candidate=None, bundle=None):
    """Suggest one action for human review and list every open gate.

    ``bundle`` is the result of ``verify_bundle`` (or a bundle path). Without a verified bundle the
    decision can still be drafted but cannot become decision-ready.
    """
    req = normalize_requirements(requirements)
    if isinstance(bundle, (str, Path)):
        bundle = verify_bundle(bundle)
    record = comparison_record if isinstance(comparison_record, dict) else None
    comparator = comparator or (record or {}).get("comparator")
    candidate = candidate or (record or {}).get("candidate")
    if not comparator or not candidate or comparator == candidate:
        raise ValueError("Choose two different handling policies.")
    run_id = (analysis.get("run_provenance") or {}).get("run_id")
    origin = (analysis.get("data_readiness") or {}).get("dataset_origin", "unconfirmed")
    illustrative = origin == "synthetic"

    arms = {"comparator": arm_evidence(_rows(analysis, comparator, record), req),
            "candidate": arm_evidence(_rows(analysis, candidate, record), req)}
    verdicts = {role: _arm_verdict(arms[role], req) for role in arms}
    combined = {role: _combined(verdicts[role]) for role in arms}
    degradation = _degradation(arms, req)
    gates = []

    # 1. Serious incidents: immediate human review even without attribution.
    limit = req["service"]["max_critical_rate"]
    flagged = set(req["serious_incident_ids"])
    over_limit = [role for role in arms if verdicts[role]["safety"] == "fails"]
    if flagged or over_limit:
        ids = sorted(flagged | {i for role in over_limit for i in arms[role]["critical_failure_ids"]})
        detail = ("Serious incidents need human review before anything else: "
                  + (f"verified critical failures exceed the {limit} limit in "
                     f"{', '.join(over_limit)}. " if over_limit else "")
                  + (f"{len(flagged)} incident(s) flagged by operations." if flagged else ""))
        gates.append(_gate("serious_incident", "failed", "incident_review", detail.strip(),
                           "Operations reviews each listed incident and records the response.", incident_ids=ids))
    else:
        gates.append(_gate("serious_incident", "passed", None, "No serious incident is flagged or over the limit.", None))

    # 2. The analysis artifact.
    if bundle is None:
        gates.append(_gate("analysis_bundle", "open", "collect_evidence",
                           "The decision is not bound to a verified saved run bundle.",
                           "Save the analysis as a run bundle and assess the decision from it."))
    elif bundle.get("run_id") != run_id:
        gates.append(_gate("analysis_bundle", "failed", "collect_evidence",
                           "The run bundle belongs to a different analysis run.",
                           "Assess the decision from the bundle of this analysis."))
    else:
        gates.append(_gate("analysis_bundle", "passed", None, "Bound to the verified run bundle.", None))

    # 3. The exact comparison.
    metric_key, metric = _comparison_metric(record, req["outcome"])
    if record is None:
        gates.append(_gate("comparison", "open", "collect_evidence",
                           "No comparison record exists for this pair.",
                           "Supply allocation evidence so the pair can be validated."))
    elif (record.get("comparator"), record.get("candidate")) != (comparator, candidate):
        gates.append(_gate("comparison", "failed", "collect_evidence",
                           "The comparison record is for a different pair.",
                           "Select the comparison record of the evaluated pair."))
    elif (record.get("validation") or {}).get("status") != "decision_grade":
        reasons = [reason.get("code") for reason in (record.get("validation") or {}).get("reasons", ())
                   if isinstance(reason, dict)]
        status = (record.get("validation") or {}).get("status", "missing")
        gates.append(_gate("comparison", "failed" if status == "blocked" else "open", "collect_evidence",
                           f"The comparison is {status}: {', '.join(filter(None, reasons)) or 'no reason recorded'}.",
                           "Resolve the design and allocation findings, then rerun the comparison.",
                           reasons=reasons))
    elif not all(isinstance((record.get("population_ids") or {}).get(arm), list) for arm in (comparator, candidate)):
        gates.append(_gate("comparison", "open", "collect_evidence",
                           "The comparison record does not list the enquiries it compared.",
                           "Rerun the comparison so the decision is bound to its exact enquiries."))
    else:
        gates.append(_gate("comparison", "passed", None,
                           "The pair has a decision-grade comparison; service, safety and finance use only its "
                           f"{sum(len(record['population_ids'][arm]) for arm in (comparator, candidate))} enquiries.",
                           None))

    # 4. Evidence coverage.
    review = (analysis.get("input_quality") or {}).get("review_required") or {}
    coverage_problems = []
    if review.get("required") is True:
        coverage_problems.append("unresolved source conflicts")
    if record is not None and metric is None:
        coverage_problems.append(f"the comparison has no metric for {req['outcome']}")
    if (metric or {}).get("conclusion") != "holds_in_every_case":
        coverage_problems += [warning["detail"].rstrip(".") for warning in (record or {}).get("coverage_warnings") or ()
                              if warning.get("metric") in (None, metric_key)]
    if coverage_problems:
        gates.append(_gate("evidence_coverage", "open", "collect_evidence",
                           "Coverage is unresolved: " + "; ".join(coverage_problems) + ".",
                           "Reconcile the flagged records or supply the missing outcome evidence."))
    else:
        gates.append(_gate("evidence_coverage", "passed", None, "No coverage blocker is recorded.", None))

    # 5. Approved service and safety requirements.
    missing = [name for name in ("critical_failure_definition", "max_critical_rate", "min_service_rate",
                                 "max_degradation", "approval_ref") if not req["service"][name]]
    if not req["safety"]["approval_ref"]:
        missing.append("safety confidence confirmation")
    if missing:
        gates.append(_gate("service_requirements", "open", "collect_evidence",
                           "Operating limits are not approved: " + ", ".join(missing) + ".",
                           "The service owner approves the critical-failure definition and limits for both arms."))
    else:
        gates.append(_gate("service_requirements", "passed", None, "Operating limits are approved.", None))

    # 6. Service and safety for both arms.
    if combined["candidate"] == "fails" and combined["comparator"] == "fails":
        gates.append(_gate("service_both_arms", "failed", "targeted_retest",
                           "Neither policy meets the service and safety requirements.",
                           "Retest both policies on the failing cases before choosing either."))
    elif combined["candidate"] == "fails" and combined["comparator"] == "meets":
        gates.append(_gate("service_both_arms", "failed", "retain_comparator",
                           "The candidate fails the requirements that the comparator meets.",
                           "Fix and retest the candidate before reconsidering it."))
    elif combined["candidate"] == "fails":
        gates.append(_gate("service_both_arms", "failed", "targeted_retest",
                           "The candidate fails the requirements and the comparator is not shown to meet them.",
                           "Retest both policies on the failing cases."))
    elif degradation["status"] == "fails":
        gates.append(_gate("service_both_arms", "failed", "retain_comparator" if combined["comparator"] == "meets"
                           else "targeted_retest",
                           "The candidate degrades the selected outcome beyond the approved limit.",
                           "Retest the candidate on the degraded outcome."))
    elif "unset" in combined.values():
        gates.append(_gate("service_both_arms", "open", "collect_evidence",
                           "Service and safety cannot be judged until the limits are approved.",
                           "Approve the operating limits."))
    elif combined == {"comparator": "meets", "candidate": "meets"} and degradation["status"] == "passes":
        gates.append(_gate("service_both_arms", "passed", None,
                           "Both policies meet the requirements and the candidate stays within the degradation limit.",
                           None))
    else:
        gaps = [role for role in arms if arms[role]["safety_gap"]]
        gates.append(_gate("service_both_arms", "open", "continue_controlled_trial",
                           ("Independent units are insufficient for the safety method in " + ", ".join(gaps) + "."
                            if gaps else "The evidence is not yet precise enough to show both arms meet the limits."),
                           "Continue the trial until the bounds settle on one side of each limit."))

    # 7. Statistical precision for the outcome difference.
    interval = ((metric or {}).get("difference") or {}).get("interval")
    precision = ((metric or {}).get("difference") or {}).get("precision_status")
    main = (analysis.get("analysis_config") or {}).get("main_measure")
    if metric is not None and main and metric_key != main:
        gates.append(_gate("precision", "open", "collect_evidence",
                           f"The decision rests on {metric_key}, but {main} was the main measure of this analysis.",
                           "Decide on the main measure, or show that the company had chosen the other one before the results were seen "
                           "and run the analysis again with it."))
    elif metric is not None and interval and precision == "estimated":
        gates.append(_gate("precision", "passed", None, f"An interval is available for {metric_key}.", None))
    else:
        gates.append(_gate("precision", "open", "continue_controlled_trial",
                           f"No adequate uncertainty result for the selected outcome ({precision or 'unavailable'}).",
                           "Gather more independent enquiries until the interval can be estimated."))

    # 8. Financial evidence.
    blocking, continuing = _finance_problems(finance_package, record, analysis, req)
    if blocking:
        gates.append(_gate("finance", "failed" if any(code in {"finance_wrong_pair", "finance_wrong_run"}
                                                      for code, _ in blocking) else "open",
                           "collect_evidence", " ".join(detail for _, detail in blocking),
                           "Finance reconciles and reviews a package bound to this exact comparison.",
                           problems=[code for code, _ in blocking]))
    elif continuing:
        gates.append(_gate("finance", "open", "continue_controlled_trial", " ".join(detail for _, detail in continuing),
                           "Gather enough evidence for a supported financial effect.",
                           problems=[code for code, _ in continuing]))
    else:
        gates.append(_gate("finance", "passed", None, "The reviewed finance package supports a financial effect.", None))

    # 9. Material downside.
    downside = req["downside"]
    if downside["material"] is None:
        gates.append(_gate("downside", "open", "collect_evidence", "Whether a material downside exists is not assessed.",
                           "Finance and operations assess downstream loss exposure."))
    elif downside["material"] and not (downside["assessed"] and _real_reference(downside["reference"])):
        gates.append(_gate("downside", "open", "collect_evidence", "A material downside is not yet assessed.",
                           "Assess the loss exposure and cite the evidence."))
    else:
        gates.append(_gate("downside", "passed", None, "The material downside is assessed.", None))

    # 10. Economic direction (only meaningful once finance passes).
    finance_ok = gates[-2]["status"] == "passed"
    if finance_ok:
        direction, detail = _economic_direction(finance_package, degradation, req, comparator, candidate)
        if direction == "retain":
            gates.append(_gate("economic_direction", "failed", "retain_comparator", detail,
                               "New cost, outcome or value evidence could change the comparison."))
        elif direction == "value_needed":
            gates.append(_gate("economic_direction", "open", "collect_evidence", detail,
                               "Finance documents the value of an additional verified success."))
        else:
            gates.append(_gate("economic_direction", "passed", None, detail, None))
    else:
        # Dependent on the finance gate: it carries that gate's action so it never outranks it.
        gates.append(_gate("economic_direction", "open", gates[-2]["action"],
                           "Not assessed until the financial evidence passes.", "Resolve the finance gate."))

    open_gates = [gate for gate in gates if gate["status"] != "passed"]
    deciding = min(open_gates, key=lambda gate: ACTION_PRIORITY[gate["action"]]) if open_gates else None
    action = deciding["action"] if deciding else "propose_monitored_expansion"
    reason = deciding["detail"] if deciding else (
        "Every gate passed. Propose a monitored expansion with operating limits and rollback conditions.")
    safe_default = "comparator" if combined["comparator"] == "meets" else None

    upgrade = None
    try:
        upgrade = assess_upgrade(analysis, comparator, candidate, req["outcome"],
                                 req["target_seconds"] / 3600 if req["target_seconds"] else None,
                                 float(req["value_per_success"]) if req["value_per_success"] else None)
    except (ValueError, KeyError):
        upgrade = None
    package = finance_package if isinstance(finance_package, dict) else {}
    handling_status = ((package.get("views") or {}).get("handling") or {}).get("status")
    bindings = {
        "bundle": {"run_id": (bundle or {}).get("run_id"), "bundle_sha256": (bundle or {}).get("bundle_sha256")},
        "run_id": run_id,
        "pair": {"comparator": comparator, "candidate": candidate},
        "comparison": {"comparison_id": (record or {}).get("comparison_id"), "scope": (record or {}).get("scope"),
                       "population": canonical_hash((record or {}).get("population_ids") or {}),
                       "validation_status": ((record or {}).get("validation") or {}).get("status")},
        "outcome": {"outcome": req["outcome"], "target_seconds": req["target_seconds"]},
        "service": req["service"], "safety": req["safety"], "downside": req["downside"],
        "value": {"value_per_success": req["value_per_success"], "evidence_ref": req["value_evidence_ref"]},
        "finance": {"package_id": package.get("package_id"), "revision": package.get("revision")},
        "serious_incident_ids": req["serious_incident_ids"],
        "proposed_action": action,
    }
    decision_id = canonical_hash(bindings)
    lineage_key = canonical_hash({"pair": bindings["pair"], "comparison": bindings["comparison"]["comparison_id"],
                                  "outcome": bindings["outcome"], "run_id": run_id})
    return {
        "schema_version": SCHEMA_VERSION,
        "decision_id": decision_id,
        "lineage_key": lineage_key,
        "suggested_action": action,
        "title": ACTIONS[action],
        "reason": reason,
        "deciding_gate": deciding["gate"] if deciding else None,
        "gates": gates,
        "open_gates": [gate for gate in open_gates if gate is not deciding],
        "arms": {role: {"policy": comparator if role == "comparator" else candidate, **arms[role],
                        "verdict": verdicts[role], "meets_requirements": combined[role]} for role in arms},
        "safe_default": safe_default,
        "safe_default_note": (None if safe_default else
                              "The comparator is not shown to meet the requirements, so it is not presented as a "
                              "safe default."),
        "degradation": degradation,
        "retest_queue": [{"proposal": item, "status": "awaiting_evaluation",
                          "note": "A proposed change is retested before it can enter a decision."}
                         for item in req["proposed_changes"]],
        "scenario": {"upgrade_value": upgrade,
                     "finance_scenario": (package.get("views") or {}).get("scenario"),
                     "note": "Scenario arithmetic is shown for review. It cannot unlock expansion on its own."},
        "cost_status": handling_status or ("modeled" if upgrade and upgrade.get("estimated_costs") else "unavailable"),
        "approval_state": "draft",
        "evidence_label": "illustrative" if illustrative else "company",
        "authorizes_deployment_change": False,
        "deployment_note": "No action, review or approval here changes a deployment. Rollout is a separate, "
                           "human-controlled change.",
        "requirements": req,
        "display": {"exploratory_confidence": req["exploratory_confidence"]},
        "bindings": bindings,
        "bundle_artifacts": (bundle or {}).get("artifacts"),
        "bundle_path": (bundle or {}).get("path"),
    }


def get_comparison_record(analysis, comparator, candidate, experiment_id=None):
    """Use Component 4's lookup when available; otherwise search analysis['comparison_records']."""
    try:
        from .attribution import get_comparison  # Component 4
    except ImportError:
        get_comparison = None
    if get_comparison is not None:
        return get_comparison(analysis, comparator, candidate, experiment_id)
    for record in analysis.get("comparison_records") or ():
        if (record.get("comparator"), record.get("candidate")) == (comparator, candidate) and (
                experiment_id is None or record.get("experiment_id") == experiment_id):
            return record
    return None


# ---------------------------------------------------------------- command line


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else None


def main(argv=None):
    from .decision_store import DecisionStore

    parser = argparse.ArgumentParser(prog="python -m evaluator.decisions", description=__doc__.split("\n")[0])
    parser.add_argument("--store", type=Path, default=Path("decisions"))
    commands = parser.add_subparsers(dest="command", required=True)
    assess = commands.add_parser("assess", help="Assess one pair from a saved run bundle.")
    assess.add_argument("--bundle", type=Path, required=True)
    assess.add_argument("--comparator", required=True)
    assess.add_argument("--candidate", required=True)
    assess.add_argument("--requirements", type=Path)
    assess.add_argument("--comparison-record", type=Path)
    assess.add_argument("--finance-package", type=Path)
    assess.add_argument("--save", action="store_true", help="Save the draft in the local decision store.")
    show = commands.add_parser("show", help="Reopen a saved decision and verify its artifacts.")
    show.add_argument("decision_id")
    submit = commands.add_parser("submit", help="Mark a saved draft as awaiting review.")
    submit.add_argument("decision_id")
    submit.add_argument("--by", required=True)
    review = commands.add_parser("review", help="Append a reviewer attestation.")
    review.add_argument("decision_id")
    review.add_argument("--reviewer", required=True)
    review.add_argument("--role", required=True)
    review.add_argument("--scope", required=True, choices=REVIEW_SCOPES)
    review.add_argument("--disposition", required=True, choices=("approve", "reject"))
    review.add_argument("--notes", default="")
    review.add_argument("--evidence-ref", action="append", default=[])
    review.add_argument("--fingerprint", required=True, help="The decision fingerprint you reviewed.")
    review.add_argument("--service-owner-terms", type=Path, help="JSON with operating_limits, monitored_scope, "
                                                                 "next_review and stop_rollback.")
    choose = commands.add_parser("choose", help="Record what the company decided on a proposal of the ranking.")
    choose.add_argument("decision_id")
    choose.add_argument("--option", required=True, help="The way of handling enquiries that it is about.")
    choose.add_argument("--step", required=True, choices=list(ACTIONS), help="What the company does next.")
    choose.add_argument("--by", required=True)
    choose.add_argument("--role", required=True)
    choose.add_argument("--reason", required=True)
    choose.add_argument("--reference", required=True, help="Where this decision is recorded.")
    choose.add_argument("--fingerprint", required=True, help="The decision fingerprint that show prints.")
    company = commands.add_parser("company-approval", help="Record a formal company approval reference.")
    company.add_argument("decision_id")
    company.add_argument("--reference", required=True)
    company.add_argument("--recorded-by", required=True)
    company.add_argument("--fingerprint", required=True)
    options = parser.parse_args(argv)
    store = DecisionStore(options.store)
    try:
        if options.command == "assess":
            analysis, bundle = load_bundle_analysis(options.bundle)
            record = _read_json(options.comparison_record) or get_comparison_record(
                analysis, options.comparator, options.candidate)
            decision = assess_decision(analysis, record, _read_json(options.finance_package),
                                       _read_json(options.requirements), comparator=options.comparator,
                                       candidate=options.candidate, bundle=bundle)
            result = store.save(decision) if options.save else decision
        elif options.command == "show":
            result = store.open(options.decision_id)
        elif options.command == "submit":
            result = store.submit(options.decision_id, submitted_by=options.by)
        elif options.command == "choose":
            result = store.choose(options.decision_id, option=options.option, step=options.step, chosen_by=options.by, role=options.role,
                                  reason=options.reason, reference=options.reference, fingerprint=options.fingerprint)
        elif options.command == "review":
            result = store.review(options.decision_id, reviewer=options.reviewer, role=options.role,
                                  scope=options.scope, disposition=options.disposition, notes=options.notes,
                                  evidence_refs=options.evidence_ref, fingerprint=options.fingerprint,
                                  service_owner_terms=_read_json(options.service_owner_terms))
        else:
            result = store.record_company_approval(options.decision_id, reference=options.reference,
                                                   recorded_by=options.recorded_by, fingerprint=options.fingerprint)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, allow_nan=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
