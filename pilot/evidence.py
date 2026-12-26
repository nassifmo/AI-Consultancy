"""Preliminary, per-measurement evidence checks shown before an intake is approved.

These checks answer "could this data support the measurement?", record by record, without
judging any enquiry. Each record is counted once per measurement even when several reasons
apply. Coverage is null when a measurement has no population. Independently usable
measurements stay usable when another measurement lacks evidence.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from evaluator.cohorts import ARMS, METHODS, request_intent
from evaluator.company_qa import _mapping as qa_mapping
from evaluator.economics import _invoice_lines
from evaluator.exports import MEASURED_WORK_METHODS
from evaluator.tracking import Tracking

IN_SCOPE_TYPES = frozenset({"status", "delay"})
ASSIGNMENT_FIELDS = ("assigned_arm", "assignment_at", "assignment_method")
DEFAULT_FOLLOW_UP_DAYS = 7
POLICY = Path(__file__).resolve().parents[1] / "evaluator" / "policy.json"
MAX_LISTED_IDS = 200
UNASSIGNED = "unassigned"
QA_FIELDS = ("review_id", "response_id", "enquiry_id", "criterion_key", "rubric_version", "label",
             "reviewed_at", "scope_ref", "source_ref")

REASONS = {
    "receipt_time_unusable": "The enquiry receipt time has no unambiguous instant.",
    "no_linked_reply": "No sent reply is linked to the enquiry.",
    "reply_time_unusable": "The linked reply has no unambiguous send time.",
    "cutoff_time_unusable": "The export has no unambiguous evidence cutoff.",
    "reply_before_receipt": "The linked reply is timestamped before the enquiry was received.",
    "reply_after_cutoff": "The linked reply was sent after the evidence cutoff.",
    "responses_coverage_unconfirmed": "The reply export is not confirmed complete, so absence cannot be distinguished from omission.",
    "missing_question_text": "The original customer question is missing.",
    "missing_reply_text": "The sent reply text or authorized transcript is missing.",
    "shipment_unresolved": "The stated reference does not resolve to one shipment owned by this customer.",
    "tracking_unavailable_at_reply": "The relevant tracking milestone or ETA was unavailable when the reply was sent.",
    "tracking_availability_unknown": "A relevant tracking update lacks a usable availability time.",
    "tracking_evidence_unusable": "The tracking records cannot establish the requested milestone or ETA at reply time.",
    "tracking_coverage_unconfirmed": "Tracking history is not confirmed complete.",
    "case_history_missing": "A linked case has no case history.",
    "required_case_not_opened": ("Tracking shows the delay threshold was crossed, so a case was required, but no case "
                                 "is linked. Confirm whether a case exists elsewhere; otherwise the evaluator records "
                                 "a missed case opening."),
    "case_requirement_depends_on_reply": ("Tracking crossed the delay threshold only after the first status reply "
                                          "and no case is linked. A case was required unless that reply is "
                                          "supported; the evaluator decides after reading the reply."),
    "cases_coverage_unconfirmed": "Case or case-history exports are not confirmed complete.",
    "work_unlinked_or_unmeasured": "Linked work records lack a measured duration or a consistent link.",
    "work_coverage_unconfirmed": "The work export is not confirmed complete, so missing work cannot be treated as zero.",
    "assignment_missing_or_invalid": "No valid allocation recorded before handling.",
    "follow_up_immature": "The follow-up window has not been fully observed by the data cutoff.",
    "ai_usage_unmetered": "An AI run lacks token or voice metering.",
    "labour_rate_missing": "No applicable labour rate is supplied.",
    "invoice_unreconciled": "AI charges for the period are not reconciled to a verified invoice group.",
    "qa_response_unmatched": "The QA review names a response that is not in the approved exports.",
    "qa_enquiry_mismatch": "The QA review's enquiry does not match the response's recorded enquiry.",
    "qa_field_missing": "The QA review lacks a criterion, rubric version, label or scope reference.",
    "qa_criterion_mapping_missing": "No approved criterion mapping is supplied (export_metadata.json company_qa_mapping).",
    "qa_criterion_unmapped": "The QA criterion has no approved mapping to an evaluator criterion.",
    "qa_rubric_mismatch": "The QA rubric version differs from the approved mapping's rubric.",
    "qa_label_unmapped": "The QA label has no approved mapping to pass, fail, unknown or not applicable.",
}


def _present(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


class _Measurement:
    def __init__(self, key, title, basis, sources):
        self.key, self.title, self.basis, self.sources = key, title, basis, sources
        self.records: dict[str, tuple[str, list[str]]] = {}

    def add(self, record_id, arm, reasons):
        self.records[record_id] = (arm, sorted(set(reasons)))

    @staticmethod
    def _summary(records):
        total = len(records)
        unknown = {rid: reasons for rid, reasons in records.items() if reasons}
        reason_counts = Counter(reason for reasons in unknown.values() for reason in reasons)
        affected = sorted(unknown)
        return {
            "population": total, "usable": total - len(unknown),
            "unknown": len(unknown), "coverage": (total - len(unknown)) / total if total else None,
            "coverage_reason": None if total else "No records meet this measurement's population definition.",
            "affected_ids": affected[:MAX_LISTED_IDS], "affected_ids_truncated": len(affected) > MAX_LISTED_IDS,
            "reasons": [{"reason": reason, "count": count, "detail": REASONS[reason]}
                        for reason, count in reason_counts.most_common()],
        }

    def result(self):
        groups = defaultdict(dict)
        for record_id, (arm, reasons) in self.records.items():
            groups[arm][record_id] = reasons
        return {
            "measurement": self.key, "title": self.title, "population_basis": self.basis,
            "source_files": self.sources,
            **self._summary({record_id: reasons for record_id, (_, reasons) in self.records.items()}),
            "by_assignment": {arm: self._summary(records) for arm, records in sorted(groups.items())},
            "preliminary": True,
        }


def _assignment(data, row):
    received = data.time("enquiries", row.get("received_at"))
    assigned = data.time("enquiries", row.get("assignment_at"))
    if (all(_present(row.get(key)) for key in ASSIGNMENT_FIELDS) and row.get("assigned_arm") in ARMS
            and row.get("assignment_method") in METHODS and received is not None and assigned is not None
            and assigned <= received):
        return row["assigned_arm"]
    return None


def _in_period(data, received):
    period = data.metadata.get("study_period")
    if received is None or not isinstance(period, list) or len(period) != 2:
        return None
    start, end = (data.time("export_metadata", value) for value in period)
    return start <= received < end if start and end else None


def _decimal(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def _reply_time_issue(sent, received, cutoff):
    if sent is None:
        return "reply_time_unusable"
    if received is not None and sent < received:
        return "reply_before_receipt"
    if cutoff is None:
        return "cutoff_time_unusable"
    if sent > cutoff:
        return "reply_after_cutoff"
    return None


def _historical_tracking_gaps(tracking, enquiry, sent):
    target = tracking.for_request(enquiry, sent)
    if target is None:
        return ["shipment_unresolved"]
    if not tracking.data.is_complete("tracking_events"):
        return ["tracking_coverage_unconfirmed"]

    intent = request_intent(enquiry, tracking.setup) or {}
    unit_status = not tracking.setup.unit_milestones.isdisjoint(intent.get("milestones", ()))
    snapshot = tracking.snapshot(target, sent, status_subject=tracking.setup.unit if unit_status else None)
    need_eta = intent.get("eta")
    need_status = intent.get("status") or intent.get("milestones") or not need_eta
    unavailable = []
    if need_eta and snapshot.eta is None:
        unavailable.append(snapshot.eta_refs)
    if need_status and snapshot.status is None:
        unavailable.append(snapshot.status_refs)
    reasons = []
    for refs in unavailable:
        if not refs:
            reasons.append("tracking_unavailable_at_reply")
        elif any(event.available is None and event.ref in refs for event in tracking._scoped(target, sent)):
            reasons.append("tracking_availability_unknown")
        else:
            reasons.append("tracking_evidence_unusable")
    return reasons


def _default_delay_hours():
    try:
        return json.loads(POLICY.read_text(encoding="utf-8"))["verification"]["delay_hours"]
    except (OSError, ValueError, KeyError, TypeError):
        return 24


def _first_answer_time(data, replies):
    """Send time of the first answer or correction, when it is unique and the replies are complete."""
    if not data.is_complete("responses"):
        return None
    times = sorted(t for r in replies if r.get("purpose") in {"answer", "correction"}
                   and (t := data.time("responses", r.get("sent_at"))) is not None)
    if not times or (len(times) > 1 and times[0] == times[1]):
        return None
    return times[0]


def _case_required(tracking, data, enquiry, received, delay_hours, first_answer_at=None):
    """Whether tracking shows a case was required, using the evaluator's escalation window.

    Returns True, False, None (cannot tell) or "depends_on_first_reply" for a status enquiry
    whose delay threshold was crossed only after its first reply.
    """
    if received is None or data.cutoff is None or received > data.cutoff:
        return None
    target = tracking.for_request(enquiry, data.cutoff)
    if target is None:
        return None
    start = received
    if tracking.for_request(enquiry, received) is None:
        # Same rule as the evaluator: the clock starts once the reference is confirmed.
        start = data.time("enquiries", enquiry.get("reference_confirmed_at"))
    if start is None or not received <= start <= data.cutoff:
        return None
    required, _, _ = tracking.escalation(target, start, data.cutoff, delay_hours)
    if required is not True or enquiry.get("enquiry_type") != "status" or first_answer_at is None:
        return required
    # The evaluator stops the window at a supported first status reply. Whether that reply is
    # supported needs the reply review, so the preview reports the dependency instead.
    before_reply, _, _ = tracking.escalation(target, start, first_answer_at, delay_hours)
    return True if before_reply is True else "depends_on_first_reply"


def measurement_readiness(data, *, follow_up_days=DEFAULT_FOLLOW_UP_DAYS, delay_hours=None):
    """Per-measurement population, usable and unknown counts, coverage, affected IDs and reasons."""
    delay_hours = _default_delay_hours() if delay_hours is None else delay_hours
    tracking = Tracking(data)
    tables = data.tables
    responses = defaultdict(list)
    for row in tables.get("responses", ()):
        responses[row.get("enquiry_id")].append(row)
    cases = defaultdict(list)
    for row in tables.get("cases", ()):
        cases[row.get("enquiry_id")].append(row)
    history = {row.get("case_id") for row in tables.get("case_history", ())}
    work_by_enquiry = defaultdict(list)
    case_owner = {row.get("case_id"): row.get("enquiry_id") for row in tables.get("cases", ())}
    for row in tables.get("agent_work", ()):
        enquiry = row.get("enquiry_id") if _present(row.get("enquiry_id")) else case_owner.get(row.get("case_id"))
        work_by_enquiry[enquiry].append(row)
    runs = defaultdict(list)
    for row in tables.get("agent_runs", ()):
        runs[row.get("enquiry_id")].append(row)
    labour_rate = _decimal((data.cost_parameters or {}).get("labor_rate_per_hour"))
    rates, _ = _invoice_lines(data, [])
    verified_periods = {key[0] for key in rates}

    basis = ("In-scope (status, delay) enquiries received inside the study period; "
             "recorded continuations of an earlier enquiry are excluded.")
    m = {
        "speed": _Measurement("speed", "Response speed", basis, ["enquiries.csv", "responses.csv"]),
        "accuracy_relevance": _Measurement(
            "accuracy_relevance", "Answer accuracy and relevance", basis,
            ["enquiries.csv", "responses.csv", "shipments.csv", "tracking_events.json"]),
        "case_handling": _Measurement(
            "case_handling", "Case handling and deadlines",
            "Population enquiries with at least one linked case, or where tracking shows a case was required.",
            ["cases.csv", "case_history.csv", "tracking_events.json", "shipments.csv"]),
        "human_work": _Measurement("human_work", "Human active work", basis, ["agent_work.csv", "cases.csv"]),
        "comparison": _Measurement(
            "comparison", "Assigned-policy comparison",
            basis + f" Follow-up of {follow_up_days} days must be observed by the data cutoff.",
            ["enquiries.csv", "rollout_log.csv"]),
        "costs": _Measurement("costs", "Scoped costs", basis,
                              ["agent_runs.json", "agent_work.csv", "ai_invoice.csv",
                               "ai_invoice_reconciliation.csv", "cost_parameters.json"]),
    }
    for row in tables.get("enquiries", ()):
        if row.get("enquiry_type") not in IN_SCOPE_TYPES:
            continue
        root = row.get("root_enquiry_id")
        if row.get("contact_relation") == "continuation" or (_present(root) and root != row.get("enquiry_id")):
            continue
        rid = row["enquiry_id"]
        received = data.time("enquiries", row.get("received_at"))
        in_period = _in_period(data, received)
        if in_period is False:
            continue
        arm = _assignment(data, row) or UNASSIGNED
        receipt = [] if received is not None else ["receipt_time_unusable"]

        replies = responses.get(rid, [])
        speed = list(receipt)
        if not replies:
            speed.append("no_linked_reply" if data.is_complete("responses") else "responses_coverage_unconfirmed")
        else:
            if not data.is_complete("responses"):
                speed.append("responses_coverage_unconfirmed")
            for reply in replies:
                issue = _reply_time_issue(data.time("responses", reply.get("sent_at")), received, data.cutoff)
                if issue:
                    speed.append(issue)
        m["speed"].add(rid, arm, speed)

        accuracy = list(receipt)
        if not _present(row.get("customer_message")):
            accuracy.append("missing_question_text")
        answers = [r for r in replies if r.get("purpose") in {"answer", "correction"}] or replies
        if not answers or any(not _present(r.get("message_text")) for r in answers):
            accuracy.append("missing_reply_text" if answers else "no_linked_reply")
        if not data.is_complete("responses"):
            accuracy.append("responses_coverage_unconfirmed")
        for reply in answers:
            sent = data.time("responses", reply.get("sent_at"))
            issue = _reply_time_issue(sent, received, data.cutoff)
            if issue:
                accuracy.append(issue)
            elif _present(reply.get("message_text")):
                accuracy.extend(_historical_tracking_gaps(tracking, row, sent))
        m["accuracy_relevance"].add(rid, arm, accuracy)

        linked_cases = cases.get(rid, [])
        if linked_cases:
            case_reasons = list(receipt)
            if any(c.get("case_id") not in history for c in linked_cases):
                case_reasons.append("case_history_missing")
            if not (data.is_complete("cases") and data.is_complete("case_history")):
                case_reasons.append("cases_coverage_unconfirmed")
            m["case_handling"].add(rid, arm, case_reasons)
        elif (required := _case_required(tracking, data, row, received, delay_hours,
                                         _first_answer_time(data, replies))) in (True, "depends_on_first_reply"):
            # A required case that never opened stays in the population as a gap to review.
            case_reasons = list(receipt) + [
                "required_case_not_opened" if required is True else "case_requirement_depends_on_reply"]
            if not data.is_complete("cases"):
                case_reasons.append("cases_coverage_unconfirmed")
            m["case_handling"].add(rid, arm, case_reasons)

        work_reasons = []
        for item in work_by_enquiry.get(rid, []):
            start = data.time("agent_work", item.get("accepted_at"))
            end = data.time("agent_work", item.get("closed_at"))
            active = _decimal(item.get("active_seconds"))
            if (item.get("measurement_method") not in MEASURED_WORK_METHODS or active is None or start is None
                    or end is None or active > Decimal(str((end - start).total_seconds()))):
                work_reasons.append("work_unlinked_or_unmeasured")
        if not data.is_complete("agent_work"):
            work_reasons.append("work_coverage_unconfirmed")
        m["human_work"].add(rid, arm, work_reasons)

        comparison = list(receipt)
        if arm == UNASSIGNED:
            comparison.append("assignment_missing_or_invalid")
        if received is None or data.cutoff is None or received + timedelta(days=follow_up_days) > data.cutoff:
            comparison.append("follow_up_immature")
        m["comparison"].add(rid, arm, comparison)

        cost = list(work_reasons)
        if labour_rate is None:
            cost.append("labour_rate_missing")
        for run in runs.get(rid, []):
            if run.get("tokens_in") in (None, "") and run.get("voice_seconds") in (None, ""):
                cost.append("ai_usage_unmetered")
            started = data.time("agent_runs", run.get("started_at"))
            if started is None or started.strftime("%Y-%m") not in verified_periods:
                cost.append("invoice_unreconciled")
        m["costs"].add(rid, arm, cost)

    results = [measurement.result() for measurement in m.values()]
    qa_rows = tables.get("company_qa")
    if qa_rows:
        qa = _Measurement("company_qa", "Company QA reference",
                          "Each supplied company QA review record.", ["company_qa.csv", "responses.csv"])
        by_response = {r.get("response_id"): r.get("enquiry_id") for r in tables.get("responses", ())}
        mapping, _ = qa_mapping(data.metadata)
        for row in qa_rows:
            reasons = []
            spec = (mapping or {}).get("criteria", {}).get(row.get("criterion_key"))
            if mapping is None:
                reasons.append("qa_criterion_mapping_missing")
            elif spec is None:
                reasons.append("qa_criterion_unmapped")
            else:
                if row.get("rubric_version") != spec["rubric_version"]:
                    reasons.append("qa_rubric_mismatch")
                if row.get("label") not in spec["labels"]:
                    reasons.append("qa_label_unmapped")
            response = row.get("response_id")
            if response not in by_response:
                reasons.append("qa_response_unmatched")
            elif _present(row.get("enquiry_id")) and row.get("enquiry_id") != by_response[response]:
                reasons.append("qa_enquiry_mismatch")
            if not all(_present(row.get(key)) for key in ("criterion_key", "rubric_version", "label", "scope_ref")):
                reasons.append("qa_field_missing")
            qa.add(row.get("review_id") or f"row-{len(qa.records) + 1}", UNASSIGNED, reasons)
        results.append(qa.result())
    else:
        results.append({"measurement": "company_qa", "title": "Company QA reference",
                        "population_basis": "No company QA file supplied.", "source_files": ["company_qa.csv"],
                        "population": 0, "usable": 0, "unknown": 0, "coverage": None, "affected_ids": [],
                        "coverage_reason": "The export contains no company QA review rows.",
                        "affected_ids_truncated": False, "reasons": [], "by_assignment": {}, "preliminary": True})
    return results


def measurement_limitations(results):
    """Short review notes for measurements with unknown evidence."""
    notes = []
    for item in results:
        if item["unknown"]:
            top = ", ".join(r["reason"] for r in item["reasons"][:3])
            notes.append(f"{item['title']}: {item['unknown']} of {item['population']} records lack usable "
                         f"evidence ({top}).")
    return notes
