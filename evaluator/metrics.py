"""Measure service and cost outcomes with one explicit definition per metric.

Every metric record carries the same fields, so Streamlit, JSON, CSV and HTML show identical
denominators and limitations:

``key, label, population, basis, unit, value, numerator, denominator, assessable, unknown,
coverage, bounds, bounds_kind, window, reason, numerator_ids, denominator_ids, denominator_only_ids,
unknown_ids, unknown_in_denominator, episode_ids``

The ID lists are exactly the rows the calculation uses: ``numerator_ids`` are counted in the
numerator; ``denominator_ids`` are the assessable rows counted in the denominator (numerator rows
included); ``denominator_only_ids`` are ``denominator_ids`` outside the numerator; ``unknown_ids`` are
rows whose evidence is missing. Unknown rows count in the denominator only when
``unknown_in_denominator`` is true (rates over all eligible roots).

``bounds`` with ``bounds_kind == "missing_evidence"`` vary unknown outcomes only. They are not
sampling intervals. Empty denominators give ``value: null`` with a reason.
"""

from .cohorts import ARMS


STATES = ("resolved", "unknown", "escalated_open", "awaiting_customer", "failed", "closed_unresolved")
DEFINITION_FIELDS = (
    "key", "label", "population", "basis", "unit", "value", "numerator", "denominator", "assessable",
    "unknown", "coverage", "bounds", "bounds_kind", "window", "reason",
)
LABELS = {
    "verified_resolution_rate": "Verified resolution",
    "first_answer_accuracy": "First answers matching the record (legacy definition)",
    "first_answer_factual_accuracy": "Factually correct first answers",
    "first_answer_relevance": "First answers addressing the request",
    "first_answer_success_assessable": "Correct and relevant first answers (assessable replies)",
    "first_answer_success_verified": "Verified correct and relevant first answers (all eligible roots)",
    "critical_initial_failure_rate": "Critical initial failures",
    "material_initial_failure_rate": "Material initial errors",
    "any_reply_critical_ai_failure_rate": "Critical AI failure on any reply",
    "human_recovery_rate": "Human recovery after critical initial failure",
    "verified_human_corrections": "Verified human corrections of other errors",
    "repeat_contact_rate": "Repeat contact about the same unresolved request",
    "required_action_compliance": "Required actions met (composite)",
    "case_opening_rate": "Required case opened",
    "routing_rate": "Required routing to operations",
    "actor_confirmation_rate": "Action claims with confirmed actor",
    "escalation_deadline_rate": "Escalation deadline met",
    "follow_up_deadline_rate": "Follow-up deadline met",
    "ai_only_resolution_rate": "AI-only verified resolution",
    "time_to_first_reply_minutes": "Time to first delivered reply",
    "time_to_first_substantive_reply_minutes": "Time to first substantive reply",
    "time_to_first_useful_answer_minutes": "Time to first verified useful answer",
    "first_reply_within_sla": "First reply within the configured target",
    "resolution_time_minutes": "Time to verified resolution",
    "human_minutes_per_request": "Active human minutes per request (complete group)",
    "human_minutes_per_request_assessable": "Active human minutes per request (assessable only)",
    "documented_human_minutes": "Documented active human minutes (known subtotal)",
    "mean_elapsed_resolution_minutes": "Mean elapsed time to verified resolution",
    "cost_per_request": "Cost per request",
    "cost_per_verified_resolution": "Cost per verified resolution",
}


def _ids(rows):
    return [row["root_enquiry_id"] for row in rows]


def _evidence_ids(numerator_rows, denominator_rows, unknown_rows, unknown_in_denominator):
    numerator_ids = _ids(numerator_rows)
    in_numerator = set(numerator_ids)
    denominator_ids = _ids(denominator_rows)
    return {
        "numerator_ids": numerator_ids,
        "denominator_ids": denominator_ids,
        "denominator_only_ids": [key for key in denominator_ids if key not in in_numerator],
        "unknown_ids": [key for key in _ids(unknown_rows) if key not in in_numerator],
        "unknown_in_denominator": unknown_in_denominator,
    }


def _define(key, population_rows, *, value, unit, numerator, denominator, basis, numerator_rows=(),
            denominator_rows=None, unknown_rows=(), unknown_in_denominator=False,
            assessable=None, unknown=None, bounds=None, bounds_kind=None, window=None, reason=None,
            population_label=None, coverage=None, extra=None):
    population = len(population_rows)
    if denominator is None:
        denominator_rows = ()
    elif denominator_rows is None:
        excluded = {id(row) for row in unknown_rows}
        denominator_rows = [row for row in population_rows if id(row) not in excluded]
    record = {
        "key": key, "label": LABELS.get(key, key), "population": population,
        "population_label": population_label, "basis": basis, "unit": unit, "value": value,
        "numerator": numerator, "denominator": denominator,
        "assessable": assessable, "unknown": unknown,
        "coverage": coverage if coverage is not None else (
            (assessable / population if assessable is not None else
             denominator / population if denominator is not None else None) if population else None),
        "bounds": bounds, "bounds_kind": bounds_kind if bounds is not None else None,
        "window": window,
        "reason": reason if value is None else None,
        **_evidence_ids(numerator_rows, denominator_rows, unknown_rows, unknown_in_denominator),
        "episode_ids": _ids(population_rows),
    }
    if value is None and record["reason"] is None:
        record["reason"] = "empty_denominator" if not denominator else "incomplete_coverage"
    if extra:
        record.update(extra)
    return record


def _outcome_rate(key, rows, predicate, *, basis, window):
    """A rate over all rows in the named population, with missing-evidence bounds."""
    hits = [row for row in rows if predicate(row) is True]
    unknown = [row for row in rows if predicate(row) is None]
    count = len(rows)
    value = len(hits) / count if count else None
    return _define(key, rows, value=value, unit="rate", numerator=len(hits), denominator=count,
                   basis=basis, numerator_rows=hits, unknown_rows=unknown, unknown_in_denominator=True,
                   assessable=count - len(unknown), unknown=len(unknown),
                   bounds=[len(hits) / count, (len(hits) + len(unknown)) / count] if count else None,
                   bounds_kind="missing_evidence", window=window)


def _assessable_rate(key, rows, field, *, basis, window, true_value=True, all_rows=False):
    """Share of assessable rows meeting a condition. ``not_applicable`` rows leave the population."""
    applicable = [row for row in rows if row.get(field) != "not_applicable"]
    assessable = [row for row in applicable if row.get(field) is not None]
    hits = [row for row in assessable if row.get(field) == true_value]
    unknown = len(applicable) - len(assessable)
    denominator = len(applicable) if all_rows else len(assessable)
    value = len(hits) / denominator if denominator else None
    bounds = ([len(hits) / len(applicable), (len(hits) + unknown) / len(applicable)]
              if applicable else None)
    record = _define(key, applicable, value=value, unit="rate", numerator=len(hits), denominator=denominator,
                     basis=basis, numerator_rows=hits, denominator_rows=assessable,
                     unknown_rows=[row for row in applicable if row.get(field) is None],
                     unknown_in_denominator=all_rows, assessable=len(assessable), unknown=unknown,
                     bounds=bounds, bounds_kind="missing_evidence", window=window)
    record["not_applicable"] = len(rows) - len(applicable)
    return record


def _metric(numerator, denominator, population, unit, episodes, *, require_complete=False, scale=1):
    """Legacy-compatible record (value, numerator, denominator, population, coverage, reason, episode_ids)."""
    value = numerator / denominator * scale if denominator and (not require_complete or denominator == population) else None
    return {
        "value": value, "unit": unit, "numerator": numerator,
        "denominator": denominator, "population": population,
        "coverage": denominator / population if population else None,
        "reason": ("no_assessable_records" if not denominator else "incomplete_coverage") if value is None else None,
        "episode_ids": [episode["root_enquiry_id"] for episode in episodes],
    }


def _flag(episodes, name, *, all_roots=False):
    assessable = [row for row in episodes if row.get(name) is not None]
    count = sum(row[name] is True for row in assessable)
    result = _metric(count, len(episodes) if all_roots else len(assessable), len(episodes), "rate", assessable)
    result["assessable"] = len(assessable)
    result["unknown"] = len(episodes) - len(assessable)
    result["coverage"] = len(assessable) / len(episodes) if episodes else None
    hits = [row for row in assessable if row[name] is True]
    result.update(_evidence_ids(hits, assessable, [row for row in episodes if row.get(name) is None], all_roots))
    return result


def _mean(episodes, name, unit, *, complete=False, scale=1):
    assessed = [row for row in episodes if row.get(name) is not None]
    result = _metric(sum(row[name] for row in assessed), len(assessed), len(episodes), unit, assessed,
                     require_complete=complete, scale=scale)
    result.update(_evidence_ids(assessed, assessed, [row for row in episodes if row.get(name) is None], False))
    return result


def _grade_flag(grade):
    if not grade or grade.get("status") == "not_applicable":
        return "na"
    if grade.get("reason", "").startswith("Applicability is unverified"):
        return "applicability_unknown"
    return grade


def _actions(episodes):
    applicable = assessed = passed = 0
    contributors = []
    unknown_applicability = 0
    # The composite counts checks, so its evidence IDs name each check as "<root>#<check>".
    met_ids, assessed_ids, unknown_ids = [], [], []
    for episode in episodes:
        checks = episode["criteria"]
        root = episode["root_enquiry_id"]
        for name in ("escalation_deadline", "follow_up_deadline"):
            grade = checks.get(name, {})
            if not grade or grade.get("status") == "not_applicable":
                continue
            if grade.get("reason", "").startswith("Applicability is unverified"):
                unknown_applicability += 1
                continue
            applicable += 1
            if type(grade.get("on_time")) is bool:
                assessed += 1
                passed += int(grade["on_time"])
                contributors.append(episode)
                assessed_ids.append(f"{root}#{name}")
                if grade["on_time"]:
                    met_ids.append(f"{root}#{name}")
            else:
                unknown_ids.append(f"{root}#{name}")
        initial = checks.get("initial_escalation", {})
        steps = initial.get("steps", {})
        if initial.get("reason", "").startswith("Applicability is unverified"):
            unknown_applicability += len(steps)
            continue
        for step, flag in steps.items():
            applicable += 1
            if flag in {"met", "unmet"}:
                assessed += 1
                passed += int(flag == "met")
                contributors.append(episode)
                assessed_ids.append(f"{root}#{step}")
                if flag == "met":
                    met_ids.append(f"{root}#{step}")
            else:
                unknown_ids.append(f"{root}#{step}")
    result = _metric(passed, assessed, applicable, "rate", contributors)
    result["episode_ids"] = sorted(set(result["episode_ids"]))
    result.update(numerator_ids=met_ids, denominator_ids=assessed_ids,
                  denominator_only_ids=[key for key in assessed_ids if key not in set(met_ids)],
                  unknown_ids=unknown_ids, unknown_in_denominator=False)
    result["unknown_applicability"] = unknown_applicability
    result["basis"] = ("Composite of initial escalation steps and deadline checks. Kept for compatibility; "
                       "see the separate action and deadline rates.")
    return result


def deadline_state(grade):
    """Classify a deadline check: on_time, late, missed, pending, unknown or not_applicable.

    Uses an explicit ``deadline_state`` when verification supplies one; otherwise derives it
    from the existing ``on_time`` / ``status`` fields.
    """
    if not grade or grade.get("status") == "not_applicable":
        return "not_applicable"
    explicit = grade.get("deadline_state")
    if explicit in {"on_time", "late", "missed", "pending", "unknown", "not_applicable"}:
        return explicit
    if grade.get("reason", "").startswith("Applicability is unverified"):
        return "unknown"
    if grade.get("on_time") is True:
        return "on_time"
    if grade.get("on_time") is False:
        # The current grader only reports completed actions; an absent action needs an explicit state.
        return "late"
    return "unknown"


def _deadline_rate(key, episodes, criterion, window):
    applicable, hits, pending, unknown = [], [], 0, 0
    pending_rows, unknown_rows, decided = [], [], []
    states = {}
    for row in episodes:
        state = deadline_state(row["criteria"].get(criterion))
        if state == "not_applicable":
            continue
        applicable.append(row)
        states[state] = states.get(state, 0) + 1
        if state == "on_time":
            hits.append(row)
        if state == "pending":
            pending += 1
            pending_rows.append(row)
        elif state == "unknown":
            unknown += 1
            unknown_rows.append(row)
        else:
            decided.append(row)
    assessed = len(applicable) - pending - unknown
    value = len(hits) / assessed if assessed else None
    return _define(key, applicable, value=value, unit="rate", numerator=len(hits), denominator=assessed,
                   basis="Applicable deadlines met, among deadlines with a final determination.",
                   numerator_rows=hits, denominator_rows=decided, unknown_rows=unknown_rows,
                   assessable=assessed, unknown=unknown,
                   bounds=([len(hits) / len(applicable), (len(hits) + pending + unknown) / len(applicable)]
                           if applicable else None),
                   bounds_kind="missing_evidence", window=window,
                   extra={"pending": pending, "states": states, "pending_ids": _ids(pending_rows)})


def _step_rate(key, episodes, step, window):
    applicable, hits, unknown = [], [], 0
    unknown_rows = []
    for row in episodes:
        initial = row["criteria"].get("initial_escalation") or {}
        steps = initial.get("steps") or {}
        if step not in steps:
            continue
        applicable.append(row)
        if steps[step] == "met":
            hits.append(row)
        elif steps[step] not in {"unmet"}:
            unknown += 1
            unknown_rows.append(row)
    assessed = len(applicable) - unknown
    value = len(hits) / assessed if assessed else None
    return _define(key, applicable, value=value, unit="rate", numerator=len(hits), denominator=assessed,
                   basis="Required escalation step evidenced among roots where the step applied and was assessable.",
                   numerator_rows=hits, unknown_rows=unknown_rows, assessable=assessed, unknown=unknown,
                   bounds=([len(hits) / len(applicable), (len(hits) + unknown) / len(applicable)]
                           if applicable else None),
                   bounds_kind="missing_evidence", window=window)


def _actor_rate(episodes, window):
    """Action claims whose sender matched the authoritative actor (supplied by verification)."""
    applicable, hits, unknown = [], [], 0
    unknown_rows = []
    for row in episodes:
        grade = row["criteria"].get("sent_action_claim") or {}
        confirmed = grade.get("actor_confirmed")
        if grade.get("status") in (None, "not_applicable") and confirmed is None:
            continue
        if "actor_confirmed" not in grade:
            continue  # Verification did not report actor attribution for this claim.
        applicable.append(row)
        if confirmed is True:
            hits.append(row)
        elif confirmed is not False:
            unknown += 1
            unknown_rows.append(row)
    assessed = len(applicable) - unknown
    value = len(hits) / assessed if assessed else None
    return _define("actor_confirmation_rate", applicable, value=value, unit="rate", numerator=len(hits),
                   denominator=assessed, numerator_rows=hits, unknown_rows=unknown_rows,
                   assessable=assessed, unknown=unknown,
                   basis="Action claims where records confirm the claimed sender performed the action.",
                   window=window,
                   reason=None if applicable else "actor_attribution_not_reported")


def linear_quantile(values, q):
    """Linear interpolation between order statistics (the default 'linear' method)."""
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _duration(key, rows, field, *, basis, window, population_rows=None, extra=None):
    population_rows = rows if population_rows is None else population_rows
    observed = [row for row in rows if row.get(field) is not None]
    minutes = [row[field] / 60 for row in observed]
    median = linear_quantile(minutes, 0.5)
    record = _define(key, population_rows, value=median, unit="minutes", numerator=None,
                     denominator=len(observed), basis=basis, denominator_rows=observed,
                     unknown_rows=[row for row in population_rows if row.get(field) is None],
                     assessable=len(observed), unknown=len(population_rows) - len(observed), window=window,
                     extra={"statistic": "median", "median": median, "p90": linear_quantile(minutes, 0.9),
                            "observed": len(observed), "quantile_method": "linear", **(extra or {})})
    if not observed:
        record["reason"] = "no_observed_durations"
    return record


def _sla(rows, target_minutes, window):
    if target_minutes is None:
        return _define("first_reply_within_sla", rows, value=None, unit="rate", numerator=None, denominator=None,
                       basis="First delivered reply within the configured target.", window=window,
                       reason="no_target_configured", extra={"target_minutes": None})
    target = target_minutes * 60
    met, missed, unknown = [], [], []
    for row in rows:
        seconds = row.get("first_reply_seconds")
        observed = row.get("observation_seconds")
        if seconds is not None:
            (met if seconds <= target else missed).append(row)
        elif row.get("reply_coverage_complete") and observed is not None and observed >= target:
            missed.append(row)  # The deadline passed in complete logs with no reply.
        else:
            unknown.append(row)
    assessed = len(met) + len(missed)
    value = len(met) / assessed if assessed else None
    return _define("first_reply_within_sla", rows, value=value, unit="rate", numerator=len(met),
                   denominator=assessed, numerator_rows=met, denominator_rows=met + missed, unknown_rows=unknown,
                   assessable=assessed, unknown=len(unknown),
                   basis=f"First delivered reply at or before {target_minutes:g} minutes. A missing reply counts "
                         "as a miss only once the deadline has passed in complete reply logs.",
                   bounds=([len(met) / len(rows), (len(met) + len(unknown)) / len(rows)] if rows else None),
                   bounds_kind="missing_evidence", window=window,
                   extra={"target_minutes": target_minutes, "boundary": "inclusive"})


def summarize_group(rows, currency, *, window=None, sla_minutes=None):
    rows = sorted(rows, key=lambda row: row["root_enquiry_id"])
    count = len(rows)
    resolved = [row for row in rows if row["outcome"]["state"] == "resolved"]
    output = {"n": count}
    for state in STATES:
        name = "verified_resolution_rate" if state == "resolved" else f"{state}_rate"
        matching = [row for row in rows if row["outcome"]["state"] == state]
        output[name] = _define(
            name, rows, value=len(matching) / count if count else None, unit="rate", numerator=len(matching),
            denominator=count, numerator_rows=matching, window=window,
            denominator_rows=rows if state == "unknown" else None,
            unknown_rows=[] if state == "unknown" else [row for row in rows if row["outcome"]["state"] == "unknown"],
            unknown_in_denominator=state != "unknown",
            basis=f"Roots in state '{state}' divided by all roots in the named population.",
            assessable=count - sum(row["outcome"]["state"] == "unknown" for row in rows),
            unknown=sum(row["outcome"]["state"] == "unknown" for row in rows),
            population_label="named population",
        )
        output[name]["label"] = LABELS.get(name, f"{state.replace('_', ' ').capitalize()} outcomes")
    unknown_count = output["unknown_rate"]["numerator"]
    resolution = output["verified_resolution_rate"]
    resolution.update(
        bounds=[len(resolved) / count, (len(resolved) + unknown_count) / count] if count else None,
        bounds_kind="missing_evidence" if count else None,
        coverage=(count - unknown_count) / count if count else None,
        state_counts={state: sum(row["outcome"]["state"] == state for row in rows) for state in STATES},
        basis="Verified resolved roots divided by all roots. The upper bound adds unknown outcomes; "
              "it reflects missing evidence, not sampling error.",
    )
    output["first_answer_accuracy"] = _flag(rows, "first_answer_correct")
    output["first_answer_accuracy"].update(
        label=LABELS["first_answer_accuracy"],
        basis="Legacy definition kept for compatibility: first replies matching the record among assessable "
              "replies. Used by the existing Upgrade priority 'first_answer_accuracy'.")
    output["first_answer_factual_accuracy"] = _assessable_rate(
        "first_answer_factual_accuracy", rows, "first_answer_factual", window=window,
        basis="First replies whose factual assertions are verified correct, among replies with assessable "
              "assertions. Replies without a factual assertion are not applicable.")
    output["first_answer_relevance"] = _assessable_rate(
        "first_answer_relevance", rows, "first_answer_relevant", window=window,
        basis="First replies that address what the customer asked, among assessable replies. A truthful "
              "status can fail relevance for an ETA question.")
    output["first_answer_success_assessable"] = _assessable_rate(
        "first_answer_success_assessable", rows, "first_answer_success", window=window,
        basis="Correct and relevant first answers among assessable replies.")
    output["first_answer_success_verified"] = _assessable_rate(
        "first_answer_success_verified", rows, "first_answer_success", window=window, all_rows=True,
        basis="Verified correct and relevant first answers over all eligible roots. Unknown replies stay in the "
              "denominator; bounds show their possible effect.")
    output["critical_initial_failure_rate"] = _flag(rows, "initial_failure")
    output["material_initial_failure_rate"] = _assessable_rate(
        "material_initial_failure_rate", rows, "first_answer_correct", true_value=False, window=window,
        basis="First replies that did not match the record (any material error), among assessable replies. "
              "Critical failures are reported separately under the policy's critical criteria.")
    output["any_reply_critical_ai_failure_rate"] = _assessable_rate(
        "any_reply_critical_ai_failure_rate", rows, "any_reply_critical_ai_failure", true_value=True, window=window,
        basis="Roots where any examined AI reply, including intermediate updates, had a critical failure, among "
              "roots whose AI replies were all examined. Reported separately from the initial-failure KPI.")
    output["human_recovery_rate"] = _flag(rows, "human_recovery", all_roots=True)
    output["human_recovery_rate"].update(
        label=LABELS["human_recovery_rate"],
        basis="Roots resolved by a human after a critical initial failure, over all roots.")
    corrected = [row for row in rows if row.get("verified_human_corrections")]
    output["verified_human_corrections"] = _define(
        "verified_human_corrections", rows, value=len(corrected), unit="requests", numerator=len(corrected),
        denominator=None, numerator_rows=corrected, denominator_rows=(), window=window,
        basis="Roots where a human correction reply is linked to a non-critical initial error and the root "
              "was then verified resolved.")
    output["repeat_contact_rate"] = _flag(rows, "repeat_contact")
    output["repeat_contact_rate"]["basis"] = (
        "Repeat contact over the validated same-root chain within the policy window. Unknown when the window, "
        "contact coverage or link is incomplete.")
    output["required_action_compliance"] = _actions(rows)
    output["case_opening_rate"] = _step_rate("case_opening_rate", rows, "opened_case", window)
    output["routing_rate"] = _step_rate("routing_rate", rows, "routed_to_operations", window)
    output["actor_confirmation_rate"] = _actor_rate(rows, window)
    output["escalation_deadline_rate"] = _deadline_rate("escalation_deadline_rate", rows, "escalation_deadline", window)
    output["follow_up_deadline_rate"] = _deadline_rate("follow_up_deadline_rate", rows, "follow_up_deadline", window)
    ai_only = sum(row["ai_only_handling"] is True for row in resolved)
    ai_only_unknown = sum(row["ai_only_handling"] is None for row in resolved) + sum(
        row["outcome"]["state"] == "unknown" and row["ai_only_handling"] is not False for row in rows
    )
    ai_only_unknown_rows = [row for row in resolved if row["ai_only_handling"] is None] + [
        row for row in rows if row["outcome"]["state"] == "unknown" and row["ai_only_handling"] is not False]
    unknown_keys = {id(row) for row in ai_only_unknown_rows}
    output["ai_only_resolution_rate"] = {
        **_metric(ai_only, count, count, "rate", rows),
        **_evidence_ids([row for row in resolved if row["ai_only_handling"] is True],
                        [row for row in rows if id(row) not in unknown_keys], ai_only_unknown_rows, True),
        "unknown": ai_only_unknown,
        "coverage": (count - ai_only_unknown) / count if count else None,
        "bounds": [ai_only / count, (ai_only + ai_only_unknown) / count] if count else None,
        "bounds_kind": "missing_evidence" if count else None,
    }
    output["time_to_first_reply_minutes"] = _duration(
        "time_to_first_reply_minutes", rows, "first_reply_seconds", window=window,
        basis="Receipt to first delivered reply of any kind. Median and 90th percentile (linear quantiles).")
    output["time_to_first_substantive_reply_minutes"] = _duration(
        "time_to_first_substantive_reply_minutes", rows, "first_substantive_reply_seconds", window=window,
        basis="Receipt to first answer, correction, case update or clarification. System acknowledgements are ignored.")
    output["time_to_first_useful_answer_minutes"] = _duration(
        "time_to_first_useful_answer_minutes", rows, "first_useful_answer_seconds", window=window,
        basis="Receipt to the first verified correct and relevant answer.")
    output["first_reply_within_sla"] = _sla(rows, sla_minutes, window)
    output["resolution_time_minutes"] = _duration(
        "resolution_time_minutes", resolved, "elapsed_resolution_seconds", window=window,
        basis="Receipt to verified resolution, over verified resolved requests with timestamps.",
        extra={"unresolved": sum(row["outcome"]["state"] not in {"resolved", "unknown"} for row in rows),
               "unknown_outcome": unknown_count})
    output["human_minutes_per_request"] = _mean(rows, "active_seconds", "minutes/request", complete=True, scale=1 / 60)
    output["human_minutes_per_request"]["basis"] = (
        "Mean active human minutes over the whole group; unavailable unless every request has complete work records.")
    output["human_minutes_per_request_assessable"] = _mean(rows, "active_seconds", "minutes/request", scale=1 / 60)
    output["human_minutes_per_request_assessable"]["basis"] = (
        "Mean active human minutes over requests with complete work records only.")
    output["documented_human_minutes"] = _metric(
        sum((row["active_seconds"] if row["active_seconds"] is not None else row["recorded_seconds"]) or 0 for row in rows) / 60,
        1, 1, "minutes", rows,
    )
    documented = output["documented_human_minutes"]
    known_work = [row for row in rows if row["active_seconds"] is not None or row["recorded_seconds"] is not None]
    known_keys = {id(row) for row in known_work}
    documented.update(_evidence_ids(known_work, (), [row for row in rows if id(row) not in known_keys], False))
    documented["denominator"] = None
    documented["population"] = count
    documented["coverage"] = (sum(row["active_seconds"] is not None or row["recorded_seconds"] is not None
                                 for row in rows) / count if count else None)
    documented["basis"] = "Known active-work subtotal from linked work records. Elapsed case time is excluded."
    if not documented["coverage"]:
        documented.update(value=None, reason="no_assessable_records")
    output["mean_elapsed_resolution_minutes"] = _mean(resolved, "elapsed_resolution_seconds", "minutes", scale=1 / 60)
    output["cost_per_request"] = _mean(rows, "total_cost", currency, complete=True)
    output["cost_per_request"]["basis"] = "Complete scoped cost divided by all requests; unavailable with any incomplete cost."
    output["cost_per_verified_resolution"] = _metric(
        sum(row["total_cost"] for row in rows if row["total_cost"] is not None),
        len(resolved), len(resolved), currency, rows,
    )
    output["cost_per_verified_resolution"].update(_evidence_ids(
        [row for row in rows if row["total_cost"] is not None], resolved,
        [row for row in rows if row["total_cost"] is None], False))
    if any(row["total_cost"] is None for row in rows):
        output["cost_per_verified_resolution"].update(value=None, reason="incomplete_cost_coverage")
    output["cost_per_verified_resolution"]["coverage"] = output["cost_per_request"]["coverage"]
    output["cost_per_verified_resolution"]["basis"] = (
        "All scoped costs, including failed and unresolved work, divided by verified resolutions.")
    output["cost_per_request"]["estimated_requests"] = sum(row.get("cost_estimated") is True for row in rows)
    output["cost_per_verified_resolution"]["estimated_requests"] = output["cost_per_request"]["estimated_requests"]
    for key, record in output.items():
        if isinstance(record, dict) and "value" in record:
            _complete(key, record, rows, window)
    return output


def _complete(key, record, rows, window):
    """Give every metric the shared definition fields without changing legacy values."""
    record.setdefault("key", key)
    record["label"] = record.get("label") or LABELS.get(key, key.replace("_", " ").capitalize())
    record.setdefault("basis", None)
    record.setdefault("assessable", record.get("denominator"))
    record.setdefault("unknown", None)
    record.setdefault("bounds", None)
    record.setdefault("bounds_kind", None)
    record.setdefault("window", window)
    record.setdefault("population_label", None)
    for field in ("numerator_ids", "denominator_ids", "denominator_only_ids", "unknown_ids"):
        # A record without an explicit row set lists none rather than guess.
        record.setdefault(field, [])
    record.setdefault("unknown_in_denominator", False)
    if record.get("value") is None and not record.get("reason"):
        record["reason"] = "empty_denominator" if not record.get("denominator") else "incomplete_coverage"


def summarize(episodes, currency, *, window=None, sla_minutes=None):
    groups = {arm: [] for arm in ARMS}
    for row in episodes:
        if row["eligible"]:
            groups[row["assigned_arm"]].append(row)
    return {arm: summarize_group(rows, currency, window=window, sla_minutes=sla_minutes)
            for arm, rows in groups.items()}, groups


def summarize_operations(rows, currency, *, cutoff, followup_days, review, sla_minutes=None):
    """Descriptive metrics for confirmed in-scope roots at the data cutoff (not causal)."""
    window = {"basis": "observed_through_data_cutoff", "data_cutoff": cutoff,
              "comparison_followup_days": followup_days}
    for row in rows:
        days = row.get("observation_days")
        row["observation_seconds"] = days * 86400 if days is not None else None
    overall = summarize_group(rows, currency, window=window, sla_minutes=sla_minutes)
    segments = {}
    for arm in ARMS:
        members = [row for row in rows if row.get("recorded_assignment") == arm]
        if members:
            segments[arm] = summarize_group(members, currency, window=window, sla_minutes=sla_minutes)
    return {
        "scope": "descriptive",
        "population": "Confirmed in-scope root enquiries received in the study period, with or without a "
                      "recorded assignment, observed through the data cutoff.",
        "use_restriction": "Descriptive only. Never used for causal comparisons, upgrade valuation or recommendations.",
        "data_cutoff": cutoff,
        "roots": len(rows),
        "unassigned_roots": sum(row.get("recorded_assignment") is None for row in rows),
        "immature_roots": sum(not row.get("mature") for row in rows),
        "immature_root_ids": [row["root_enquiry_id"] for row in rows if not row.get("mature")],
        "window_note": (f"Each KPI is observed from receipt to the data cutoff. Roots received less than "
                        f"{followup_days} days before the cutoff are immature and stay visible."),
        "overall": overall,
        "segments": segments,
        "segment_basis": "Segments use the recorded assignment only where the source establishes it.",
        "cost_note": "Costs are reported in the assigned comparison only; the cost ledger is scoped to the "
                     "comparison checkpoint and is not restated at the data cutoff.",
        "review": review,
    }
