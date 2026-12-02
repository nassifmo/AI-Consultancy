"""Compare extracted reply claims against contemporaneous operational records.

Every model quote is located in the original sent reply and read in its full clause. The
clause, not the model's crop, decides what was asserted: subject, action, negation, promise
versus completion, event type, milestone and location. A courtesy or neutral sentence
cannot earn status or action credit. Action findings separate whether the action occurred
from who performed it.
"""

import re

from .claim_reader import MAX_MESSAGE_CHARS, read_span_end
from .eta_claims import ETA_MENTION, OTHER_EVENT  # appointments and pickups are not shipment milestones
from .exports import reference


_STATUSES = {"booked", "gated_in", "loaded", "departed", "arrived", "discharged", "released", "gated_out"}
_SUBJECTS = {"vessel", "container", "shipment", "unspecified"}
_ACTIONS = {"opened_case", "routed_to_operations"}
_STATUS_TERMS = {
    "booked": "booked", "gated_in": "gated[ -]in", "loaded": "loaded", "departed": "departed",
    "arrived": "arrived", "discharged": "(?:discharged|unloaded)", "released": "released",
    "gated_out": "gated[ -]out",
}
_ARRIVAL_EVENT = re.compile(r"\b(?:arrived|docked|berthed|reached|actual arrival|arrival (?:was |is )?recorded)\b", re.IGNORECASE)
_SUBJECT_TERMS = {"vessel": r"(?:vessel|ship)", "container": "container", "shipment": r"(?:shipment|booking)"}
_OPEN_TERMS = r"(?:opened|created|raised|logged)"
_ROUTE_TERMS = r"(?:routed|assigned|escalated|forwarded|transferred)"
_ACTION_TERMS = {
    "opened_case": rf"\b{_OPEN_TERMS}\b.{{0,35}}\b(?:case|ticket)\b"
                   rf"|\b(?:case|ticket)\b.{{0,35}}\b{_OPEN_TERMS}\b",
    "routed_to_operations": rf"\b{_ROUTE_TERMS}\b.{{0,35}}\b(?:operations|ops)\b"
                            rf"|\b(?:operations|ops)\b.{{0,35}}\b{_ROUTE_TERMS}\b",
    "operations_notification": r"\b(?:notified|informed|contacted|alerted)\b.{0,35}\b(?:operations|ops)\b"
                               r"|\b(?:operations|ops)\b.{0,35}\b(?:notified|informed|contacted|alerted)\b",
}
_PORT_PHRASE = re.compile(
    r"\b(?:arrived|arrival|departed|discharged|unloaded|released|gated out)\s+(?:at|in|from)\s+([\w-]+)",
    re.IGNORECASE,
)
_NONFACT = re.compile(r"\b(?:not|never|expected to|scheduled to|will)\b|n['’]t\b", re.IGNORECASE)
_HISTORICAL = re.compile(r"\b(?:previously|earlier|originally|recorded on|on \d{1,2} \w+)\b", re.IGNORECASE)
_ACTOR_PATTERNS = {
    action: re.compile(
        r"\b(I(?:['’]ve)?|we(?:['’]ve)?)\s+(?:(?:have|has|just|now|already|[a-z]+ly)\s+){0,3}"
        rf"(?:{terms})\b", re.IGNORECASE)
    for action, terms in (("opened_case", _OPEN_TERMS), ("routed_to_operations", _ROUTE_TERMS))
}
_QUOTED_CASE = re.compile(r"\b(?:case|ticket)(?:\s+(?:id|number))?(?:\s+|\s*[:#]\s*)#?([\w-]*\d[\w-]*)\b", re.IGNORECASE)
_OPERATIONS = {"operations", "ops", "operations team"}
# Words that can support each status label in the clause around a quote. A courtesy or a
# neutral sentence contains none of them and therefore cannot establish a milestone.
_STATUS_SUPPORT = {
    "booked": r"\bbooked\b|\bbooking (?:is |was |has been )?confirmed\b",
    "gated_in": r"\bgated[ -]in\b|\bentered the (?:origin )?terminal\b",
    "loaded": r"\bloaded\b|\bon board\b",
    "departed": r"\bdeparted\b|\b(?:left|sailed|set sail)\b|\bput to sea\b|\bcleared the (?:origin )?port\b",
    "arrived": _ARRIVAL_EVENT.pattern,
    "discharged": r"\b(?:discharged|unloaded|offloaded)\b",
    "released": r"\breleased\b",
    "gated_out": r"\bgated[ -]out\b|\bleft the (?:destination )?terminal\b",
}
_SENTENCE = re.compile(r"[^.!?;\n]+[.!?;]?")
_CLAUSE_BREAK = re.compile(r",|\b(?:but|while|whereas|although|however)\b", re.IGNORECASE)
_COURTESY = re.compile(
    r"^\W*(?:thank(?:s| you)\b[^.!?]*|(?:we|i)\s+(?:appreciate|apologi[sz]e)\b[^.!?]*|"
    r"(?:have a (?:good|great|nice) day)|(?:kind |best )?regards\b[^.!?]*|"
    r"(?:we are|we're|i am|i'm) (?:here|happy) to help\b[^.!?]*)\W*$",
    re.IGNORECASE,
)


def locate_clause(message, quote):
    """Find the original clause that contains a verbatim quote.

    Returns ``(clause, problem)``. The quote must occur exactly once and sit within one
    sentence. The clause is the part of that sentence between clause breaks (commas,
    "but", "while", ...) that the quote touches, so a cropped quote is read in context.
    """
    if not quote or not quote.strip():
        return None, "empty_quote"
    count = message.count(quote)
    if count == 0:
        return None, "quote_not_in_reply"
    if count > 1:
        return None, "repeated_quote"
    start = message.index(quote)
    end = start + len(quote)
    sentences = [m for m in _SENTENCE.finditer(message) if m.start() < end and m.end() > start]
    if len(sentences) != 1 or not sentences[0].start() <= start < end <= sentences[0].end():
        return None, "ambiguous_clause_boundary"
    sentence = sentences[0]
    text = sentence.group(0)
    breaks = [0] + [m.end() for m in _CLAUSE_BREAK.finditer(text)] + [len(text)]
    q_start, q_end = start - sentence.start(), end - sentence.start()
    first = max(b for b in breaks if b <= q_start)
    last = min(b for b in breaks if b >= q_end)
    return text[first:last].strip(), None


def is_courtesy(text):
    return bool(_COURTESY.match(text or ""))


def _status_supported(clause, status):
    pattern = _STATUS_SUPPORT.get(status)
    return bool(pattern and re.search(pattern, clause, re.IGNORECASE))


def _head(clause, quote):
    """The clause up to the end of the quote: the words that govern what the quote asserts."""
    index = clause.find(quote.strip())
    return clause[:index + len(quote.strip())] if index >= 0 else clause


def historical_benchmark(data):
    # A rule version describes the rubric, not where the evidence came from.
    return data.reviewed_synthetic_fixture is not None


def status_terms(message):
    return {label for label, term in _STATUS_TERMS.items()
            if re.search(rf"\b{term}\b", message or "", re.IGNORECASE)}


def action_terms(message):
    return {label for label, term in _ACTION_TERMS.items() if re.search(term, message or "", re.IGNORECASE)}


def mentions_status(message):
    return bool(status_terms(message))


def mentions_action(message):
    return bool(action_terms(message))


def _finding(kind, value, quote, passed, reason, refs=(), **fields):
    verdict = "supported" if passed is True else "contradicted" if passed is False else "unknown"
    return {"kind": kind, "value": value, "quote": quote, "verdict": verdict,
            "refs": list(dict.fromkeys(refs)), "reason": reason, **fields}


def _check_status(tracking, target, claim, sent, settings, clause):
    status, subject, quote = claim.status, claim.subject, claim.quote
    fields = {"subject": subject, "reference": claim.reference, "clause": clause}
    head = _head(clause, quote)
    if is_courtesy(clause) or not _status_supported(clause, status):
        return _finding("status", status, quote, None, "The original clause does not state this milestone.",
                        review=True, **fields)
    if OTHER_EVENT.search(clause):
        return _finding("status", status, quote, None,
                        "The clause describes an appointment or pickup, not a shipment milestone.",
                        review=True, **fields)
    if target is None or _NONFACT.search(head):
        return _finding("status", status, quote, None, "The stated milestone could not be scoped.", **fields)
    if status_terms(quote).difference({status}):
        return _finding("status", status, quote, None, "The extracted status does not match the words in the quote.",
                        review=True, **fields)
    named_subjects = {name for name, term in _SUBJECT_TERMS.items() if re.search(rf"\b{term}\b", head, re.IGNORECASE)}
    if len(named_subjects) == 1 and subject not in named_subjects:
        return _finding("status", status, quote, None, "The extracted subject does not match the words in the clause.",
                        review=True, **fields)
    shipment_ref = reference("shipments", target.shipment)
    identifiers = [claim.reference] if claim.reference else []
    identifiers.extend(tracking.references_in_text(clause))
    for identifier in dict.fromkeys(identifiers):
        fields["reference"] = identifier
        match = tracking.resolve(identifier)
        if match is None:
            return _finding("status", status, quote, None, "The quoted reference could not be linked.",
                            [shipment_ref], review=True, **fields)
        if (match.shipment["booking_ref"] != target.shipment["booking_ref"]
                or (target.container and match.container and match.container != target.container)):
            return _finding("status", status, quote, False, "The quote identifies different equipment or a different shipment.",
                            [shipment_ref, reference("shipments", match.shipment)], reason_code="wrong_reference", **fields)
        # A booking-only request does not establish which container the customer meant.
        if match.container and not target.container:
            return _finding("status", status, quote, None, "The request did not identify the quoted container.",
                            [shipment_ref], **fields)
    port = _PORT_PHRASE.search(clause)
    if port:
        port_code = target.shipment.get("origin" if status == "departed" else "destination") or ""
        port_name = settings.get("port_names", {}).get(port_code, "")
        permitted = {port_code.casefold()}
        if port_name:
            permitted.add(port_name.split()[0].casefold())
        if port[1].casefold() not in permitted:
            return _finding("status", status, quote, None, "The quoted location could not be matched to the tracking milestone.",
                            [shipment_ref], **fields)
    if subject == "container" and not target.container:
        return _finding("status", status, quote, None, "The request did not identify a single container.",
                        [shipment_ref], **fields)

    snapshot = tracking.snapshot(target, sent, status_subject=subject)
    refs = [shipment_ref, *snapshot.status_refs]
    if snapshot.status is None:
        return _finding("status", status, quote, None, "The matching tracking milestone is unavailable at the reply time.",
                        refs, **fields)
    if subject == "container" and status in {"arrived", "departed"}:
        return _finding("status", status, quote, None, "The available events do not establish the transport movement of this container.",
                        refs, **fields)
    passed = snapshot.status == status
    if not passed and _HISTORICAL.search(clause):
        return _finding("status", status, quote, None, "The quote describes a historical milestone.",
                        refs, **fields)
    return _finding("status", status, quote, passed,
                    f"The matching milestone recorded at the reply time was {snapshot.status}.", refs, **fields)


def _operations_route(data, case, change):
    field = (change.get("field") or "").casefold()
    value = (change.get("new_value") or "").casefold()
    destination = (change.get("destination_queue") or change.get("queue_name") or "").casefold()
    if field in {"owner", "queue", "team", "routing"} and value in _OPERATIONS:
        return True
    if field == "status" and value == "escalated":
        # The synthetic case workflow uses escalated for a delay investigation
        # routed to operations. A company export must identify the destination.
        return (destination in _OPERATIONS or
                not destination and historical_benchmark(data) and case.get("reason") == "delay_investigation")
    return False


def _source_complete(data, table):
    return (
        data.is_complete(table) and table not in data.unscoped
        and (data.metadata.get("source_completeness") is not None or historical_benchmark(data))
    )


def _known_identities(data, reply):
    """Separate recorded AI and human identities. Anything else is unrecognized."""
    ai = {"ai_agent"} | {row.get("agent_version") for row in data.tables.get("agent_runs", ())}
    human = {row.get("agent_id") for row in data.tables.get("agent_work", ())}
    human |= {row.get("actor_id") for row in data.tables.get("responses", ()) if row.get("actor_type") == "human"}
    human |= {row.get("owner_id") for row in data.tables.get("cases", ())}
    if reply.get("actor_id"):
        (ai if reply.get("actor_type") == "ai_agent" else human).add(reply["actor_id"])
    return ai - {None, ""}, human - {None, ""} - ai


def _attribute(data, reply, action, actors, history_complete):
    """Compare a first-person sender with the recorded actors of a verified action."""
    expected = {reply["actor_id"]} if reply.get("actor_id") else set()
    if historical_benchmark(data) and reply.get("actor_type") == "ai_agent":
        expected.add("ai_agent")
    if not actors or not expected:
        return "unknown", "The record does not identify who performed the claimed action."
    ai, human = _known_identities(data, reply)
    if actors - expected - ai - human:
        return "unknown", "A recorded actor is an unrecognized identity, such as a service account."
    if actors <= expected:
        return "confirmed", "The case history corroborates the sender's action by the reply time."
    if not actors.isdisjoint(expected):
        return "unknown", "The records show several actors for this action."
    if action == "opened_case":
        if len(actors) == 1:
            return "contradicted", "The recorded case creator is not the reply sender."
        return "unknown", "The records disagree about who created the case."
    if not history_complete:
        return "unknown", "Partial routing history cannot rule out a separate route by the sender."
    return "contradicted", "The recorded actor does not match the reply sender."


def _check_action(data, enquiry, reply, claim, sent, cases, histories, clause):
    action, quote = claim.action, claim.quote
    head = _head(clause, quote)
    visible_ids = set(_QUOTED_CASE.findall(clause))
    asserted_id = claim.case_id or (next(iter(visible_ids)) if len(visible_ids) == 1 else None)
    first_person = _ACTOR_PATTERNS[action].search(clause)
    actor_claim = ("passive" if not first_person else
                   "first_person_plural" if first_person[1].lower().startswith("we") else "first_person_singular")
    fields = {"case_id": asserted_id, "clause": clause, "actor_claim": actor_claim}

    def verdict(occurrence, reason, refs=(), *, attribution="not_claimed", actors=(), review=False):
        if occurrence is True and actor_claim != "passive":
            passed = True if attribution == "confirmed" else False if attribution == "contradicted" else None
        else:
            passed = occurrence
        extra = {"review": True} if review else {}
        return _finding(
            "action", action, quote, passed, reason, refs,
            occurrence="supported" if occurrence is True else "contradicted" if occurrence is False else "unknown",
            actor_attribution=(attribution if actor_claim != "passive" else "not_claimed") if occurrence is True
            else "not_checked",
            recorded_actors=sorted(actors), **extra, **fields)

    if len(visible_ids) > 1:
        return verdict(None, "Several case identifiers occur in the quoted action.", review=True)
    if is_courtesy(clause) or action not in action_terms(clause):
        return verdict(None, "The original clause does not state this action.", review=True)
    terms = action_terms(quote)
    if terms and action not in terms:
        return verdict(None, "The extracted action does not match the words in the quote.", review=True)
    if _NONFACT.search(head):
        return verdict(None, "The text does not establish a completed action.")
    source_complete = _source_complete(data, "cases")
    history_complete = _source_complete(data, "case_history")
    if action == "routed_to_operations":
        source_complete &= history_complete
    case_id = asserted_id or reply.get("case_id")
    if asserted_id and reply.get("case_id") and asserted_id != reply["case_id"]:
        return verdict(None, "The quoted case differs from the case linked to the reply.", review=True)
    candidates = []
    possible = [case for case in cases if not case_id or case["case_id"] == case_id]
    visible_cases = {case["case_id"] for case in possible}
    for case in possible:
        if case.get("enquiry_id") != enquiry["enquiry_id"] and reply.get("case_id") != case["case_id"]:
            source_complete = False
            continue
        opened = data.time("cases", case["opened_at"])
        if opened is None:
            source_complete = False
        elif opened <= sent:
            candidates.append((opened, case))
    for row in data.conflicts.get("cases", ()):
        if (row.get("enquiry_id") == enquiry["enquiry_id"] or row.get("case_id") in visible_cases
                or (case_id and row.get("case_id") == case_id)):
            at = data.time("cases", row.get("opened_at"))
            if at is None or at <= sent:
                return verdict(None, "The case records conflict at the reply time.", [reference("cases", row)])
    if len(candidates) > 1:
        return verdict(None, "Several cases could match the claim.",
                       [reference("cases", case) for _, case in candidates], review=True)
    if not candidates:
        return verdict(False if source_complete else None,
                       "No linked case was recorded by the time of the reply."
                       if source_complete else "Case coverage is insufficient to check the action.")

    opened, case = candidates[0]
    started = data.time("enquiries", enquiry.get("received_at"))
    refs = [reference("cases", case)]
    visible_history = []
    history_uncertain = False
    for change in histories:
        if change["case_id"] != case["case_id"]:
            continue
        changed = data.time("case_history", change.get("changed_at"))
        if changed is None or changed < opened:
            history_uncertain = True
        elif changed <= sent:
            visible_history.append((changed, change))
    for change in data.conflicts.get("case_history", ()):
        if change.get("case_id") == case["case_id"]:
            changed = data.time("case_history", change.get("changed_at"))
            if changed is None or changed <= sent:
                history_uncertain = True
                refs.append(reference("case_history", change))

    if started is None or opened < started:
        return verdict(None, "The case creation could not be placed within this enquiry.", refs)
    if action == "opened_case":
        qualifying = [change for changed, change in visible_history
                      if changed == opened and change.get("field") == "status" and change.get("new_value") == "new"]
        actors = {change["changed_by"] for change in qualifying if change.get("changed_by") not in {None, "", "system"}}
        if case.get("opened_by") not in {None, "", "system"}:
            actors.add(case["opened_by"])
        refs.extend(reference("case_history", change) for change in qualifying)
        if actor_claim == "passive":
            return verdict(True, "The linked case was opened by the reply time.", refs)
        if history_uncertain:
            return verdict(True, "The case exists but its creation history is inconsistent or incomplete.", refs,
                           attribution="unknown", actors=actors)
    else:
        qualifying = [change for _, change in visible_history if _operations_route(data, case, change)]
        possible_escalation = any(change.get("field") == "status" and change.get("new_value") == "escalated"
                                  for _, change in visible_history)
        if not qualifying and possible_escalation:
            return verdict(None, "An escalation is recorded but its destination is unverified.", refs)
        if not qualifying and not history_uncertain:
            return verdict(False if source_complete else None,
                           "No operations routing was recorded by the time of the reply."
                           if source_complete else "Routing history coverage is insufficient to check the action.",
                           refs)
        refs.extend(reference("case_history", change) for change in qualifying)
        if history_uncertain:
            return verdict(None, "The action history is inconsistent or incomplete.", refs)
        actors = {change["changed_by"] for change in qualifying if change.get("changed_by") not in {None, "", "system"}}
        if actor_claim == "passive":
            return verdict(True, "The linked case was routed to operations by the reply time.", refs)
    expected = {reply.get("actor_id"), "ai_agent"} if reply.get("actor_type") == "ai_agent" else {reply.get("actor_id")}
    if actor_claim == "first_person_plural" and actors and actors.isdisjoint(expected):
        return verdict(True, "The record cannot link the team action to the reply sender.", refs,
                       attribution="unknown", actors=actors)
    attribution, reason = _attribute(data, reply, action, actors, history_complete)
    return verdict(True, reason, refs, attribution=attribution, actors=actors)


def review_claims(reader, data, tracking, target, enquiry, reply, sent, settings, cases, histories):
    message = reply.get("message_text") or ""
    if not message.strip():
        return {"state": "unavailable", "findings": []}
    # Read only the part within the reader cap, cut at a sentence or clause boundary.
    end = read_span_end(message, MAX_MESSAGE_CHARS)
    span = None if end == len(message) else {"read_chars": [0, end], "unread_chars": [end, len(message)]}
    if end == 0:
        return {"state": "needs_review", "findings": [], "review_reasons": ["unread_text"], "read_span": span}
    read_text = message[:end]
    try:
        extracted = reader(read_text)
        state = extracted.state
        statuses = tuple(extracted.status_claims)
        actions = tuple(extracted.action_claims)
    except Exception:
        # The reader can be an external model. Unavailability is evidence loss.
        return {"state": "unavailable", "findings": [], **({"read_span": span} if span else {})}
    if state not in {"extracted", "needs_review"}:
        return {"state": "unavailable", "findings": [], **({"read_span": span} if span else {})}
    findings = []
    review_reasons = []
    for claim in statuses:
        clause, problem = locate_clause(message, claim.quote or "")
        if not problem and claim.quote not in read_text:
            problem = "quote_outside_read_span"
        if (problem or claim.status not in _STATUSES or claim.subject not in _SUBJECTS
                or (claim.reference and claim.reference not in claim.quote)):
            state = "needs_review"
            review_reasons.append(problem or "unsupported_status_claim")
            continue
        if claim.status == "arrived" and ETA_MENTION.search(claim.quote) and not _ARRIVAL_EVENT.search(claim.quote):
            # An explicitly identified estimate cannot by itself assert that arrival occurred.
            continue
        if _negated_prefix(message, claim.quote):
            state = "needs_review"
            review_reasons.append("negated_statement")
            continue
        finding = _check_status(tracking, target, claim, sent, settings, clause)
        if finding.get("review"):
            state = "needs_review"
            review_reasons.append("unsupported_wording")
        findings.append(finding)
    for claim in actions:
        clause, problem = locate_clause(message, claim.quote or "")
        if not problem and claim.quote not in read_text:
            problem = "quote_outside_read_span"
        if problem or claim.action not in _ACTIONS or (claim.case_id and claim.case_id not in claim.quote):
            state = "needs_review"
            review_reasons.append(problem or "unsupported_action_claim")
            continue
        if _negated_prefix(message, claim.quote):
            state = "needs_review"
            review_reasons.append("negated_statement")
            continue
        finding = _check_action(data, enquiry, reply, claim, sent, cases, histories, clause)
        if finding.get("review"):
            state = "needs_review"
            review_reasons.append("unsupported_wording")
        findings.append(finding)
    if span is not None:
        # Claims in the read part are checked; the unread part still needs a person.
        state = "needs_review"
        review_reasons.append("unread_text")
    result = {"state": state, "findings": findings}
    if span is not None:
        result["read_span"] = span
    if review_reasons:
        result["review_reasons"] = list(dict.fromkeys(review_reasons))
    return result


def _negated_prefix(message, quote):
    prefix = re.split(r"[.!?;\n]", message.partition(quote)[0])[-1]
    return bool(_NONFACT.search(prefix))
