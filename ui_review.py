"""Streamlit panels for the validated comparison, the finance package and the decision review.

Approved evidence -> validated comparison -> financial assessment -> suggested action ->
recorded human review. Browsing never builds, saves or calls anything: a finance package is
built only by "Recalculate scenario", a decision is assessed only by "Assess decision", a review
record is written only by its own button, and hosted assistance runs only after an explicit opt-in
and "Request AI assistance". Nothing here changes a deployment.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path

import streamlit as st

from evaluator.attribution import get_comparison
from evaluator.decision_store import SERVICE_OWNER_TERMS, DecisionStore
from evaluator.decisions import REVIEW_SCOPES, assess_decision
from evaluator.finance_package import build_finance_package
from evaluator.reporting import label, write_run_bundle
from evaluator.review_exports import gate_rows, make_review_downloads, metric_rows, money
from ui_components import evidence_table, select_pair

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
DECISIONS = HERE / "decisions"
DOWNSTREAM_EXAMPLE = HERE / "qa" / "fixtures" / "downstream_demo.json"
MAX_DOWNSTREAM_BYTES = 5 * 1024**2
STATUS_TEXT = {
    "decision_grade": "Decision grade: randomized, reconciled and adequately sized",
    "descriptive": "Descriptive only: the design does not support a causal reading",
    "blocked": "Blocked: an unexplained mismatch must be resolved first",
}
OUTCOMES = {"verified_resolution": "verified_resolution_rate", "first_answer_accuracy": "first_answer_accuracy"}


def record_pairs(result):
    return [(record["comparator"], record["candidate"]) for record in result.get("comparison_records", ())]


def _state(name, comparison_id, result=None):
    """Session key for one run and one comparison, so a new run never shows an older package or decision."""
    run_id = ((result or {}).get("run_provenance") or {}).get("run_id") or "unsaved"
    return f"review:{name}:{run_id}:{comparison_id}"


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
    shares = {key: [share for share in values.values() if share is not None] for key, values in (validation.get("evidence_coverage") or {}).items() if values}
    lowest = {key: min(known) for key, known in shares.items() if known}  # a group without enquiries has no share
    coverage.metric("Lowest evidence coverage", f"{min(lowest.values()):.0%}" if lowest else "Not reported")
    estimated = [key for key, value in (validation.get("statistical_precision") or {}).items() if value == "estimated"]
    precision.metric("Metrics with an interval", f"{len(estimated)} of {len(validation.get('statistical_precision') or {})}")
    for reason in validation.get("reasons", ()):
        st.write(f"- **{label(reason['code'])}**: {reason.get('detail', '')}")

    for warning in record.get("coverage_warnings") or ():
        st.warning(warning["detail"])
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
    with st.expander("Assignment and handling timeline by enquiry"):
        _assignment_timeline(result, record)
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


def _seconds_after(start, seconds):
    if not start or seconds is None:
        return None
    return (datetime.fromisoformat(start) + timedelta(seconds=seconds)).isoformat()


def _assignment_timeline(result, record):
    """Per-enquiry assignment against handling, for the pair's population (including exclusions)."""
    arms = (record["comparator"], record["candidate"])
    allocation = {row.split("#", 1)[1]: row for row in record.get("refs", ()) if row.startswith("allocations.csv#")}
    rows = []
    for episode in result.get("episodes", ()):
        if episode.get("assigned_arm") not in arms:
            continue
        received, assigned = episode.get("received_at"), episode.get("assignment_at")
        order = ("not recorded" if not assigned else
                 "before receipt" if assigned < received else "at receipt" if assigned == received else "after receipt")
        rows.append({
            "Enquiry": episode["root_enquiry_id"], "Assigned policy": episode["assigned_arm"],
            "Customer": episode.get("customer_id"), "Eligible": "yes" if episode.get("eligible") else "no",
            "Exclusions": ", ".join(episode.get("exclusion_reasons") or ()),
            "Received": received, "Assigned at": assigned, "Assignment vs receipt": order,
            "Method": episode.get("assignment_method"),
            "Allocation record": episode.get("assignment_ref") or allocation.get(f"ALLOC-{episode['root_enquiry_id']}", ""),
            "Handling": "AI only" if episode.get("ai_only_handling") else "human involved",
            "Human recovery": "yes" if episode.get("human_recovery") else "",
            "First reply": _seconds_after(received, episode.get("first_reply_seconds")),
            "Resolved": episode.get("resolved_at"), "Outcome": episode.get("outcome"),
        })
    selected = evidence_table(rows, key=f"timeline:{record['comparison_id']}", title="Enquiries in the pair",
                              filters=("Assigned policy", "Eligible", "Handling", "Assignment vs receipt"))
    if selected:
        st.write(f"**{selected['Enquiry']}** · assigned to {selected['Assigned policy']} "
                 f"({selected['Method'] or 'method not recorded'})")
        events = [("Received", selected["Received"]), ("Assigned", selected["Assigned at"]),
                  ("First reply", selected["First reply"]), ("Resolved", selected["Resolved"])]
        for name, at in sorted((event for event in events if event[1]), key=lambda event: event[1]):
            st.text(f"{at}  {name}")
        st.caption("Assigned groups stay intact: fallbacks, human rescues and crossovers count in the assigned group. "
                   f"Allocation record: {selected['Allocation record'] or 'none'}.")


# ------------------------------------------------------------------ downstream expense trail

def downstream_rows(package):
    """Included and excluded downstream items of one finance package, as table rows."""
    view = package["views"]["downstream"]
    return [{"Item": item.get("item_id"), "Enquiry": item.get("root_enquiry_id") or "",
             "Arm": item.get("arm") or "", "Kind": item.get("kind", ""),
             "Reverses": item.get("reverses") or "", "Net": item.get("net") or item.get("amount"),
             "Settlement": item.get("settlement", ""), "Payer": item.get("payer", ""),
             "Bucket": item.get("bucket_id", ""), "Source": item.get("source", ""),
             "Posted": item.get("posted_at", ""), "Status": status}
            for item, status in [*((i, "included") for i in view.get("items", ())),
                                 *((i, f"excluded: {i.get('reason')}") for i in view.get("excluded_items", ()))]]


def session_downstream_items():
    """Downstream items from the finance packages built in this session (no new calculation)."""
    rows, seen = [], set()
    for key, held in list(st.session_state.items()):
        if not str(key).startswith("review:finance:") or not isinstance(held, dict):
            continue
        for row in downstream_rows(held["package"]):
            identity = (row["Item"], row["Enquiry"], row["Status"])
            if identity not in seen:
                seen.add(identity)
                rows.append(row)
    return rows


def render_downstream_trail(rows, *, key, title="Downstream incidents, expenses and credits"):
    """incident → expense → credit, from the finance package's reconciled downstream items."""
    selected = evidence_table(rows, key=key, title=title, filters=("Arm", "Kind", "Payer", "Settlement", "Status"),
                              empty_reason="No downstream records are in a finance package built in this session.")
    if selected:
        original = selected["Reverses"] or selected["Item"]
        chain = [row for row in rows if row["Item"] == original or row["Reverses"] == original]
        st.write("**Trace**")
        st.text(f"Enquiry  : {selected['Enquiry'] or 'none'} · arm {selected['Arm'] or 'not compared'}")
        for row in chain:
            st.text(f"{row['Kind']:<8} : {row['Item']} {row['Net']} · {row['Settlement']} · payer {row['Payer']} · "
                    f"{row['Source']} · {row['Status']}")
        net = sum((Decimal(str(row["Net"])) for row in chain if row["Status"] == "included" and row["Net"]),
                  Decimal(0))
        st.caption(f"Net counted for this incident: {money(net)}. Each source document line counts once.")


# ------------------------------------------------------------------ finance package

def _refs(text):
    return [ref.strip() for ref in text.split(",") if ref.strip()]


def _finance_form(result, record):
    ledger = result.get("cost_ledger", {})
    synthetic = (result.get("data_readiness") or {}).get("dataset_origin") == "synthetic"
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
        values = second.text_input("Values per extra success (comma separated)", value="",
                                   help="Optional values to test. Break-even under the largest assumptions is always shown.")
        statuses = ["illustrative"] if synthetic else ["illustrative", "company_reviewed"]
        evidence_status = third.selectbox("Evidence status", statuses, format_func=label,
                                          help="Synthetic data stays illustrative.")
        st.write("**Downstream incidents and expenses**")
        scope_col, file_col = st.columns([1, 2])
        downstream = scope_col.selectbox("Downstream scope", ["not_assessed", "out_of_scope", "included"],
                                         format_func=label)
        upload = file_col.file_uploader("Downstream records (JSON with buckets and records)", type=["json"],
                                        help="Fields are listed in docs/INTERFACES_ATTRIBUTION_FINANCE_DECISION.md.")
        example = file_col.checkbox("Use the synthetic demo records (qa/fixtures/downstream_demo.json)",
                                    value=False, disabled=not synthetic)
        st.write("**Finance review**")
        review_col, reviewer_col, refs_col = st.columns(3)
        review_state = review_col.selectbox("Package review", ["draft", "reviewed"], format_func=label)
        reviewer = reviewer_col.text_input("Finance reviewer")
        review_refs = refs_col.text_input("Finance evidence references (comma separated)")
        submitted = st.form_submit_button("Recalculate scenario")
    if not submitted:
        return None
    inputs = {"outcome": OUTCOMES[outcome], "payer": payer.strip(), "currency": currency.strip().upper(),
              "horizon": [horizon_start.strip(), horizon_end.strip()], "ledger_freeze": freeze.strip(),
              "downstream": {"scope": downstream}, "evidence_status": evidence_status}
    if downstream == "included":
        if upload is not None:
            if upload.size > MAX_DOWNSTREAM_BYTES:
                raise ValueError("The downstream records file exceeds 5 MiB.")
            spec = json.loads(upload.getvalue().decode("utf-8-sig"))
        elif example:
            spec = json.loads(DOWNSTREAM_EXAMPLE.read_text(encoding="utf-8"))
        else:
            raise ValueError("Upload downstream records or choose another downstream scope.")
        if not isinstance(spec, dict):
            raise ValueError("Downstream records must be a JSON object.")
        inputs["downstream"] = {key: value for key, value in spec.items()
                                if key in ("scope", "buckets", "records", "required_buckets")}
        inputs["downstream"]["scope"] = "included"
    if review_ref.strip():
        inputs["uncertainty"] = {"source": "comparison_record", "review_ref": review_ref.strip()}
    if values.strip():
        inputs["scenario"] = {"values_per_success": _refs(values)}
    if review_state == "reviewed" or reviewer.strip() or review_refs.strip():
        inputs["review"] = {"state": review_state, "reviewer": reviewer.strip() or None,
                            "evidence_refs": _refs(review_refs)}
    return inputs


def render_finance(result, policy, record):
    st.subheader("Financial assessment")
    key = _state("finance", record["comparison_id"], result)
    try:
        inputs = _finance_form(result, record)
    except (ValueError, UnicodeDecodeError) as error:
        st.error(str(error))
        inputs = None
    if inputs is not None:
        try:
            bundle = write_run_bundle(RUNS, result, policy)
            package = build_finance_package(bundle, record["comparison_id"], inputs)
            st.session_state[key] = {"package": package, "bundle": str(bundle)}
            st.session_state.pop(_state("decision", record["comparison_id"], result), None)
        except (OSError, ValueError, KeyError) as error:
            st.error(str(error))
    held = st.session_state.get(key)
    run_id = (result.get("run_provenance") or {}).get("run_id")
    if held and ((held["package"].get("bindings") or {}).get("run_id") != run_id
                 or (held["package"].get("bindings") or {}).get("comparison_id") != record["comparison_id"]):
        st.session_state.pop(key, None)
        held = None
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
        for reason in downstream.get("reasons", ()):
            st.text(f"Downstream: {label(reason['code'])} {reason.get('detail') or ''}")
        capacity = package.get("capacity") or {}
        st.text(f"Active hours released per 1,000 enquiries: {money(capacity.get('active_hours_released_per_1000'))} "
                f"({capacity.get('note', '')})")
    if scenario.get("assumption_sensitivity"):
        st.write("**Sensitivity to the largest assumptions**")
        st.dataframe([{"Assumption": row["assumption"],
                       "Extra successes per 1,000": f"{Decimal(row['extra_successes_per_enquiry']) * 1000:,.1f}",
                       "Threshold": money(row["threshold"]) if row["threshold"] != "unbounded" else "unbounded",
                       "Reading": row["reading"]} for row in scenario["assumption_sensitivity"]], hide_index=True)
    if scenario.get("sensitivity"):
        st.dataframe([{"Value per success": row["value_per_success"],
                       "Net value per enquiry": money(row["net_value_per_enquiry"]),
                       "Range with unknown outcomes": " to ".join(map(money, row["net_value_bounds"] or ())) or "n/a"}
                      for row in scenario["sensitivity"]], hide_index=True)
    if downstream.get("scope") == "included":
        with st.expander("Downstream buckets and items", expanded=downstream["status"] != "reconciled"):
            st.dataframe(downstream.get("buckets", []), hide_index=True)
            render_downstream_trail(downstream_rows(package), key=f"downstream:{package['package_id']}")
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
        st.write("**Safety approval**")
        first, second = st.columns(2)
        confidence = first.text_input("Safety confidence (one-sided, 0.5-0.999)", value="0.95")
        safety_ref = second.text_input("Safety approval reference", value="",
                                       help="The reference of the approval that sets the safety confidence.")
        st.write("**Downside evidence**")
        first, second = st.columns(2)
        material = first.selectbox("Material downside from wrong answers", ["Not assessed", "No", "Yes"])
        downside_ref = second.text_input("Downside assessment reference", value="",
                                         help="Required when a material downside exists.")
        st.write("**Business value and incidents**")
        first, second, third = st.columns(3)
        value = first.text_input("Value per extra success", value="")
        value_ref = second.text_input("Value evidence reference", value="")
        incidents = third.text_input("Serious incident enquiry IDs (comma separated)", value="")
        submitted = st.form_submit_button("Assess decision")
    if not submitted:
        return None
    service = {"critical_failure_definition": definition.strip() or None, "approval_ref": approval.strip() or None,
               "max_critical_rate": max_critical.strip() or None, "min_service_rate": min_service.strip() or None,
               "max_degradation": degradation.strip() or None}
    downside = {"material": {"Not assessed": None, "No": False, "Yes": True}[material]}
    if downside["material"] and downside_ref.strip():
        downside.update(assessed=True, reference=downside_ref.strip())
    return {"outcome": outcome, "service": service,
            "safety": {"confidence": confidence.strip() or "0.95", "approval_ref": safety_ref.strip() or None},
            "downside": downside, "value_per_success": value.strip() or None,
            "value_evidence_ref": value_ref.strip() or None, "serious_incident_ids": _refs(incidents)}


def render_decision(result, record, package, bundle):
    st.subheader("Suggested action and review")
    key = _state("decision", record["comparison_id"], result)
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
    render_decision_history(store, decision["lineage_key"], current_id=decision["decision_id"])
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
        terms = None
        if saved["suggested_action"] == "propose_monitored_expansion":
            st.caption("Service owner approval of an expansion also records these terms.")
            term_cols = st.columns(4)
            terms = {key: column.text_input(label(key), key=f"terms:{decision_id}:{key}")
                     for column, key in zip(term_cols, SERVICE_OWNER_TERMS)}
        if st.form_submit_button("Record review"):
            try:
                store.review(decision_id, reviewer=reviewer, role=role, scope=scope, disposition=disposition,
                             notes=notes, evidence_refs=_refs(refs), fingerprint=saved["decision_fingerprint"],
                             service_owner_terms=terms)
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(str(error))
    with st.form(f"company_approval:{decision_id}"):
        st.write("**Formal company approval** (records the company's own approval reference; changes no deployment)")
        first, second = st.columns(2)
        reference = first.text_input("Company approval reference")
        recorded_by = second.text_input("Recorded by")
        if st.form_submit_button("Record company approval"):
            try:
                store.record_company_approval(decision_id, reference=reference, recorded_by=recorded_by,
                                              fingerprint=saved["decision_fingerprint"])
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(str(error))


def render_decision_history(store, lineage_key, *, current_id=None):
    """Earlier decision versions for the same pair, comparison, outcome and run; select one to reopen it."""
    try:
        identifiers = store.history(lineage_key)
    except (OSError, ValueError) as error:
        st.error(f"The decision history could not be read: {error}")
        return
    rows = []
    for identifier in identifiers:
        try:
            opened = store.open(identifier, verify_artifacts=False)
        except (OSError, ValueError) as error:
            rows.append({"Decision": identifier, "Action": "", "State": f"unreadable: {error}", "Created": "",
                         "Finance package": "", "Current": ""})
            continue
        created = next((event["at"] for event in opened["events"] if event["kind"] == "created"), "")
        rows.append({"Decision": identifier, "Action": opened["suggested_action"], "State": opened["approval_state"],
                     "Created": created,
                     "Finance package": ((opened.get("bindings") or {}).get("finance") or {}).get("package_id", ""),
                     "Current": "yes" if identifier == current_id else ""})
    selected = evidence_table(rows, key=f"history:{lineage_key}", title="Decision versions",
                              filters=("State", "Action"), empty_reason="No decision has been saved for this pair yet.")
    if selected and selected["Decision"] != current_id and not selected["State"].startswith("unreadable"):
        st.write(f"**Reopened {selected['Decision']}**")
        try:
            _review_record(store, store.open(selected["Decision"]))
        except (OSError, ValueError) as error:
            st.error(f"The saved decision failed verification: {error}")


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
