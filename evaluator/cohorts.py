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

A contact that is missing from the list of groups may be a follow-up that nobody linked, for example because
its reference is mistyped. It is never linked by a guess: it widens the results of every earlier enquiry of the
same customer that it may belong to (``possible_follow_ups``). If a person, or the company's rule on mistyped
numbers, names its item, only the earlier enquiries about that item are left.
"""

from collections import Counter, defaultdict
from datetime import timedelta

from .asked_again import NOT_SETTLED, judge, same_item, same_request
from .exports import NOT_JUDGED, reference
from .replies import request_intent
from .senders import written_by_human

ARMS = ("human_baseline", "agent_v1", "agent_v2")
METHODS = {"randomized", "before_after", "regional_rollout"}
ROOT_RELATIONS = {"initial", "new_request"}
SUBSTANTIVE_PURPOSES = {"answer", "correction", "case_update", "clarification"}
ACKNOWLEDGEMENT_PURPOSES = {"acknowledgement", "auto_acknowledgement", "auto_reply"}
UNRESOLVED_STATES = {"failed", "unknown", "awaiting_customer"}
POSSIBLE_FOLLOW_UP = "possible_follow_up"
_FACT_CRITERIA = ("shipment_identity", "milestone_status", "eta_accuracy", "coordination_eta", "sent_action_claim")
_RELEVANCE_CRITERIA = ("eta_request_answered", "arrival_decision")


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


def answer_quality(criteria, enquiry, setup):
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
        intent = request_intent(enquiry, setup) or {}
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
                recovered = written_by_human(reply.get("actor_type"))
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


def possible_follow_ups(verifier, latest, days):
    """Contacts without a group that may follow up on an earlier enquiry, with the enquiries they may belong to.

    Only contacts that are missing from the list of groups (``allocations``) count. One that was assigned when it came
    in was handled as a new enquiry, so there the list itself is incomplete. One that was assigned earlier belongs to
    the enquiry of this customer with that assignment. Without any assignment, every enquiry of the customer that was
    still being followed up is possible.
    """
    data, found = verifier.data, {}
    listed = {row.get("enquiry_id") for rows in (data.tables.get("allocations", ()), data.conflicts.get("allocations", ())) for row in rows}
    if not listed:
        return found

    def assignment(row):
        return row.get("assigned_arm"), row.get("assignment_method"), data.time("enquiries", row.get("assignment_at"))

    customers = defaultdict(list)
    for row in verifier.enquiries:
        if row["enquiry_id"] in listed and row.get("contact_relation") in ROOT_RELATIONS and (row.get("customer_id") or "").strip():
            customers[row["customer_id"]].append(row)
    for row in verifier.enquiries:
        key, at = row["enquiry_id"], data.time("enquiries", row.get("received_at"))
        if (key in listed or at is None or row.get("contact_relation") not in ROOT_RELATIONS or row.get("root_enquiry_id") != key
                or not (latest[key]["in_scope"] or row.get("enquiry_type") == NOT_JUDGED)):
            continue
        own = assignment(row)
        if (row.get("assignment_at") or "").strip() and (own[2] is None or own[2] >= at):
            continue
        earlier = [other["enquiry_id"] for other in customers[row.get("customer_id")]
                   if (start := data.time("enquiries", other.get("received_at"))) is not None and start < at <= start + timedelta(days=days)
                   and (own[2] is None or assignment(other) == own)]
        about_it = [root for root in earlier if _known_link(verifier, verifier.enquiries_by_id[root], row)]
        if earlier:
            found[key] = sorted(about_it or earlier)
    return found


def _known_link(verifier, first, later):
    """Whether both contacts are about the same item, which the records alone do not show for one of them."""
    tracking, at = verifier.tracking, verifier.data.cutoff
    return bool((tracking.corrected(first, at) or tracking.corrected(later, at))
                and tracking.same_request_target(first, later, at, require_same_container=False))


def _credit(verifier, row, contacts, reviews, at, overlap_ids):
    """Decide which later contacts may resolve the root, re-verifying them against its question."""
    root, *later = reviews
    root_reply_reviews = [root]
    credited, notes = [], []
    root_unresolved = root["outcome"]["state"] in UNRESOLVED_STATES
    for contact, assessment in zip(contacts[1:], later):
        contact_id = contact["enquiry_id"]
        note = {"enquiry_id": contact_id, "credited": False, "reason": None}
        need = same_request(verifier, row, contact)
        if need is not True:
            note["reason"] = "different_request_intent" if need is False else "unknown_request_intent"
        elif not assessment.get("verification", {}).get("replies"):
            note["reason"] = "continuation_not_resolved"
        else:
            # Carry the root's question into verification of the later reply.
            merged = dict(contact, customer_message=row.get("customer_message"),
                          enquiry_type=row.get("enquiry_type"), request_profile=row.get("request_profile"),
                          decision_cutoff_at=row.get("decision_cutoff_at"))
            reassessed = verifier.evaluate_at(merged, at, overlap_ids)
            root_reply_reviews.append(reassessed)
            if assessment["outcome"]["state"] != "resolved":
                note["reason"] = "continuation_not_resolved"
            elif not root_unresolved:
                note["reason"] = "root_already_settled"
            elif reassessed["outcome"]["state"] == "resolved":
                credited.append(reassessed)
                note.update(credited=True, reason="addresses_root_request")
            else:
                note["reason"] = "does_not_address_root_request"
        notes.append(note)
    return credited, notes, root_reply_reviews


def _chain_repeat(verifier, row, contacts, root_review, at, disputed_links):
    """Repeat contact over the validated same-root chain within the inclusive policy window.

    ``contacts`` holds (later contact, whether it is about the same item).
    """
    data = verifier.data
    received = data.time("enquiries", row.get("received_at"))
    window = verifier.settings["repeat_window_days"]
    if received is None or at is None:
        return {"same_unresolved_request": None, "refs": [], "basis": "chain", "reason": "unknown_timing"}
    end = received + timedelta(days=window)
    unknown_reason = None
    if at < end:
        unknown_reason = "window_not_observed"
    elif not data.is_complete("enquiries") or "enquiries" in data.unscoped:
        unknown_reason = "incomplete_contact_coverage"
    elif disputed_links:
        unknown_reason = "ambiguous_contact_link"
    details = root_review.get("verification", {})
    before = (details.get("repeat_contact") or {}).get("without_it") or {
        "state": root_review["outcome"]["state"], "resolved_at": details.get("resolved_at")}
    again, rows, reason = judge(verifier, row, contacts, received, at, before)
    return {"same_unresolved_request": None if again is False and unknown_reason else again,
            "refs": [reference("enquiries", contact) for contact in rows], "basis": "chain", "reason": reason or unknown_reason}


def _timing(verifier, contacts, reviews, root_reply_reviews, received, at, complete):
    """Customer-visible reply timing for the episode, observed through ``at``."""
    data = verifier.data
    sent = []
    for contact in contacts:
        for reply in verifier.responses[contact["enquiry_id"]]:
            when = data.time("responses", reply.get("sent_at"))
            if when is not None and received is not None and at is not None and received <= when <= at:
                sent.append((when, reply))
    sent.sort(key=lambda item: (item[0], item[1]["response_id"]))

    def seconds(when):
        return (when - received).total_seconds() if when is not None else None

    coverage = complete and all(review.get("verification", {}).get("reply_coverage", {}).get("response_order_known")
                                is True for review in reviews)
    first = sent[0] if sent and coverage else (None, None)
    substantive = next(((when, reply) for when, reply in sent
                        if reply.get("purpose") in SUBSTANTIVE_PURPOSES
                        and reply.get("purpose") not in ACKNOWLEDGEMENT_PURPOSES
                        and reply.get("actor_type") in {"ai_agent", "human"}), (None, None)) if coverage else (None, None)
    useful_ids = {
        reply["response_id"] for review in root_reply_reviews
        for reply in review.get("verification", {}).get("replies", ())
        if reply["verdict"] == "supported" and answer_quality(
                reply["criteria"], contacts[0], verifier.setup)["success"] is True
    }
    useful = next(((when, reply) for when, reply in sent if reply["response_id"] in useful_ids),
                  (None, None)) if coverage else (None, None)
    return {
        "first_reply_seconds": seconds(first[0]),
        "first_reply_ref": reference("responses", first[1]) if first[1] else None,
        "first_substantive_reply_seconds": seconds(substantive[0]),
        "first_substantive_reply_ref": reference("responses", substantive[1]) if substantive[1] else None,
        "first_useful_answer_seconds": seconds(useful[0]),
        "first_useful_answer_ref": reference("responses", useful[1]) if useful[1] else None,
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


def _episode_record(verifier, row, contacts, reviews, at, overlap_ids, disputed_links, linked_continuations, possible=()):
    """``possible`` holds (contact, review) of contacts that may belong to this enquiry."""
    data = verifier.data
    enquiry_id = row["enquiry_id"]
    received = data.time("enquiries", row.get("received_at"))
    scopes, work_scopes = {}, {}
    for contact in linked_continuations:
        contact_id = contact["enquiry_id"]
        # Looking back from the checkpoint, a reference that staff confirmed after the message also counts.
        known_at = at if data.time("enquiries", contact.get("received_at")) is not None else None
        scope = verifier.tracking.same_request_target(row, contact, known_at)
        scopes[contact_id] = scope
        work_scopes[contact_id] = scope if scope is not None else verifier.tracking.same_request_target(
            row, contact, known_at, require_same_container=False)
    scope_notes = []
    scoped_contacts, scoped_reviews = [row], reviews[:1]
    work_reviews = reviews[:1]
    doubtful_work = []  # reviews of contacts that may be about another shipment
    unknown_work_scope = False
    for contact, review in zip(contacts[1:], reviews[1:]):
        contact_id = contact["enquiry_id"]
        scope = scopes[contact_id]
        work_scope = work_scopes[contact_id]
        if work_scope is True:
            work_reviews.append(review)
        elif work_scope is None:
            unknown_work_scope = True
            doubtful_work.append(review)
        if scope is True:
            scoped_contacts.append(contact)
            scoped_reviews.append(review)
        else:
            scope_notes.append({"enquiry_id": contact_id, "credited": False,
                                "reason": ("different_shipment" if scope is False else "unverified_shipment")})
    contacts, reviews = scoped_contacts, scoped_reviews
    if possible:
        unknown_work_scope = True
        doubtful_work.extend(review for _, review in possible)
    window = timedelta(days=verifier.settings["repeat_window_days"])
    about_it = {contact["enquiry_id"]: same_item(verifier, row, contact, at) for contact, _ in possible if _known_link(verifier, row, contact)}
    may_repeat = [contact for contact, _ in possible if data.time("enquiries", contact["received_at"]) <= received + window
                  and contact["enquiry_id"] not in about_it and same_request(verifier, row, contact) is not False]
    root = reviews[0]
    credited, notes, root_reply_reviews = (
        _credit(verifier, row, contacts, reviews, at, overlap_ids) if at else ([], [], [root]))
    outcome, resolved_at, recovered = _outcome(root, credited)
    conflicting_link = any(when is None or at is None or when <= at for when in disputed_links)
    unknown_scope = any(note["reason"] == "unverified_shipment" for note in scope_notes)
    if conflicting_link:
        outcome = {"state": "unknown", "refs": outcome["refs"], "reason": "Conflicting episode link"}
        resolved_at, recovered = None, None
    details = root.get("verification", {})
    if row.get("contact_relation") in ROOT_RELATIONS:
        later = [(contact, same_item(verifier, row, contact, at) if scopes[contact["enquiry_id"]] is None else scopes[contact["enquiry_id"]])
                 for contact in linked_continuations]
        if about_it:
            later += [(contact, about_it[contact["enquiry_id"]]) for contact, _ in possible if contact["enquiry_id"] in about_it]
            later.sort(key=lambda item: item[0]["received_at"])
        repeat = _chain_repeat(verifier, row, later, root, at, conflicting_link)
    else:
        repeat = dict(details.get("repeat_contact") or {"same_unresolved_request": None, "refs": []}, basis="legacy_link")
    if conflicting_link:
        repeat = {**repeat, "same_unresolved_request": None, "reason": "ambiguous_contact_link"}
    if may_repeat and repeat.get("same_unresolved_request") is not True:
        repeat = {**repeat, "same_unresolved_request": None, "reason": "ambiguous_contact_link",
                  "refs": [*(repeat.get("refs") or ()), *(reference("enquiries", contact) for contact in may_repeat)]}
    if repeat.get("same_unresolved_request") is None and (found := verifier.findings.take("asked_again", enquiry_id)):
        repeat = {**repeat, "same_unresolved_request": found.value, "refs": [*(repeat.get("refs") or ()), found.ref],
                  "reason": "answer_of_a_person"}
    if not conflicting_link and outcome["state"] == "resolved" and repeat.get("refs") and repeat["same_unresolved_request"] is not False:
        # Solved means that the customer did not have to ask again, also when a later reply was right in the end.
        again = repeat["same_unresolved_request"] is True
        outcome = {"state": "failed" if again else "unknown", "refs": list(dict.fromkeys(outcome["refs"] + repeat["refs"])),
                   "reason": "The customer asked for the same thing again." if again else NOT_SETTLED}
        resolved_at, recovered = None, recovered if again else None
    records = [review.get("verification", {}).get("human_work", {}) for review in work_reviews]
    total = [record.get("active_seconds") for record in records]
    known = [record["recorded_seconds"] for record in records if record.get("recorded_seconds") is not None]
    active = sum(total) if not (conflicting_link or unknown_work_scope) and all(value is not None for value in total) else None
    most = [record.get("possible_seconds", record.get("active_seconds"))
            for record in (*records, *(review.get("verification", {}).get("human_work", {}) for review in doubtful_work))]
    only_ai = [record.get("ai_only_handling") for record in records]
    resolved = data.time("responses", resolved_at)
    quality = answer_quality(root.get("criteria", {}), row, verifier.setup)
    corrections = _human_corrections(verifier, contacts, received, at, root, outcome["state"])
    critical = _any_reply_critical(reviews)
    if (conflicting_link or unknown_scope or possible) and critical is not True:
        critical = None
    return {
        **({"possible_contacts": [contact["enquiry_id"] for contact, _ in possible]} if possible else {}),
        "contacts": [contact["enquiry_id"] for contact in contacts],
        "all_contacts": [enquiry_id] + [contact["enquiry_id"] for contact in linked_continuations
                                       if work_scopes[contact["enquiry_id"]] is True],
        "outcome": outcome,
        "initial_failure": root.get("initial_failure"),
        "any_reply_critical_ai_failure": critical,
        "human_recovery": recovered,
        "first_answer_correct": (details.get("initial_reply") or {}).get("matches_record"),
        "first_answer_factual": quality["factual"],
        "first_answer_relevant": quality["relevant"],
        "first_answer_success": quality["success"],
        "criteria": root.get("criteria", {}),
        "repeat_contact": repeat.get("same_unresolved_request"),
        "repeat_contact_detail": {key: repeat.get(key) for key in ("refs", "basis", "reason")},
        "continuation_review": notes + scope_notes,
        "verified_human_corrections": corrections,
        "active_seconds": active,
        "recorded_seconds": sum(known) if known else None,
        # Only for incomplete staff time: the most that the work records can still hold.
        **({"possible_seconds": sum(most)} if active is None and None not in most and not conflicting_link else {}),
        "work_refs": list(dict.fromkeys(ref for record in records for ref in record.get("refs", []))),
        "ai_only_handling": (False if False in only_ai else True
                             if not unknown_work_scope and all(value is True for value in only_ai) else None),
        "resolved_at": resolved_at,
        "elapsed_resolution_seconds": (resolved - received).total_seconds() if resolved and received and resolved >= received else None,
        "observation_seconds": (at - received).total_seconds() if at and received and at >= received else None,
        **_timing(verifier, contacts, reviews, root_reply_reviews, received, at,
                  complete=not (conflicting_link or unknown_scope)),
    }


def _any_reply_critical(reviews):
    """Critical AI failure on any examined reply across the root and its credited continuations."""
    speakers = [item.get("speaker", {}).get("actor_type")
                for review in reviews for item in review.get("verification", {}).get("replies", ())]
    ai_replies = "ai_agent" in speakers
    flags = [review.get("any_reply_critical_ai_failure") for review in reviews if "any_reply_critical_ai_failure" in review]
    if True in flags:
        return True
    if not ai_replies:
        coverage = (review.get("verification", {}).get("reply_coverage", {}) for review in reviews)
        if any(written_by_human(speaker) is None for speaker in speakers):
            return None  # an unknown sender may be an AI agent
        return None if any(item.get("response_order_known") is False for item in coverage) else "not_applicable"
    if not flags or None in flags:
        return None
    return False


def assemble_episodes(verifier, latest, days, overlap_ids):
    data = verifier.data
    received, continuations, disputed = _members(verifier)
    episodes, snapshots = [], {}
    unknown_links = []
    unplaced = possible_follow_ups(verifier, latest, days)
    may_have = defaultdict(list)
    for contact_id, roots in unplaced.items():
        for root_id in roots:  # with the later contacts that are linked to this one
            may_have[root_id].extend([verifier.enquiries_by_id[contact_id], *continuations.get(contact_id, ())])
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
        if enquiry_id in unplaced:
            reasons.append(POSSIBLE_FOLLOW_UP)
        contacts = [row]
        reviews = [initial]
        all_continuations = continuations.get(enquiry_id, [])
        if checkpoint and at <= checkpoint and initial["in_scope"]:
            contacts.extend(other for other in all_continuations if received[other["enquiry_id"]] <= checkpoint)
            reviews = [verifier.evaluate_at(contact, checkpoint, overlap_ids) for contact in contacts]
            snapshots.update((contact["enquiry_id"], review) for contact, review in zip(contacts, reviews))
        possible = [(contact, verifier.evaluate_at(contact, checkpoint, overlap_ids)) for contact in may_have[enquiry_id]
                    if checkpoint and received[contact["enquiry_id"]] <= checkpoint] if initial["in_scope"] else []
        for contact, review in possible:
            snapshots.setdefault(contact["enquiry_id"], review)
        record = _episode_record(verifier, row, contacts, reviews, checkpoint, overlap_ids,
                                 disputed.get(enquiry_id, []), all_continuations, possible)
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
            **({"may_follow_up_on": unplaced[enquiry_id]} if enquiry_id in unplaced else {}),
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
    unplaced = possible_follow_ups(verifier, latest, followup_days)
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
        if enquiry_id in unplaced:
            review.append({"enquiry_id": enquiry_id, "reason": POSSIBLE_FOLLOW_UP})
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
