"""Verify case actions and the case lifecycle from linked operational records."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import re

from fields import setup_for

from .case_words import NO_WORDS, OPEN_STATUSES, CaseWords, key
from .claim_checks import (
    _operations_route, _source_complete, historical_benchmark, is_courtesy, mentions_action, mentions_status,
)
from .exports import ExportData, reference
from .replies import _sent_run


PLAIN_STATUSES = {"new", "open", "pending_customer"}  # words of our own format for a case that is being worked on
RESOLVED_CODES = {"resolved_info_provided", "resolved_after_investigation"}
UNRESOLVED_CODES = {"customer_unreachable", "cancelled", "escalated_to_operations"}
CUSTOMER_UPDATE_PURPOSES = {"case_update", "correction"}
DEADLINE_STATES = ("on_time", "late", "missed", "pending", "unknown", "not_applicable")
_HANDOFF_UPDATE = re.compile(
    r"\b(?:transferred|handed (?:over|off)|passed (?:on|over)?|forwarded|assigned|routed|escalated)\b[^.!?]{0,40}"
    r"\b(?:colleague|specialist|team|human|agent|operations|department)\b",
    re.IGNORECASE,
)
_CASE_OPENED = re.compile(r"\b(?:opened|created|raised|logged)\b[^.!?]{0,40}\b(?:case|ticket)\b", re.IGNORECASE)
_CASE_CLOSED = re.compile(r"\bclosed\b[^.!?]{0,40}\b(?:case|ticket|enquiry)\b", re.IGNORECASE)
_UNCOMPLETED = re.compile(r"\b(?:will|could|might|would|not|never|plan to)\b|n['’]t\b", re.IGNORECASE)
_FIRST_PERSON = re.compile(r"\bI(?:['’]ve)?\b", re.IGNORECASE)


def qualifying_update(data, response, case, sent, creation, routes, changes, review_sent):
    """Distinguish a verified case update, a non-update, and an update lacking proof."""
    setup = setup_for(data)
    message = response.get("message_text")
    if not isinstance(message, str) or not message.strip():
        return None, []
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", message.strip()) if part.strip()]
    if sentences and all(is_courtesy(sentence) for sentence in sentences):
        return False, []
    placeholder = historical_benchmark(data) and message.strip().casefold() == f"update on your {setup.item}."
    action_patterns = (_CASE_OPENED, _HANDOFF_UPDATE, _CASE_CLOSED)
    if not (placeholder or setup.arrival_context.search(message) or mentions_status(message, setup)
            or mentions_action(message) or setup.progress.search(message)
            or any(pattern.search(message) for pattern in action_patterns)):
        return False, []
    review = review_sent(response)
    if review.evidence["shipment_identity"]["passed"] is False:
        return False, review.refs
    findings = (review.reply_claims or {}).get("findings", ())
    actions = [item for item in findings if item["kind"] == "action"]
    if any(item["verdict"] == "contradicted" for item in actions):
        return False, review.refs
    if any(item["verdict"] == "supported" for item in actions):
        return True, review.refs
    closed = [(when, item) for when, item in changes if item.get("new_value") == "closed"]
    action_asserted = False
    action_mentioned = False
    for pattern, records in zip(action_patterns, (creation, routes, closed)):
        for sentence in sentences:
            match = pattern.search(sentence)
            if match is None:
                continue
            action_mentioned = True
            if _UNCOMPLETED.search(sentence[:match.start()]):
                continue
            action_asserted = True
            actor_required = bool(_FIRST_PERSON.search(sentence[:match.start()]))
            matching = [item for when, item in records if when <= sent
                        and (not actor_required or (response.get("actor_id")
                                                     and response["actor_id"] == item.get("changed_by")))]
            if matching:
                return True, [reference("case_history", item) for item in matching]
            if pattern is _CASE_OPENED and case.get("opened_by") and (
                not actor_required or response.get("actor_id") == case["opened_by"]
            ):
                return True, [reference("cases", case)]

    if action_mentioned and not action_asserted and not (setup.arrival_context.search(message) or mentions_status(message, setup)):
        return False, review.refs
    requested = (review.requested_eta or {}).get("state")
    if requested == "omitted" or (requested in {"unknown", "declared_unavailable"} and mentions_status(message, setup)):
        return False, review.refs
    eta = review.evidence.get("eta_accuracy") or review.evidence.get("coordination_eta") or {}
    follows_tracking = eta.get("day_fits_record") or (eta.get("observed_at") and eta["observed_at"] == eta.get("reference_at"))
    if follows_tracking or review.verdict == "supported":
        return True, review.refs
    given = eta.get("observed_at") or eta.get("stated_day")
    if (review.verdict == "failed" or (setup.other_event.search(message) and not given)
            or (given and eta.get("reference_at") and eta.get("day_fits_record", False) is not None)):
        return False, review.refs
    return None, review.refs


def classify_deadline(due, observed, checkpoint, complete, refs, minor_seconds, *, trigger=None, kind=""):
    """Classify one required deadline at the observation checkpoint.

    on_time: done at or before the deadline (an exact-deadline completion is on time).
    late: done after it. missed: not done, observed through the deadline, complete logs.
    pending: not done and the checkpoint is before the deadline. unknown: insufficient coverage.
    """
    record = {"deadline": kind, "reference_at": due.isoformat(), "refs": list(dict.fromkeys(refs)),
              "checked_through": checkpoint.isoformat()}
    if trigger is not None:
        record["trigger_at"] = trigger.isoformat()
    if observed is not None:
        record.update(_deadline(observed, due, record["refs"], minor_seconds))
        record["state"] = "on_time" if observed <= due else "late"
        record["delay_seconds"] = max(0.0, (observed - due).total_seconds())
        return record
    if checkpoint < due:
        record["state"] = "pending"
    elif complete:
        record["state"] = "missed"
        record["overdue_at_least_seconds"] = (checkpoint - due).total_seconds()
    else:
        record["state"] = "unknown"
    return record


@dataclass
class Casework:
    evidence: dict = field(default_factory=dict)
    follow_up_required: bool | None = None
    outcome: dict | None = None
    case_ids: list[str] = field(default_factory=list)
    human_actor_ids: set[str] = field(default_factory=set)
    unexplained: dict[str, list[str]] = field(default_factory=dict)  # words that only the company can explain
    resolved_at: datetime | None = None
    deadlines: dict = field(default_factory=dict)


def _in_view(start: datetime, end: datetime, at: datetime | None) -> bool:
    return at is not None and start <= at <= end


def _deadline(observed: datetime, due: datetime, refs: list[str], minor_seconds: float) -> dict:
    evidence = {"observed_at": observed.isoformat(), "reference_at": due.isoformat(), "refs": refs}
    # The reviewed benchmark identifies a one-second miss as minor. Larger
    # deviations need evidence of the customer or operational consequence.
    if 0 < (observed - due).total_seconds() <= minor_seconds:
        evidence["context_impact"] = "minor"
    return evidence


def _initial_run(data: ExportData, runs: list[dict], reply: dict, sent: datetime) -> dict | None:
    return _sent_run(data, reply, sent, runs)


def _initial_actions(data, reply, runs, creation, routes, trigger, due, case_ref):
    if not reply:
        return None, set()
    sent = data.time("responses", reply.get("sent_at"))
    if sent is None or sent < trigger or reply.get("actor_type") not in {"human", "ai_agent"}:
        return None, set()

    ai_reply = reply["actor_type"] == "ai_agent"
    actor = reply.get("actor_id")
    run = _initial_run(data, runs, reply, sent) if ai_reply else None
    steps = run["steps"] if run else []
    actions = {step["tool_name"] for step in steps if step.get("success") is True and isinstance(step.get("tool_name"), str)}
    # Only a complete matched trace can show that the initial handling omitted a step.
    recorded_steps = [step.get("step_no") for step in steps]
    complete = (
        data.cutoff >= due and run is not None
        and all(data.is_complete(name) for name in ("agent_runs", "cases", "case_history"))
        and run.get("handoff_flag") is False
        and "send_message" in actions and recorded_steps == list(range(1, len(steps) + 1))
        and all(isinstance(step.get("tool_name"), str) and type(step.get("success")) is bool for step in steps)
    )
    refs = [reference("responses", reply)]
    if run is not None:
        refs.append(reference("agent_runs", run))

    observations = {}
    for criterion, events, tool in (
        ("opened_case", creation, "create_case"),
        ("routed_to_operations", routes, "escalate_case"),
    ):
        matching = [
            (when, change) for when, change in events
            if when >= trigger
            and change.get("changed_by") in ({actor, "ai_agent"} if ai_reply else {actor})
            and (not ai_reply or when <= sent or tool in actions)
            and bool(change.get("changed_by"))
        ]
        if matching:
            observations[criterion] = True
            refs.append(reference("case_history", matching[0][1]))
        elif case_ref and ai_reply and tool in actions and not events and historical_benchmark(data):
            # The CRM case corroborates the trace, but the trace has no action timestamp.
            observations[criterion] = True
            refs.append(case_ref)
        elif complete and tool not in actions:
            observations[criterion] = False
        else:
            observations[criterion] = None
    return {"steps": observations, "refs": refs}, actions


def _case_status(changes: list[tuple[datetime, dict]], closed: datetime | None, words: CaseWords = NO_WORDS) -> str | None:
    """Read the latest status, accepting a documented reopening after closure."""
    if not changes:
        return "closed" if closed else "open"
    last_time = changes[-1][0]
    latest = [change for when, change in changes if when == last_time]
    destinations = {key(change.get("new_value")) for change in latest}
    if len(destinations) > 1:
        destinations -= {key(change.get("old_value")) for change in latest}
    if len(destinations) != 1:
        return None
    status = next(iter(destinations))
    if words.closes(status):
        ends = [last_time]
        for when, change in reversed(changes):  # "solved", and a few days later "closed", are one ending
            if not words.closes(change.get("new_value")):
                break
            ends.append(when)
        return "closed" if closed in ends else None
    if words.is_open(status):
        if closed is None:
            return "open"
        if closed >= last_time:
            return None
        if any(when > closed and words.closes(change.get("old_value")) and
               words.is_open(change.get("new_value")) for when, change in changes):
            return "open"
    return None


def review_casework(
    data: ExportData,
    enquiry: dict,
    cases: list[dict],
    histories: list[dict],
    responses: list[dict],
    runs: list[dict],
    *,
    required: bool | None,
    trigger_at: datetime | None,
    initial_reply: dict | None,
    escalation_hours: float,
    followup_hours: float,
    deadline_minor_seconds: float,
    responses_complete: bool = False,
    review_sent,
    words: CaseWords = NO_WORDS,
) -> Casework:
    """Reconstruct initial actions, eventual action timing and terminal status independently."""
    result = Casework(follow_up_required=False if required is False else None)
    result.deadlines = {
        "escalation": {"deadline": "escalation", "state": "not_applicable" if required is False else "unknown"},
        "follow_up": {"deadline": "follow_up", "state": "not_applicable" if required is False else "unknown"},
    }
    received = data.time("enquiries", enquiry.get("received_at"))
    cutoff = data.cutoff
    if received is None or cutoff is None or received > cutoff:
        return result

    visible = []
    for case in cases:
        opened = data.time("cases", case.get("opened_at"))
        if _in_view(received, cutoff, opened):
            visible.append((opened, case))
    result.case_ids = [case["case_id"] for _, case in visible]
    visible_case_ids = set(result.case_ids)
    known_ai_actors = {row["agent_version"] for row in runs if isinstance(row.get("agent_version"), str)}
    known_ai_actors.update({None, "", "ai_agent", "system"})
    linked_changes = []
    for change in histories:
        changed = data.time("case_history", change.get("changed_at"))
        if change.get("case_id") in visible_case_ids and _in_view(received, cutoff, changed):
            if change.get("changed_by") not in known_ai_actors:
                result.human_actor_ids.add(change["changed_by"])
            linked_changes.append((changed, change))
    if required is not True or trigger_at is None:
        return result
    result.deadlines["follow_up"] = {"deadline": "follow_up", "state": "unknown"}

    # Our own format names the reason of such a case. In a company's files, passing it on shows what it was for.
    passed_on = {change.get("case_id") for _, change in linked_changes if words.passed_on and _operations_route(data, {}, change, words)}
    candidates = [(opened, case) for opened, case in visible
                  if opened >= trigger_at and (case.get("reason") == "delay_investigation" or case["case_id"] in passed_on)]
    if len(candidates) > 1 or any(
        (row.get("enquiry_id") == enquiry.get("enquiry_id") or row.get("case_id") in visible_case_ids)
        and (data.time("cases", row.get("opened_at")) or cutoff) <= cutoff
        for row in data.conflicts.get("cases", [])
    ):
        return result

    opened, case = candidates[0] if candidates else (None, None)
    case_ref = reference("cases", case) if case is not None else None
    case_id = case["case_id"] if case is not None else None
    case_changes = sorted(
        ((when, change) for when, change in linked_changes if change.get("case_id") == case_id),
        key=lambda item: item[0],
    )
    changes = [(when, change) for when, change in case_changes if change.get("field") == "status"]
    if case is not None and any(
        row.get("case_id") == case_id and row.get("field") in {"status", "owner", "queue", "team", "routing"} and
        (data.time("case_history", row.get("changed_at")) or cutoff) <= cutoff
        for row in data.conflicts.get("case_history", [])
    ):
        return result

    due = trigger_at + timedelta(hours=escalation_hours)
    creation = [(when, change) for when, change in changes if when == opened and key(change.get("new_value")) == "new"]
    routes = [(when, change) for when, change in case_changes
              if when >= opened and _operations_route(data, case, change, words)]
    initial_actions, tools = _initial_actions(data, initial_reply, runs, creation, routes, trigger_at, due, case_ref)
    if initial_actions is not None:
        result.evidence["initial_escalation"] = initial_actions
    route = routes[0] if routes else None
    if route is None and not historical_benchmark(data):
        # Without a case for the delay, every case since then may be the one.
        since = {other["case_id"] for when, other in visible if when >= trigger_at} if case is None else {case_id}
        steps = {key(change.get("new_value")): change["new_value"] for _, change in linked_changes
                 if change.get("case_id") in since and change.get("field") in {"status", "queue", "team", "routing"} and key(change.get("new_value"))}
        # Once the company has named the words for passing a case on, its other words mean something else.
        if asked := [word for name, word in steps.items() if not words.closes(name) and name not in PLAIN_STATUSES
                     and (not words.passed_on or name == "escalated")]:
            result.unexplained["passed_on"] = sorted(asked)
    # A missing route counts as missed only with complete case and routing logs, and when no
    # other linked case after the trigger could hold the escalation under a different reason.
    routing_logs_complete = (
        _source_complete(data, "cases") and _source_complete(data, "case_history")
        and not result.unexplained  # one of these words may say that it was passed on
        and not any(when >= trigger_at for when, other in visible if other is not case)
        and not (historical_benchmark(data) and "escalate_case" in tools)
        # An escalation with an unverified destination may be the route: not a proven miss.
        and not any(change.get("field") == "status" and key(change.get("new_value")) == "escalated"
                    for _, change in case_changes)
    )
    escalation_refs = [ref for ref in (case_ref, reference("case_history", route[1]) if route else None) if ref]
    escalation = classify_deadline(
        due, route[0] if route else None, cutoff, routing_logs_complete,
        escalation_refs or [reference("enquiries", enquiry)], deadline_minor_seconds,
        trigger=trigger_at, kind="escalation",
    )
    result.deadlines["escalation"] = escalation
    if escalation["state"] in {"on_time", "late", "missed", "pending"}:
        result.evidence["escalation_deadline"] = {key: escalation[key] for key in escalation
                                                  if key not in {"deadline", "checked_through", "trigger_at"}}
    if case is None:
        result.deadlines["follow_up"] = {"deadline": "follow_up", "state": "not_applicable",
                                         "reason": "No escalation case was opened."}
        return result

    result.follow_up_required = True
    opened_ref = [case_ref]
    if route:
        opened_ref.append(reference("case_history", route[1]))

    closed = data.time("cases", case.get("closed_at"))
    visible_close = closed if _in_view(opened, cutoff, closed) else None
    updates = []
    nonqualifying_refs, uncertain_updates = [], []
    for response in responses:
        if response.get("case_id") != case_id or response.get("purpose") not in CUSTOMER_UPDATE_PURPOSES:
            continue
        sent = data.time("responses", response.get("sent_at"))
        if not _in_view(opened, visible_close or cutoff, sent):
            continue
        qualifies, refs = qualifying_update(data, response, case, sent, creation, routes, changes, review_sent)
        if qualifies is True:
            updates.append((sent, response, refs))
        elif qualifies is False:
            nonqualifying_refs.append(reference("responses", response))
        else:
            uncertain_updates.append((sent, reference("responses", response)))
    updates.sort(key=lambda item: item[0])
    follow_due = opened + timedelta(hours=followup_hours)
    first = updates[0] if updates else None
    ambiguous_before_due = any(when <= follow_due for when, _ in uncertain_updates)
    complete_before_due = responses_complete and not ambiguous_before_due
    observed = first[0] if first and (first[0] <= follow_due or complete_before_due) else None
    follow_up = classify_deadline(
        follow_due, observed, cutoff, complete_before_due,
        [case_ref] + ([reference("responses", first[1]), *first[2]] if first else []),
        deadline_minor_seconds, trigger=opened, kind="follow_up",
    )
    # A closure ends the window for updates on this case.
    if follow_up["state"] == "pending" and visible_close and visible_close < follow_due:
        follow_up["state"] = "missed" if complete_before_due else "unknown"
        follow_up["reason"] = "The case closed before any qualifying customer update."
    if nonqualifying_refs:
        follow_up["non_qualifying_update_refs"] = nonqualifying_refs
    if uncertain_updates:
        follow_up["unverified_update_refs"] = [ref for _, ref in uncertain_updates]
    result.deadlines["follow_up"] = follow_up
    if follow_up["state"] in {"on_time", "late", "missed", "pending"}:
        result.evidence["follow_up_deadline"] = {key: follow_up[key] for key in follow_up
                                                 if key not in {"deadline", "checked_through", "trigger_at",
                                                                "non_qualifying_update_refs", "unverified_update_refs"}}

    if ((case.get("closed_at") and (closed is None or closed < opened))
            or (case.get("closure_code") and closed is None and not any(
                words.closes(change.get("old_value")) and words.is_open(change.get("new_value"))
                for _, change in changes))
            or any(when < opened for when, _ in changes)
            or any(change.get("case_id") == case_id and change.get("field") == "status"
                   and data.time("case_history", change.get("changed_at")) is None for change in histories)):
        return result
    status = _case_status(changes, visible_close, words)
    closure = case.get("closure_code")
    last_word = closure or (changes[-1][1].get("new_value") if changes else "closed")
    ending = words.ending(last_word)
    if visible_close and status != "open" and ending is None and closure not in RESOLVED_CODES | UNRESOLVED_CODES and key(last_word) not in OPEN_STATUSES:
        result.unexplained["ending"] = [last_word]
    routed = route is not None or historical_benchmark(data) and "escalate_case" in tools
    if status == "open" and routed:
        state = "escalated_open"
    elif status == "closed" and (closure in UNRESOLVED_CODES or ending == "not_solved"):
        state = "closed_unresolved"
    elif status == "closed" and (closure in RESOLVED_CODES or ending == "solved") and routed and updates:
        state = "resolved"
    else:
        return result

    refs = list(opened_ref)
    if changes:
        refs.append(reference("case_history", changes[-1][1]))
    if route is None and routed and initial_actions:
        refs.extend(initial_actions["refs"])
    if state == "resolved":
        refs.append(reference("responses", updates[-1][1]))
        result.resolved_at = visible_close
    result.outcome = {"state": state, "refs": list(dict.fromkeys(refs))}
    return result
