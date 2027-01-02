"""Compare extracted reply claims against contemporaneous operational records.

Every model quote is located in the original sent reply and read in its full clause. The
clause, not the model's crop, decides what was asserted: subject, action, negation, promise
versus completion, event type, milestone and location. A courtesy or neutral sentence
cannot earn status or action credit. Action findings separate whether the action occurred
from who performed it.
"""

import re

from .case_words import NO_WORDS, CaseWords, key
from .claim_reader import MAX_MESSAGE_CHARS, StatusClaim, read_span_end
from fields import setup_for

from .eta_claims import stated_day
from .exports import reference
from .stated_times import NO_HOUR


_ACTIONS = {"opened_case", "routed_to_operations"}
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


def _status_supported(clause, status, setup):
    pattern = setup.status_support.get(status)
    return bool(pattern and re.search(pattern, clause, re.IGNORECASE))


def _head(clause, quote):
    """The clause up to the end of the quote: the words that govern what the quote asserts."""
    index = clause.find(quote.strip())
    return clause[:index + len(quote.strip())] if index >= 0 else clause


def historical_benchmark(data):
    # A rule version describes the rubric, not where the evidence came from.
    return data.reviewed_synthetic_fixture is not None


def status_terms(message, setup):
    return {label for label, term in setup.status_terms.items()
            if re.search(rf"(?<!\bto be )\b{term}\b", message or "", re.IGNORECASE)}  # "is still to be done" does not say that it was done


def status_disagreements(claims, missed, message, setup):
    """Statuses that the AI and the fixed wording rules read differently in one reply."""
    found = [{"fact": "status", "rules": "not_stated", "rules_value": finding["reason"], "ai": finding["value"],
              "ai_quote": finding["quote"]}
             for finding in claims["findings"] if finding["kind"] == "status" and finding.get("differs")]
    if claims["state"] == "extracted":  # an AI that is unsure already sends the reply to review
        found += [{"fact": "status", "rules": status, "ai": "not_stated", "ai_quote": None,
                   "rules_value": re.search(rf"\b{setup.status_terms[status]}\b", message, re.IGNORECASE)[0]}
                  for status in sorted(missed)]
    return found


def action_terms(message):
    return {label for label, term in _ACTION_TERMS.items() if re.search(term, message or "", re.IGNORECASE)}


def mentions_status(message, setup):
    return bool(status_terms(message, setup))


def mentions_action(message):
    return bool(action_terms(message))


def _different_item(setup):
    return f"The quote identifies {'different equipment or ' if setup.unit else ''}a different {setup.item}."


def _finding(kind, value, quote, passed, reason, refs=(), **fields):
    verdict = "supported" if passed is True else "contradicted" if passed is False else "unknown"
    return {"kind": kind, "value": value, "quote": quote, "verdict": verdict,
            "refs": list(dict.fromkeys(refs)), "reason": reason, **fields}


def _check_status(tracking, target, claim, sent, settings, clause, setup, *, confirmed=False, past=False, time=None):
    """Compare one stated status with the records.

    ``confirmed``: a second question to the AI confirmed the meaning of the sentence, so our word lists need not know
    it. ``past``: the reply states a later status or a date as well, so this one only has to be recorded. ``time`` is
    that date.
    """
    status, subject, quote = claim.status, claim.subject, claim.quote
    fields = {"subject": subject, "reference": claim.reference, "clause": clause}
    head = _head(clause, quote)
    if is_courtesy(clause) or not (confirmed or _status_supported(clause, status, setup)):
        return _finding("status", status, quote, None, "The original clause does not state this milestone.",
                        review=True, differs=True, **fields)
    if not confirmed and setup.other_event.search(clause):
        return _finding("status", status, quote, None,
                        f"The clause describes an appointment or pickup, not a {setup.item} milestone.",
                        review=True, differs=True, **fields)
    if target is None or (not confirmed and _NONFACT.search(head)):
        return _finding("status", status, quote, None, "The stated milestone could not be scoped.", **fields)
    if status_terms(quote, setup).difference({status}):
        return _finding("status", status, quote, None, "The extracted status does not match the words in the quote.",
                        review=True, differs=True, **fields)
    named_subjects = {name for name, term in setup.subject_terms.items() if re.search(rf"\b{term}\b", head, re.IGNORECASE)}
    if not confirmed and len(named_subjects) == 1 and subject not in named_subjects:
        return _finding("status", status, quote, None, "The extracted subject does not match the words in the clause.",
                        review=True, differs=True, **fields)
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
            return _finding("status", status, quote, False, _different_item(setup),
                            [shipment_ref, reference("shipments", match.shipment)], reason_code="wrong_reference", **fields)
        # A booking-only request does not establish which container the customer meant.
        if match.container and not target.container:
            return _finding("status", status, quote, None, f"The request did not identify the quoted {setup.unit}.",
                            [shipment_ref], **fields)
    port = None if confirmed else setup.place_phrase.search(clause)  # a confirmed sentence was read with the roles of its places
    if port:
        port_code = target.shipment.get("origin" if status in setup.origin_statuses else "destination") or ""
        port_name = settings.get("port_names", {}).get(port_code, "")
        permitted = {port_code.casefold()}
        if port_name:
            permitted.add(port_name.split()[0].casefold())
        if port[1].casefold() not in permitted:
            return _finding("status", status, quote, None, "The quoted location could not be matched to the tracking milestone.",
                            [shipment_ref], **fields)
    if subject == setup.unit and not target.container:
        return _finding("status", status, quote, None, f"The request did not identify a single {setup.unit}.",
                        [shipment_ref], **fields)

    if past:
        known, times, refs = tracking.happened(target, sent, status)
        refs = [shipment_ref, *refs]
        if not known or (time is not None and time.instant is None and time.problem != NO_HOUR):
            reason = time.problem if known else f"The records do not clearly show whether and when this {setup.item} was {status}."
            return _finding("status", status, quote, None, reason, refs, **fields)
        if not times:
            now, order = tracking.snapshot(target, sent, status_subject="unspecified"), setup.statuses.index
            if now.status is not None and order(now.status) > order(status):  # it must have happened, but its record is missing
                return _finding("status", status, quote, None, f"The records show {now.status}, but no record of when this {setup.item} was {status}.",
                                [*refs, *now.status_refs], **fields)
            return _finding("status", status, quote, False, f"No {status} event was recorded at the reply time.", refs, **fields)
        if time is None:
            return _finding("status", status, quote, True, f"The records show that this {setup.item} was {status} before the reply.", refs, **fields)
        if time.instant is None:
            place = target.shipment.get("origin" if status in setup.origin_statuses else "destination")
            day = stated_day(time.day, place, settings)
            near = {day.within(at, settings["routine_eta_minor_seconds"]) for at in times}
        else:
            near = {abs((time.instant - at.replace(second=0, microsecond=0) if time.precision == 60 else time.instant - at).total_seconds())
                    <= settings["routine_eta_minor_seconds"] for at in times}
        return _finding("status", status, quote, near.pop() if len(near) == 1 else None,
                        f"The {status} event was recorded for {', '.join(at.isoformat() for at in times)}.", refs, **fields)
    snapshot = tracking.snapshot(target, sent, status_subject=subject)
    refs = [shipment_ref, *snapshot.status_refs]
    if snapshot.status is None:
        if snapshot.units_differ:
            return _finding("status", status, quote, None, f"The {setup.unit}s of this {setup.item} were in different states at the reply time.",
                            refs, reason_code="units_differ", **fields)
        return _finding("status", status, quote, None, "The matching tracking milestone is unavailable at the reply time.",
                        refs, **fields)
    if subject == setup.unit and status in setup.unit_excluded_statuses:
        return _finding("status", status, quote, None, f"The available events do not establish the transport movement of this {setup.unit}.",
                        refs, **fields)
    passed = snapshot.status == status
    if not passed and _HISTORICAL.search(clause):
        return _finding("status", status, quote, None, "The quote describes a historical milestone.",
                        refs, **fields)
    return _finding("status", status, quote, passed,
                    f"The matching milestone recorded at the reply time was {snapshot.status}.", refs, **fields)


def _operations_route(data, case, change, words=NO_WORDS):
    field = (change.get("field") or "").casefold()
    value = (change.get("new_value") or "").casefold()
    destination = (change.get("destination_queue") or change.get("queue_name") or "").casefold()
    teams = _OPERATIONS | words.passed_on
    if field in {"owner", "queue", "team", "routing"} and key(value) in teams:
        return True
    if field == "status" and key(value) in words.passed_on:
        return not destination or key(destination) in teams  # a recorded destination says more than the status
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
    if reply.get("actor_id") and reply.get("actor_type") == "ai_agent":
        ai.add(reply["actor_id"])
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


def _check_action(data, enquiry, reply, claim, sent, cases, histories, clause, words=NO_WORDS):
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
        qualifying = [change for _, change in visible_history if _operations_route(data, case, change, words)]
        possible_escalation = any(change.get("field") == "status" and key(change.get("new_value")) == "escalated"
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


def _sentence_findings(tracking, target, reading, sent, settings, setup):
    """Check every status that the sentences of a reply state. A sentence without two equal answers stays open."""
    order = {status: index for index, status in enumerate(setup.statuses)}
    times = {(one.sentence, one.status): one.time for one in reading.of("time") if one.agreed and one.status}
    stated, findings = reading.of("status"), []
    latest = max((order[one.value] for one in stated if one.agreed), default=None)
    for one in dict.fromkeys(stated):
        if not one.agreed:
            findings.append(_finding(
                "status", one.value or "unclear", one.sentence, None, "The AI is not sure what this sentence says about the status."
                if one.value is None else "The two answers of the AI about this sentence differ.", review=True))
            continue
        kind = next(event.kind for event in setup.events if event.status == one.value)
        named = {name for name, term in setup.subject_terms.items() if re.search(rf"\b{term}\b", one.sentence, re.IGNORECASE)
                 and setup.subject_kinds.get(name) == kind}  # "waits for the ship" says nothing about the ship
        if setup.unit and named == {setup.unit} and not target.container:
            named = set()  # "your container" of a request about the whole booking: the status has to hold for every unit
        time = times.get((one.sentence, one.value))
        # The arrival time itself is checked with the arrival estimates, against the newest recorded arrival.
        findings.append(_check_status(
            tracking, target, StatusClaim(one.value, named.pop() if len(named) == 1 else "unspecified", one.sentence), sent, settings,
            one.sentence, setup, confirmed=True, past=time is not None or order[one.value] < latest,
            time=None if one.value == setup.arrival_status else time))
    return findings


def review_claims(reader, data, tracking, target, enquiry, reply, sent, settings, cases, histories, sentences=None):
    """``sentences`` is the reading of ``sentence_reader``. It replaces the statuses that the whole-reply reading found."""
    setup = setup_for(data)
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
    if sentences is not None:
        statuses = ()
        findings = _sentence_findings(tracking, target, sentences, sent, settings, setup)
        if not sentences.available:
            state = "unavailable"
        elif any(finding.get("review") for finding in findings):
            state = "needs_review"
            review_reasons.append("unclear_sentence")
    for claim in statuses:
        clause, problem = locate_clause(message, claim.quote or "")
        if not problem and claim.quote not in read_text:
            problem = "quote_outside_read_span"
        if (problem or claim.status not in setup.statuses or claim.subject not in setup.subjects
                or (claim.reference and claim.reference not in claim.quote)):
            state = "needs_review"
            review_reasons.append(problem or "unsupported_status_claim")
            continue
        if (claim.status == setup.arrival_status and setup.eta_mention.search(claim.quote)
                and not _status_supported(claim.quote, claim.status, setup)):
            # An explicitly identified estimate cannot by itself assert that arrival occurred.
            continue
        if _negated_prefix(message, claim.quote):
            state = "needs_review"
            review_reasons.append("negated_statement")
            continue
        finding = _check_status(tracking, target, claim, sent, settings, clause, setup)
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
        finding = _check_action(data, enquiry, reply, claim, sent, cases, histories, clause, CaseWords.of(settings))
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
