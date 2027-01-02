"""Validate attribution for one exact policy comparison and build its comparison record.

The record (schema ``comparison-1.0``, see docs/INTERFACES_ATTRIBUTION_FINANCE_DECISION.md) is
keyed by experiment, comparator, candidate, scope and checkpoint. Comparison, Upgrade Value and
Recommendation should all read the same record through ``get_comparison``.

A comparison is **decision_grade** only for a manifest-declared, concurrent, fixed-probability,
enquiry-level randomization whose allocation roster reconciles before outcomes are inspected,
whose assignments precede the first treatment-relevant event, and which has enough independent
units. Anything else stays **descriptive** (reportable, not causal). An unexplained allocation
mismatch makes it **blocked**. Valid assigned enquiries stay in their assigned group (the
comparison estimates the assigned policy package); actual handling is reported separately.

Inputs (optional, through reviewed intake):

* ``experiment_manifest.json`` (schema ``experiment-1.0``)::

      {"schema_version": "experiment-1.0", "experiments": [{
         "experiment_id": "EXP-1", "status": "active" | "superseded",
         "eligible_population": {"enquiry_types": ["status", "delay"], "description": "..."},
         "enrolment_window": ["iso", "iso"], "follow_up_days": 7,
         "assignment": {"mechanism": "fixed_probability_randomization", "unit": "enquiry",
                        "concurrent": true},
         "blocks": [{"block_id": "B1", "window": ["iso", "iso"] (optional), "region": null,
                     "probabilities": {"human_baseline": "0.5", "agent_v1": "0.5"}}],
         "policies": {"human_baseline": {"configuration_id": "..."}},
         "explained_discrepancies": [{"block_id": "B1", "reason": "...", "review_ref": "..."}],
         "source_owner_review_ref": "..."}]}

* ``allocations.csv``: ``allocation_id, experiment_id, block_id, enquiry_id, assigned_policy,
  assigned_at, source_ref`` (one row per independent allocator event).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math

import numpy as np
from scipy import stats

from . import coverage
from .cohorts import POSSIBLE_FOLLOW_UP
from .comparisons import BOOTSTRAP_METHOD, confidence_for, interval_from_samples, resample_totals
from .exports import reference

SCHEMA_VERSION = "comparison-1.0"
MANIFEST_SCHEMA = "experiment-1.0"
SUPPORTED_MECHANISM = "fixed_probability_randomization"
ALLOCATION_ALPHA = 0.001  # predeclared flag threshold, Bonferroni-adjusted across tested blocks
MIN_EXPECTED_PER_ARM = 5  # below this the count diagnostic is reported as insufficient
DEFAULT_SAFETY_CONFIDENCE = 0.95
SAFETY_TEMPLATE_NOTE = ("Proposed 95% one-sided safety template. A reviewer must confirm the confidence and the "
                        "limits before they are used in a decision.")
BINARY_METRICS = {
    "verified_resolution_rate": ("outcome", "resolved"),
    "first_answer_accuracy": ("first_answer_correct", True),
    "critical_initial_failure_rate": ("initial_failure", True),
}
CONTINUOUS_METRICS = {
    "human_minutes_per_request": "active_seconds",
    "cost_per_request": "total_cost",
}
ASSIGNMENT_REASONS = {"missing_or_invalid_assignment", "assignment_after_handling"}
POST_OUTCOME_REASONS = {"incomplete_followup"}


# ---------------------------------------------------------------- small statistics


def allocation_test(observed, probabilities):
    """Sample-ratio diagnostic for one block over all declared arms.

    Two arms: exact two-sided binomial test. Three or more: Pearson chi-square when every
    expected count is adequate. Returns (test, p_value) with test "insufficient" otherwise.
    """
    arms = list(probabilities)
    counts = [int(observed.get(arm, 0)) for arm in arms]
    n = sum(counts)
    expected = [n * float(probabilities[arm]) for arm in arms]
    if n == 0 or min(expected) < MIN_EXPECTED_PER_ARM:
        return "insufficient", None
    if len(arms) == 2:
        return "exact_binomial", float(stats.binomtest(counts[0], n, float(probabilities[arms[0]])).pvalue)
    return "pearson", float(stats.chisquare(counts, expected).pvalue)


def upper_binomial_bound(events, n, confidence):
    """Exact (Clopper-Pearson) one-sided upper bound for a proportion."""
    if n <= 0:
        return None
    if events >= n:
        return 1.0
    return float(stats.beta.ppf(confidence, events + 1, n - events))


def lower_binomial_bound(successes, n, confidence):
    """Exact (Clopper-Pearson) one-sided lower bound for a proportion."""
    if n <= 0:
        return None
    if successes <= 0:
        return 0.0
    return float(stats.beta.ppf(1 - confidence, successes, n - successes + 1))


# ---------------------------------------------------------------- manifest and allocations


def _decimal(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and 0 <= number <= 1 else None


def _experiments(manifest):
    if not isinstance(manifest, dict) or manifest.get("schema_version") != MANIFEST_SCHEMA:
        return None
    experiments = manifest.get("experiments")
    return [item for item in experiments if isinstance(item, dict)] if isinstance(experiments, list) else None


def _window(data, value):
    if not isinstance(value, list) or len(value) != 2:
        return None
    start, end = (data.time("export_metadata", item) for item in value)
    return (start, end) if start and end and start < end else None


def _declared_arms(experiment):
    arms = []
    for block in experiment.get("blocks") or ():
        for arm in (block.get("probabilities") or {}):
            if arm not in arms:
                arms.append(arm)
    return arms


def select_experiment(data, comparator, candidate, experiment_id=None):
    """The active experiment that declares both policies (or the named one), with a reason if none."""
    experiments = _experiments(data.experiment_manifest)
    if experiments is None:
        return None, ("no_experiment_manifest" if data.experiment_manifest is None else "invalid_experiment_manifest")
    candidates = [item for item in experiments
                  if (experiment_id is None or item.get("experiment_id") == experiment_id)
                  and item.get("status", "active") != "superseded"
                  and {comparator, candidate} <= set(_declared_arms(item))]
    if not candidates:
        return None, "pair_not_in_active_experiment"
    if len(candidates) > 1:
        return None, "ambiguous_experiment"
    return candidates[0], None


def _first_treatment_event(verifier, enquiry_id):
    """Earliest agent run start, human work acceptance, sent reply or case opening for the enquiry."""
    data = verifier.data
    times, missing = [], False
    sources = (
        ("agent_runs", verifier.runs.get(enquiry_id, ()), "started_at"),
        ("agent_work", verifier.work.get(enquiry_id, ()), "accepted_at"),
        ("responses", verifier.responses.get(enquiry_id, ()), "sent_at"),
        ("cases", verifier.cases.get(enquiry_id, ()), "opened_at"),
    )
    for table, rows, key in sources:
        for row in rows:
            at = data.time(table, row.get(key))
            if at is None:
                missing = True
            else:
                times.append(at)
    return (min(times) if times else None), missing


def reconcile_allocations(data, verifier, experiment, enquiries_by_id):
    """Allocation per enquiry for one experiment, before any outcome is inspected.

    Returns (allocations, roster, problems) where ``allocations`` maps enquiry ID to
    {arm, block, at, refs, status}, ``roster`` holds per-block observed counts over all declared
    arms, and ``problems`` counts duplicates, conflicts, out-of-scope rows and chronology issues.
    """
    experiment_id = experiment.get("experiment_id")
    declared = set(_declared_arms(experiment))
    blocks = {block.get("block_id"): block for block in experiment.get("blocks") or ()}
    population_types = set((experiment.get("eligible_population") or {}).get("enquiry_types") or ())
    window = _window(data, experiment.get("enrolment_window"))
    problems = Counter()
    by_enquiry = defaultdict(list)
    for row in data.tables.get("allocations", ()):
        if row.get("experiment_id") != experiment_id:
            continue
        by_enquiry[row.get("enquiry_id")].append(row)
    for row in data.conflicts.get("allocations", ()):
        if row.get("experiment_id") == experiment_id:
            problems["conflicting_allocation_record"] += 1
            by_enquiry[row.get("enquiry_id")].append({**row, "_conflicting_record": True})

    allocations = {}
    for enquiry_id, rows in by_enquiry.items():
        enquiry = enquiries_by_id.get(enquiry_id)
        if enquiry is None:
            problems["allocation_for_unknown_enquiry"] += len(rows)
            continue
        received = data.time("enquiries", enquiry.get("received_at"))
        in_population = ((not population_types or enquiry.get("enquiry_type") in population_types)
                         and received is not None and window is not None and window[0] <= received < window[1])
        if not in_population:
            problems["out_of_scope_allocation"] += len(rows)
            continue
        arms = {row.get("assigned_policy") for row in rows}
        block_ids = {row.get("block_id") for row in rows}
        refs = [reference_allocation(row) for row in rows]
        if len(rows) > 1:
            problems["duplicate_allocator_event"] += len(rows) - 1
        if any(row.get("_conflicting_record") for row in rows) or len(arms) > 1 or len(block_ids) > 1:
            allocations[enquiry_id] = {"status": "conflicting", "arm": None, "refs": refs}
            problems["conflicting_assignment"] += 1
            continue
        arm, block = arms.pop(), block_ids.pop()
        times = {data.time("allocations", row.get("assigned_at")) for row in rows}
        at = min(times) if None not in times else None
        if arm not in declared or block not in blocks:
            allocations[enquiry_id] = {"status": "invalid", "arm": arm, "block": block, "refs": refs}
            problems["undeclared_arm_or_block"] += 1
            continue
        status = "valid"
        if at is not None and window is not None and not window[0] <= at < window[1]:
            problems["allocation_outside_window"] += 1
        if at is None:
            status = "unverified_chronology"
        elif received is not None and at > received:
            first, missing = _first_treatment_event(verifier, enquiry_id)
            if first is not None and at > first:
                status = "post_handling"
            elif first is not None and at == first or missing:
                status = "unverified_chronology"
        allocations[enquiry_id] = {"status": status, "arm": arm, "block": block, "at": at, "refs": refs}
        if status != "valid":
            problems[status] += 1

    roster = defaultdict(Counter)
    for item in allocations.values():
        if item["status"] in {"valid", "post_handling", "unverified_chronology"}:
            roster[item["block"]][item["arm"]] += 1  # the full roster, whatever happened afterwards
    missing = [enquiry_id for enquiry_id, enquiry in enquiries_by_id.items()
               if enquiry_id not in allocations and _is_population_root(data, enquiry, population_types, window)]
    problems["missing_allocation"] = len(missing)
    gaps = roster_period_gaps(data, enquiries_by_id, population_types, window)
    if gaps:
        problems["roster_period_gap"] = len(gaps)
    return allocations, roster, problems, missing, gaps


def _could_unbalance(experiment, roster, blocks, number):
    """Whether this many more enquiries in a single group would fail the check of the planned probabilities."""
    flagged = {row["block"] for row in blocks if row["flagged"]}
    for block in experiment.get("blocks") or ():
        name = block.get("block_id")
        for arm in block.get("probabilities") or ():
            more = {**roster, name: roster.get(name, Counter()) + Counter({arm: number})}
            if any(row["flagged"] and row["block"] not in flagged for row in allocation_blocks(experiment, more)):
                return True
    return False


GAP_ALPHA = 0.001
MIN_ROOTS_FOR_GAP_CHECK = 20


def roster_period_gaps(data, enquiries_by_id, population_types, window):
    """Runs of whole days in the enrolment window with no in-scope enquiries, at an implausible length.

    The roster can only cover the experiment if the export covers its enrolment window. Days are
    counted in UTC over the window, limited to the export's study period and data cutoff. A run of
    empty days is flagged when, at the observed daily rate, a Poisson count of zero over that run
    has probability below 0.001 divided by the number of days (exp(-rate * L) < alpha / days).
    """
    if window is None:
        return []
    start, end = window
    period = data.metadata.get("study_period")
    if isinstance(period, (list, tuple)) and len(period) == 2:
        bounds = [data.time("export_metadata", value) for value in period]
        if bounds[0] is not None and bounds[0] > start:
            start = bounds[0]
        if bounds[1] is not None and bounds[1] < end:
            end = bounds[1]
    cutoff = getattr(data, "cutoff", None)
    if cutoff is not None and cutoff < end:
        end = cutoff
    if end <= start:
        return []
    first_day, last_day = start.date(), (end - timedelta(microseconds=1)).date()
    days = (last_day - first_day).days + 1
    counts = Counter()
    for enquiry in enquiries_by_id.values():
        if _is_population_root(data, enquiry, population_types, window):
            received = data.time("enquiries", enquiry.get("received_at"))
            if start <= received < end:
                counts[received.date()] += 1
    total = sum(counts.values())
    if total < MIN_ROOTS_FOR_GAP_CHECK:
        return []
    rate = total / days
    limit = math.log(days / GAP_ALPHA)
    gaps, run = [], []
    for offset in range(days + 1):
        day = first_day + timedelta(days=offset) if offset < days else None
        if day is not None and counts.get(day, 0) == 0:
            run.append(day)
            continue
        if run and rate * len(run) > limit:
            gaps.append({"first_day": run[0].isoformat(), "last_day": run[-1].isoformat(), "days": len(run),
                         "expected_enquiries": round(rate * len(run), 1)})
        run = []
    return gaps


def _is_population_root(data, enquiry, population_types, window):
    if enquiry.get("contact_relation") == "continuation":
        return False
    received = data.time("enquiries", enquiry.get("received_at"))
    return ((not population_types or enquiry.get("enquiry_type") in population_types)
            and received is not None and window is not None and window[0] <= received < window[1])


def reference_allocation(row):
    return f"allocations.csv#{row.get('allocation_id')}"


def allocation_blocks(experiment, roster):
    """Expected versus observed counts per block with a multiplicity-adjusted flag."""
    rows = []
    for block in experiment.get("blocks") or ():
        planned = {arm: _decimal(value) for arm, value in (block.get("probabilities") or {}).items()}
        observed = {arm: roster.get(block.get("block_id"), Counter()).get(arm, 0) for arm in planned}
        n = sum(observed.values())
        valid = None not in planned.values() and abs(sum(planned.values(), Decimal(0)) - 1) <= Decimal("1e-9")
        test, p_value = allocation_test(observed, planned) if valid else ("invalid_probabilities", None)
        rows.append({"block": block.get("block_id"), "region": block.get("region"),
                     "planned": {arm: str(value) if value is not None else None for arm, value in planned.items()},
                     "observed": observed,
                     "expected": {arm: (n * float(value) if value is not None else None) for arm, value in planned.items()},
                     "test": test, "p_value": p_value})
    tested = sum(row["p_value"] is not None for row in rows)
    threshold = ALLOCATION_ALPHA / tested if tested else ALLOCATION_ALPHA
    explained = {item.get("block_id") for item in experiment.get("explained_discrepancies") or ()
                 if isinstance(item, dict) and item.get("review_ref")}
    for row in rows:
        row["adjusted_threshold"] = threshold
        row["flagged"] = row["p_value"] is not None and row["p_value"] < threshold
        row["explained"] = row["flagged"] and row["block"] in explained
    return rows


# ---------------------------------------------------------------- metrics on the pair population


def _binary_value(row, metric):
    field, target = BINARY_METRICS[metric]
    if field == "outcome":
        state = row["outcome"]["state"]
        return None if state == "unknown" else state == target
    value = row.get(field)
    return None if value is None else value is target


def _continuous_value(row, metric):
    value = row.get(CONTINUOUS_METRICS[metric])
    if value is None:
        return None
    return value / 60 if metric == "human_minutes_per_request" else value


def binary_summary(rows, metric):
    n = len(rows)
    true = sum(_binary_value(row, metric) is True for row in rows)
    unknown = sum(_binary_value(row, metric) is None for row in rows)
    assessable = n - unknown
    return {"n": n, "true": true, "unknown": unknown, "assessable": assessable,
            "verified_rate": true / n if n else None,
            "assessable_rate": true / assessable if assessable else None,
            "unknown_range": [true / n, (true + unknown) / n] if n else None,
            "coverage": assessable / n if n else None}


def _difference(left, right):
    """Candidate minus comparator on verified rates, with the unknown-compatible range."""
    if not left["n"] or not right["n"]:
        return None, None
    point = right["verified_rate"] - left["verified_rate"]
    low = right["unknown_range"][0] - left["unknown_range"][1]
    high = right["unknown_range"][1] - left["unknown_range"][0]
    return point, [low, high]


def _customer_totals(rows_by_arm, customers, value):
    totals = np.zeros((len(customers), 4))
    for index, rows in enumerate(rows_by_arm):
        for row in rows:
            v = value(row)
            if v is None:
                continue
            totals[customers[row["customer_id"]], 2 * index] += v
            totals[customers[row["customer_id"]], 2 * index + 1] += 1
    return totals


def pair_metrics(left, right, config, *, estimate_intervals, arms=("comparator", "candidate")):
    """Per-metric rates, ranges and labelled intervals, using one shared set of customer draws.

    Every measure except the main one gets a wider interval (``confidence_for``).
    """
    customers = {c: i for i, c in enumerate(sorted({row["customer_id"] for row in left + right}))}
    minimum = config["minimum_customers_per_arm_for_interval"]
    clusters = [len({row["customer_id"] for row in rows}) for rows in (left, right)]
    columns, specs = [], []
    for metric in BINARY_METRICS:
        # Verified rate over all eligible: unknown counts as not verified (0) and stays in n.
        columns.append(_customer_totals((left, right), customers,
                                        lambda row, m=metric: 1.0 if _binary_value(row, m) is True else 0.0))
        specs.append(metric)
    for metric in CONTINUOUS_METRICS:
        columns.append(_customer_totals((left, right), customers, lambda row, m=metric: _continuous_value(row, m)))
        specs.append(metric)
    # The same rates among the enquiries whose result is known. An unknown one leaves both counts.
    columns += [_customer_totals((left, right), customers, lambda row, m=metric: _binary_value(row, m)) for metric in BINARY_METRICS]
    samples = None
    if estimate_intervals and customers and min(clusters) >= minimum:
        samples = resample_totals(np.hstack(columns), config["bootstrap_resamples"], config["bootstrap_seed"])

    def estimated(index, point, unknown_range, statistic):
        """A difference with its interval, or the reason why it has none."""
        interval, status, reason = None, "estimated", None
        if point is None:
            status, reason = "not_estimated", "missing_metric"
        elif not estimate_intervals:
            status, reason = "not_estimated", "design_not_decision_grade"
        elif min(clusters) < minimum:
            status, reason = "too_few_units", f"fewer than {minimum} independent customers in an arm"
        else:
            confidence = confidence_for(specs[index % len(specs)], config)  # the known-result rates follow in the same order
            bounds, valid, problem = interval_from_samples(samples[:, 4 * index:4 * index + 4], confidence)
            if bounds is None:
                status = "insufficient_variation" if problem == "degenerate_resamples" else "too_few_units"
                reason = problem
            else:
                interval = {"statistic": statistic, "lower": bounds[0], "upper": bounds[1],
                            "confidence": confidence, "method": BOOTSTRAP_METHOD,
                            "seed": config["bootstrap_seed"], "valid_resamples": valid,
                            "requested_resamples": config["bootstrap_resamples"],
                            "batch_cap_bytes": 64 * 1024**2, "shared_draws": True}
        return {"point": point, "unknown_range": unknown_range, "interval": interval,
                "precision_status": status, "precision_reason": reason, "statistic": statistic}

    output = {}
    for index, metric in enumerate(specs):
        known = None
        if metric in BINARY_METRICS:
            a, b = binary_summary(left, metric), binary_summary(right, metric)
            point, unknown_range = _difference(a, b)
            first, second = arms
            entry = {"verified_rate": {first: a["verified_rate"], second: b["verified_rate"]},
                     "assessable_rate": {first: a["assessable_rate"], second: b["assessable_rate"]},
                     "unknown_range": {first: a["unknown_range"], second: b["unknown_range"]},
                     "coverage": {first: a["coverage"], second: b["coverage"]},
                     "counts": {first: {k: a[k] for k in ("n", "true", "unknown")},
                                second: {k: b[k] for k in ("n", "true", "unknown")}},
                     "unit": "proportion",
                     "assessable_difference": (b["assessable_rate"] - a["assessable_rate"]
                                               if a["assessable_rate"] is not None and b["assessable_rate"] is not None
                                               else None)}
            statistic = "difference in verified rate over all eligible enquiries (candidate minus comparator)"
            known = estimated(len(specs) + index, entry["assessable_difference"], None,
                              "difference in rate among enquiries with a known result (candidate minus comparator)")
            entry["known_difference"] = {**known, "assumption": coverage.ASSUMPTION,
                                         "tipping_point": coverage.tipping_point(metric, arms, (a, b))}
        else:
            values = [[_continuous_value(row, metric) for row in rows] for rows in (left, right)]
            measured = [[v for v in vs if v is not None] for vs in values]
            means = [sum(vs) / len(vs) if vs else None for vs in measured]
            point = means[1] - means[0] if None not in means else None
            unknown_range = None
            first, second = arms
            entry = {"mean_among_assessable": {first: means[0], second: means[1]},
                     "coverage": {first: len(measured[0]) / len(left) if left else None,
                                  second: len(measured[1]) / len(right) if right else None},
                     "unit": "minutes per enquiry" if metric == "human_minutes_per_request" else "currency per enquiry"}
            statistic = "difference in mean among enquiries with complete evidence (candidate minus comparator)"
        entry["main_measure"] = metric == config["main_measure"]
        entry["difference"] = estimated(index, point, unknown_range, statistic)
        entry["coverage_gap"] = coverage.gap(entry["coverage"][first], entry["coverage"][second], config["coverage_gap_limit"])
        entry["conclusion"] = coverage.conclusion(entry["difference"], known, entry["coverage_gap"]["flagged"])
        output[metric] = entry
    return output, clusters


def safety_assessment(left, right, confidence, arms=("comparator", "candidate")):
    """Exact one-sided bounds per arm. Unknown critical status counts toward risk; unknown service
    counts against the minimum-service bound. Dependence (repeated customers) leaves a gap."""
    names, arms, gaps = arms, {}, []
    pair_customers = Counter(row["customer_id"] for row in left + right)
    if any(count > 1 for count in pair_customers.values()):
        gaps.append("Repeated customers across the pair make enquiries dependent; the exact bound needs one "
                    "enquiry per customer.")
    for name, rows in zip(names, (left, right)):
        n = len(rows)
        critical = sum(row.get("initial_failure") is True for row in rows)
        unknown = sum(row.get("initial_failure") is None for row in rows)
        served = sum(row["outcome"]["state"] == "resolved" for row in rows)
        customers = Counter(row["customer_id"] for row in rows)
        dependent = any(pair_customers[customer] > 1 for customer in customers)
        if n == 0:
            gaps.append(f"{name}: no eligible enquiries")
        arms[name] = {"critical_failures": critical, "unknown": unknown, "n": n,
                      "upper_bound": upper_binomial_bound(critical + unknown, n, confidence) if n and not dependent else None,
                      "verified_service": served,
                      "min_service_lower_bound": lower_binomial_bound(served, n, confidence) if n and not dependent else None,
                      "independent_units": len(customers)}
    return {"confidence": confidence, "sided": "one", "method": "exact_binomial_upper",
            "status": "gap" if gaps else "assessed", "gaps": gaps, "template_note": SAFETY_TEMPLATE_NOTE,
            "arms": arms}


# ---------------------------------------------------------------- record assembly


def _comparison_id(experiment_id, comparator, candidate, scope):
    payload = json.dumps({"experiment_id": experiment_id, "comparator": comparator, "candidate": candidate,
                          "scope": scope}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def _actual_handling(verifier, rows):
    breakdown = {"actual_config": Counter(), "handoffs": 0, "overrides": 0}
    for row in rows:
        enquiry_id = row["root_enquiry_id"]
        runs = verifier.runs.get(enquiry_id, ())
        versions = sorted({run.get("agent_version") for run in runs if run.get("agent_version")})
        breakdown["actual_config"][",".join(versions) if versions else "human_only"] += 1
        breakdown["handoffs"] += any(run.get("handoff_flag") in (True, "true") for run in runs)
        expected_ai = row["assigned_arm"] != "human_baseline"
        crossed = (expected_ai and row["assigned_arm"] not in versions) or (not expected_ai and versions)
        breakdown["overrides"] += bool(crossed)
    return {**breakdown, "actual_config": dict(breakdown["actual_config"])}


def _relevant_rollout_overrides(data, comparator, candidate, window):
    """Rollout records that could change this pair's evidence: regional or non-random rules for the
    pair's policies effective inside the enrolment window. Earlier, superseded records are ignored."""
    reasons = []
    for row in data.tables.get("rollout_log", ()):
        if row.get("agent_version") not in {comparator, candidate}:
            continue
        day = data.time("export_metadata", f"{row.get('date')}T00:00:00+00:00") if row.get("date") else None
        if window is None or day is None or not window[0] <= day < window[1]:
            continue
        if row.get("region"):
            reasons.append({"code": "regional_override",
                            "detail": f"Regional rollout record for {row['agent_version']} in {row['region']} "
                                      f"on {row['date']} applies inside the enrolment window.",
                            "ref": reference_rollout(row)})
        elif row.get("arm_assignment_rule") not in (None, "", "random_by_enquiry"):
            reasons.append({"code": "nonrandom_rollout_rule",
                            "detail": f"Rollout rule {row['arm_assignment_rule']} for {row['agent_version']} "
                                      f"applies inside the enrolment window.", "ref": reference_rollout(row)})
    return reasons


def reference_rollout(row):
    return f"rollout_log.csv#{row.get('date')}|{row.get('agent_version')}|{row.get('region') or ''}"


def build_comparison_record(verifier, episodes, config, comparator, candidate, *, experiment_id=None,
                            legacy_status=None):
    data = verifier.data
    days = config["comparison_followup_days"]
    safety_confidence = config.get("safety_confidence", DEFAULT_SAFETY_CONFIDENCE)
    reasons = []

    def reason(code, detail):
        reasons.append({"code": code, "detail": detail})

    experiment, missing = select_experiment(data, comparator, candidate, experiment_id)
    enquiries_by_id = {row["enquiry_id"]: row for row in data.tables.get("enquiries", ())}
    status = "descriptive"
    design_valid = False
    blocks, allocations, roster, problems, missing_ids, period_gaps = [], {}, {}, Counter(), [], []
    window = None
    refs, follow_ups = [], []

    if experiment is None:
        reason(missing, {
            "no_experiment_manifest": "No experiment manifest was supplied; the dataset-wide assignment fields can "
                                      "describe this pair but cannot make it decision-grade.",
            "invalid_experiment_manifest": "The experiment manifest is not a supported experiment-1.0 document.",
            "pair_not_in_active_experiment": "No active experiment declares both policies.",
            "ambiguous_experiment": "Several active experiments declare both policies; name the experiment.",
        }[missing])
        population = [row for row in episodes if row["eligible"] and row["assigned_arm"] in {comparator, candidate}]
        left = [row for row in population if row["assigned_arm"] == comparator]
        right = [row for row in population if row["assigned_arm"] == candidate]
        scope = {"population": "Eligible roots from the dataset-wide assignment fields (legacy, descriptive).",
                 "enrolment_window": data.metadata.get("study_period"), "checkpoint_days": days, "unit": "enquiry"}
        excluded = Counter(r for row in episodes if row["assigned_arm"] in {comparator, candidate}
                           for r in row["exclusion_reasons"])
        assigned = Counter(row["assigned_arm"] for row in episodes if row["assigned_arm"] in {comparator, candidate})
    else:
        experiment_id = experiment.get("experiment_id")
        refs.append(f"experiment_manifest.json#{experiment_id}")
        window = _window(data, experiment.get("enrolment_window"))
        assignment = experiment.get("assignment") or {}
        declared = _declared_arms(experiment)
        if (assignment.get("mechanism") != SUPPORTED_MECHANISM or assignment.get("unit") != "enquiry"
                or assignment.get("concurrent") is not True):
            reason("unsupported_design", "Only a concurrent fixed-probability enquiry-level randomization is "
                                         "supported for decision-grade attribution.")
        if window is None:
            reason("invalid_enrolment_window", "The enrolment window is missing or invalid.")
        if experiment.get("follow_up_days") not in (None, days):
            reason("follow_up_differs", f"The manifest declares {experiment.get('follow_up_days')} follow-up days; "
                                        f"this comparison uses {days}.")
        if any(block.get("region") for block in experiment.get("blocks") or ()):
            reason("regional_override", "A regional allocation block applies; its estimator is not validated.")
        probability_vectors = {json.dumps(block.get("probabilities"), sort_keys=True)
                               for block in experiment.get("blocks") or ()}
        if len(probability_vectors) > 1:
            reason("changing_allocation_probabilities",
                   "Allocation probabilities change across blocks; the unadjusted estimator is not validated.")
        for block in experiment.get("blocks") or ():
            planned = block.get("probabilities") or {}
            if set(planned) != set(declared):
                reason("incomplete_probabilities", f"Block {block.get('block_id')} does not give a probability "
                                                   "for every declared arm.")
        for item in _relevant_rollout_overrides(data, comparator, candidate, window):
            reasons.append(item)

        allocations, roster, problems, missing_ids, period_gaps = reconcile_allocations(
            data, verifier, experiment, enquiries_by_id)
        # A contact that may follow up on an earlier enquiry needs no group of its own. It widens the results instead.
        unplaced = {row["root_enquiry_id"]: row["assignment_at"] for row in episodes if POSSIBLE_FOLLOW_UP in row["exclusion_reasons"]}
        follow_ups = [enquiry_id for enquiry_id in missing_ids if enquiry_id in unplaced]
        missing_ids = [enquiry_id for enquiry_id in missing_ids if enquiry_id not in unplaced]
        problems["missing_allocation"] = len(missing_ids)
        blocks = allocation_blocks(experiment, roster)
        # Without any assignment such a contact could also be an enquiry that the list of groups forgot.
        forgotten = sum(unplaced[enquiry_id] is None for enquiry_id in follow_ups)
        if forgotten and _could_unbalance(experiment, roster, blocks, forgotten):
            reason("too_many_contacts_without_a_group",
                   f"{forgotten} contacts have no group. They may follow up on earlier enquiries. If the list of groups "
                   "forgot them instead, the groups would no longer fit the planned probabilities.")
        for row in blocks:
            if row["test"] == "invalid_probabilities":
                reason("incomplete_probabilities", f"Block {row['block']} probabilities do not sum to one.")
            elif row["test"] == "insufficient":
                reason("allocation_diagnostic_insufficient",
                       f"Block {row['block']} has too few allocations for the count diagnostic.")
        unexplained = [row for row in blocks if row["flagged"] and not row["explained"]]
        explained = [row for row in blocks if row["flagged"] and row["explained"]]
        for row in unexplained:
            reason("allocation_mismatch", f"Block {row['block']} allocations differ from the planned probabilities "
                                          f"(p={row['p_value']:.3g} < {row['adjusted_threshold']:.3g}).")
        for row in explained:
            reason("allocation_mismatch_explained", f"Block {row['block']} mismatch has a recorded explanation; "
                                                    "it stays descriptive.")
        # Roster coverage: every eligible original enquiry in the window has one allocation dated inside
        # the window, and no whole period is missing. These block unless a reviewed explanation names them.
        explained_codes = {item.get("code") for item in experiment.get("explained_discrepancies") or ()
                           if isinstance(item, dict) and item.get("code") and item.get("review_ref")}
        uncovered = []
        gap_text = ", ".join(f"{gap['first_day']} to {gap['last_day']}" for gap in period_gaps[:5])
        for code, detail in (
            ("missing_allocation", "Eligible enquiries received in the enrolment window have no allocation record."),
            ("allocation_outside_window", "Allocations are dated outside the declared enrolment window."),
            ("roster_period_gap", f"Whole days of the enrolment window have no in-scope enquiries ({gap_text})."),
        ):
            if not problems.get(code):
                continue
            if code in explained_codes:
                reason(f"{code}_explained", f"{detail} Count {problems[code]}; a reviewed explanation is recorded, "
                                            "so the comparison stays descriptive.")
            else:
                reason(code, f"{detail} Count {problems[code]}; the roster does not cover the declared experiment.")
                uncovered.append(code)
        for code, detail in (
            ("conflicting_assignment", "An enquiry has allocation records naming different policies or blocks."),
            ("post_handling", "An assignment was recorded after the first treatment-relevant event."),
            ("unverified_chronology", "The order of assignment and first handling cannot be established."),
            ("undeclared_arm_or_block", "An allocation names a policy or block the manifest does not declare."),
        ):
            if problems.get(code):
                reason(code, f"{detail} ({problems[code]})")

        # Pair population: in-scope roots with complete follow-up, allocated validly to this pair.
        population = []
        excluded = Counter()
        for row in episodes:
            allocation = allocations.get(row["root_enquiry_id"])
            if allocation is None:
                continue
            if allocation["arm"] not in {comparator, candidate}:
                continue  # another declared arm: part of the roster, not of this pair
            other = [r for r in row["exclusion_reasons"] if r not in ASSIGNMENT_REASONS]
            if allocation["status"] != "valid":
                excluded[allocation["status"]] += 1
                continue
            if other:
                excluded.update(other)
                continue
            population.append({**row, "assigned_arm": allocation["arm"], "allocation_refs": allocation["refs"]})
        left = [row for row in population if row["assigned_arm"] == comparator]
        right = [row for row in population if row["assigned_arm"] == candidate]
        assigned = Counter(item["arm"] for item in allocations.values() if item.get("arm") in set(declared))
        scope = {"population": (experiment.get("eligible_population") or {}).get(
                     "description", "Eligible population declared in the experiment manifest."),
                 "enrolment_window": experiment.get("enrolment_window"), "checkpoint_days": days, "unit": "enquiry"}
        refs.extend(ref for row in population for ref in row["allocation_refs"][:1])
        design_valid = not [r for r in reasons if r["code"] not in {"allocation_diagnostic_insufficient"}]
        status = "blocked" if unexplained or uncovered else "descriptive"

    clusters = [len({row["customer_id"] for row in rows}) for rows in (left, right)]
    minimum = config["minimum_customers_per_arm_for_interval"]
    if experiment is not None and design_valid:
        if not left or not right:
            reason("missing_comparison_arm", "An arm has no eligible enquiries.")
        elif min(clusters) < minimum:
            reason("insufficient_independent_units",
                   f"Each arm needs at least {minimum} independent customers; found {clusters}.")
        else:
            status = "decision_grade"
    metrics, _ = pair_metrics(left, right, config, estimate_intervals=status == "decision_grade",
                              arms=(comparator, candidate))
    crossovers = _actual_handling(verifier, left + right)
    record = {
        "schema_version": SCHEMA_VERSION,
        "comparison_id": _comparison_id(experiment_id, comparator, candidate, scope),
        "experiment_id": experiment_id,
        "comparator": comparator, "candidate": candidate,
        "scope": scope,
        "validation": {"status": status, "design_valid": design_valid, "reasons": reasons,
                       "evidence_coverage": {metric: values.get("coverage") for metric, values in metrics.items()},
                       "statistical_precision": {metric: values["difference"]["precision_status"]
                                                 for metric, values in metrics.items()}},
        "allocation": {"blocks": blocks, "roster_complete": experiment is not None and not missing_ids
                       and not problems.get("conflicting_assignment")
                       and not problems.get("allocation_outside_window") and not period_gaps,
                       "period_gaps": period_gaps,
                       "problems": dict(problems), "missing_allocation_ids": sorted(missing_ids)[:200],
                       **({"possible_follow_up_ids": sorted(follow_ups)} if follow_ups else {})},
        "counts": {"assigned": dict(assigned), "eligible": {comparator: len(left), candidate: len(right)},
                   "excluded": dict(excluded), "crossovers": crossovers["overrides"],
                   "independent_customers": {comparator: clusters[0], candidate: clusters[1]}},
        "handling_breakdown": {
            comparator: _actual_handling(verifier, left), candidate: _actual_handling(verifier, right),
            "note": "Assigned groups are kept intact (fallbacks, human rescues and crossovers stay in their "
                    "assigned group). The comparison estimates the assigned policy package.",
        },
        "metrics": metrics,
        "coverage_warnings": coverage.warnings(metrics, (comparator, candidate), config["unknown_outcome_limit"]),
        "safety": safety_assessment(left, right, safety_confidence, arms=(comparator, candidate)),
        "legacy_comparison_status": legacy_status,
        "refs": refs[:500],
        "population_ids": {comparator: sorted(row["root_enquiry_id"] for row in left),
                           candidate: sorted(row["root_enquiry_id"] for row in right)},
    }
    return record


def build_comparison_records(verifier, episodes, config, legacy_status=None):
    """One record per configured pair (from the active experiment when a manifest is supplied)."""
    return [build_comparison_record(verifier, episodes, config, comparator, candidate, legacy_status=legacy_status)
            for comparator, candidate in config["comparison_pairs"]]


def get_comparison(analysis, comparator, candidate, experiment_id=None):
    """The comparison record for an exact pair (and experiment, when given), or None."""
    for record in analysis.get("comparison_records") or ():
        if (record["comparator"] == comparator and record["candidate"] == candidate
                and (experiment_id is None or record["experiment_id"] == experiment_id)):
            return record
    return None
