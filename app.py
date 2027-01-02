"""Local workspace for inspecting shipment support and comparing handling policies."""

from contextlib import contextmanager
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

import streamlit as st

from evaluator.analysis import DEFAULT_CONFIG, analyze_loaded
from evaluator.causes import CAUSES, WHERE, find_causes
from evaluator.claim_reader import OllamaClaimReader
from evaluator.comparisons import interval_rule, percent
from evaluator.exports import EXPORT_FILENAMES, load_exports
from evaluator.one_group import without_groups
from evaluator.reporting import disagreement_rows, format_measure, label, make_downloads, metric_basis, metric_evidence, metric_id_rows, metric_rows, operational_rows, write_run_bundle
from evaluator.recommendation import assess_recommendation
from evaluator.upgrade_value import assess_error_loss_scenario, assess_upgrade
from evaluator.verification import _settings
from evaluator.grading import grade_enquiry
from input_quality_ui import render_data_statement, render_input_quality
from intake_ui import IMPORTS, render_company_import
from pilot.approval import APPROVAL_FILENAME, audit_for_evaluation
from ui_components import calculation_and_evidence, evidence_table, select_pair, select_view
from ui_review import (render_comparison_record, render_downstream_trail, render_value_and_decision,
                       session_downstream_items)


HERE = Path(__file__).resolve().parent
DATASETS = HERE / "datagen" / "datasets"
RUNS = HERE / "runs"
POLICY = HERE / "evaluator" / "policy.json"
MAX_UPLOAD = 100 * 1024**2
MAX_EXPANSION = 300 * 1024**2
# Every file the evaluator loads, plus the copied service rules and the intake approval record.
EXPORT_FILES = set(EXPORT_FILENAMES) | {"service_rules.yaml", APPROVAL_FILENAME}
DEMONSTRATIONS = {
    "Three handling policies · clean demo": DATASETS / "release_1" / "demo" / "exports",
    "Tiny dataset": DATASETS / "release_1" / "tiny" / "exports",
    "Development dataset": DATASETS / "release_1" / "dev" / "exports",
    "Damaged exports": DATASETS / "release_1" / "damaged" / "exports",
    "Identical agent policies": DATASETS / "release_1" / "null_effect" / "exports",
    "Before and after rollout": DATASETS / "release_1" / "confounded" / "exports",
    "Staged regional rollout": DATASETS / "release_1" / "staged" / "exports",
    "Allocation mismatch (declared split differs)": DATASETS / "release_1" / "allocation_mismatch" / "exports",
    "S28 · Vessel status and ETA": DATASETS / "scenarios" / "S28" / "exports",
    "S32 · Wrong container with human recovery": DATASETS / "scenarios" / "S32" / "exports",
    "S33 · Missed escalation with human recovery": DATASETS / "scenarios" / "S33" / "exports",
}
UPLOAD = "Upload an approved exports ZIP"


@contextmanager
def unpack_exports(payload):
    """Accept only direct, regular, recognized entries beneath exports/."""
    if len(payload) > MAX_UPLOAD:
        raise ValueError("The ZIP is larger than the 100 MiB upload limit.")
    try:
        with ZipFile(BytesIO(payload)) as archive:
            members = {}
            expanded_size = 0
            for entry in archive.infolist():
                mode = stat.S_IFMT(entry.external_attr >> 16)
                name = entry.filename
                if entry.orig_filename != name or entry.flag_bits & 1:
                    raise ValueError("ZIP entries must be unencrypted and have valid names.")
                if name == "exports/" and entry.is_dir() and mode in (0, stat.S_IFDIR):
                    continue
                parts = name.split("/")
                if len(parts) != 2 or parts[0] != "exports" or parts[1] not in EXPORT_FILES:
                    raise ValueError("Place only supported export files directly inside the exports folder.")
                if mode not in (0, stat.S_IFREG) or entry.is_dir():
                    raise ValueError("ZIP entries must be regular files.")
                if entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError("Use a standard stored or deflated ZIP.")
                filename = parts[1]
                if filename in members:
                    raise ValueError(f"The ZIP repeats {filename}.")
                members[filename] = entry
                expanded_size += entry.file_size
                if expanded_size > MAX_EXPANSION:
                    raise ValueError("The expanded exports exceed the 300 MiB limit.")
            if not {"export_metadata.json", "enquiries.csv"} <= members.keys():
                raise ValueError("The ZIP must contain exports/export_metadata.json and exports/enquiries.csv.")
            with TemporaryDirectory(prefix="shipment-evaluation-") as temporary:
                root = Path(temporary) / "exports"
                root.mkdir()
                for filename, entry in members.items():
                    with archive.open(entry) as source, (root / filename).open("xb") as target:
                        shutil.copyfileobj(source, target, length=64 * 1024)
                    if (root / filename).stat().st_size != entry.file_size:
                        raise ValueError(f"The ZIP entry {filename} has an inconsistent size.")
                yield root
    except BadZipFile as error:
        raise ValueError("The uploaded file is not a valid ZIP archive.") from error


def _available_demos():
    datasets = {name: path for name, path in DEMONSTRATIONS.items() if path.is_dir()}
    prepared = st.session_state.get("shipment_import_path")
    if prepared:
        path = Path(prepared)
        if path.is_dir() and path.resolve().is_relative_to(IMPORTS.resolve()):
            datasets["Approved company files"] = path
    return datasets


def _apply_theme():
    st.markdown(
        """<style>
        .stApp, [data-testid="stHeader"] { background: #fff; color: #171717; }
        [data-testid="stAppViewContainer"] { color: #171717; }
        [data-testid="stMainBlockContainer"] { max-width: 75rem; padding-top: 3.2rem; }
        h1, h2, h3 { color: #151515; letter-spacing: -.025em; }
        h1 { font-size: clamp(1.85rem, 5vw, 3rem); line-height: 1.13; }
        [data-testid="stCaptionContainer"] p { color: #484848; }
        [data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
        [data-testid="stMetric"] { padding: .8rem 1rem; border: 1px solid #d8d8d8; border-radius: .35rem; }
        .stButton button[kind="primary"], [data-testid="stFormSubmitButton"] button[kind="primary"] {
          background: #202020; color: #fff; border-color: #202020;
        }
        [role="tab"][aria-selected="true"] { color: #171717; }
        [data-baseweb="tab-highlight"] { background: #171717; }
        [data-testid="stAlertContainer"] { background: #f1f1f1; color: #202020; }
        </style>""",
        unsafe_allow_html=True,
    )


def _metric_name(key):
    if key == "human_minutes_per_enquiry":
        return "Active human minutes per request"
    if key == "eta_request_answered":
        return "Requested ETA answered"
    return label(key)


def _number(value):
    return str(value) if value is not None else "Unavailable"


def _timeline_detail(detail):
    if not isinstance(detail, dict):
        return detail or ""
    parts = []
    for field, value in detail.items():
        if value is None:
            continue
        if field == "steps":
            steps = []
            for step in value:
                success = step.get("success")
                status = "ok" if success is True else "failed" if success is False else "unconfirmed"
                if step.get("tool"):
                    steps.append(f"{step['tool']} ({status})")
            value = ", ".join(steps)
        parts.append(f"{label(field)} {value}")
    return " · ".join(parts)


def _readiness(result):
    render_data_statement(result.get("data_statement"))
    data = result.get("data_readiness", {})
    groups = result.get("group_metrics", {})
    columns = st.columns(3)
    columns[0].metric("Eligible initial requests", data.get("eligible_roots", 0))
    columns[1].metric("Handling groups", sum(1 for group in groups.values() if group.get("n", 0)))
    quality = result.get("input_quality")
    notices = quality.get("issues", []) if quality else data.get("input_issues", [])
    columns[2].metric("Input issues", len(notices))
    if quality:
        render_input_quality(result)
    readiness = result.get("readiness_assessment", {})
    if readiness:
        st.subheader("What can we measure from these records?")
        st.table([
            {"Result": item["title"], "Evidence": label(item["status"]),
             "Share we can check": format_measure(item.get("coverage"), "rate"), "Evidence check": item["reason"]}
            for item in readiness["capabilities"]
        ])
        st.caption("The share includes both successes and failures we can verify. Pilot accuracy still needs review with the company.")
        with st.expander("Source fields, joins, and extraction gaps"):
            st.dataframe(readiness.get("joins", []), hide_index=True)
            st.json({"tables": readiness.get("tables", []), "issues": readiness.get("issues", [])})
    if data.get("study_period"):
        st.write("**Study period**  " + " to ".join(map(str, data["study_period"])))
    if data.get("data_cutoff"):
        st.write(f"**Evidence cutoff**  {data['data_cutoff']}")
    provenance = result.get("run_provenance", {})
    if provenance.get("policy_version"):
        st.write(f"**Applied grading policy**  {provenance['policy_version']}")
    if approval := provenance.get("intake_approval"):
        with st.expander("Approved intake revision"):
            st.text(approval["approval_id"])
            st.text(f"Reviewed by {approval['reviewer']} · {approval['approved_at']}")
            st.text(approval["review_note"])
            if audit := provenance.get("intake_audit"):
                st.write(f"**Normalized exports**  {label(audit['exports'])}")
                st.write(f"**Source audit**  {label(audit['source_audit'])}")
                if audit.get("lineage_label"):
                    st.caption(audit["lineage_label"])
                for problem in audit.get("problems", []):
                    st.warning(problem)
            if approval["limitations"]:
                st.write("**Limitations recorded at approval**")
                for note in approval["limitations"]:
                    st.text(note)
    extraction = provenance.get("claim_extraction")
    if extraction and extraction.get("provider") in {"openai", "anthropic"}:
        record = extraction.get("run_record") or {}
        st.write(f"**Reply reader**  Hosted {extraction['provider'].title()} · {extraction['model']}")
        st.caption(f"Hosted calls {extraction['reads']} of {extraction['max_reads']} allowed. "
                   f"Estimated evaluator inference spend USD {record.get('estimated_spend_usd', '?')} "
                   f"(rate card {record.get('rate_card_as_of', '?')}; the provider invoice is authoritative and this "
                   "is separate from support deployment cost). Failures: "
                   f"{record.get('failures') or 'none'}. Unread replies stay unknown or need review.")
        with st.expander("Hosted reader run details"):
            model_ids = record.get("provider_reported_models") or []
            st.write("Provider-reported model " + (", ".join(model_ids) or "Unavailable"))
            if record.get("reviewed_synthetic_fixture"):
                st.write(f"Reviewed synthetic fixture {record['reviewed_synthetic_fixture']}")
            elapsed = record.get("network_elapsed_seconds")
            if elapsed is not None:
                st.write(f"Time waiting on provider {elapsed:.3f} seconds")
            st.json(record.get("usage") or {}, expanded=False)
    elif extraction:
        st.write(f"**Reply reader**  Local Ollama · {extraction['model']}")
        if not extraction.get("reads"):
            st.warning("The local model read no replies in this run, so reply findings stay unknown. "
                       "Check that Ollama is running and the model is installed, then run again.")
        st.caption(f"Local model calls {extraction['reads']} of {extraction['max_reads']} allowed. "
                   "Each extracted claim is checked against operational records. See Enquiry evidence for review items.")
    else:
        st.caption("Local AI reply reading was off for this run.")
    if data.get("comparison_status"):
        st.write(f"**Comparison readiness**  {label(data['comparison_status'])}")
    if data.get("randomization_limit"):
        st.caption(data["randomization_limit"])
    exclusions = data.get("exclusion_counts", {})
    if exclusions:
        st.dataframe(
            [{"Exclusion": label(reason), "Initial requests": count} for reason, count in exclusions.items()],
            hide_index=True,
        )
    if data.get("files"):
        with st.expander("Input files and hashes"):
            st.dataframe(data["files"], hide_index=True)
    if not quality and data.get("input_issues"):
        with st.expander("Input issues"):
            st.json(data["input_issues"])
    if result.get("limitations"):
        with st.expander("Limits of the evidence", expanded=True):
            for item in result["limitations"]:
                st.write(item.get("message", item) if isinstance(item, dict) else item)


def _metric_table_row(row, value, basis):
    bounds = row.get("bounds")
    return {
        "Group": label(row["arm"]) if row["arm"] != "all_confirmed_roots" else "All confirmed roots",
        "Measure": row.get("label") or _metric_name(row["metric"]), "Result": value,
        "Basis": basis, "Assessable / unknown": metric_evidence(row),
        "Coverage": format_measure(row.get("coverage"), "fraction"),
        "Missing-evidence bounds": (" to ".join(format_measure(bound, row["unit"]) for bound in bounds)
                                    if bounds else ""),
        "Definition": row.get("basis") or "",
        "Evidence gap": label(row["reason"]) if row.get("reason") else "",
    }


def _metric_request_trace(rows, scope):
    sources = {
        f"{label(row['arm'])} · {row.get('label') or _metric_name(row['metric'])}": row
        for row in rows if metric_id_rows(row)
    }
    if sources:
        with st.expander("Requests behind a measure"):
            key = st.selectbox("Select a measure", list(sources), key=f"metric_trace:{scope}")
            row = sources[key]
            st.write(metric_basis(row))
            st.dataframe(
                [{"Initial enquiry": entry["id"], "Role in the calculation": entry["role"]}
                 for entry in metric_id_rows(row)],
                hide_index=True,
            )
            st.caption("Search for an ID in Enquiry evidence to review the shipment, replies and case records.")


def _operations_and_qa(result):
    operations = result.get("operational_metrics") or {}
    st.subheader("Descriptive operations")
    if operations:
        st.caption(f"{operations['population']} {operations['use_restriction']}")
        top = st.columns(4)
        top[0].metric("Confirmed roots", f"{operations['roots']:,}")
        top[1].metric("Without recorded assignment", f"{operations['unassigned_roots']:,}")
        top[2].metric("Immature at the cutoff", f"{operations['immature_roots']:,}")
        top[3].metric("Root status to review", f"{len(operations['review']):,}")
        st.caption(operations["window_note"] + " " + operations.get("cost_note", ""))
        st.toggle("Show recorded-assignment segments", key="shipment_all_operations")
        rows = [row for row in operational_rows(result)
                if st.session_state.get("shipment_all_operations") or row["arm"] == "all_confirmed_roots"]
        st.dataframe([_metric_table_row(row, format_measure(row["value"], row.get("unit")), metric_basis(row))
                      for row in rows], hide_index=True, height=390)
        _metric_request_trace(rows, "operations")
        if operations["review"]:
            with st.expander("Contacts whose root status needs review"):
                st.dataframe(operations["review"], hide_index=True)
    qa = result.get("company_qa") or {}
    st.subheader("Company QA comparison")
    if qa.get("status") not in {"compared", "no_comparable_pairs"}:
        st.info(qa.get("reason") or "No company QA labels were supplied.")
        return
    st.caption(qa["reference"] + " " + qa["sample_coverage"]["note"])
    counts = qa["counts"]
    columns = st.columns(5)
    for panel, (title, key) in zip(columns, (
            ("Paired", "paired"), ("Agreement", "agreement"),
            ("Company pass · evaluator fail", "company_pass_evaluator_fail"),
            ("Company fail · evaluator pass", "company_fail_evaluator_pass"), ("Unknown", "unknown"))):
        panel.metric(title, f"{counts[key]:,}")
    st.caption(f"Unmatched {counts['unmatched']:,} · incompatible {counts['incompatible']:,} · "
               f"rejected {counts['rejected']:,} · conflicting {counts['conflicting']:,}. Sample coverage "
               f"{qa['sample_coverage']['labelled_enquiries']:,} of {qa['sample_coverage']['in_scope_enquiries']:,} "
               "in-scope enquiries.")
    if qa["disagreements"]:
        st.write("**Disagreements to investigate**")
        st.dataframe([{
            "Enquiry": item["enquiry_id"], "Reply": item["response_id"], "Company criterion": item["criterion_key"],
            "Company": item["company_label"], "Evaluator": item["evaluator_label"],
            "Category": label(item["category"]), "Evaluator reason": item.get("evaluator_reason") or "",
            "Company source": item.get("source_ref") or item["source"],
            "Evaluator evidence": ", ".join(item.get("evaluator_refs") or []),
        } for item in qa["disagreements"]], hide_index=True)
    for group, title in (("unmatched", "Unmatched rows"), ("incompatible", "Incompatible rows"),
                         ("rejected", "Rejected rows"), ("conflicting", "Conflicting ratings")):
        if qa.get(group):
            with st.expander(f"{title} ({len(qa[group]):,})"):
                st.dataframe(qa[group], hide_index=True)


def _comparisons(result):
    if without_groups(result):
        st.info("No record shows which enquiries went to which way of handling, so there is nothing to compare. Operations and QA describes "
                "today's handling as a whole. For a comparison, new enquiries have to go to the AI agent or to staff at random, with a record of who got which.")
        return
    render_comparison_record(result)
    st.divider()
    groups = result.get("group_metrics", {})
    st.caption("Verified resolutions at the comparison checkpoint")
    overview = st.columns(3)
    for panel, (arm, metrics) in zip(overview, groups.items()):
        resolution = metrics["verified_resolution_rate"]
        panel.metric(label(arm), format_measure(resolution["value"], resolution["unit"]))
        panel.caption(f"{metrics['n']:,} eligible requests")
    selected_measurements = [
        "verified_resolution_rate", "first_answer_accuracy", "critical_initial_failure_rate",
        "unknown_rate", "human_minutes_per_request", "cost_per_request", "cost_per_verified_resolution",
    ]
    visible = st.toggle("Show all group measures")
    group_rows = [row for row in metric_rows(result) if visible or row["metric"] in selected_measurements]
    st.subheader("Service quality, human effort, and costs")
    if group_rows and any(group.get("n") for group in groups.values()):
        st.dataframe([_metric_table_row(row, format_measure(row["value"], row.get("unit")), metric_basis(row))
                      for row in group_rows], hide_index=True, height=390)
        _metric_request_trace(group_rows, "comparison")
    else:
        st.info("This input provides no eligible assigned groups. Individual evidence remains available.")
    st.subheader("Deployment comparisons")
    if rule := interval_rule(result.get("analysis_config", {})):
        st.caption(rule)
    for comparison in result.get("comparisons", []):
        title = f"{label(comparison['treatment'])} versus {label(comparison['comparator'])}"
        has_groups = bool(comparison.get("comparator_n") and comparison.get("treatment_n"))
        with st.expander(title, expanded=has_groups):
            status = label(comparison.get("status", "unavailable"))
            reason = comparison.get("reason")
            st.write(f"**{status}**  {reason or ''}")
            rows = []
            for key, record in comparison.get("metrics", {}).items():
                unit = record.get("unit")
                interval = record.get("interval")
                spread = (" to ".join(format_measure(bound, unit) for bound in interval)
                          + f" ({percent(record.get('confidence_level') or 0.95)})") if interval else "Unavailable"
                bounds = record.get("identification_bounds")
                outer = " to ".join(format_measure(bound, unit) for bound in bounds) if bounds else ""
                rows.append({
                    "Measure": _metric_name(key),
                    "Difference": format_measure(record.get("estimate"), unit),
                    "Sampling interval": spread,
                    "Bounds with unknown outcomes": outer,
                    "Interpretation": ("Randomized estimate" if record.get("causal_interpretation") else
                                       "Unavailable" if record.get("estimate") is None else "Descriptive"),
                    "Evidence gap": label(record["reason"]) if record.get("reason") else "",
                    "Interpretation limit": record.get("interpretation_limit") or "",
                })
            if rows:
                st.dataframe(rows, hide_index=True)
            hours = comparison.get("capacity_hours_per_1000")
            value = comparison.get("capacity_resource_value_per_1000")
            currency = result.get("cost_ledger", {}).get("currency")
            if hours is not None:
                st.write(f"**Capacity released per 1,000 enquiries**  {format_measure(hours, 'hours')}")
            if value is not None:
                st.write(f"**Estimated resource value per 1,000 enquiries**  {format_measure(value, currency)}")
            if comparison.get("diagnostics"):
                st.json(comparison["diagnostics"], expanded=False)
    if not result.get("comparisons"):
        st.info("Comparison results appear when the exports contain an eligible comparison population.")
    diagnostics = result.get("data_readiness", {})
    if diagnostics.get("monthly_trends") or diagnostics.get("rollout_records"):
        with st.expander("Rollout and monthly counts"):
            for field, title in (("monthly_trends", "Monthly results"), ("intake_mix", "Enquiry mix"),
                                 ("rollout_records", "Rollout records")):
                if diagnostics.get(field):
                    st.write(f"**{title}**")
                    st.dataframe(diagnostics[field], hide_index=True)


@st.fragment
def _upgrade_value(result):
    pairs = [
        (item["comparator"], item["treatment"])
        for item in result.get("comparisons", [])
        if item.get("comparator_n") and item.get("treatment_n")
    ]
    if not pairs:
        st.info("Run an evaluation with two eligible handling policies to compare their value.")
        return

    priorities = {
        "verified_resolution_within_target": "Verified resolution within the time target",
        "verified_resolution": "Verified resolution by the end of follow-up",
        "first_answer_accuracy": "Verified correct first answer",
    }
    success_names = {
        "verified_resolution_within_target": "resolution within the time target",
        "verified_resolution": "verified resolution",
        "first_answer_accuracy": "verified correct first answer",
    }
    followup_minutes = result["analysis_config"]["comparison_followup_days"] * 1440
    currency = result.get("cost_ledger", {}).get("currency")
    left, right = st.columns(2)
    with left:
        comparator, treatment = select_pair(pairs, label, key_suffix="upgrade")
    priority = right.selectbox("Business priority", tuple(priorities), format_func=priorities.get,
                               key="upgrade_priority")
    left, right = st.columns(2)
    target_minutes = left.number_input(
        "Resolution time target (minutes)", min_value=1, max_value=followup_minutes,
        value=60, step=1, key=f"upgrade_target_{followup_minutes}",
        help="Count requests whose resolution was verified and occurred within this many minutes of intake.",
    )
    decision_scope = f"{result['run_provenance']['run_id']}:{comparator}:{treatment}"
    value_scope = f"{decision_scope}:{priority}"
    if priority == "verified_resolution_within_target":
        value_scope += f":{target_minutes}"
    value = right.number_input(
        f"Value of one additional success ({currency or 'currency'})", min_value=0.0, value=None,
        step=0.50, format="%.2f", placeholder="Optional", key=f"upgrade_value:{value_scope}",
        disabled=currency is None,
        help=f"Enter what one extra {success_names[priority]} is worth beyond costs already in the ledger.",
    )
    assessments = {
        key: assess_upgrade(result, comparator, treatment, key,
                            target_seconds=int(target_minutes) * 60 if key == "verified_resolution_within_target" else None,
                            value_per_success=value if key == priority else None)
        for key in priorities
    }
    assessment = assessments[priority]
    change = assessment["success_difference"]
    cost = assessment["incremental_cost_per_request"]
    break_even = assessment["break_even_value_per_success"]
    loss_limit = assessment["max_value_per_lost_success"]
    difference, outcomes, threshold = st.columns(3)
    difference.metric("Cost change per request", format_measure(cost, currency))
    outcomes.metric("Change in verified successes per 1,000", f"{change * 1000:+.1f}" if change is not None else "Unavailable")
    threshold.metric("Break-even value per extra success" if loss_limit is None else "Break-even value per lost success",
                     format_measure(break_even if loss_limit is None else loss_limit, currency))
    decision_panel = st.container()

    if assessment["break_even_value_bounds"] is not None:
        lower, upper = assessment["break_even_value_bounds"]
        if upper is None:
            st.caption(f"Break-even starts at {format_measure(lower, currency)} in the most favorable case. "
                       "The gain could disappear once the unknown outcomes are resolved.")
        else:
            st.caption(f"The break-even range from missing outcomes is {format_measure(lower, currency)} to "
                       f"{format_measure(upper, currency)} per extra success.")
    if loss_limit is not None:
        st.caption("The treatment cost less and had fewer verified successes. The threshold is the most one lost "
                   "success could be worth before it outweighs the modeled savings at the observed rates.")
    elif cost is not None and change is not None and cost > 0 and change <= 0:
        st.caption("The verified results show higher cost without a gain on this priority.")
    elif cost is not None and change is not None and cost <= 0 and change >= 0:
        st.caption("The verified results show no extra cost and no loss on this priority.")
    if cost is None:
        st.warning("A cost comparison needs complete costs in one currency for both handling policies.")
    elif assessment["estimated_costs"]:
        st.caption("Cost includes modeled resource use or allocations. Use the ledger to check those assumptions.")
    if assessment["comparison_status"] != "randomized_assignment":
        st.caption("The comparison describes the observed groups. Check the study design before attributing a difference to the upgrade.")

    net = assessment["net_value_per_request"]
    if net is not None:
        st.write(f"**Illustrative net value per request**  {format_measure(net, currency)}")
        lower, upper = assessment["net_value_bounds"]
        st.caption(f"Possible range with the same costs and value assumption: {format_measure(lower, currency)} "
                   f"to {format_measure(upper, currency)} per request.")
        if assessment["status"] == "inconclusive_missing_evidence":
            st.warning("The unknown outcomes leave the cost justification uncertain at the value entered.")
        elif assessment["status"] == "modeled_benefit_exceeds_cost":
            st.write("The treatment yields higher modeled value on this priority throughout the range.")
        elif assessment["status"] == "modeled_cost_exceeds_benefit":
            st.write("The treatment yields lower modeled value on this priority throughout the range.")
        elif assessment["status"] == "modeled_break_even":
            st.write("The two policies break even on this priority at the value entered.")
    elif cost is not None:
        st.caption("Enter your value per success to see how it compares with the change in cost.")

    rows = []
    for key, item in assessments.items():
        delta_bounds = item["success_difference_bounds"]
        rows.append({
            "Outcome": priorities[key],
            **{
                label(arm): (f"{data['successes']:,}/{data['eligible']:,} verified · {data['unknown']:,} unknown")
                for arm, data in item["metrics"].items()
            },
            "Change with unknowns": (" to ".join(format_measure(endpoint * 100, "pp") for endpoint in delta_bounds)
                                     if delta_bounds is not None else "Unavailable"),
        })
    st.dataframe(rows, hide_index=True)
    st.caption("Each row uses all eligible requests. The ranges show how missing outcomes could change the "
               "comparison. Sampling uncertainty and the value of other outcomes are outside those ranges.")
    critical_checks = []
    for arm in (comparator, treatment):
        failures = result["group_metrics"][arm].get("critical_initial_failure_rate", {})
        if failures.get("denominator"):
            critical_checks.append(f"{label(arm)} {failures['numerator']}/{failures['denominator']}")
    if critical_checks:
        st.caption("Critical first failures among assessable requests · " + " · ".join(critical_checks))
    with st.expander("Financial downside of wrong answers"):
        st.write("Test what happens if wrong answers lead to extra charges, such as a failed truck trip or compensation.")
        loss = st.number_input(
            f"Assumed additional loss per 1,000 enquiries ({currency or 'currency'})",
            min_value=0.0, value=None, step=100.0, placeholder="Optional", disabled=cost is None,
            key=f"error_loss:{decision_scope}",
            help="Enter the extra loss for the selected policy relative to the comparator. Count only costs outside the ledger and the entered value per success.",
        )
        if loss is not None and cost is not None:
            scenario = assess_error_loss_scenario(assessment, loss)
            assessment["error_loss_scenario"] = scenario
            st.metric("Cost change per request with assumed loss",
                      format_measure(scenario["cost_change_with_loss_per_request"], currency))
            if scenario["net_value_with_loss_bounds"] is not None:
                st.metric("Illustrative net value per request with assumed loss",
                          format_measure(scenario["net_value_with_loss_per_request"], currency))
                low, high = scenario["net_value_with_loss_bounds"]
                st.caption(f"Range with missing service outcomes {format_measure(low, currency)} to "
                           f"{format_measure(high, currency)} per request.")
            st.caption("The entered amount is hypothetical. If it could erase a favorable result, the recommendation asks for evidence before expanding.")
        elif cost is None:
            st.caption("Comparable scoped costs are needed to calculate this scenario.")
    with decision_panel:
        _render_decision(result, assessment, decision_scope, value_scope,
                         additional_loss_per_1000=loss if cost is not None else None)
    st.download_button("Download value assessment", json.dumps(assessment, indent=2, allow_nan=False),
                       file_name="upgrade_value.json", mime="application/json", on_click="ignore")


def _evaluate(path, policy, config, reader, audit):
    """The analysis, and the cause of every proven failure as far as the rules can prove one."""
    data = load_exports(path, analysis=True, require_approval=True)
    result = analyze_loaded(data, policy, config, claim_reader=reader, intake_audit=audit)
    return result, find_causes(result, data, policy)


def _render_decision(result, assessment, decision_scope, value_scope, *, additional_loss_per_1000=None):
    """Failure evidence only. The suggested action comes from the single decision engine further down."""
    st.subheader("Critical failures to review")
    if (result.get("input_quality") or {}).get("review_required", {}).get("required"):
        st.warning("Data issues need review before expansion. See Data readiness for the affected records.")
    decision = assess_recommendation(
        result, assessment["comparator"], assessment["treatment"], assessment["priority"],
        target_seconds=assessment["target_seconds"], value_per_success=None,
    )
    st.caption("This panel lists evidence only. The suggested action, its limits and its review are in "
               "**Suggested action and review** below, which uses only the enquiries of the validated comparison.")
    found = st.session_state.get("shipment_causes") or {"causes": [], "failures": []}
    causes = [cause for cause in found["causes"] if cause["group"] == assessment["treatment"]]
    failures = [failure for failure in found["failures"] if failure["group"] == assessment["treatment"]]
    if causes:
        st.markdown(f"**Why handling failed under {label(assessment['treatment'])}**")
        for cause in causes:
            st.write(f"**{cause['name']} · {cause['failures']:,} {'failure' if cause['failures'] == 1 else 'failures'}**")
            st.caption(f"Look in {WHERE[cause['fix_in']]}. Test: {cause['proposed_test']}")
        st.caption("These causes cover every proven failure, critical or not. A person confirms a cause before it supports a proposal.")
    if still_open := sum(failure["cause"] is None for failure in failures):
        st.caption(f"{still_open:,} proven {'failure has' if still_open == 1 else 'failures have'} no proven cause yet.")
    critical = decision["critical_check"]
    if critical["bounds"]:
        lower, upper = (format_measure(value, "rate") for value in critical["bounds"])
        st.caption(f"Critical failures at any reply in this sample: {lower} to {upper}. "
                   f"{critical['verified_failures']:,} verified, {critical['unknown']:,} unknown, "
                   f"{critical['eligible']:,} eligible.")
    with st.expander("Failure evidence and download"):
        if critical["failure_episode_ids"]:
            st.write("**Verified critical enquiry IDs**  " + ", ".join(critical["failure_episode_ids"][:8]))
            st.caption("Find an ID in Enquiry evidence. The download includes the full list.")
        if critical["unknown_episode_ids"]:
            st.write("**Enquiry IDs with unknown critical checks**  " + ", ".join(critical["unknown_episode_ids"][:8]))
        if failures:
            st.dataframe([{"Enquiry": failure["enquiry_id"], "Failure": label(failure["kind"]),
                           "Cause": CAUSES[failure["cause"]].name if failure["cause"] else "Not proven", "Why": failure["why"],
                           "Source records": ", ".join(failure["refs"])} for failure in failures], hide_index=True)
        evidence = {"comparator": assessment["comparator"], "candidate": assessment["treatment"],
                    "critical_check": {key: value for key, value in critical.items() if key not in ("limit", "status")},
                    "causes": causes, "failures": failures,
                    "note": "Evidence only. The suggested action is in decision.json from Suggested action and review."}
        st.download_button("Download failure evidence", json.dumps(evidence, indent=2, allow_nan=False),
                           file_name="critical_failure_evidence.json", mime="application/json", on_click="ignore")


def _reply_details(verification):
    rows = []
    claims = []
    for key, phase in (("initial_reply", "First answer"), ("last_reply", "Latest answer")):
        reply = verification.get(key)
        if reply:
            actor = reply.get("actor_id") or label(reply.get("actor_type") or "unknown")
            rows.append({
                "Phase": phase,
                "Sent": reply.get("sent_at") or "Unknown",
                "Actor": actor,
                "Verdict": label(reply.get("verdict") or "unknown"),
                "Reason": reply.get("reason"),
                "Evidence": ", ".join(reply.get("refs", [])),
            })
            requested_eta = reply.get("requested_eta") or {}
            if requested_eta:
                rows[-1]["Requested ETA"] = label(requested_eta["state"])
                rows[-1]["Classification basis"] = "AI reading" if requested_eta.get("basis") == "ai" else "Rules"
                handoff = requested_eta.get("handoff")
                if handoff:
                    rows[-1]["Human handoff"] = label(handoff["state"])
                    rows[-1]["Handoff evidence"] = handoff["reason"]
            interpretation = reply.get("eta_interpretation")
            if interpretation:
                if interpretation["state"] != "classified":
                    rows[-1]["AI reading"] = label(interpretation["state"])
                for field, heading in (("request_quote", "Quoted request"), ("reply_quote", "Quoted reply")):
                    if interpretation[field]:
                        rows[-1][heading] = interpretation[field]
            extraction = reply.get("reply_claims")
            if extraction is not None:
                for finding in extraction.get("findings", []):
                    claims.append({
                        "Phase": phase,
                        "Customer saw": finding.get("quote"),
                        "Claim": label(finding.get("value") or "unknown"),
                        "Verdict": label(finding.get("verdict") or "unknown"),
                        "Reason": finding.get("reason"),
                        "Evidence": ", ".join(finding.get("refs", [])),
                    })
                if extraction.get("state") != "extracted":
                    st.caption(f"{phase} claim extraction · {label(extraction.get('state') or 'unknown')}")
    if rows:
        st.dataframe(rows, hide_index=True)
    if claims:
        st.subheader("Claims in sent replies")
        st.dataframe(claims, hide_index=True)
    if replies := verification.get("replies"):
        with st.expander("Checks on every sent reply"):
            coverage = verification.get("reply_coverage") or {}
            if coverage.get("examined_by_reader") is not None:
                st.caption(f"Reader examined {coverage['examined_by_reader']} of {coverage['replies']} sent replies.")
            st.dataframe([
                {"Reply ID": reply["response_id"], "Sent": reply["sent_at"],
                 "Purpose": label(reply["purpose"]), "Actor": label(reply["speaker"]["actor_type"]),
                 "Verdict": label(reply["verdict"]), "Review": label(reply["review_state"]),
                 "Corrected later": "Yes" if reply.get("corrected_later") else "—",
                 "Reason": reply.get("reason"), "Source records": ", ".join(reply.get("refs", []))}
                for reply in replies
            ], hide_index=True)
            material = [{"Reply ID": reply["response_id"], "Customer saw": claim.get("quote"),
                         "Verdict": label(claim.get("verdict") or "unknown"), "Reason": claim.get("reason"),
                         "Source records": ", ".join(claim.get("refs", []))}
                        for reply in replies for claim in reply.get("claims", [])]
            if material:
                st.dataframe(material, hide_index=True)


def _enquiry_evidence(result):
    enquiries = result.get("enquiries", [])
    if not enquiries:
        st.info("This input contains no enquiries to inspect.")
        return
    query = st.text_input("Find an enquiry", placeholder="Enter an enquiry ID")
    recovery_only = st.checkbox("Show verified human recoveries")
    matches = [
        record for record in enquiries
        if query.strip().casefold() in record["enquiry_id"].casefold()
        and (not recovery_only or record.get("verification", {}).get("human_recovery") is True)
    ]
    if not matches:
        st.info("No enquiries match these filters.")
        return
    by_id = {record["enquiry_id"]: record for record in matches}
    selected = st.selectbox("Enquiry", options=list(by_id))
    record = by_id[selected]
    checkpoint = record.get("checkpoint_result")
    episode = next((item for item in result.get("episodes", [])
                    if selected in item.get("all_contacts", item.get("contacts", []))), None)
    if episode and episode.get("assigned_arm"):
        st.caption(f"Assigned policy {label(episode['assigned_arm'])} · Initial enquiry {episode['root_enquiry_id']}")
    scope = st.radio("Observation", ["Latest available evidence", "Comparison checkpoint"], horizontal=True) if checkpoint else None
    assessment = checkpoint if scope == "Comparison checkpoint" else record
    verification = assessment.get("verification", {})
    outcome = assessment.get("outcome", {})
    columns = st.columns(3)
    columns[0].metric("Service outcome", label(outcome.get("state") or "unknown"))
    failure = assessment.get("initial_failure")
    first = verification.get("initial_reply") or {}
    ai_failure = failure is True and first.get("actor_type") == "ai_agent"
    failure_label = "Initial AI critical failure" if ai_failure else "Initial critical failure"
    columns[1].metric(failure_label, "Unknown" if failure is None else "Yes" if failure else "No")
    recovery = verification.get("human_recovery")
    columns[2].metric("Human recovery", "Unknown" if recovery is None else "Verified" if recovery else "No")
    if ai_failure and recovery is True:
        st.warning("The AI made a critical error in its first answer. A human corrected it and resolved the enquiry. "
                   "The error still counts against the AI.")
    if outcome.get("reason"):
        st.caption(outcome["reason"])
    if outcome.get("refs"):
        st.write("**Outcome evidence**  " + ", ".join(outcome["refs"]))
    _reply_details(verification)
    checks = []
    for key, grade in assessment.get("criteria", {}).items():
        error = grade.get("eta_error_seconds")
        delay = grade.get("delay_seconds")
        checks.append({
            "Check": _metric_name(key),
            "Result": label(grade.get("status") or "unknown"),
            "Severity": label(grade.get("severity") or "unknown"),
            "ETA error (s)": error,
            "ETA penalty (/100)": grade.get("timing_failure_score"),
            "Overdue (s)": delay,
            "Reason": grade.get("reason") or ("Matched by the booking. The reply does not name the container."
                                              if grade.get("match_level") == "booking" else "")
            or (f"The customer's number has a typing mistake. It was read as {grade['read_as']}." if grade.get("read_as") else ""),
            "Source records": ", ".join(grade.get("refs", [])),
        })
    replies = verification.get("replies") or []
    if replies:
        st.subheader("Every sent reply")
        coverage = verification.get("reply_coverage") or {}
        if coverage.get("not_examined_response_ids"):
            st.caption("Not examined within the reader budget: " + ", ".join(coverage["not_examined_response_ids"]))
        st.dataframe([{
            "Response": item.get("response_id"), "Sent": item.get("sent_at"),
            "Speaker": (item.get("speaker") or {}).get("actor_id") or label((item.get("speaker") or {}).get("actor_type") or "unknown"),
            "Scope": label(item.get("scope") or "unknown"), "Verdict": label(item.get("verdict") or "unknown"),
            "Critical failure": {True: "Yes", False: "No"}.get(item.get("critical_failure"), "Unknown"),
            "Corrected later": "Yes" if item.get("corrected_later") else "",
            "Review": label(item.get("review_state") or ""), "Evidence": ", ".join(item.get("refs", [])),
        } for item in replies], hide_index=True)
        if disputed := disagreement_rows([assessment]):
            st.warning("The fixed rules and the AI read these facts differently. A person needs to decide.")
            st.dataframe([{"Response": item["response_id"], "Fact": label(item["fact"]),
                           "Rules read": label(item["rules"]), "Rule evidence": item["rules_value"],
                           "AI read": label(item["ai"]), "AI quote": item["ai_quote"]} for item in disputed], hide_index=True)
        if assessment.get("any_reply_critical_ai_failure") is True:
            st.warning("At least one AI reply had a critical failure, including intermediate updates.")
    deadlines = verification.get("deadlines") or {}
    if deadlines:
        st.dataframe([{"Deadline": label(name), "State": label(item.get("state") or "unknown"),
                       "Reference time": item.get("reference_at"), "Checked through": item.get("checked_through"),
                       "Overdue (s)": item.get("delay_seconds") or item.get("overdue_at_least_seconds"),
                       "Reason": item.get("reason") or "", "Evidence": ", ".join(item.get("refs", []))}
                      for name, item in deadlines.items()], hide_index=True)
    qa_rows = [pair for pair in (result.get("company_qa") or {}).get("pairs", [])
               if pair.get("enquiry_id") == selected and pair.get("category") != "agreement"]
    if qa_rows:
        st.subheader("Company QA disagreements")
        st.dataframe([{"Criterion": pair.get("criterion_key"), "Company": pair.get("company_label"),
                       "Evaluator": pair.get("evaluator_label"), "Category": label(pair.get("category")),
                       "Evaluator reason": pair.get("evaluator_reason") or "",
                       "Evidence": ", ".join(pair.get("evaluator_refs", []))} for pair in qa_rows], hide_index=True)
    if checks:
        st.subheader("Verification checks")
        st.dataframe(checks, hide_index=True)
        if any(check["ETA penalty (/100)"] is not None for check in checks):
            st.caption("ETA penalty runs from 0 for an exact match to 100 for full timing failure. "
                       "The built-in limits are illustrative benchmark settings.")
    failures = [failure for failure in (st.session_state.get("shipment_causes") or {}).get("failures", ())
                if failure["enquiry_id"] == selected]
    if failures:
        st.subheader("Why it failed")
        for failure in failures:
            cause = CAUSES.get(failure["cause"])
            st.write(f"**{cause.name if cause else 'No proven cause yet'}**  {failure['why']}")
            if cause:
                st.caption(f"Look in {WHERE[cause.where]}. Test: {cause.proposal}")
            st.caption("Source records · " + ", ".join(failure["refs"]))
    work = verification.get("human_work", {})
    if work:
        st.write(f"**Active human work**  {format_measure(work.get('active_seconds'), 'seconds')}")
        if work.get("active_seconds") is None and work.get("recorded_seconds") is not None:
            st.write(f"**Documented subtotal**  {format_measure(work['recorded_seconds'], 'seconds')}")
        if work.get("refs"):
            st.write("**Work records**  " + ", ".join(work["refs"]))
        if work.get("unmeasured_refs"):
            st.caption("These records do not establish active time. They are excluded from measured effort and labour cost. "
                       + ", ".join(work["unmeasured_refs"]))
    root = episode["root_enquiry_id"] if episode else selected
    ledger_rows = [{"Category": label(entry.get("category") or "unclassified"), "Period": entry.get("period"),
                    "Amount": entry.get("amount"), "Currency": entry.get("currency"),
                    "Allocation": entry.get("allocation_rule"), "Estimated": "Yes" if entry.get("estimated") else "",
                    "Sources": ", ".join(entry.get("refs") or [])}
                   for entry in result.get("cost_ledger", {}).get("entries", []) if entry.get("root_enquiry_id") == root]
    expenses = [row for row in session_downstream_items() if row["Enquiry"] == root]
    if ledger_rows or expenses:
        st.subheader("Linked cost and expense evidence")
        st.caption(f"Handling costs and downstream expenses allocated to initial enquiry {root}.")
        evidence_table(ledger_rows, key=f"enquiry_costs:{root}", title="Handling cost entries",
                       empty_reason="No handling cost entries are allocated to this enquiry.")
        if expenses:
            render_downstream_trail(expenses, key=f"enquiry_downstream:{root}",
                                    title="Downstream incidents, expenses and credits")
    timeline = assessment.get("timeline") or (record.get("timeline") if scope != "Comparison checkpoint" else None)
    if timeline is None and episode and episode.get("checkpoint"):
        boundary = episode["checkpoint"]
        timeline = [event for event in record.get("timeline", []) if event["at"] <= boundary]
    if timeline:
        st.subheader("Evidence timeline")
        st.dataframe([
            {"When": event["at"], "Event": event["event"], "Actor": event.get("actor_id"),
             "Detail": _timeline_detail(event.get("detail")), "Source": event.get("ref")}
            for event in timeline
        ], hide_index=True)
    with st.expander("Full enquiry result"):
        st.json(assessment)


def _costs(result):
    ledger = result.get("cost_ledger", {})
    currency = ledger.get("currency")
    cash = ledger.get("realized_cash_savings")
    cash_measure = cash.get("value") if isinstance(cash, dict) else cash
    st.write(f"**Realized cash savings**  {format_measure(cash_measure, currency)}")
    cash_reason = cash.get("reason") if isinstance(cash, dict) else ledger.get("cash_savings_reason")
    if cash_reason:
        st.caption(cash_reason)
    entries = ledger.get("entries", [])
    if entries:
        summary = {}
        for entry in entries:
            key = (entry.get("category") or "unclassified", entry.get("currency") or "unknown",
                   entry.get("scope") or "unknown")
            if entry.get("amount") is not None:
                summary[key] = summary.get(key, Decimal(0)) + Decimal(str(entry["amount"]))
        st.dataframe(
            [{"Category": label(category), "Currency": unit, "Scope": label(scope),
              "Documented amount": f"{amount:,.2f}"}
             for (category, unit, scope), amount in sorted(summary.items())],
            hide_index=True,
        )
        arms = {item["root_enquiry_id"]: item.get("assigned_arm") for item in result.get("episodes", [])}
        pairs = [(item["comparator"], item["treatment"]) for item in result.get("comparisons", [])
                 if item.get("comparator_n") and item.get("treatment_n")]
        pair = select_pair(pairs, label, key_suffix="costs") if pairs else None
        rows = [{"Category": label(entry.get("category") or "unclassified"), "Period": entry.get("period"),
                 "Amount": entry.get("amount"), "Currency": entry.get("currency"), "Scope": entry.get("scope"),
                 "Arm": arms.get(entry.get("root_enquiry_id")) or "unallocated",
                 "Enquiry": entry.get("root_enquiry_id") or "", "Allocation": entry.get("allocation_rule"),
                 "Estimated": "Yes" if entry.get("estimated") else "", "Sources": ", ".join(entry.get("refs") or []),
                 "Payer": (entry.get("tariff") or {}).get("payer") or (ledger.get("scope") or {}).get("payer")
                 or "not recorded",
                 "Provider": (entry.get("tariff") or {}).get("provider") or "not recorded",
                 "Model": (entry.get("tariff") or {}).get("billed_model") or "not recorded"}
                for entry in entries]
        if pair:
            in_pair = st.toggle("Only the selected policy pair", value=False, key="costs_pair_only")
            if in_pair:
                rows = [row for row in rows if row["Arm"] in pair]
        selected = evidence_table(rows, key="cost_entries", title="Ledger entries",
                                  filters=("Arm", "Category", "Currency", "Period", "Scope", "Payer", "Provider",
                                           "Model"))
        if selected:
            _cost_trace(selected, ledger, result)
        downstream = session_downstream_items()
        if pair and in_pair:
            downstream = [row for row in downstream if row["Arm"] in pair]
        render_downstream_trail(downstream, key="costs_downstream")
    else:
        st.info("No attributable costs could be calculated from this input.")
    if ledger.get("reconciliation"):
        with st.expander("Invoice reconciliation"):
            st.json(ledger["reconciliation"])
    if ledger.get("staffing"):
        with st.expander("Recorded staffing"):
            st.dataframe(ledger["staffing"], hide_index=True)
    if ledger.get("issues"):
        with st.expander("Cost evidence gaps"):
            st.json(ledger["issues"])
    if ledger.get("full_deployment_scenario"):
        forecast = ledger["full_deployment_scenario"]
        st.write(f"**Full deployment forecast**  {format_measure(forecast.get('total_cost'), currency)}")
        if forecast.get("reason"):
            st.caption(forecast["reason"])
    assumptions = result.get("analysis_config", {})
    if assumptions:
        with st.expander("Analysis settings used"):
            st.json(assumptions)


def _cost_trace(entry, ledger, result):
    """Follow one ledger entry: invoice line → billable meter (agent run or work record) → enquiry."""
    st.write("**Trace**")
    sources = [ref for ref in entry["Sources"].split(", ") if ref]
    invoices = [ref for ref in sources if ref.startswith("ai_invoice")]
    meters = [ref for ref in sources if not ref.startswith(("ai_invoice", "cost_parameters"))]
    rates = [ref for ref in sources if ref.startswith("cost_parameters")]
    st.text(f"Invoice or rate source : {', '.join(invoices + rates) or 'none (estimate or allocation)'}")
    st.text(f"Billable meter/record  : {', '.join(meters) or 'none'}")
    st.text(f"Enquiry                : {entry['Enquiry'] or 'unallocated'} · arm {entry['Arm']}")
    st.text(f"Allocation rule        : {entry['Allocation']}")
    for item in ledger.get("reconciliation", []):
        if item.get("source") in invoices:
            st.caption(f"Reconciliation for {item['source']}: billed {item.get('amount')} {item.get('currency')} · "
                       f"included {item.get('included')} · excluded {item.get('excluded')} · "
                       f"unallocated {item.get('unallocated')}")
    episode = next((row for row in result.get("episodes", []) if row["root_enquiry_id"] == entry["Enquiry"]), None)
    if episode:
        cost = ledger.get("per_episode", {}).get(entry["Enquiry"], {})
        st.caption(f"Enquiry cost: total {cost.get('total_cost')} · known {cost.get('known_cost')} · "
                   f"gaps {', '.join(cost.get('unknown_reasons', [])) or 'none'}")


def _render_downloads(result, policy):
    def prepare():
        st.session_state["shipment_downloads"] = make_downloads(result)

    formats = st.session_state.get("shipment_downloads")
    with st.expander("Download and save results", expanded=bool(formats)):
        st.button("Prepare downloads", on_click=prepare)
        if formats:
            for title, filename, mime in (
                ("Download full results", "analysis.json", "application/json"),
                ("Download group metrics", "group_metrics.csv", "text/csv"),
                ("Download cost ledger", "cost_ledger.csv", "text/csv"),
                ("Download summary", "summary.html", "text/html"),
                ("Download operations metrics", "operational_metrics.csv", "text/csv"),
                ("Download company QA comparison", "company_qa_comparison.csv", "text/csv"),
            ):
                if filename in formats:
                    st.download_button(title, formats[filename], filename, mime, on_click="ignore")
        if st.button("Save run bundle"):
            try:
                destination = write_run_bundle(RUNS, result, policy)
                st.success(f"Saved {destination.name}.")
            except (OSError, ValueError) as error:
                st.error(str(error))


def main():
    st.set_page_config(page_title="Shipment AI value evaluator", layout="wide")
    _apply_theme()
    st.title("Shipment AI value evaluator")
    render_company_import(unpack_exports)
    demos = _available_demos()
    settings = st.session_state.get("shipment_settings", DEFAULT_CONFIG)
    with st.form("shipment_analysis_controls"):
        source, horizon, resamples = st.columns([3, 1, 1], vertical_alignment="bottom")
        dataset = source.selectbox("Evidence source", [*demos, UPLOAD], key="shipment_source")
        days = horizon.number_input(
            "Follow-up days", min_value=1, max_value=365, value=settings["comparison_followup_days"], step=1,
            help="Observe each initial request for the same number of days before comparing the groups.",
        )
        samples = resamples.number_input(
            "Bootstrap samples", min_value=200, max_value=10000, value=settings["bootstrap_resamples"], step=100,
            help="Repeated draws of existing customers estimate sampling uncertainty. Each request keeps its assigned handling group.",
        )
        upload = st.file_uploader(
            "Optional approved exports ZIP", type=["zip"],
            help="Use Prepare company files to review a new export. This option reuses a previously approved snapshot.",
        )
        with st.expander("Company service rules"):
            policy_upload = st.file_uploader("Grading policy (optional JSON)", type=["json"], key="company_policy")
            st.caption("Use the company-approved service rules for a pilot. The bundled rules are synthetic benchmark settings.")
        with st.expander("Read sent replies with local AI"):
            use_reader = st.checkbox("Enable local Ollama reply reader", key="shipment_read_claims")
            model = st.text_input("Installed Ollama model", value="qwen2.5:7b-instruct", key="shipment_claim_model")
            max_reads = st.number_input("Maximum local model calls", min_value=1, max_value=OllamaClaimReader.max_reads_allowed, value=25, step=1,
                                        key="shipment_max_claim_reads")
            st.caption("Ollama reads the customer question and sent reply on this computer. The evaluator checks times and claims against the records. "
                       "Start with one scenario. Replies above the call limit need review.")
        with st.expander("Read sent replies with a hosted model (synthetic demos only)"):
            use_hosted = st.checkbox("Allow billable hosted reads", key="shipment_hosted_reader",
                                     help="Sends the synthetic question and reply text to the selected provider.")
            hosted_provider = st.selectbox("Provider", ["openai", "anthropic"], key="shipment_hosted_provider",
                                           format_func={"openai": "OpenAI", "anthropic": "Anthropic"}.get)
            hosted_model = st.text_input("Hosted model ID (blank for the default)", value="",
                                         key="shipment_hosted_model",
                                         help="Defaults: gpt-6-luna or claude-haiku-5-5. The ID is used as typed.")
            hosted_cols = st.columns(3)
            hosted_reads = hosted_cols[0].number_input("Maximum hosted calls", min_value=1, max_value=500, value=25,
                                                       step=1, key="shipment_hosted_max_reads")
            hosted_tokens = hosted_cols[1].number_input("Output tokens per call", min_value=16, max_value=8000,
                                                        value=1000, step=50, key="shipment_hosted_tokens")
            hosted_usd = hosted_cols[2].number_input("Estimated spend stop (USD)", min_value=0.01, max_value=100.0,
                                                     value=0.50, step=0.05, key="shipment_hosted_usd")
            st.caption("Keys are read from OPENAI_API_KEY or ANTHROPIC_API_KEY on this computer. Hosted reads are "
                       "limited to the bundled synthetic demonstrations; approved company exports stay local. "
                       "Each call is checked against the records like a local read. No retries are made.")
        submitted = st.form_submit_button("Run evaluation", type="primary")
    if submitted:
        for name in ("shipment_analysis", "shipment_causes", "shipment_downloads"):
            st.session_state.pop(name, None)
        config = {**DEFAULT_CONFIG, "comparison_followup_days": int(days), "bootstrap_resamples": int(samples)}
        try:
            if policy_upload is not None and policy_upload.size > 2 * 1024**2:
                raise ValueError("The grading policy exceeds 2 MiB.")
            policy = json.loads(policy_upload.getvalue().decode("utf-8-sig")) if policy_upload is not None else json.loads(POLICY.read_text(encoding="utf-8"))
            _settings(policy)
            for profile in policy.get("profiles", {}):
                grade_enquiry(policy, {"enquiry_id": "policy-validation", "profile": profile})
            if use_reader and use_hosted:
                raise ValueError("Choose either the local Ollama reader or a hosted reader.")
            reader = OllamaClaimReader(model, max_reads=int(max_reads)) if use_reader else None
            if reader is not None and (problem := reader.check_ready()):
                raise ValueError(f"The local AI reader cannot run. {problem}")
            if use_hosted:
                if dataset == UPLOAD:
                    raise ValueError("Hosted reads are limited to the bundled synthetic demonstrations. "
                                     "Use the local reader for approved company exports.")
                from evaluator.hosted_readers import hosted_reader_for_exports

                reader = hosted_reader_for_exports(
                    demos[dataset], hosted_provider, model=hosted_model.strip() or None, allow_billable=True,
                    max_reads=int(hosted_reads), max_output_tokens=int(hosted_tokens), max_usd=str(hosted_usd),
                )
            with st.spinner("Checking records and comparing handling policies"):
                if dataset == UPLOAD:
                    if upload is None:
                        raise ValueError("Choose an approved exports ZIP before running the evaluation.")
                    with unpack_exports(upload.getvalue()) as path:
                        audit = audit_for_evaluation(path, required=True)
                        result, causes = _evaluate(path, policy, config, reader, audit)
                else:
                    path = demos[dataset]
                    audit = audit_for_evaluation(path, required=True) if dataset == "Approved company files" else None
                    result, causes = _evaluate(path, policy, config, reader, audit)
            st.session_state["shipment_causes"] = causes
            st.session_state["shipment_analysis"] = (result, dataset, policy)
            st.session_state["shipment_settings"] = config
        except (OSError, ValueError, TypeError, OverflowError) as error:
            st.error(str(error))
    result_state = st.session_state.get("shipment_analysis")
    if result_state is None:
        st.write("Choose a demonstration dataset or prepare and approve company files to start.")
        return
    result, dataset_name, policy = result_state
    origin = result.get("data_readiness", {}).get("dataset_origin")
    if origin == "synthetic" or dataset_name in DEMONSTRATIONS:
        st.info("Synthetic demonstration. Results apply to the simulated workflow.")
    else:
        st.info("Imported exports. The evidence checks below show which comparisons are supported.")
    st.caption(f"{dataset_name} · {result.get('analysis_config', {}).get('comparison_followup_days', '?')} days of comparison follow-up")
    views = {
        "Data readiness": _readiness, "Comparison": _comparisons, "Operations and QA": _operations_and_qa,
        "Upgrade value": _upgrade_value, "Enquiry evidence": _enquiry_evidence, "Costs and settings": _costs,
    }
    # Only the selected view is rendered; switching views re-renders without re-running the analysis.
    view = select_view()
    views[view](result)
    if view == "Upgrade value":
        render_value_and_decision(result, policy)
    _render_downloads(result, policy)


if __name__ == "__main__":
    main()
