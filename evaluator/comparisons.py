"""Estimate assigned-policy differences and document design limitations."""

from collections import Counter, defaultdict
from datetime import date
from math import fsum, isclose

import numpy as np


METRICS = {
    "verified_resolution_rate": ("percentage points", 100),
    "first_answer_accuracy": ("percentage points", 100),
    "critical_initial_failure_rate": ("percentage points", 100),
    "human_minutes_per_request": ("minutes/request", 1),
    "cost_per_request": (None, 1),
}


# The company names one of these as the main measure before the results are seen ("outcome" in its criteria document).
MAIN_MEASURES = {"verified_resolution_rate": "enquiries proven solved", "first_answer_accuracy": "right first answers"}


def confidence_for(metric, config):
    """How sure the interval of one measure must be before a difference counts.

    The main measure keeps the confidence level. The others share its risk equally (Bonferroni), so that the chance of any
    false difference among all of them together stays as small as for one.
    """
    level = config["confidence_level"]
    return level if metric == config["main_measure"] else 1 - (1 - level) / (len(METRICS) - 1)


def percent(level):
    return f"{round(level * 100, 2):g}%"


def interval_rule(config):
    """The rule as one sentence for a person, or None for an analysis from before the rule."""
    if "main_measure" not in config:
        return None
    main, other = (percent(confidence_for(metric, config)) for metric in (config["main_measure"], None))
    return (f"The main measure is the share of {MAIN_MEASURES[config['main_measure']]}. A difference in it counts if the {main} interval "
            f"excludes zero. In each of the {len(METRICS) - 1} other measures it needs the {other} interval, because among many measures one differs by chance.")


MAX_BATCH_BYTES = 64 * 1024**2  # cap on one batch of the customer weight matrix
BOOTSTRAP_METHOD = "customer_cluster_bootstrap"


def cluster_weights(n_clusters, n_resamples, seed):
    """Full weight matrix (legacy helper, kept for compatibility on small inputs)."""
    return np.random.default_rng(seed).multinomial(n_clusters, np.full(n_clusters, 1 / n_clusters), size=n_resamples)


def batch_rows(n_clusters):
    """Rows per batch so that one int64 weight batch stays within MAX_BATCH_BYTES."""
    return max(1, MAX_BATCH_BYTES // (8 * max(1, n_clusters)))


def cluster_weight_batches(n_clusters, n_resamples, seed):
    """Yield the same multinomial draws as ``cluster_weights`` in bounded batches.

    The draws come from one seeded generator in order, so the concatenated batches equal
    the single full matrix exactly while never holding more than one batch in memory.
    """
    rng = np.random.default_rng(seed)
    probabilities = np.full(n_clusters, 1 / n_clusters)
    size = batch_rows(n_clusters)
    done = 0
    while done < n_resamples:
        rows = min(size, n_resamples - done)
        yield rng.multinomial(n_clusters, probabilities, size=rows)
        done += rows


def resample_totals(totals, n_resamples, seed):
    """Resampled column sums of per-customer totals, drawn once and shared by every column.

    ``totals`` has one row per customer (accumulated once) and one column per quantity, so
    outcomes and costs evaluated jointly use the same customer draws.
    """
    totals = np.asarray(totals, dtype=float)
    parts = [weights @ totals for weights in cluster_weight_batches(len(totals), n_resamples, seed)]
    return np.vstack(parts) if parts else np.zeros((0, totals.shape[1]))


def percentile_difference(totals, weights, confidence):
    return interval_from_samples(weights @ totals, confidence)


def interval_from_samples(samples, confidence):
    usable = (samples[:, 1] > 0) & (samples[:, 3] > 0)
    values = samples[usable]
    if len(values) < 0.95 * len(samples):
        return None, len(values), "unstable_resamples"
    differences = values[:, 2] / values[:, 3] - values[:, 0] / values[:, 1]
    if np.ptp(differences) <= 1e-12:
        return None, len(values), "degenerate_resamples"
    tail = (1 - confidence) / 2
    return np.quantile(differences, [tail, 1 - tail]).tolist(), len(values), None


def _value(row, metric):
    if metric == "verified_resolution_rate":
        return int(row["outcome"]["state"] == "resolved")
    if metric == "first_answer_accuracy":
        return row.get("first_answer_correct")
    if metric == "critical_initial_failure_rate":
        return row.get("initial_failure")
    if metric == "human_minutes_per_request":
        seconds = row["active_seconds"]
        return seconds / 60 if seconds is not None else None
    return row["total_cost"]


def _metric_totals(metric, left, right, customers, scale):
    """Per-customer [comparator sum, comparator n, treatment sum, treatment n] for one metric."""
    totals = np.zeros((len(customers), 4))
    cluster_counts = []
    for index, rows in enumerate((left, right)):
        represented = set()
        for row in rows:
            value = _value(row, metric)
            if value is None:
                continue
            customer = row["customer_id"]
            represented.add(customer)
            location = customers[customer]
            totals[location, index * 2] += value * scale
            totals[location, index * 2 + 1] += 1
        cluster_counts.append(len(represented))
    return totals, cluster_counts


def _estimate(metric, comparator, treatment, left, right, groups, customers, samples, config, status, currency,
              totals=None, cluster_counts=None):
    unit, scale = METRICS[metric]
    base = groups[comparator][metric]
    ai = groups[treatment][metric]
    bounds = None
    if metric == "verified_resolution_rate" and base["bounds"] and ai["bounds"]:
        bounds = [(ai["bounds"][0] - base["bounds"][1]) * scale, (ai["bounds"][1] - base["bounds"][0]) * scale]
    delta = ((ai["value"] - base["value"]) * scale
             if base["value"] is not None and ai["value"] is not None else None)
    interval = None
    resamples = 0
    reason = None
    if totals is None:
        totals, cluster_counts = _metric_totals(metric, left, right, customers, scale)
    if delta is None:
        reason = "missing_or_incomplete_metric"
    elif status != "randomized_assignment":
        reason = status
    elif samples is None or min(cluster_counts) < config["minimum_customers_per_arm_for_interval"]:
        reason = "too_few_assessable_customers"
    else:
        interval, resamples, reason = interval_from_samples(samples, confidence_for(metric, config))
    complete = base["coverage"] == ai["coverage"] == 1
    if metric == "verified_resolution_rate":
        complete = complete and bounds is not None and abs(bounds[1] - bounds[0]) < 1e-12
    estimates_inputs = bool(base.get("estimated_requests") or ai.get("estimated_requests"))
    return {
        "estimate": delta, "unit": unit or currency, "interval": interval, "identification_bounds": bounds,
        "status": "unavailable" if delta is None else "estimated_inputs" if estimates_inputs else "observed_difference",
        "reason": reason, "cluster_counts": cluster_counts, "valid_resamples": resamples,
        "interval_method": "pooled_customer_cluster_percentile" if interval is not None else None,
        "confidence_level": confidence_for(metric, config) if interval is not None else None,
        "main_measure": metric == config["main_measure"],
        "comparator_n": base["population"], "treatment_n": ai["population"],
        "coverage": [base["coverage"], ai["coverage"]],
        "causal_interpretation": bool(complete and not estimates_inputs and interval is not None),
        "interpretation_limit": ("Unknown outcomes widen the range for underlying resolution."
                                 if metric == "verified_resolution_rate" and bounds and bounds[1] > bounds[0] + 1e-12
                                 else "The cost includes modeled allocations." if estimates_inputs
                                 else "The metric has incomplete evidence coverage." if delta is not None and not complete
                                 else None),
    }


def compare(groups, group_rows, status, config, ledger):
    output = []
    rate = ledger.get("labor_rate_per_hour")
    currency = ledger.get("currency")
    for comparator, treatment in config["comparison_pairs"]:
        left, right = group_rows[comparator], group_rows[treatment]
        customers = {customer: i for i, customer in enumerate(sorted({row["customer_id"] for row in left + right}))}
        # Accumulate per-customer totals once for every metric, then draw the customers once
        # (in bounded batches) and share those draws across outcomes and costs.
        prepared = {metric: _metric_totals(metric, left, right, customers, METRICS[metric][1]) for metric in METRICS}
        samples = None
        if status == "randomized_assignment" and len(customers) >= config["minimum_customers_per_arm_for_interval"]:
            joint = np.hstack([prepared[metric][0] for metric in METRICS])
            samples = resample_totals(joint, config["bootstrap_resamples"], config["bootstrap_seed"])
        metrics = {
            metric: _estimate(metric, comparator, treatment, left, right, groups, customers,
                              samples[:, 4 * index:4 * index + 4] if samples is not None else None,
                              config, status, currency, *prepared[metric])
            for index, metric in enumerate(METRICS)
        }
        work = metrics["human_minutes_per_request"]
        capacity = -work["estimate"] * 1000 / 60 if work["estimate"] is not None else None
        output.append({
            "comparator": comparator, "treatment": treatment,
            "status": status if left and right else "missing_comparison_arm",
            "reason": (None if status == "randomized_assignment" and left and right else
                       "An arm has no eligible roots." if not left or not right else
                       "Recorded assignment does not support a randomized comparison."),
            "comparator_n": len(left), "treatment_n": len(right), "metrics": metrics,
            "capacity_hours_per_1000": capacity,
            "capacity_resource_value_per_1000": capacity * rate if capacity is not None and rate is not None else None,
            "capacity_status": ("randomized_estimate" if work["causal_interpretation"] else
                                "descriptive" if capacity is not None else "unavailable"),
            "capacity_interval": ([-work["interval"][1] * 1000 / 60, -work["interval"][0] * 1000 / 60]
                                  if work["interval"] else None),
        })
    return output


def apply_validated_status(comparisons, records):
    """Bind each legacy dataset-wide comparison to the pair's validated comparison record.

    The legacy comparison uses the dataset-wide assignment fields. It may be read causally only when the
    validated record for the same pair (comparison-1.0, built from the experiment manifest and the
    allocation roster) is decision-grade. Otherwise every metric is marked descriptive and the record's
    status and reasons are carried, so no summary can show a causal reading the record does not support.
    Legacy keys are kept; the added keys are ``validated_status``, ``validated_reasons``,
    ``comparison_id`` and, per metric, ``validated_status``.
    """
    by_pair = {(record.get("comparator"), record.get("candidate")): record for record in records or ()}
    for comparison in comparisons:
        record = by_pair.get((comparison["comparator"], comparison["treatment"]))
        if record is None:
            status, reasons, comparison_id = "descriptive", [{
                "code": "no_comparison_record",
                "detail": "No validated comparison record exists for this pair."}], None
        else:
            validation = record.get("validation") or {}
            status, reasons = validation.get("status", "descriptive"), list(validation.get("reasons") or ())
            comparison_id = record.get("comparison_id")
        comparison.update(validated_status=status, validated_reasons=reasons, comparison_id=comparison_id)
        if status == "decision_grade":
            for metric in comparison["metrics"].values():
                metric["validated_status"] = status
            continue
        codes = ", ".join(reason.get("code", "") for reason in reasons) or "no reason recorded"
        note = f"Validated comparison record is {status.replace('_', ' ')} ({codes}); shown as descriptive."
        comparison["reason"] = f"{note} {comparison['reason']}" if comparison.get("reason") else note
        for metric in comparison["metrics"].values():
            metric["causal_interpretation"] = False
            metric["validated_status"] = status
            if metric.get("estimate") is not None:
                metric["interpretation_limit"] = " ".join(
                    part for part in (metric.get("interpretation_limit"), note) if part)
        if comparison.get("capacity_status") == "randomized_estimate":
            comparison["capacity_status"] = "descriptive"
    return comparisons


def _randomization_limit(rollout, eligible):
    dates = [date.fromisoformat(row["assignment_at"][:10]) for row in eligible]
    start, end = min(dates), max(dates)
    schedules = {row["assigned_arm"]: {} for row in eligible}
    for record in rollout:
        arm = record["agent_version"]
        if arm not in schedules or record.get("region"):
            continue
        try:
            day = date.fromisoformat(record["date"])
        except (ValueError, TypeError):
            return "A rollout effective date is invalid."
        schedules[arm][day] = record
    documented_shares = []
    for schedule in schedules.values():
        initial_date = max((day for day in schedule if day <= start), default=None)
        if initial_date is None:
            return "Each compared policy needs a concurrent allocation record from the first eligible assignment."
        shares = set()
        effective_records = [schedule[day] for day in schedule if initial_date <= day <= end]
        for record in effective_records:
            if record["arm_assignment_rule"] != "random_by_enquiry":
                return "An active policy lacks enquiry-level random allocation during the comparison window."
            share = record.get("traffic_share")
            if share in (None, "") and len(effective_records) == 1:
                continue  # Older exports document the random allocation without a share.
            try:
                share = float(share)
            except (ValueError, TypeError):
                return "Recorded allocation changes need usable traffic shares."
            if not 0 < share <= 1:
                return "Each compared policy needs a positive, valid traffic share throughout the comparison window."
            shares.add(share)
        if len(shares) > 1:
            return "The current unadjusted comparison cannot account for changing allocation shares."
        documented_shares.extend(shares)
    total_share = fsum(documented_shares)
    if (total_share > 1 and not isclose(total_share, 1)) or (len(schedules) > 1 and 1 in documented_shares):
        return "The documented shares cannot allocate the same comparison population across these policies."
    return None


def design_diagnostics(data, episodes, unlinked_contacts):
    eligible = [row for row in episodes if row["eligible"]]
    rollout = data.tables["rollout_log"]
    methods = Counter(row["assignment_method"] for row in eligible)
    nonrandom = any(row.get("arm_assignment_rule") in {"by_region", "all_traffic"} for row in rollout)
    incomplete = any(
        row["exclusion_reasons"] and set(row["exclusion_reasons"]).intersection(
            {"missing_or_invalid_assignment", "missing_or_invalid_root", "assignment_after_handling"})
        and not set(row["exclusion_reasons"]).intersection({"out_of_scope", "outside_study_period", "incomplete_followup", "possible_follow_up"})
        for row in episodes
    )
    randomization_limit = None
    if nonrandom or any(method != "randomized" for method in methods):
        status = "unsupported_design"
    elif not eligible or incomplete or unlinked_contacts or not data.is_complete("enquiries"):
        status = "incomplete_assignment"
    else:
        randomization_limit = (_randomization_limit(rollout, eligible) if data.is_complete("rollout_log")
                               else "The rollout log is unavailable or incomplete.")
        status = "unverified_randomization" if randomization_limit else "randomized_assignment"
    trends = defaultdict(lambda: {"eligible_roots": 0, "resolved": 0, "unknown": 0})
    intake_mix = Counter()
    for row in eligible:
        region = row["assignment_unit_id"] if row["assignment_method"] == "regional_rollout" else None
        month = row["received_at"][:7]
        trend = trends[month, region, row["assigned_arm"]]
        trend["eligible_roots"] += 1
        trend["resolved"] += row["outcome"]["state"] == "resolved"
        trend["unknown"] += row["outcome"]["state"] == "unknown"
        intake_mix[(month, region, row["assigned_arm"], row.get("enquiry_type"))] += 1
    return {
        "comparison_status": status, "randomization_limit": randomization_limit,
        "methods": dict(methods), "rollout_records": rollout,
        "required_for_regional_attribution": ["contemporaneous comparison regions", "credible common trends",
                                             "sufficient region-level inference", "aligned reference target population"],
        "monthly_trends": [{"month": month, "region": region, "arm": arm, **values}
                           for (month, region, arm), values in sorted(trends.items(), key=lambda item: str(item[0]))],
        "intake_mix": [{"month": month, "region": region, "arm": arm, "enquiry_type": enquiry_type, "count": count}
                       for (month, region, arm, enquiry_type), count in sorted(intake_mix.items(), key=lambda item: str(item[0]))],
    }
