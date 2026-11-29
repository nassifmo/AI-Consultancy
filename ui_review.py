"""Streamlit panels for the validated comparison, the finance package and the decision review.

Approved evidence -> validated comparison -> financial assessment -> suggested action ->
recorded human review. Browsing never builds, saves or calls anything: a finance package is
built only by "Recalculate scenario", a decision is assessed only by "Assess decision", a review
record is written only by its own button, and hosted assistance runs only after an explicit opt-in
and "Request AI assistance". Nothing here changes a deployment.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import streamlit as st

from evaluator.attribution import get_comparison
from evaluator.decision_store import DecisionStore
from evaluator.decisions import REVIEW_SCOPES, assess_decision
from evaluator.finance_package import build_finance_package
from evaluator.reporting import label, write_run_bundle
from evaluator.review_exports import gate_rows, make_review_downloads, metric_rows, money
from ui_components import evidence_table, select_pair

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
DECISIONS = HERE / "decisions"
STATUS_TEXT = {
    "decision_grade": "Decision grade: randomized, reconciled and adequately sized",
    "descriptive": "Descriptive only: the design does not support a causal reading",
    "blocked": "Blocked: an unexplained mismatch must be resolved first",
}
OUTCOMES = {"verified_resolution": "verified_resolution_rate", "first_answer_accuracy": "first_answer_accuracy"}


def record_pairs(result):
    return [(record["comparator"], record["candidate"]) for record in result.get("comparison_records", ())]


def _state(name, comparison_id):
    return f"review:{name}:{comparison_id}"


# ------------------------------------------------------------------ comparison record

def render_comparison_record(result):
    """The validated comparison for the shared policy pair."""
    st.subheader("Validated comparison")
    pairs = record_pairs(result)
    if not pairs:
        st.info("No comparison records are available for this input.")
        return None
    comparator, candidate = select_pair(pairs, label, key_suffix="comparison")
    record = get_comparison(result, comparator, candidate)
    validation = record["validation"]
    status = validation["status"]
    (st.success if status == "decision_grade" else st.error if status == "blocked" else st.warning)(
        STATUS_TEXT.get(status, status))
    st.caption(f"Comparison {record['comparison_id']} · experiment {record.get('experiment_id') or 'none (legacy design)'}"
               f" · {record['scope'].get('population') or ''} · checkpoint {record['scope'].get('checkpoint_days')} days")
    design, coverage, precision = st.columns(3)
    design.metric("Design validity", "Valid" if validation.get("design_valid") else "Not valid")
    lowest = {key: min(values.values()) for key, values in (validation.get("evidence_coverage") or {}).items() if values}
    coverage.metric("Lowest evidence coverage", f"{min(lowest.values()):.0%}" if lowest else "Not reported")
    estimated = [key for key, value in (validation.get("statistical_precision") or {}).items() if value == "estimated"]
    precision.metric("Metrics with an interval", f"{len(estimated)} of {len(validation.get('statistical_precision') or {})}")
    for reason in validation.get("reasons", ()):
        st.write(f"- **{label(reason['code'])}**: {reason.get('detail', '')}")

    st.write("**Metrics** (unknown outcomes are shown as a range, never counted as failures or successes)")
    st.dataframe(metric_rows(record), hide_index=True)
    with st.expander("Evidence coverage and precision by metric"):
        st.dataframe([{"metric": key, **{f"coverage {arm}": f"{share:.0%}" for arm, share in values.items()},
                       "precision": (validation.get("statistical_precision") or {}).get(key)}
                      for key, values in (validation.get("evidence_coverage") or {}).items()], hide_index=True)

    allocation = record.get("allocation") or {}
    with st.expander("Allocation: planned, expected and observed", expanded=status != "decision_grade"):
        st.dataframe([{"block": block["block"], "arm": arm, "planned share": block["planned"].get(arm),
                       "expected": round(block["expected"].get(arm, 0), 1), "observed": block["observed"].get(arm),
                       "test": block.get("test"), "p value": block.get("p_value"),
                       "threshold": block.get("adjusted_threshold"), "flagged": block.get("flagged")}
                      for block in allocation.get("blocks", ()) for arm in block.get("planned", {})], hide_index=True)
        st.caption(f"Roster complete: {allocation.get('roster_complete')} · problems: "
                   + (", ".join(f"{label(key)} {value}" for key, value in (allocation.get("problems") or {}).items())
                      or "none"))
    counts = record.get("counts") or {}
    with st.expander("Counts, exclusions, crossovers and handling"):
        st.dataframe([{"arm": arm, "assigned": counts.get("assigned", {}).get(arm),
                       "eligible": counts.get("eligible", {}).get(arm),
                       "independent customers": (counts.get("independent_customers") or {}).get(arm),
                       "handoffs": (record.get("handling_breakdown") or {}).get(arm, {}).get("handoffs"),
                       "overrides": (record.get("handling_breakdown") or {}).get(arm, {}).get("overrides"),
                       "actual configurations": ", ".join(
                           f"{key} {value}" for key, value in
                           ((record.get("handling_breakdown") or {}).get(arm, {}).get("actual_config") or {}).items())}
                      for arm in (comparator, candidate)], hide_index=True)
        st.caption(f"Crossovers: {counts.get('crossovers', 0)} · exclusions: "
                   + (", ".join(f"{label(key)} {value}" for key, value in (counts.get("excluded") or {}).items()) or "none"))
        if (record.get("handling_breakdown") or {}).get("note"):
            st.caption(record["handling_breakdown"]["note"])
    safety = record.get("safety") or {}
    with st.expander("Safety bounds", expanded=safety.get("status") == "gap"):
        st.write(f"{safety.get('confidence', 0):.0%} {safety.get('sided', '')}-sided "
                 f"{label(safety.get('method', ''))} · status **{safety.get('status')}**")
        st.dataframe([{"arm": arm, **values} for arm, values in (safety.get("arms") or {}).items()], hide_index=True)
        for gap in safety.get("gaps", ()):
            st.warning(gap)
        if safety.get("template_note"):
            st.caption(safety["template_note"])
    return record


# ------------------------------------------------------------------ finance package

def _finance_form(result, record):
    ledger = result.get("cost_ledger", {})
    period = (result.get("data_readiness") or {}).get("study_period") or record["scope"].get("enrolment_window") or []
    start = str(period[0])[:7] if period else date.today().strftime("%Y-%m")
    with st.form(f"finance_inputs:{record['comparison_id']}"):
        st.write("**Finance inputs** (the scenario is recalculated only when you press the button)")
        first, second, third = st.columns(3)
        outcome = first.selectbox("Outcome valued", list(OUTCOMES), format_func=label)
        payer = second.text_input("Payer", value="carrier")
        currency = third.text_input("Currency", value=ledger.get("currency") or "USD", max_chars=3)
        horizon_start = first.text_input("Horizon start (YYYY-MM)", value=start)
        horizon_end = second.text_input("Horizon end (YYYY-MM)", value=start)
        freeze = third.text_input("Ledger freeze (ISO time)", value=f"{date.today().isoformat()}T00:00:00+00:00")
        review_ref = first.text_input("Interval review reference", value="",
                                      help="Reference to the review of the comparison interval. Leave blank to omit.")
        downstream = second.selectbox("Downstream costs", ["not_assessed", "out_of_scope"], format_func=label)
        values = third.text_input("Values per extra success (comma separated)", value="",
                                  help="Sensitivity values only; the break-even threshold is always shown.")
        submitted = st.form_submit_button("Recalculate scenario")
    if not submitted:
        return None
    inputs = {"outcome": OUTCOMES[outcome], "payer": payer.strip(), "currency": currency.strip().upper(),
              "horizon": [horizon_start.strip(), horizon_end.strip()], "ledger_freeze": freeze.strip(),
              "downstream": {"scope": downstream}, "evidence_status": "illustrative"}
    if review_ref.strip():
        inputs["uncertainty"] = {"source": "comparison_record", "review_ref": review_ref.strip()}
    if values.strip():
        inputs["scenario"] = {"values_per_success": [value.strip() for value in values.split(",") if value.strip()]}
    return inputs


def render_finance(result, policy, record):
    st.subheader("Financial assessment")
    key = _state("finance", record["comparison_id"])
    inputs = _finance_form(result, record)
    if inputs is not None:
        try:
            bundle = write_run_bundle(RUNS, result, policy)
            package = build_finance_package(bundle, record["comparison_id"], inputs)
            st.session_state[key] = {"package": package, "bundle": str(bundle)}
            st.session_state.pop(_state("decision", record["comparison_id"]), None)
        except (OSError, ValueError, KeyError) as error:
            st.error(str(error))
    held = st.session_state.get(key)
    if not held:
        st.caption("No finance package yet for this comparison.")
        return None, None
    package = held["package"]
    views = package["views"]
    handling, downstream, scenario = views["handling"], views["downstream"], views["scenario"]
    st.caption(f"Package {package['package_id']} · revision {package['revision']} · {package['evidence_status']} · "
               f"review {package['review']['state']}")
    left, middle, right = st.columns(3)
    left.metric(f"Handling ({handling['status']})", money(handling.get("delta_per_enquiry")),
                help="Candidate minus comparator handling cost per eligible enquiry.")
    middle.metric(f"Downstream ({downstream['status']})", money(downstream.get("delta_per_enquiry")))
    right.metric(f"Break-even ({scenario['status']})", money(scenario.get("break_even_per_extra_success")),
                 help="Value one extra success must exceed to cover the handling cost difference.")
    effect = package["financial_effect"]
    (st.success if effect["status"] == "supported" else st.warning)(
        f"Financial effect {effect['status']}"
        + (": " + "; ".join(label(reason["code"]) for reason in effect.get("reasons", ())) if effect.get("reasons") else ""))
    with st.expander("Calculation"):
        for arm, line in (handling.get("denominator") or {}).items():
            st.text(f"{arm}: {line}")
        for line in scenario.get("explanation", ()):
            st.text(line)
        st.text(f"Worst case: {scenario.get('worst_case')} · best case: {money(scenario.get('best_case'))}")
        capacity = package.get("capacity") or {}
        st.text(f"Active hours released per 1,000 enquiries: {money(capacity.get('active_hours_released_per_1000'))} "
                f"({capacity.get('note', '')})")
    return package, held["bundle"]


# ------------------------------------------------------------------ decision and review

def _requirements_form(record):
    with st.form(f"decision_requirements:{record['comparison_id']}"):
        st.write("**Service requirements** (leave a limit blank when it has not been agreed)")
        first, second, third = st.columns(3)
        outcome = first.selectbox("Outcome", list(OUTCOMES), format_func=label)
        definition = second.text_input("Critical failure definition", value="")
        approval = third.text_input("Limits approval reference", value="")
        max_critical = first.text_input("Maximum critical failure rate (0-1)", value="")
        min_service = second.text_input("Minimum service rate (0-1)", value="")
        degradation = third.text_input("Maximum degradation (0-1)", value="")
        submitted = st.form_submit_button("Assess decision")
    if not submitted:
        return None
    service = {"critical_failure_definition": definition.strip() or None, "approval_ref": approval.strip() or None,
               "max_critical_rate": max_critical.strip() or None, "min_service_rate": min_service.strip() or None,
               "max_degradation": degradation.strip() or None}
    return {"outcome": outcome, "service": service}


def render_decision(result, record, package, bundle):
    st.subheader("Suggested action and review")
    key = _state("decision", record["comparison_id"])
    if package is None:
        st.caption("Build the finance package first; the decision binds to it.")
        return None, None
    requirements = _requirements_form(record)
    if requirements is not None:
        try:
            decision = assess_decision(result, record, package, requirements, comparator=record["comparator"],
                                       candidate=record["candidate"], bundle=bundle)
            st.session_state[key] = decision
        except (OSError, ValueError, KeyError) as error:
            st.error(str(error))
    decision = st.session_state.get(key)
    if decision is None:
        return None, None
    st.markdown(f"**{decision['title']}** · `{decision['suggested_action']}`")
    st.write(decision["reason"])
    st.caption(f"Decision {decision['decision_id']} · deciding gate {decision.get('deciding_gate')} · "
               f"{decision.get('evidence_label')} evidence. {decision.get('deployment_note', '')}")
    evidence_table(gate_rows(decision), key=f"gates:{decision['decision_id']}", title="Gates", filters=("status",))
    store = DecisionStore(DECISIONS)
    saved = None
    try:
        saved = store.open(decision["decision_id"]) if (DECISIONS / decision["decision_id"]).exists() else None
    except (OSError, ValueError) as error:
        st.error(f"The saved review record could not be verified: {error}")
    if saved is None:
        if st.button("Save for review", key=f"save:{decision['decision_id']}"):
            try:
                store.save(decision)
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(str(error))
    if saved is not None:
        _review_record(store, saved)
    return decision, saved


def _review_record(store, saved):
    approval = saved["approval"]
    decision_id = saved["decision_id"]
    st.write(f"**Review state: {approval['state']}** · required scopes {', '.join(approval['required_scopes'])}"
             + (f" · missing {', '.join(approval['missing'])}" if approval["missing"] else ""))
    st.caption(approval["label"])
    if approval.get("superseded_by"):
        st.warning(f"Superseded by decision {approval['superseded_by']}. Review the current draft instead.")
    evidence_table([{"seq": index + 1, "kind": event["kind"], "at": event["at"],
                     "who": event.get("reviewer") or event.get("by") or event.get("recorded_by") or "",
                     "scope": event.get("scope") or "", "disposition": event.get("disposition") or "",
                     "evidence": ", ".join(event.get("evidence_refs") or ())}
                    for index, event in enumerate(saved["events"])], key=f"events:{decision_id}", title="Review record")
    if approval["state"] == "superseded":
        return
    with st.form(f"submit:{decision_id}"):
        submitter = st.text_input("Submitted by")
        if st.form_submit_button("Submit for review"):
            try:
                store.submit(decision_id, submitted_by=submitter)
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(str(error))
    with st.form(f"review:{decision_id}"):
        first, second, third = st.columns(3)
        reviewer = first.text_input("Reviewer")
        role = second.text_input("Role")
        scope = third.selectbox("Scope", REVIEW_SCOPES, format_func=label)
        disposition = first.selectbox("Disposition", ["approve", "reject"])
        refs = second.text_input("Evidence references (comma separated)")
        notes = st.text_area("Notes", max_chars=4000)
        if st.form_submit_button("Record review"):
            try:
                store.review(decision_id, reviewer=reviewer, role=role, scope=scope, disposition=disposition,
                             notes=notes, evidence_refs=[ref.strip() for ref in refs.split(",") if ref.strip()],
                             fingerprint=saved["decision_fingerprint"])
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(str(error))


def render_assistance(result, decision):
    """Optional hosted assistance: off by default, synthetic only, one explicit request per click."""
    with st.expander("AI assistance for the reviewer (synthetic demonstrations only)"):
        synthetic = (result.get("data_readiness") or {}).get("dataset_origin") == "synthetic"
        from evaluator.decision_assist import TASKS, deterministic_explanation, request_assistance

        st.text(deterministic_explanation(decision))
        if not synthetic:
            st.caption("Hosted assistance is limited to synthetic evidence in this release.")
            return
        allow = st.checkbox("Allow one billable hosted request", value=False, key=f"assist_allow:{decision['decision_id']}")
        provider = st.selectbox("Provider", ["anthropic", "openai"], key=f"assist_provider:{decision['decision_id']}")
        task = st.selectbox("Task", list(TASKS), format_func=TASKS.get, key=f"assist_task:{decision['decision_id']}")
        if st.button("Request AI assistance", disabled=not allow, key=f"assist:{decision['decision_id']}"):
            try:
                reply = request_assistance(decision, task, enabled=True, provider=provider, analysis=result,
                                           allow_billable=True, max_requests=1)
            except ValueError as error:
                reply = {"status": "unavailable", "reason": str(error), "items": []}
            st.session_state[f"assist_reply:{decision['decision_id']}"] = reply
        reply = st.session_state.get(f"assist_reply:{decision['decision_id']}")
        if reply:
            st.write(f"Status: {reply['status']}" + (f" · {reply.get('reason') or reply.get('failure')}"
                                                       if reply.get("reason") or reply.get("failure") else ""))
            for item in reply.get("items", ()):
                st.write(f"- *Hypothesis* ({item['kind']}): {item['statement']} [{', '.join(item['evidence_ids'])}]")
            if reply.get("label"):
                st.caption(reply["label"])


def render_review_downloads(record, package, decision, saved):
    files = make_review_downloads(record, package, decision, saved)
    with st.expander("Download this comparison and decision"):
        for filename, data in files.items():
            mime = ("application/json" if filename.endswith(".json") else
                    "text/csv" if filename.endswith(".csv") else "text/html")
            st.download_button(filename, data, filename, mime, on_click="ignore",
                               key=f"review_download:{record['comparison_id']}:{filename}")


def render_value_and_decision(result, policy):
    """Finance package, suggested action, review and downloads for the shared pair."""
    pairs = record_pairs(result)
    if not pairs:
        return
    st.divider()
    st.header("Financial assessment and decision")
    comparator, candidate = select_pair(pairs, label, key_suffix="decision")
    record = get_comparison(result, comparator, candidate)
    st.caption(f"{label(candidate)} vs {label(comparator)} · comparison {record['comparison_id']} "
               f"({record['validation']['status']})")
    package, bundle = render_finance(result, policy, record)
    decision, saved = render_decision(result, record, package, bundle)
    if decision is not None:
        render_assistance(result, decision)
    render_review_downloads(record, package, decision, saved)
