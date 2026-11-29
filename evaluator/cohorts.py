"""Build fixed initial-request cohorts and reconstruct their follow-up.

Two populations are built from the same verified contacts:

* **Assigned comparison episodes** use the recorded policy assignment, in-scope roots inside the
  study period and full follow-up through the comparison checkpoint. Only these feed causal
  comparisons, upgrade valuation and recommendations.
* **Operational roots** describe every confirmed in-scope root at the data cutoff, including roots
  without a recorded assignment. They are descriptive only.

A later contact can only resolve its root when it is a validated continuation on the same
shipment and its reply, re-verified against the root's own question, satisfies the root's
requirements. Repeat contact is assessed over the whole validated chain.
"""

from collections import Counter, defaultdict
from datetime import timedelta
import re

from .exports import reference
from .replies import ETA_REQUEST, STATUS_REQUEST, coordination_request, explicit_eta_request
from .verification import NEW_ESTIMATE, REPEAT

ARMS = ("human_baseline", "agent_v1", "agent_v2")
METHODS = {"randomized", "before_after", "regional_rollout"}
ROOT_RELATIONS = {"initial", "new_request"}
SUBSTANTIVE_PURPOSES = {"answer", "correction", "case_update", "clarification"}
ACKNOWLEDGEMENT_PURPOSES = {"acknowledgement", "auto_acknowledgement", "auto_reply"}
UNRESOLVED_STATES = {"failed", "unknown", "awaiting_customer"}
_MILESTONES = {
    "departure": re.compile(r"\bdepart(?:ed|ure|s|ing)?\b|\bsail(?:ed|ing)?\b", re.IGNORECASE),
    "discharge": re.compile(r"\b(?:unload(?:ed|ing)?|discharg(?:e|ed|ing))\b", re.IGNORECASE),
    "arrival_status": re.compile(r"\b(?:has|have|did)\b.{0,40}\barrive[ds]?\b", re.IGNORECASE),
    "release": re.compile(r"\breleas(?:e|ed)\b|\bpick ?up\b", re.IGNORECASE),
}
_FACT_CRITERIA = ("shipment_identity", "milestone_status", "eta_accuracy", "coordination_eta", "sent_action_claim")
_RELEVANCE_CRITERIA = ("eta_request_answered", "arrival_decision")


# ---------------------------------------------------------------- request intent


def request_intent(enquiry):
    """Describe what a customer asked for, or None when no question text is available."""
    message = enquiry.get("customer_message") or ""
    if not message.strip():
        return None
    return {
        "eta": explicit_eta_request(enquiry) or bool(ETA_REQUEST.search(message)),
        "milestones": frozenset(name for name, pattern in _MILESTONES.items() if pattern.search(message)),
        "coordination": coordination_request(enquiry),
        "status": bool(STATUS_REQUEST.search(message)),
        "repeat": bool(REPEAT.search(message)),
        "new_estimate": bool(NEW_ESTIMATE.search(message)),
    }


def _same_need(root_intent, later_intent):
    """True when the later question pursues the root's need, False for a different need."""
    if root_intent is None or later_intent is None:
        return None
    if later_intent["repeat"]:
        return True
    if later_intent["new_estimate"]:
        return False
    asked = (root_intent["eta"], root_intent["coordination"], root_intent["milestones"])
    if not any(asked) and not root_intent["status"]:
        return None
    covers = ((not root_intent["eta"] or later_intent["eta"])
              and (not root_intent["coordination"] or later_intent["coordination"])
              and root_intent["milestones"] <= later_intent["milestones"]
              and (not root_intent["status"] or later_intent["status"] or later_intent["milestones"]
                   or later_intent["eta"]))
    return covers


# ---------------------------------------------------------------- answer quality


def _criterion_flag(grade):
    status = (grade or {}).get("status")
    if status in (None, "not_applicable"):
        return "na"
    if status == "met":
        return True
    if status in {"unmet", "partial"}:
        return False
    if status == "measured":
        return grade.get("severity") not in {"material", "critical"}
    return None


def answer_quality(criteria, enquiry):
    """Separate factual correctness of a reply from whether it addressed the request."""
    facts = [_criterion_flag(criteria.get(name)) for name in _FACT_CRITERIA]
    facts = [flag for flag in facts if flag != "na"]
    factual = ("not_applicable" if not facts else False if False in facts
               else None if None in facts else True)
    relevance_flags = [_criterion_flag(criteria.get(name)) for name in _RELEVANCE_CRITERIA]
    relevance_flags = [flag for flag in relevance_flags if flag != "na"]
    if relevance_flags:
        relevant = False if False in relevance_flags else None if None in relevance_flags else True
    else:
        # A status request is addressed when a checkable status was given.
        intent = request_intent(enquiry) or {}
        milestone = _criterion_flag(criteria.get("milestone_status"))
        if intent.get("status") or intent.get("milestones") or enquiry.get("enquiry_type") in {"status", "delay"}:
            relevant = None if milestone in (None, "na") else True
        else:
            relevant = None
    if factual is False or relevant is False:
        success = False
    elif factual in (True, "not_applicable") and relevant is True:
        success = True
    else:
        success = None
    return {"factual": factual, "relevant": relevant, "success": success}


# ---------------------------------------------------------------- chain reconstruction


def _refs(results):
    return list(dict.fromkeys(ref for result in results for ref in result["outcome"]["refs"]))


def _outcome(root, credited):
    """Apply a credited continuation to the root outcome; never erase an earlier resolution."""
    outcome = root["outcome"]
    details = root.get("verification", {})
    resolved_at = details.get("resolved_at")
    required = details.get("escalation", {}).get("required")
    recovered = details.get("human_recovery")
    # A later answer cannot discharge an older open CRM case.
    if credited and required is False and not details.get("case_ids"):
        final = credited[-1]
        final_details = final.get("verification", {})
        if final["outcome"]["state"] == "resolved" and outcome["state"] in UNRESOLVED_STATES:
            outcome = {"state": "resolved", "refs": _refs([root, final])}
            resolved_at = final_details.get("resolved_at")
            if root.get("initial_failure") is True:
                reply = final_details.get("last_reply") or {}
                recovered = reply.get("actor_type") == "human"
    return outcome, resolved_at, recovered


def _members(verifier):
    data = verifier.data
    received = {
        row["enquiry_id"]: data.time("enquiries", row.get("received_at"))
        for row in verifier.enquiries
    }
    continuations, disputed = defaultdict(list), defaultdict(list)
    linked = set()
    pending = (row for row in verifier.enquiries if row.get("contact_relation") == "continuation")

    def contact_order(row):
        key = row["enquiry_id"]
        at = received[key]
        return at is None, at, key

    for row in sorted(pending, key=contact_order):
        key = row["enquiry_id"]
        root_id = row.get("root_enquiry_id")
        parent_id = row.get("related_enquiry_id")
        root = verifier.enquiries_by_id.get(root_id)
        parent = verifier.enquiries_by_id.get(parent_id)
        at, root_at, parent_at = received[key], received.get(root_id), received.get(parent_id)
        if (root and parent and at and root_at and parent_at and root_at <= parent_at < at
                and root.get("contact_relation") in ROOT_RELATIONS
                and root.get("root_enquiry_id") == root_id
                and parent.get("root_enquiry_id") == root_id
                and (parent_id == root_id or parent_id in linked)
                and row.get("customer_id") == parent.get("customer_id") == root.get("customer_id")
                and row.get("assigned_arm") == root.get("assigned_arm")
                and row.get("assignment_unit_id") == root.get("assignment_unit_id")
                and row.get("assignment_method") == root.get("assignment_method")
                and data.time("enquiries", row.get("assignment_at")) == data.time("enquiries", root.get("assignment_at"))):
            continuations[root_id].append(row)
            linked.add(key)
        elif root_id:
            disputed[root_id].append(at)
    return received, continuations, disputed


def _same_shipment(verifier, row, contact, at):
    target = verifier.tracking.for_request(row, at) if at else None
    candidate = verifier.tracking.for_request(contact, at) if at else None
    return bool(target and candidate and target.shipment["booking_ref"] == candidate.shipment["booking_ref"]
                and (not target.container or not candidate.container or target.container == candidate.container))


def _credit(verifier, row, contacts, reviews, at, overlap_ids):
    """Decide which later contacts may resolve the root, re-verifying them against its question."""
    root, *later = reviews
    credited, notes = [], []
    root_unresolved = root["outcome"]["state"] in UNRESOLVED_STATES
    for contact, assessment in zip(contacts[1:], later):
        note = {"enquiry_id": contact["enquiry_id"], "credited": False, "reason": None}
        if not _same_shipment(verifier, row, contact, at):
            note["reason"] = "different_or_unverified_shipment"
        elif assessment["outcome"]["state"] != "resolved":
            note["reason"] = "continuation_not_resolved"
        elif not root_unresolved:
            note["reason"] = "root_already_settled"
        elif _same_need(request_intent(row), request_intent(contact)) is False:
            note["reason"] = "different_request_intent"
        else:
            # Carry the root's question into verification of the later reply.
            merged = dict(contact, customer_message=row.get("customer_message"),
                          enquiry_type=row.get("enquiry_type"))
            if row.get("decision_cutoff_at"):
                merged["decision_cutoff_at"] = row["decision_cutoff_at"]
            reassessed = verifier.evaluate_at(merged, at, overlap_ids)
            if reassessed["outcome"]["state"] == "resolved":
                credited.append(reassessed)
                note.update(credited=True, reason="addresses_root_request")
            else:
                note["reason"] = "does_not_address_root_request"
        notes.append(note)
    return credited, notes


def _chain_repeat(verifier, row, contacts, root_review, at, disputed_links):
    """Repeat contact over the validated same-root chain within the inclusive policy window."""
    data = verifier.data
    received = data.time("enquiries", row.get("received_at"))
    window = verifier.settings["repeat_window_days"]
    if received is None or at is None:
        return {"same_unresolved_request": None, "refs": [], "basis": "chain", "reason": "unknown_timing"}
    end = received + timedelta(days=window)
    root_intent = request_intent(row)
    unknown_reason = None
    if data.cutoff is None or data.cutoff < end:
        unknown_reason = "window_not_observed"
    elif not data.is_complete("enquiries") or "enquiries" in data.unscoped:
        unknown_reason = "incomplete_contact_coverage"
    elif disputed_links:
        unknown_reason = "ambiguous_contact_link"
    refs = []
    for contact in contacts[1:]:
        when = data.time("enquiries", contact.get("received_at"))
        if when is None:
            unknown_reason = unknown_reason or "unknown_timing"
            continue
        if not received < when <= end:
            continue
        refs.append(reference("enquiries", contact))
        need = _same_need(root_intent, request_intent(contact))
        if need is True and (request_intent(contact) or {}).get("repeat"):
            return {"same_unresolved_request": True, "refs": refs, "basis": "chain", "reason": "explicit_follow_up"}
        if need is True:
            if root_review["outcome"]["state"] in UNRESOLVED_STATES:
                return {"same_unresolved_request": True, "refs": refs, "basis": "chain",
                        "reason": "same_request_while_unresolved"}
            unknown_reason = unknown_reason or "same_request_after_resolution"
        elif need is None:
            unknown_reason = unknown_reason or "request_intent_unavailable"
    return {"same_unresolved_request": None if unknown_reason else False, "refs": refs, "basis": "chain",
            "reason": unknown_reason}


def _timing(verifier, contacts, received, at, root_review, quality, resolved_at):
    """Customer-visible reply timing for the episode, observed through ``at``."""
    data = verifier.data
    sent = []
    for contact in contacts:
        for reply in verifier.responses[contact["enquiry_id"]]:
            when = data.time("responses", reply.get("sent_at"))
            if when is not None and received is not None and at is not None and received <= when <= at:
                sent.append((when, reply))
    sent.sort(key=lambda item: item[0])

    def seconds(when):
        return (when - received).total_seconds() if when is not None else None

    first = sent[0][0] if sent else None
    substantive = next((when for when, reply in sent
                        if reply.get("purpose") in SUBSTANTIVE_PURPOSES
                        and reply.get("purpose") not in ACKNOWLEDGEMENT_PURPOSES
                        and reply.get("actor_type") in {"ai_agent", "human"}), None)
    useful = None
    initial = (root_review.get("verification") or {}).get("initial_reply") or {}
    if quality["success"] is True and initial.get("sent_at"):
        useful = data.time("responses", initial["sent_at"])
    elif resolved_at:
        useful = data.time("responses", resolved_at)
    coverage = data.is_complete("responses") and "responses" not in data.unscoped
    return {
        "first_reply_seconds": seconds(first),
        "first_substantive_reply_seconds": seconds(substantive),
        "first_useful_answer_seconds": seconds(useful),
        "reply_coverage_complete": coverage,
        "observed_through": at.isoformat() if at else None,
    }


def _human_corrections(verifier, contacts, received, at, root_review, outcome_state):
    """A verified human correction of a non-critical initial error, linked by its correction reply."""
    data = verifier.data
    initial = (root_review.get("verification") or {}).get("initial_reply") or {}
    if initial.get("matches_record") is not False or root_review.get("initial_failure") is True:
        return []
    initial_at = data.time("responses", initial.get("sent_at"))
    refs = []
    for contact in contacts:
        for reply in verifier.responses[contact["enquiry_id"]]:
            when = data.time("responses", reply.get("sent_at"))
            if (reply.get("purpose") == "correction" and reply.get("actor_type") == "human"
                    and when is not None and initial_at is not None and at is not None and initial_at < when <= at):
                refs.append(reference("responses", reply))
    return refs if outcome_state == "resolved" else []


def _episode_record(verifier, row, contacts, reviews, at, overlap_ids, disputed_links, linked_continuations):
    data = verifier.data
    enquiry_id = row["enquiry_id"]
    received = data.time("enquiries", row.get("received_at"))
    root = reviews[0]
    credited, notes = _credit(verifier, row, contacts, reviews, at, overlap_ids) if at else ([], [])
    outcome, resolved_at, recovered = _outcome(root, credited)
    conflicting_link = any(when is None or at is None or when <= at for when in disputed_links)
    if conflicting_link:
        outcome = {"state": "unknown", "refs": outcome["refs"], "reason": "Conflicting episode link"}
        resolved_at, recovered = None, None
    details = root.get("verification", {})
    if row.get("contact_relation") in ROOT_RELATIONS:
        repeat = _chain_repeat(verifier, row, contacts, root, at, conflicting_link)
    else:
        repeat = dict(details.get("repeat_contact") or {"same_unresolved_request": None, "refs": []}, basis="legacy_link")
    if conflicting_link:
        repeat = {**repeat, "same_unresolved_request": None, "reason": "ambiguous_contact_link"}
    elif (outcome["state"] == "resolved" and not credited and repeat.get("same_unresolved_request") is True
          and repeat.get("reason") == "explicit_follow_up"):
        # A confirmed recurrence of the same need changes a previously verified resolution.
        outcome = {"state": "failed", "refs": list(dict.fromkeys(outcome["refs"] + repeat.get("refs", []))),
                   "reason": "Confirmed recurrence of the same request"}
        resolved_at, recovered = None, recovered
    records = [review.get("verification", {}).get("human_work", {}) for review in reviews]
    total = [record.get("active_seconds") for record in records]
    known = [record["recorded_seconds"] for record in records if record.get("recorded_seconds") is not None]
    only_ai = [record.get("ai_only_handling") for record in records]
    resolved = data.time("responses", resolved_at)
    quality = answer_quality(root.get("criteria", {}), row)
    corrections = _human_corrections(verifier, contacts, received, at, root, outcome["state"])
    return {
        "contacts": [contact["enquiry_id"] for contact in contacts],
        "all_contacts": [enquiry_id] + [contact["enquiry_id"] for contact in linked_continuations],
        "outcome": outcome,
        "initial_failure": root.get("initial_failure"),
        "any_reply_critical_ai_failure": _any_reply_critical(reviews),
        "human_recovery": recovered,
        "first_answer_correct": (details.get("initial_reply") or {}).get("matches_record"),
        "first_answer_factual": quality["factual"],
        "first_answer_relevant": quality["relevant"],
        "first_answer_success": quality["success"],
        "criteria": root.get("criteria", {}),
        "repeat_contact": repeat.get("same_unresolved_request") if not conflicting_link else None,
        "repeat_contact_detail": {key: repeat.get(key) for key in ("refs", "basis", "reason")},
        "continuation_review": notes,
        "verified_human_corrections": corrections,
        "active_seconds": sum(total) if not conflicting_link and all(value is not None for value in total) else None,
        "recorded_seconds": sum(known) if known else None,
        "work_refs": list(dict.fromkeys(ref for record in records for ref in record.get("refs", []))),
        "ai_only_handling": False if False in only_ai else True if all(value is True for value in only_ai) else None,
        "resolved_at": resolved_at,
        "elapsed_resolution_seconds": (resolved - received).total_seconds() if resolved and received and resolved >= received else None,
        "observation_seconds": (at - received).total_seconds() if at and received and at >= received else None,
        **_timing(verifier, contacts, received, at, root, quality, resolved_at),
    }


def _any_reply_critical(reviews):
    """Critical AI failure on any examined reply across the root and its credited continuations."""
    ai_replies = any(item.get("speaker", {}).get("actor_type") == "ai_agent"
                     for review in reviews for item in review.get("verification", {}).get("replies", ()))
    flags = [review.get("any_reply_critical_ai_failure") for review in reviews if "any_reply_critical_ai_failure" in review]
    if not ai_replies:
        return "not_applicable"  # no AI reply was sent in this chain
    if True in flags:
        return True
    if not flags or None in flags:
        return None
    return False


def assemble_episodes(verifier, latest, days, overlap_ids):
    data = verifier.data
    received, continuations, disputed = _members(verifier)
    episodes, snapshots = [], {}
    unknown_links = []
    actual_linked = {row["enquiry_id"] for members in continuations.values() for row in members}

    for row in verifier.enquiries:
        enquiry_id = row["enquiry_id"]
        relation = row.get("contact_relation")
        if relation == "continuation":
            if enquiry_id not in actual_linked:
                unknown_links.append(enquiry_id)
            continue
        initial = latest[enquiry_id]
        at = received[enquiry_id]
        intended = at + timedelta(days=days) if at else None
        checkpoint = min(data.cutoff, intended) if data.cutoff and intended else None
        reasons = []
        if not initial["in_scope"]:
            reasons.append("out_of_scope")
        if initial["in_study_period"] is not True:
            reasons.append("outside_study_period" if initial["in_study_period"] is False else "unknown_study_period")
        if at is None or checkpoint is None or checkpoint < intended:
            reasons.append("incomplete_followup")
        if relation not in ROOT_RELATIONS or row.get("root_enquiry_id") != enquiry_id:
            reasons.append("missing_or_invalid_root")
        method = row.get("assignment_method")
        arm = row.get("assigned_arm")
        assigned_at = data.time("enquiries", row.get("assignment_at"))
        unit = row.get("assignment_unit_id")
        if (arm not in ARMS or method not in METHODS or not unit or not assigned_at or not at or assigned_at > at
                or not row.get("customer_id", "").strip()
                or (method == "randomized" and unit != enquiry_id)
                or ("enquiries" in data.unscoped)):
            reasons.append("missing_or_invalid_assignment")
        initial_reply = initial.get("verification", {}).get("initial_reply") or {}
        reply_time = data.time("responses", initial_reply.get("sent_at"))
        if assigned_at and reply_time and assigned_at > reply_time:
            reasons.append("assignment_after_handling")
        contacts = [row]
        reviews = [initial]
        all_continuations = continuations.get(enquiry_id, [])
        if checkpoint and at <= checkpoint and initial["in_scope"]:
            contacts.extend(other for other in all_continuations if received[other["enquiry_id"]] <= checkpoint)
            reviews = [verifier.evaluate_at(contact, checkpoint, overlap_ids) for contact in contacts]
            snapshots.update((contact["enquiry_id"], review) for contact, review in zip(contacts, reviews))
        record = _episode_record(verifier, row, contacts, reviews, checkpoint, overlap_ids,
                                 disputed.get(enquiry_id, []), all_continuations)
        episodes.append({
            "root_enquiry_id": enquiry_id,
            "customer_id": row.get("customer_id") or None,
            "enquiry_type": row.get("enquiry_type"),
            "assigned_arm": arm if arm in ARMS else None,
            "assignment_method": method or None,
            "assignment_unit_id": unit or None,
            "assignment_at": assigned_at.isoformat() if assigned_at else None,
            "received_at": at.isoformat() if at else None,
            "checkpoint": checkpoint.isoformat() if checkpoint else None,
            "eligible": not reasons,
            "exclusion_reasons": reasons,
            "assignment_ref": reference("enquiries", row),
            **record,
        })

    exclusions = Counter(reason for item in episodes for reason in item["exclusion_reasons"])
    return episodes, snapshots, dict(exclusions), sorted(unknown_links)


def assemble_operational_roots(verifier, latest, overlap_ids, followup_days):
    """Describe every confirmed in-scope root at the data cutoff, assigned or not.

    These rows never feed the causal comparison, upgrade valuation or recommendation.
    Returns the descriptive rows and the contacts whose root status needs review.
    """
    data = verifier.data
    received, continuations, disputed = _members(verifier)
    linked = {row["enquiry_id"] for members in continuations.values() for row in members}
    cutoff = data.cutoff
    rows, review = [], []
    for row in verifier.enquiries:
        enquiry_id = row["enquiry_id"]
        relation = row.get("contact_relation")
        result = latest[enquiry_id]
        if relation == "continuation":
            if enquiry_id not in linked:
                review.append({"enquiry_id": enquiry_id, "reason": "unlinked_continuation"})
            continue
        if relation not in ROOT_RELATIONS or row.get("root_enquiry_id") != enquiry_id:
            if result.get("in_scope"):
                review.append({"enquiry_id": enquiry_id, "reason": "root_status_unknown"})
            continue
        if not result.get("in_scope") or result.get("in_study_period") is not True:
            continue
        at = received[enquiry_id]
        contacts = [row] + [other for other in continuations.get(enquiry_id, [])
                            if cutoff is not None and received[other["enquiry_id"]] is not None
                            and received[other["enquiry_id"]] <= cutoff]
        reviews = [result] + [latest[other["enquiry_id"]] for other in contacts[1:]]
        record = _episode_record(verifier, row, contacts, reviews, cutoff, overlap_ids,
                                 disputed.get(enquiry_id, []), continuations.get(enquiry_id, []))
        arm = row.get("assigned_arm")
        mature_at = at + timedelta(days=followup_days) if at else None
        rows.append({
            "root_enquiry_id": enquiry_id,
            "customer_id": row.get("customer_id") or None,
            "enquiry_type": row.get("enquiry_type"),
            "recorded_assignment": arm if arm in ARMS else None,
            "received_at": at.isoformat() if at else None,
            "checkpoint": cutoff.isoformat() if cutoff else None,
            "observation_days": (cutoff - at).total_seconds() / 86400 if cutoff and at else None,
            "mature": bool(mature_at and cutoff and cutoff >= mature_at),
            "eligible": True,
            # The cost ledger follows the comparison checkpoint; it is not restated at the data cutoff.
            "total_cost": None, "known_cost": None, "cost_estimated": None,
            **record,
        })
    return rows, review
