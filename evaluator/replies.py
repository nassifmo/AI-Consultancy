"""Check what was sent against source records visible at that time."""

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from functools import partial
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fields import setup_for

from .claim_checks import (action_terms, historical_benchmark, mentions_action, mentions_status, review_claims,
                           status_disagreements, status_terms)
from .claim_reader import MAX_MESSAGE_CHARS, EtaReading, read_span_end
from .eta_claims import (DAY_SECONDS, arrival_from_sentences, conflicting_eta_passage, eta_disagreement, quoted_eta,
                         requested_eta_response, sent_eta, stated_day)
from .exports import reference
from .grading import ETA_NOT_SETTLED, NONE
from .sentence_reader import read_sentences, states_nothing
from .sources import parse_container_refs
from .stated_times import WholeDay, stated_times


TIMING_CONSTRAINT = re.compile(r"\b(pickup|deadline|cutoff|appointment|before|after|by \d)\b", re.IGNORECASE)
REFERENCE_QUALIFIER = re.compile(
    r"\b(?:not|ignore|disregard|previously|earlier|mistakenly|incorrectly)\b", re.IGNORECASE,
)


@dataclass
class ReplyReview:
    reply: dict
    verdict: str = "unknown"
    matches_record: bool | None = None
    evidence: dict = field(default_factory=dict)
    eta_in_scope: bool | None = None
    status_in_scope: bool | None = None
    action_in_scope: bool | None = None
    requested_eta: dict | None = None
    eta_interpretation: dict | None = None
    reply_claims: dict | None = None
    disagreements: list[dict] = field(default_factory=list)  # facts the fixed rules and the AI read differently
    refs: list[str] = field(default_factory=list)
    reason: str | None = None
    units_differ: bool = False  # the status is open because the units of the item were in different states
    states_nothing: bool = False  # the reply only asks the customer for something, so nothing in it can be wrong

    @property
    def states_a_fact(self):
        """It says something about the item that can be right or wrong, in whatever wording. What was only asked for does not count."""
        times = (self.evidence.get(name, {}).get("eta_claim_basis", "no_eta_in_sent_message") for name in ("eta_accuracy", "coordination_eta"))
        return bool((self.reply_claims or {}).get("findings")) or any(basis != "no_eta_in_sent_message" for basis in times)


def coordination_request(enquiry: dict, setup) -> bool:
    return enquiry.get("request_profile") == "arrival_coordination" or bool(
        setup.coordination_request.search(enquiry.get("customer_message") or "")
    )


def explicit_eta_request(enquiry: dict, setup) -> bool:
    return coordination_request(enquiry, setup) or bool(
        setup.explicit_eta_request.search((enquiry.get("customer_message") or "").strip()))


def request_intent(enquiry, setup, port_names=()):
    """Describe the request using only its observed phrasing and configured port names."""
    message = enquiry.get("customer_message") or ""
    if not message.strip():
        return None
    operational_text = setup.not_a_milestone.sub("", message)
    return {
        "eta": explicit_eta_request(enquiry, setup) or bool(setup.eta_request.search(operational_text)),
        "milestones": frozenset(name for name, pattern in setup.milestones.items() if pattern.search(operational_text)),
        "coordination": coordination_request(enquiry, setup),
        "status": bool(setup.status_request.search(operational_text)),
        "repeat": bool(setup.repeat.search(message)),
        "new_estimate": bool(setup.new_estimate.search(message)),
        "ports": {port for port in port_names if re.search(rf"\b{re.escape(port)}\b", message, re.IGNORECASE)},
    }


def new_request(root, later):
    """Whether the later message itself names a new subject: a newly published estimate, or another place."""
    return bool(later["new_estimate"] or (root["ports"] and later["ports"] and root["ports"].isdisjoint(later["ports"])))


def same_request_need(root, later):
    """Recognize the same need without letting generic repeat wording override a new request."""
    if root is None or later is None:
        return None
    if new_request(root, later):
        return False
    asked = (root["eta"], root["coordination"], root["milestones"], root["status"])
    later_specific = any(later[key] for key in ("eta", "coordination", "milestones", "status"))
    if later["repeat"] and not later_specific:
        return True
    if not any(asked) or not later_specific:
        return None
    return bool((not root["eta"] or later["eta"])
            and (not root["coordination"] or later["coordination"])
            and (not root["milestones"] or root["milestones"] <= later["milestones"])
            and (not root["status"] or later["status"] or later["milestones"] or later["eta"]))


def interpret_exchange(reader, question, message):
    """Classify the exchange, reading only the part of the reply within the reader cap.

    Returns the reading and the read span (None when the whole reply was read).
    """
    interpret = getattr(reader, "interpret_eta", None)
    if not callable(interpret) or not question.strip() or not message.strip():
        return None, None
    end = read_span_end(message, max(MAX_MESSAGE_CHARS - len(question), 0))
    span = None if end == len(message) else {"read_chars": [0, end], "unread_chars": [end, len(message)]}
    if end == 0:
        return EtaReading(state="needs_review"), span
    reading = interpret(question, message[:end])
    if span is not None and reading.state == "classified" and (
        reading.response in {"omitted", "declared_unavailable"}
        or (reading.reply_quote is not None and reading.reply_quote not in message[:end])
    ):
        # An omission or unavailability can only be judged on the whole reply, and a quote must
        # lie inside the read part.
        reading = EtaReading(state="needs_review")
    return reading, span


def _place_roles(shipment, settings, setup):
    """Every configured place name with its role for this item, so that the AI need not know geography."""
    roles = {}
    for code, name in settings.get("port_names", {}).items():
        role = (setup.place_roles[1] if code == shipment.get("destination") else setup.place_roles[0] if code == shipment.get("origin")
                else "another place")
        for each in (name, *settings.get("port_other_names", {}).get(code, ())):
            roles[each] = role
    return roles


def _apply_eta_interpretation(reading, known, explicit):
    ai_eta_request = (reading is not None and reading.state == "classified" and reading.intent == "arrival_time")
    if not explicit and not ai_eta_request:
        return None
    state, basis = known, "rules" if explicit else "ai"
    if known == "unknown" and ai_eta_request and reading.response != "unknown":
        state, basis = reading.response, "ai"
    return {"state": state, "basis": basis}


def _successful_steps(run: dict, tool: str) -> list[dict]:
    steps = run.get("steps")
    if not isinstance(steps, list):
        return []
    return [s for s in steps if isinstance(s, dict) and s.get("tool_name") == tool and s.get("success") is True]


def _sent_run(data, reply: dict, sent: datetime, runs: list[dict]) -> dict | None:
    if reply.get("actor_type") != "ai_agent" or not reply.get("actor_id"):
        return None
    matched = []
    for run in runs:
        if run.get("agent_version") != reply["actor_id"] or run.get("response_text") != reply.get("message_text"):
            continue
        if not _successful_steps(run, "send_message"):
            continue
        started = data.time("agent_runs", run.get("started_at"))
        ended = data.time("agent_runs", run.get("ended_at"))
        if started is None or ended is None or not started <= min(sent, ended):
            continue
        explicit_link = bool(reply.get("run_id") or run.get("response_id"))
        if reply.get("run_id") and reply["run_id"] != run.get("run_id"):
            continue
        if run.get("response_id") and run["response_id"] != reply.get("response_id"):
            continue
        if explicit_link or ended == sent:
            matched.append(run)
    return matched[0] if len(matched) == 1 else None


def _identity(tracking, target, reply: dict, run: dict | None, text_targets) -> bool | None:
    if target is None:
        return None
    sent_booking = tracking.resolve(reply.get("shipment_reference"))
    sent_container = tracking.resolve(reply.get("container_reference"))
    tool_targets = []
    if run is not None:
        tool_targets = [
            tracking.resolve(step.get("tool_input")) for step in _successful_steps(run, "get_tracking_status")
        ]
    sent_targets = [match for match in (sent_booking, sent_container) if match is not None]
    # A conclusively wrong outbound reference matters even if a separate lookup was correct.
    if any(match.shipment["booking_ref"] != target.shipment["booking_ref"] for match in sent_targets):
        return False
    if target.container and any(match.container and match.container != target.container for match in sent_targets):
        return False
    if (reply.get("shipment_reference") and sent_booking is None) or (reply.get("container_reference") and sent_container is None):
        return None
    text_matches = [
        None if match is None else (
            match.shipment["booking_ref"] == target.shipment["booking_ref"]
            and (not target.container or not match.container or match.container == target.container)
        )
        for match in text_targets
    ]
    if False in text_matches:
        return (False if all(matches is False for matches in text_matches)
                and not REFERENCE_QUALIFIER.search(reply.get("message_text") or "") else None)
    if None in text_matches:
        return None
    sent_targets.extend(text_targets)
    tool_identities = {
        (match.shipment["booking_ref"], match.container) for match in tool_targets if match is not None
    }
    if len(tool_identities) > 1:
        return None
    if tool_identities:
        booking, container = next(iter(tool_identities))
        if booking != target.shipment["booking_ref"] or (target.container and container and container != target.container):
            return False
    if any(match is None for match in tool_targets):
        return None
    if target.container and reply.get("container_reference"):
        return sent_container is not None and sent_container.container == target.container
    if target.container and any(match.container == target.container for match in sent_targets + [m for m in tool_targets if m]):
        return True
    refs = parse_container_refs(target.shipment.get("container_refs"))
    if target.container and (len(refs.valid) > 1 or not refs.complete):
        # The customer named one unit and the reply names only its booking. That is no wrong unit. What the
        # reply says is still checked against the records of the unit the customer asked about.
        return True if sent_targets else None
    return True if sent_targets or tool_identities else None


def _matched_by_booking(target, reply, text_targets, tracking) -> bool:
    """Whether the reply names only the booking, although the customer asked about one of several units."""
    refs = parse_container_refs(target.shipment.get("container_refs"))
    if not target.container or (len(refs.valid) < 2 and refs.complete):
        return False
    named = [tracking.resolve(reply.get("container_reference")), tracking.resolve(reply.get("shipment_reference")), *text_targets]
    return not any(match is not None and match.container for match in named)


def _cutoff(data, enquiry: dict, at: datetime, port: str, settings: dict, setup) -> datetime | None:
    explicit = enquiry.get("decision_cutoff_at")
    if explicit:
        return data.time("enquiries", explicit)
    question = enquiry.get("customer_message") or ""
    clock = setup.local_cutoff.search(question)
    zone_name = settings["port_timezones"].get(port)
    if clock is None or not zone_name:
        return None
    try:
        zone = ZoneInfo(zone_name)
        local = at.astimezone(zone)
        # The requested local date has to be explicit. Never infer it from the answer.
        dates = (f"{local.day} {local:%B}", f"{local.day:02d} {local:%B}")
        if not any(re.search(r"\b" + re.escape(date) + r"\b", question, re.IGNORECASE) for date in dates):
            return None
        time = local.replace(hour=int(clock[1]), minute=int(clock[2]), second=0, microsecond=0)
        if time.replace(fold=0).utcoffset() != time.replace(fold=1).utcoffset():
            return None
        return time
    except (ValueError, ZoneInfoNotFoundError):
        return None


def _status_check(target, enquiry: dict, reply: dict, snapshot, settings: dict, setup) -> bool | None:
    status = reply.get("claimed_status")
    if not status:
        destination = settings.get("port_names", {}).get(target.shipment.get("destination"))
        if destination and re.search(
            rf"\bno recorded {re.escape(destination)} arrival yet\b", reply.get("message_text") or "", re.IGNORECASE,
        ):
            if snapshot.eta_kind in {"EST", "PLN"}:
                return True
            if snapshot.eta_kind == "ACT":
                return False
    if not snapshot.status:
        return None
    if not status:
        return None
    # A question about one unit needs that unit. An item-wide arrival alone cannot
    # establish what happened to one of its units.
    if setup.unit_request.search(enquiry.get("customer_message") or "") and not target.container:
        return None
    return status.casefold() == snapshot.status


def _matches_display(observed, reference_time, precision):
    """Whether the reply gives this time as exactly as it is written. None: a date that fits in one time zone only."""
    if isinstance(observed, WholeDay):
        return observed.fits(reference_time)
    if precision == 60:
        reference_time = reference_time.replace(second=0, microsecond=0)
    return observed == reference_time


def _unaccounted(findings, message, kind, terms):
    """What the fixed rules see in the reply and the AI did not report."""
    selected = [finding for finding in findings if finding["kind"] == kind]
    unquoted = message
    for finding in selected:
        unquoted = unquoted.replace(finding["quote"], " ")
    return terms(unquoted) or terms(message).difference(finding["value"] for finding in selected)


def _claim_check(findings, message, kind, terms):
    verdicts = {finding["verdict"] for finding in findings if finding["kind"] == kind}
    unaccounted = _unaccounted(findings, message, kind, terms)
    return False if "contradicted" in verdicts else True if verdicts == {"supported"} and not unaccounted else None


def _only_asks(reply, message, sent, settings, tracking, claim_reader, setup) -> bool:
    """A reply such as "Please send us your booking number". A fact that stands in such a reply as well keeps it open."""
    return (reply.get("purpose") == "clarification" and callable(getattr(claim_reader, "short_answer", None))
            and 0 < len(message.strip()) <= MAX_MESSAGE_CHARS and not any(char.isdigit() for char in message)
            and not tracking.references_in_text(message) and not stated_times(message, sent, None, settings.get("day_first"))
            and not (mentions_status(message, setup) or mentions_action(message) or setup.eta_mention.search(message))
            and states_nothing(claim_reader, message, setup))


def review_reply(data, tracking, enquiry: dict, reply: dict, runs: list[dict], settings: dict, *,
                 claim_reader=None, cases=(), histories=(), person=None) -> ReplyReview:
    setup = setup_for(data)
    result = ReplyReview(reply)

    def ask_person(check, *refs, about=reply.get("response_id")):
        """What a person found out about a check that the records leave open, with its reference in ``refs``."""
        found = person.take(check, about) if person is not None else None
        for listed in refs if found is not None else ():
            listed.append(found.ref)
        return None if found is None else found.value

    sent = data.time("responses", reply.get("sent_at"))
    if sent is None:
        result.reason = "The time of the sent reply is unverified."
        return result
    target = tracking.for_request(enquiry, sent)
    run = _sent_run(data, reply, sent, runs)
    result.refs = [reference("enquiries", enquiry), reference("responses", reply)]
    if run is not None:
        result.refs.append(reference("agent_runs", run))
    if target is not None:
        result.refs.append(reference("shipments", target.shipment))
        if tracking.given_item(enquiry, sent):
            for check in ("meant_item", "asked_item"):
                ask_person(check, result.refs, about=enquiry["enquiry_id"])
    text_targets = [tracking.resolve(identifier) for identifier in tracking.references_in_text(reply.get("message_text"))]
    result.refs.extend(ref for ref in dict.fromkeys(
        reference("shipments", match.shipment) for match in text_targets if match is not None
    ) if ref not in result.refs)
    identity = _identity(tracking, target, reply, run, text_targets)
    read_as = tracking.read_as(enquiry, sent) if target is not None and not tracking.given_item(enquiry, sent) else None
    if identity is False and read_as:
        identity = None  # a number that we read as mistyped never proves a reply about the wrong item
    if identity is None and target is not None:
        other_item = ask_person("other_item", result.refs)
        identity = None if other_item is None else not other_item
    result.evidence["shipment_identity"] = {"passed": identity, "refs": result.refs.copy()}
    if identity is True and _matched_by_booking(target, reply, text_targets, tracking):
        result.evidence["shipment_identity"]["match_level"] = "booking"
    if identity is True and read_as:
        result.evidence["shipment_identity"]["read_as"] = read_as
    message = reply.get("message_text") or ""
    if identity is not True:
        if claim_reader is not None:
            result.reply_claims = review_claims(
                claim_reader, data, tracking, target, enquiry, reply, sent, settings, cases, histories,
            )
        findings = (result.reply_claims or {}).get("findings", ())
        if identity is None and not findings and _only_asks(reply, message, sent, settings, tracking, claim_reader, setup):
            result.states_nothing, result.evidence = True, {}
            result.reason = "The reply only asks the customer for information. It states nothing that could be wrong."
            return result
        result.action_in_scope = mentions_action(message) or any(f["kind"] == "action" for f in findings)
        action_pass = None
        if result.action_in_scope:
            result.refs.extend(ref for f in findings for ref in f["refs"] if ref not in result.refs)
            action_pass = _claim_check(findings, message, "action", action_terms)
            if action_pass is None:
                action_pass = ask_person("action", result.refs)
            if action_pass == NONE:
                action_pass, result.action_in_scope = None, False
        if result.action_in_scope:
            result.evidence["sent_action_claim"] = {"passed": action_pass, "refs": result.refs.copy()}
        if identity is False:
            result.reason = f"The reply used the wrong {setup.wrong_item}."
        elif action_pass is False:
            result.reason = "The sent reply contradicted an independently verified case action."
        else:
            result.reason = f"The requested and reported {setup.item} could not be reliably linked."
        if identity is False or action_pass is False:
            result.verdict, result.matches_record = "failed", False
        return result

    snapshot = tracking.snapshot(target, sent)
    question = enquiry.get("customer_message") or ""
    planned = coordination_request(enquiry, setup)
    eta_claim = reply.get("claimed_eta")
    if not eta_claim and run is not None:
        eta_claim = run.get("claimed_eta")
    port = target.shipment.get("destination")
    port_name = settings.get("port_names", {}).get(port)
    port_timezone = settings["port_timezones"].get(port)
    observed, precision, eta_basis = sent_eta(message, sent, port_name, port_timezone, setup)
    legacy = claim_reader is None and historical_benchmark(data)
    named = any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", message, re.IGNORECASE)
                for name in (port_name, *settings.get("port_other_names", {}).get(port, ())) if name)
    times = stated_times(message, sent, port_timezone if named else None, settings.get("day_first"))
    # An exact statement about one unit is compared with the records of that unit, its time included.
    unit_result = (setup.unit_check(data, tracking, target, question, message, sent, port, port_name)
                   if setup.unit_check and not legacy else None)
    by_sentence, open_time = None, None
    if callable(getattr(claim_reader, "short_answer", None)) and len(message) <= MAX_MESSAGE_CHARS:
        by_sentence = read_sentences(claim_reader, message, times, setup, sent=sent, references=tracking.references_in_text(message),
                                     places=_place_roles(target.shipment, settings, setup))
        observed, precision, eta_basis, open_time = arrival_from_sentences(
            by_sentence, (observed, precision, eta_basis), port_name, setup, partial(stated_day, place=port, settings=settings))
    elif eta_basis == "no_eta_in_sent_message" and not legacy and times and unit_result is None:
        eta_basis = "sent_eta_needs_review"  # a time that nobody read keeps the reply open
        open_time = times[0].problem or "The reply gives a time that is not checked: no rule knows what it stands for."
    structured = (data.time("responses", reply["claimed_eta"]) if reply.get("claimed_eta") else
                  data.time("agent_runs", eta_claim) if run is not None else None)
    known_response = requested_eta_response(message, eta_basis, setup)
    reading, eta_span = interpret_exchange(claim_reader, question, message)
    if reading is not None:
        result.eta_interpretation = asdict(reading)
        if eta_span is not None:
            result.eta_interpretation["read_span"] = eta_span
    result.requested_eta = _apply_eta_interpretation(reading, known_response, explicit_eta_request(enquiry, setup))
    if disputed := eta_disagreement(known_response, observed, reading, message, sent, port_name, port_timezone, times):
        result.disagreements.append(disputed)
        result.requested_eta["state"] = "unknown"  # the AI saw an arrival request, so this record exists
        observed, precision, eta_basis = None, None, "readers_disagree"
    eta_text = result.requested_eta is not None
    eta_response = (result.requested_eta or {}).get("state")
    non_answer = eta_response in {"omitted", "declared_unavailable"}
    if eta_text and eta_response == "provided" and known_response == "unknown" and by_sentence is not None:
        # The reply gives an arrival time, but its sentences do not settle which one. One quote alone does not either.
        eta_basis = "sent_eta_needs_review"
    elif eta_text and eta_response == "provided" and known_response == "unknown":
        observed, precision, eta_basis = quoted_eta(reading.reply_quote, message, sent, port_name, port_timezone, setup)
        if conflicting_eta_passage(message, port_name, setup):
            eta_response = result.requested_eta["state"] = "unknown"
    if eta_text:
        result.evidence["eta_request_answered"] = {
            "passed": None if eta_response == "unknown" else not non_answer,
            "context_impact": "material", "refs": result.refs.copy(),
        }
    if eta_basis == "no_eta_in_sent_message" and legacy and structured is not None and not non_answer:
        observed, eta_basis = structured, "legacy_structured_claim"
    person_refs, no_time_given = [], False
    if observed is None:
        given = ask_person("stated_arrival", person_refs)
        no_time_given = given == NONE
        if given is not None and not no_time_given:
            observed, precision, eta_basis = given, 60, "a_person"
            if not isinstance(given, datetime):
                observed, precision = stated_day(given, port, settings), DAY_SECONDS
    if observed is not None and snapshot.eta is None:
        snapshot = replace(snapshot, eta=ask_person("recorded_arrival", person_refs))
    status_text = bool(setup.status_request.search(question))
    result.status_in_scope = status_text or (bool(reply.get("claimed_status")) if legacy else mentions_status(message, setup))
    result.eta_in_scope = (eta_basis != "no_eta_in_sent_message" or eta_text
                           or (legacy and not question and snapshot.eta_kind in {"EST", "PLN"}))

    checks = []
    record_checks = []
    failed_after, too_far, wrong_by_unsettled = settings.get("eta_failed_after_hours"), False, False

    def says_nothing(refs, *, expected):
        """A person read the reply: it makes no such statement, so none can be wrong. Where the customer may have
        asked for one, it stays open whether the reply was enough."""
        result.refs.extend(ref for ref in refs if ref not in result.refs)
        if expected:
            checks.append(None)
            record_checks.append(None)

    if no_time_given and result.eta_in_scope:
        result.eta_in_scope = False
        says_nothing(person_refs, expected=eta_text or not question)
    status_pass, status_refs = None, []
    if legacy and result.status_in_scope:
        status_pass = _status_check(target, enquiry, reply, snapshot, settings, setup)
        result.units_differ = status_pass is None and snapshot.units_differ
        if status_pass is None:
            status_pass = ask_person("status", status_refs)
        if status_pass == NONE:
            result.status_in_scope = False
            says_nothing(status_refs, expected=status_text or not question)
    if legacy and result.status_in_scope:
        result.evidence["milestone_status"] = {
            "passed": status_pass, "refs": result.refs + snapshot.status_refs + snapshot.eta_refs + status_refs,
        }
        checks.append(status_pass)
        record_checks.append(status_pass)
    if not legacy:
        if claim_reader is not None:
            result.reply_claims = review_claims(
                claim_reader, data, tracking, target, enquiry, reply, sent, settings, cases, histories, by_sentence,
            )
            if result.reply_claims["state"] != "extracted":
                checks.append(None)
                record_checks.append(None)
        findings = result.reply_claims["findings"] if result.reply_claims else []
        for finding in findings:
            result.refs.extend(ref for ref in finding["refs"] if ref not in result.refs)
        if any(finding.get("reason_code") == "wrong_reference" for finding in findings):
            result.evidence["shipment_identity"] = {"passed": False, "refs": result.refs.copy()}
        result.action_in_scope = mentions_action(message) or any(f["kind"] == "action" for f in findings)
        result.status_in_scope |= any(f["kind"] == "status" for f in findings)
        for needed, kind, criterion, terms in (
            (result.status_in_scope, "status", "milestone_status", partial(status_terms, setup=setup)),
            (result.action_in_scope, "action", "sent_action_claim", action_terms),
        ):
            if needed:
                passed = _claim_check(findings, message, kind, terms)
                refs = result.refs.copy()
                result.units_differ |= passed is None and any(finding.get("reason_code") == "units_differ" for finding in findings)
                if kind == "status":
                    missed = _unaccounted(findings, message, kind, terms) if unit_result is None else ()
                    if unit_result is not None:
                        passed, unit_refs = unit_result
                        refs.extend(ref for ref in unit_refs if ref not in refs)
                        result.refs.extend(ref for ref in unit_refs if ref not in result.refs)
                    if result.reply_claims:
                        differ = status_disagreements(result.reply_claims, missed, message, setup)
                        result.disagreements += differ
                        if differ and passed:
                            passed = None  # one side may not win alone
                if passed is None:
                    passed = ask_person(kind, refs)
                if passed == NONE:
                    setattr(result, f"{kind}_in_scope", False)
                    says_nothing(refs, expected=kind == "status" and (status_text or not question))
                    continue
                result.evidence[criterion] = {"passed": passed, "refs": refs}
                checks.append(passed)
                record_checks.append(passed)
    if result.eta_in_scope:
        disagrees = (eta_basis in {"sent_message", "ai_quote", "ai_sentence"} and structured is not None
                     and _matches_display(observed, structured, precision) is False)
        whole_day = isinstance(observed, WholeDay)
        eta_result = {
            "observed_at": observed.isoformat() if observed is not None and not whole_day else None,
            **({"stated_day": observed.isoformat(), "stated_day_spans": [[end.isoformat() for end in span] for span in observed.spans]}
               if whole_day else {}),
            "reference_at": snapshot.eta.isoformat() if snapshot.eta is not None else None,
            "refs": result.refs + snapshot.eta_refs + person_refs,
            "eta_claim_basis": eta_basis,
            "eta_display_precision_seconds": precision,
            "structured_eta_disagrees": disagrees,
            **({"open_because": open_time} if open_time and observed is None else {}),
        }
        if disagrees:
            eta_result["structured_eta_at"] = structured.isoformat()
        eta_match = None
        exact_eta = None
        if observed is not None and snapshot.eta is not None:
            nearest, farthest = map(abs, observed.error(snapshot.eta) if whole_day else [(observed - snapshot.eta).total_seconds()] * 2)
            exact_eta = _matches_display(observed, snapshot.eta, precision)
            if whole_day:
                eta_result["day_fits_record"] = exact_eta
            if exact_eta:
                eta_match = True
            elif (not planned and enquiry.get("enquiry_type") == "status"
                  and not TIMING_CONSTRAINT.search(question) and farthest <= settings["routine_eta_minor_seconds"]):
                eta_match = True
                eta_result["context_impact"] = "minor"
        if planned:
            cutoff = _cutoff(data, enquiry, snapshot.eta, target.shipment.get("destination"), settings,
                             setup) if snapshot.eta else None
            decision_pass = None
            if cutoff is not None:
                eta_result["decision_cutoff_at"] = cutoff.isoformat()
                decisions = {team.casefold() for team in setup.monitoring_decision.findall(reply.get("message_text") or "")}
                if len(decisions) == 1:
                    correct_team = "morning" if snapshot.eta <= cutoff else "afternoon"
                    decision_pass = next(iter(decisions)) == correct_team
                side = observed.before(cutoff) if whole_day else observed <= cutoff if observed is not None else None
                if side is not None:  # a limit inside the stated day leaves only the date itself to check
                    eta_match = side == (snapshot.eta <= cutoff)
            if decision_pass is None:
                decision_pass = ask_person("decision", eta_result["refs"])
            result.evidence["arrival_decision"] = {
                "passed": decision_pass, "context_impact": "material", "refs": eta_result["refs"],
            }
            checks.append(decision_pass)
        if exact_eta is False and failed_after is not None and nearest > failed_after * 3600:
            # The company's own limit. Of a date without an hour only the proven part of the error counts.
            too_far, eta_match = True, False
            eta_result.update(failed_after_hours=failed_after, context_impact="material")
        result.evidence["coordination_eta" if planned else "eta_accuracy"] = eta_result
        checks.append(eta_match)
        record_checks.append(exact_eta)
        wrong_by_unsettled = eta_match is None and exact_eta is False
    result.refs.extend(ref for ref in dict.fromkeys(snapshot.status_refs + snapshot.eta_refs) if ref not in result.refs)
    if eta_response == "omitted":
        result.verdict = "failed"
        result.reason = "The sent reply did not answer the customer's arrival-time question."
    elif False in checks:
        result.verdict = "failed"
        result.reason = (f"The arrival time in the reply is wrong by more than {failed_after:g} hours." if too_far and checks.count(False) == 1
                         else "The sent reply contradicted a verified status, action or decision.")
    elif checks and all(check is True for check in checks):
        result.verdict = "supported"
    elif checks.count(None) == 1 and wrong_by_unsettled:
        result.reason = ETA_NOT_SETTLED
    elif result.disagreements:
        result.reason = "The fixed rules and the AI read this reply differently. A person needs to decide."
    else:
        result.reason = "Evidence is incomplete for the requested reply or its operational context."
    if eta_response == "omitted" or False in record_checks:
        result.matches_record = False
    elif record_checks and all(check is True for check in record_checks):
        result.matches_record = True
    return result
