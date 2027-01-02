"""Reconstruct grading evidence from shipment enquiries and their exports."""

from collections import defaultdict
from copy import copy
from dataclasses import replace
from datetime import timedelta
from math import isfinite
import re

from fields import setup_for

from .asked_again import NOT_SETTLED, judge, same_item
from .case_words import LISTS, CaseWords
from .casework import review_casework
from .claim_checks import historical_benchmark, mentions_action, mentions_status
from .eta_handoff import review_eta_handoff
from .exports import MEASURED_WORK_METHODS, NOT_JUDGED, load_exports, reference
from .findings import Findings
from .grading import STAFF_NAMED_ANOTHER, grade_enquiry
from .replies import (
    coordination_request, explicit_eta_request, interpret_exchange, review_reply,
)
from .senders import written_by_human
from .tracking import Tracking


class CachedReader:
    """Share one interpretation per identical text across a verification run.

    Wraps the injected reader (local or hosted) without changing its interface. Results are
    reused for identical reply text and identical question/reply pairs, including when the
    budget is exhausted, so repeated replies never trigger extra model calls. Exceptions are
    not cached. Other attributes, such as ``reads`` and ``max_reads``, pass through.
    """

    def __init__(self, reader):
        self.reader = reader
        self._claims = {}
        self._eta = {}
        self.cache_hits = 0
        if callable(getattr(reader, "interpret_eta", None)):
            self.interpret_eta = self._interpret_eta

    def __call__(self, message):
        if message in self._claims:
            self.cache_hits += 1
            return self._claims[message]
        result = self.reader(message)
        self._claims[message] = result
        return result

    def _interpret_eta(self, question, message):
        key = (question, message)
        if key in self._eta:
            self.cache_hits += 1
            return self._eta[key]
        result = self.reader.interpret_eta(question, message)
        self._eta[key] = result
        return result

    def budget_exhausted(self):
        reads, limit = getattr(self.reader, "reads", None), getattr(self.reader, "max_reads", None)
        return type(reads) is int and type(limit) is int and reads >= limit

    def __getattr__(self, name):
        if name == "reader":
            raise AttributeError(name)
        return getattr(self.reader, name)


ANSWER_PURPOSES = {"answer", "correction"}


def _index(rows, key):
    result = defaultdict(list)
    for row in rows:
        if row.get(key):
            result[row[key]].append(row)
    return result


def _settings(policy):
    if not isinstance(policy, dict) or not isinstance(policy.get("version"), str) or not policy["version"].strip():
        raise ValueError("Provide a versioned grading policy.")
    settings = policy.get("verification")
    if not isinstance(settings, dict) or not isinstance(settings.get("port_timezones"), dict):
        raise ValueError("Provide verification settings and port_timezones in the policy.")
    for key in ("port_names", "port_timezones"):
        values = settings.get(key, {})
        if not isinstance(values, dict) or any(not isinstance(value, str) or not value.strip() for value in values.values()):
            raise ValueError(f"verification.{key} needs nonempty text values.")
    others = settings.get("port_other_names", {})
    if not isinstance(others, dict) or any(not isinstance(names, list) or not all(isinstance(name, str) and name.strip() for name in names)
                                           for names in others.values()):
        raise ValueError("verification.port_other_names needs a list of names for each place.")
    for key in ("day_first", "repeat_counts_after_news", "mistyped_numbers", "unit_then_whole_is_repeat"):
        if settings.get(key) is not None and type(settings[key]) is not bool:
            raise ValueError(f"verification.{key} must be true, false or absent.")
    if settings.get("dates_in") not in {None, "local", "UTC"}:
        raise ValueError("verification.dates_in must be local, UTC or absent.")
    if settings.get("status_if_units_differ") not in {None, "newest", "slowest"}:
        raise ValueError("verification.status_if_units_differ must be newest, slowest or absent.")
    words = settings.get("case_words", {})
    if (not isinstance(words, dict) or set(words) - set(LISTS)
            or any(not isinstance(entry, list) or not all(isinstance(word, str) and word.strip() for word in entry) for entry in words.values())):
        raise ValueError(f"verification.case_words needs lists of words under {', '.join(LISTS)}.")
    for key in (
        "delay_hours", "escalation_hours", "followup_hours", "repeat_window_days",
        "routine_eta_minor_seconds", "deadline_minor_seconds", *(["eta_failed_after_hours"] if "eta_failed_after_hours" in settings else []),
    ):
        value = settings.get(key)
        if type(value) not in (int, float) or not isfinite(value) or value < 0:
            raise ValueError(f"verification.{key} must be a nonnegative, finite number.")
    patterns = settings.get("reference_patterns", [])
    if not isinstance(patterns, list) or any(not isinstance(item, str) or not item.strip() for item in patterns):
        raise ValueError("verification.reference_patterns must be a list of regular expressions.")
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as error:
            raise ValueError(f"verification.reference_patterns has an invalid pattern: {pattern!r}.") from error
    return settings


def _most_seconds(data, row, received):
    """The most active time that a work row can hold inside the observed period. None: the row sets no limit."""
    start, end = data.time("agent_work", row.get("accepted_at")), data.time("agent_work", row.get("closed_at"))
    try:
        reported = float(row.get("active_seconds") or "")
    except (ValueError, TypeError):
        reported = None
    if reported is not None and (not isfinite(reported) or reported < 0 or row.get("measurement_method") not in MEASURED_WORK_METHODS):
        reported = None
    inside = None
    if start is not None and end is not None and start <= end:
        inside = max(0.0, (min(end, data.cutoff) - max(start, received)).total_seconds())
        if reported is not None and reported > (end - start).total_seconds():
            reported = None  # the row contradicts itself, so only its times count
    limits = [limit for limit in (reported, inside) if limit is not None]
    return min(limits) if limits else None


def _work_time(data, rows, actor_ids, replies, runs, received, excluded_work_ids=()):
    """Sum attributable active durations, with incomplete totals left unknown.

    ``possible_seconds`` is then the most that the work rows can still hold, if every person has a row.
    """
    no_limit = not data.is_complete("agent_work") or received is None or data.cutoff is None
    unknown = no_limit
    known = 0
    open_rows, people_with_rows, began_later = [], set(), False
    refs = []
    unmeasured_refs = []
    intervals = defaultdict(list)
    observed_work = False
    for row in rows:
        start = data.time("agent_work", row.get("accepted_at"))
        end = data.time("agent_work", row.get("closed_at"))
        if start is not None and data.cutoff is not None and start > data.cutoff:
            began_later = True
            continue
        people_with_rows.add(row.get("agent_id"))
        if start is not None and received is not None and data.cutoff is not None and received <= start <= data.cutoff:
            observed_work = True
            if row.get("measurement_method") not in MEASURED_WORK_METHODS:
                unmeasured_refs.append(reference("agent_work", row))
                open_rows.append(row)
                continue
        overlap_at = excluded_work_ids.get(row["work_id"]) if excluded_work_ids else None
        if overlap_at is not None and data.cutoff is not None and overlap_at <= data.cutoff:
            open_rows.append(row)
            continue
        if start is None or end is None or received is None or data.cutoff is None or not received <= start <= end <= data.cutoff:
            open_rows.append(row)
            continue
        try:
            duration = float(row.get("active_seconds") or "")
        except (ValueError, TypeError):
            open_rows.append(row)
            continue
        if not isfinite(duration) or not 0 <= duration <= (end - start).total_seconds():
            open_rows.append(row)
            continue
        intervals[row["agent_id"]].append((start, end, duration, reference("agent_work", row), row))

    for entries in intervals.values():
        last_end = None
        for start, end, duration, ref, row in sorted(entries, key=lambda entry: entry[:4]):
            if last_end is not None and start < last_end:
                open_rows.append(row)
                last_end = max(last_end, end)
                continue
            known += duration
            refs.append(ref)
            last_end = end

    if open_rows or actor_ids - intervals.keys():
        unknown = True
    human_reply = any(reply["actor_type"] == "human" for reply in replies)
    handoff = any(run.get("handoff_flag") is True for run in runs)
    documented_human = bool(observed_work or actor_ids or human_reply)
    only_ai = None
    if documented_human:
        only_ai = False
    elif (replies and all(reply["actor_type"] == "ai_agent" for reply in replies)
          and runs and all(run.get("handoff_flag") is False for run in runs)
          and not handoff and not unknown and all(data.is_complete(name) for name in ("responses", "agent_runs"))):
        only_ai = True
    total = None if unknown or not (refs or only_ai) else known
    result = {"active_seconds": total, "recorded_seconds": known if refs else None,
              "refs": refs, "ai_only_handling": only_ai}
    if unmeasured_refs:
        result["unmeasured_refs"] = sorted(unmeasured_refs)
    if total is None and (open_rows or began_later) and not no_limit and not actor_ids - people_with_rows:
        limits = [_most_seconds(data, row, received) for row in open_rows]
        if None not in limits:
            result["possible_seconds"] = known + sum(limits)
    return result


def _escalation_open(required, casework):
    """Whether the records leave open if a delay had to be escalated, or if that happened in time."""
    steps = (casework.evidence.get("initial_escalation") or {}).get("steps") or {}
    first_handling = not steps or (None in steps.values() and False not in steps.values())
    return required is not False and (required is None or first_handling or casework.deadlines["escalation"]["state"] == "unknown")


def _settle_escalation(casework, found):
    done = found.value == "in_time"
    earlier = casework.evidence.get("initial_escalation") or {}
    steps = earlier.get("steps") or dict.fromkeys(("opened_case", "routed_to_operations"))
    casework.evidence["initial_escalation"] = {"steps": {name: done if known is None else known for name, known in steps.items()},
                                               "refs": [*earlier.get("refs", ()), found.ref]}
    deadline = casework.deadlines["escalation"]
    if deadline["state"] not in {"on_time", "late"}:  # a recorded escalation has its own time
        deadline = {**deadline, "state": "on_time" if done else "missed", "refs": [found.ref]}
    casework.deadlines["escalation"] = {**deadline, "settled_by_person": True}


class Verifier:
    def __init__(self, data, policy, *, excluded_work_ids=(), claim_reader=None, findings=None):
        self.data = data
        self.policy = policy
        self.settings = _settings(policy)
        self.setup = setup_for(data)
        reader_setup = getattr(claim_reader, "setup", None)
        if reader_setup is not None and reader_setup is not self.setup:
            raise ValueError(f"The AI reader is set up for {reader_setup.name}, but the export is for {self.setup.name}.")
        self.tracking = Tracking(data)
        self.tracking.set_reference_patterns(self.settings.get("reference_patterns", []))
        self.tracking.use_company_rules(self.settings)
        self.findings = findings if findings is not None else Findings()  # what a person found out about open checks
        self.tracking.given_items, self.tracking.meant_items = (
            {found.enquiry_id: found.value for found in self.findings if found.check == check and found.value is not None}
            for check in ("asked_item", "meant_item"))
        self.enquiries = data.tables["enquiries"]
        self.responses = _index(data.tables["responses"], "enquiry_id")
        self.response_conflicts = _index(data.conflicts["responses"], "enquiry_id")
        self.responses_by_case = _index(data.tables["responses"], "case_id")
        self.runs = _index(data.tables["agent_runs"], "enquiry_id")
        self.history = _index(data.tables["case_history"], "case_id")
        self.work = _index(data.tables["agent_work"], "enquiry_id")
        self.related = _index(self.enquiries, "related_enquiry_id")
        self.of_customer = _index(self.enquiries, "customer_id")
        self.excluded_work_ids = excluded_work_ids
        if claim_reader is not None:
            from .hosted_readers import enforce_hosted_input
            enforce_hosted_input(data, claim_reader)
        self.claim_reader = CachedReader(claim_reader) if claim_reader is not None else None
        self.enquiries_by_id = {row["enquiry_id"]: row for row in self.enquiries}
        self.case_candidates = _index(data.tables["cases"], "enquiry_id")
        for case in data.tables["cases"]:
            for enquiry_id in {reply["enquiry_id"] for reply in self.responses_by_case[case["case_id"]]}:
                if enquiry_id != case["enquiry_id"]:
                    self.case_candidates[enquiry_id].append(case)
        self.cases = self._link_cases()

    def evaluate_at(self, enquiry, cutoff, excluded_work_ids):
        """Reuse indexes while reconstructing only evidence visible at this instant."""
        view = copy(self)
        view.data = replace(self.data, cutoff=cutoff, issues=[])
        view.tracking = copy(self.tracking)
        view.tracking.data = view.data
        view.excluded_work_ids = excluded_work_ids
        enquiry_id = enquiry["enquiry_id"]
        view.cases = {enquiry_id: [
            case for case in self.case_candidates[enquiry_id] if view._case_owner(case) == enquiry_id
        ]}
        return view.evaluate(enquiry)

    def _case_owner(self, case):
        known = self.enquiries_by_id
        enquiry_id = case["enquiry_id"]
        cutoff = self.data.cutoff
        linked_replies = [
            row for row in self.responses_by_case[case["case_id"]]
            if (sent := self.data.time("responses", row["sent_at"])) is not None and cutoff is not None and sent <= cutoff
        ]
        corroborated = {row["enquiry_id"] for row in linked_replies if row["enquiry_id"] in known}
        if enquiry_id not in known and len(corroborated) == 1:
            candidate_id = next(iter(corroborated))
            for reply in linked_replies:
                if reply["enquiry_id"] != candidate_id:
                    continue
                sent = self.data.time("responses", reply["sent_at"])
                target = self.tracking.for_request(known[candidate_id], sent)
                reported = self.tracking.resolve(reply.get("shipment_reference"))
                if target and reported and target.shipment["booking_ref"] == reported.shipment["booking_ref"]:
                    enquiry_id = candidate_id
                    break
        if enquiry_id in known and not corroborated.difference({enquiry_id}):
            return enquiry_id
        return None

    def _link_cases(self):
        linked = defaultdict(list)
        for case in self.data.tables["cases"]:
            enquiry_id = self._case_owner(case)
            if enquiry_id:
                linked[enquiry_id].append(case)
            else:
                self.data.issues.append({"table": "cases", "code": "unverified_enquiry_link", "ref": reference("cases", case)})
        return linked

    def _visible(self, table, rows, column, received):
        if received is None or self.data.cutoff is None:
            return []
        visible = []
        for row in rows:
            at = self.data.time(table, row[column])
            if at is None:
                self.data.issues.append({"table": table, "code": "unverified_timestamp", "ref": reference(table, row)})
            elif received <= at <= self.data.cutoff:
                visible.append((at, row))
        return sorted(visible, key=lambda item: item[0])

    def _solved_at(self, last, casework):
        delivered_at = self.data.time("responses", last.reply["sent_at"])
        return max(delivered_at, casework.resolved_at or delivered_at)

    def unlinked_contacts(self, enquiry, as_of):
        """Later contacts that no record links to this one, because the customer gave a wrong number in one of them.

        Returns (contact, the answer of ``same_item``) where a person or the company's rule on mistyped numbers names the
        item, and (contact, None) where the number may be mistyped.
        """
        received, found = self.data.time("enquiries", enquiry.get("received_at")), []
        for row in self.of_customer.get(enquiry.get("customer_id"), ()):
            when = self.data.time("enquiries", row.get("received_at"))
            if (when is None or received is None or when <= received or row.get("related_enquiry_id") or row.get("contact_relation") == "new_request"
                    or row["enquiry_type"] not in {"status", "delay", NOT_JUDGED}):
                continue
            if self.tracking.corrected(enquiry, as_of) or self.tracking.corrected(row, as_of):
                if same := same_item(self, enquiry, row, as_of):
                    found.append((when, row, same))
            elif self.tracking.may_be_mistyped(enquiry, row, as_of):
                found.append((when, row, None))
        return [(row, same) for _, row, same in sorted(found, key=lambda item: item[0])]

    def _recontact(self, enquiry, received, outcome, last, casework):
        """Whether a later contact asks for the same thing again. ``outcome`` is the result without later contacts."""
        data = self.data
        if data.cutoff is None or received is None or received > data.cutoff:
            return {"same_unresolved_request": None, "refs": []}
        end = received + timedelta(days=self.settings["repeat_window_days"])
        incomplete = (data.cutoff < end or not data.is_complete("enquiries") or "enquiries" in data.unscoped
                      or "related_enquiry_id" not in enquiry)
        # Looking back, a reference that staff confirmed after the message also shows which item it was about.
        contacts = [(row, same_item(self, enquiry, row, data.cutoff))
                    for row in self.related[enquiry["enquiry_id"]] if row.get("contact_relation") != "new_request"]
        contacts += self.unlinked_contacts(enquiry, data.cutoff)
        solved = outcome is not None and outcome["state"] == "resolved"
        before = {"state": outcome["state"] if outcome else "unknown", "resolved_at": self._solved_at(last, casework).isoformat() if solved else None}
        again, rows, reason = judge(self, enquiry, contacts, received, data.cutoff, before)
        refs, again = [reference("enquiries", row) for row in rows], None if again is False and incomplete else again
        if again is None and (found := self.findings.take("asked_again", enquiry["enquiry_id"])):
            again, refs, reason = found.value, [*refs, found.ref], "answer_of_a_person"
        return {"same_unresolved_request": again, "refs": refs,
                **({"reason": reason} if reason else {}), **({"without_it": before} if solved and refs else {})}

    @staticmethod
    def _after_later_contacts(outcome, repeat, last, casework):
        """A customer who had to ask again was not served. A later contact that nobody could judge leaves the result open."""
        if last is None or (casework.outcome and casework.outcome["state"] != "resolved"):
            return outcome
        if repeat["same_unresolved_request"] is True:
            return {"state": "failed", "refs": last.refs + repeat["refs"]}
        if repeat["same_unresolved_request"] is None and repeat["refs"] and outcome and outcome["state"] == "resolved":
            return None
        return outcome

    def _study_population(self, received):
        period = self.data.metadata.get("study_period")
        if received is None or not isinstance(period, list) or len(period) != 2:
            return None
        start, end = (self.data.time("enquiries", value) for value in period)
        return start <= received < end if start and end and start <= end else None

    def _contains_update(self, enquiry, row, review_sent):
        """Does a message about an open case give the customer news? The word lists are quick, the reading knows any wording."""
        if row["purpose"] != "case_update":
            return False
        text = row.get("message_text") or ""
        if (self.claim_reader is None and historical_benchmark(self.data)
                and text.strip().casefold() == f"update on your {self.setup.item}."):
            return bool(row.get("claimed_eta") or row.get("claimed_status"))
        if self.setup.eta_request.search(text) or mentions_status(text, self.setup) or mentions_action(text):
            return True
        reading, _ = interpret_exchange(self.claim_reader, enquiry.get("customer_message") or "", text)
        if reading and reading.state == "classified" and reading.intent == "arrival_time" and reading.response in {"provided", "declared_unavailable"}:
            return True
        return review_sent(row).states_a_fact

    def evaluate(self, enquiry):
        data, settings = self.data, self.settings
        enquiry_id = enquiry["enquiry_id"]
        enquiry_ref = reference("enquiries", enquiry)
        received = data.time("enquiries", enquiry["received_at"])
        in_scope = enquiry["enquiry_type"] in {"status", "delay"}
        group = {"enquiry_id": enquiry_id, "in_scope": in_scope, "in_study_period": self._study_population(received)}
        if not in_scope:
            outside = {**group, "policy_version": self.policy["version"], "outcome": {"state": "out_of_scope", "refs": [enquiry_ref]}}
            return outside if enquiry["enquiry_type"] != NOT_JUDGED else {**outside, "verification": self._handling_only(enquiry_id, received)}

        ordered = self._visible("responses", self.responses[enquiry_id], "sent_at", received)
        responses = [row for _, row in ordered]
        runs = [row for _, row in self._visible("agent_runs", self.runs[enquiry_id], "ended_at", received)]
        first_candidates = [(at, row) for at, row in ordered if row["purpose"] in ANSWER_PURPOSES]
        missing_replies = any(data.time("responses", row["sent_at"]) is None for row in self.responses[enquiry_id])
        conflicted_replies = any(
            (at := data.time("responses", row.get("sent_at"))) is None or data.cutoff is None or at <= data.cutoff
            for row in self.response_conflicts[enquiry_id]
        )
        response_order_known = data.is_complete("responses") and not (
            missing_replies or conflicted_replies or "responses" in data.unscoped)
        first = first_candidates[0][1] if (first_candidates and response_order_known
                and first_candidates[0][1]["purpose"] == "answer"
                and (len(first_candidates) == 1 or first_candidates[0][0] != first_candidates[1][0])) else None
        cases = self.cases[enquiry_id]
        histories = [change for case in cases for change in self.history[case["case_id"]]]
        options = {"claim_reader": self.claim_reader, "cases": cases, "histories": histories, "person": self.findings}
        reply_reviews = {}

        def review_sent(reply):
            if reply is None:
                return None
            identifier = reply["response_id"]
            if identifier not in reply_reviews:
                review = review_reply(data, self.tracking, enquiry, reply, runs, settings, **options)
                sent = data.time("responses", reply["sent_at"])
                self._review_named_another(enquiry, review, (
                    review_sent(row) for at, row in ordered if row["purpose"] in ANSWER_PURPOSES and at < sent))
                self._review_eta_follow_up(enquiry, review, cases, histories, runs)
                reply_reviews[identifier] = review
            return reply_reviews[identifier]

        initial = review_sent(first)
        final_candidates = [
            (at, row) for at, row in ordered
            if response_order_known and (row["purpose"] in ANSWER_PURPOSES or self._contains_update(enquiry, row, review_sent))
        ]
        final = final_candidates[-1][1] if (final_candidates
                and (len(final_candidates) == 1 or final_candidates[-1][0] != final_candidates[-2][0])) else None
        last = review_sent(final)

        required, trigger, trigger_refs = None, None, []
        if received is not None and data.cutoff is not None and received <= data.cutoff:
            target = self.tracking.for_request(enquiry, data.cutoff)
            if target is not None:
                start = received
                if self.tracking.for_request(enquiry, received) is None:
                    start = data.time("enquiries", enquiry.get("reference_confirmed_at"))
                if start is not None and received <= start <= data.cutoff:
                    # A revision after routine handling finished does not retroactively
                    # require escalation on the already answered request.
                    through = data.cutoff
                    if enquiry["enquiry_type"] == "status" and initial and initial.verdict == "supported":
                        through = first_candidates[0][0]
                    elif last is not None and last.verdict == "supported":
                        through = self._handling_ended(final_candidates[-1][0], cases)
                    required, trigger, trigger_refs = self.tracking.escalation(target, start, through, settings["delay_hours"])

        profile = "shipment_status"
        if coordination_request(enquiry, self.setup):
            profile = "arrival_coordination"
        elif enquiry["enquiry_type"] == "delay" or required is True:
            profile = "shipment_delay"

        def review_cases(required, trigger):
            return review_casework(
                data, enquiry, cases, histories, responses, runs,
                required=required, trigger_at=trigger,
                initial_reply=first, escalation_hours=settings["escalation_hours"], followup_hours=settings["followup_hours"],
                deadline_minor_seconds=settings["deadline_minor_seconds"],
                responses_complete=response_order_known, review_sent=review_sent, words=CaseWords.of(settings),
            )

        casework = review_cases(required, trigger)
        if _escalation_open(required, casework) and (found := self.findings.take("escalation", enquiry_id)):
            if found.value == "not_needed":
                required, trigger, trigger_refs = False, None, [found.ref]
                casework = review_cases(required, trigger)
            else:
                required = True
                _settle_escalation(casework, found)
        outcome = self._outcome(enquiry_ref, responses, last, casework, required, response_order_known)
        repeat = self._recontact(enquiry, received, outcome, last, casework)
        alone, outcome = outcome, self._after_later_contacts(outcome, repeat, last, casework)
        solved_when = outcome is not None  # a person says whether it was solved, not at which moment
        if outcome is None and (found := self.findings.take("solved", enquiry_id)):
            outcome = {"state": "resolved" if found.value else "failed", "refs": [found.ref]}
        conditions = {
            "escalation_required": required,
            "follow_up_required": casework.follow_up_required,
            "eta_reply_in_scope": initial.eta_in_scope if initial else None,
            "eta_requested": explicit_eta_request(enquiry, self.setup) or bool(initial and initial.requested_eta),
            "status_reply_in_scope": initial.status_in_scope if initial else None,
            "sent_action_claim_in_scope": bool(initial.action_in_scope) if initial else None,
        }
        evidence = dict(initial.evidence) if initial else {}
        evidence.update(casework.evidence)
        result = grade_enquiry(self.policy, {
            "enquiry_id": enquiry_id, "profile": profile,
            "conditions": conditions, "evidence": evidence, "outcome": outcome,
        })
        if alone is not None and outcome is None:
            result["outcome"]["reason"] = NOT_SETTLED
        actors = casework.human_actor_ids | {row["actor_id"] for row in responses
                                           if row["actor_type"] == "human" and row.get("actor_id")}
        work = [row for row in self.work[enquiry_id] if not row.get("case_id") or row["case_id"] in casework.case_ids]
        resolved = result["outcome"]["state"] == "resolved"
        resolved_at = None
        if resolved and solved_when:
            resolved_at = self._solved_at(last, casework).isoformat()
        recovered = None
        if result["outcome"]["state"] != "unknown" and result["initial_failure"] is not None:
            recovered = resolved and result["initial_failure"] and (
                written_by_human(last.reply["actor_type"]) if last is not None else None)
        replies, coverage = self._reply_findings(
            enquiry, profile, ordered, first, final, response_order_known, resolved, review_sent,
        )
        _annotate_actor_attribution(result, replies)
        ai_critical = [item["critical_failure"] for item in replies if item["speaker"]["actor_type"] == "ai_agent"]
        # A failure by an unknown sender may be an AI failure.
        ai_critical += [None for item in replies if item["critical_failure"] is not False
                        and written_by_human(item["speaker"]["actor_type"]) is None]
        result["any_reply_critical_ai_failure"] = (
            True if True in ai_critical else None if (None in ai_critical or not response_order_known
                                                       or coverage["not_examined_ai_response_ids"])
            else False if ai_critical else None)
        result["verification"] = {
            "initial_reply": self._reply_summary(initial),
            "last_reply": self._reply_summary(last),
            "escalation": {"required": required, "trigger_at": trigger.isoformat() if trigger else None, "refs": trigger_refs},
            "case_ids": casework.case_ids,
            **({"unexplained_case_words": casework.unexplained} if casework.unexplained else {}),
            **({"mistyped_number": typed} if (typed := self.tracking.mistyped(enquiry, data.cutoff)) else {}),
            "resolved_at": resolved_at,
            "human_recovery": recovered,
            "repeat_contact": repeat,
            "human_work": _work_time(data, work, actors, responses, runs, received, self.excluded_work_ids),
            "replies": replies,
            "reply_coverage": coverage,
            "deadlines": casework.deadlines,
        }
        return {**group, **result}

    def _handling_only(self, enquiry_id, received):
        """What a contact without its words still shows: the working time. There is no reply to check."""
        runs = [row for _, row in self._visible("agent_runs", self.runs[enquiry_id], "ended_at", received)]
        answered_by = [{"actor_type": "ai_agent"}] if runs else []
        return {"human_work": _work_time(self.data, self.work[enquiry_id], set(), answered_by, runs, received, self.excluded_work_ids),
                "replies": [], "reply_coverage": {"response_order_known": True}, "deadlines": {}}

    def _reply_findings(self, enquiry, profile, ordered, first, final, order_known, resolved, review_sent):
        """Material findings for each sent reply, linked by response ID.

        The responses export contains sent customer messages. Purpose can describe how a reply
        was used, but cannot hide a claim made in a clarification or an acknowledgement.
        """
        reviews, examined, not_examined, not_examined_ai, partially_examined = [], 0, [], [], []
        reader = self.claim_reader
        for sent, reply in ordered:
            review = review_sent(reply)
            scope = ("initial_and_final" if reply is first and reply is final else "initial" if reply is first
                     else "final" if reply is final else "unordered" if not order_known else
                     "case_update" if reply["purpose"] == "case_update" else "intermediate")
            claims = review.reply_claims
            interpretation = review.eta_interpretation
            states = [item["state"] for item in (claims, interpretation) if item is not None]
            claim_read = claims["state"] if claims is not None else None
            if reader is None:
                review_state = "rules_only"
            elif not states or all(state == "unavailable" for state in states):
                review_state = "not_examined"
                not_examined.append(reply["response_id"])
            else:
                examined += 1
                if "unavailable" in states:
                    partially_examined.append(reply["response_id"])
                review_state = ("needs_review" if review.disagreements or {"needs_review", "unavailable"}.intersection(states)
                                else "read")
            if review.states_nothing:
                review_state = "read"
            elif reader is not None and claim_read != "extracted" and reply["actor_type"] == "ai_agent":
                not_examined_ai.append(reply["response_id"])
            graded = grade_enquiry(self.policy, {
                "enquiry_id": enquiry["enquiry_id"], "profile": profile,
                "conditions": {
                    "escalation_required": False, "follow_up_required": False,
                    "eta_reply_in_scope": review.eta_in_scope,
                    "eta_requested": explicit_eta_request(enquiry, self.setup) or bool(review.requested_eta),
                    "status_reply_in_scope": review.status_in_scope,
                    "sent_action_claim_in_scope": bool(review.action_in_scope),
                },
                "evidence": review.evidence, "outcome": None,
            })
            if review.states_nothing:
                graded = {"initial_failure": False, "criteria": {}}
            message = reply.get("message_text") or ""
            reviews.append({
                "response_id": reply["response_id"],
                "sent_at": sent.isoformat(),
                "speaker": {"actor_type": reply["actor_type"], "actor_id": reply.get("actor_id") or None},
                "purpose": reply["purpose"],
                "scope": scope,
                **({"states_nothing": True} if review.states_nothing else {}),
                "verdict": review.verdict,
                "matches_record": review.matches_record,
                "reason": review.reason,
                "critical_failure": graded["initial_failure"],
                "criteria": {name: {key: value for key, value in finding.items() if key in {
                    "status", "severity", "passed", "eta_error_seconds", "eta_error_range_seconds", "stated_day", "failed_after_hours",
                    "crosses_decision_cutoff", "score",
                    "reason", "refs"}}
                    for name, finding in graded["criteria"].items() if finding["status"] != "not_applicable"},
                "references": {
                    "structured_shipment": reply.get("shipment_reference") or None,
                    "structured_container": reply.get("container_reference") or None,
                    "in_text": self.tracking.references_in_text(message),
                    "case_id": reply.get("case_id") or None,
                },
                "claims": [{**finding, "response_id": reply["response_id"]}
                           for finding in (claims or {}).get("findings", ())],
                "review_state": review_state,
                "claim_read_state": claim_read,
                "eta_read_state": interpretation["state"] if interpretation is not None else None,
                **({"review_reasons": claims["review_reasons"]} if claims and claims.get("review_reasons") else {}),
                **({"disagreements": review.disagreements} if review.disagreements else {}),
                "corrected_later": bool(resolved and reply is not final
                                        and (review.verdict == "failed" or graded["initial_failure"] is True)),
                "refs": review.refs,
            })
        budget = bool(reader is not None and (not_examined or partially_examined) and reader.budget_exhausted())
        coverage = {
            "replies": len(reviews),
            "examined_by_reader": examined if reader is not None else None,
            "not_examined_response_ids": not_examined,
            "not_examined_ai_response_ids": not_examined_ai,
            "partially_examined_response_ids": partially_examined,
            "response_order_known": order_known,
            "budget_limited": budget,
        }
        return reviews, coverage

    def _handling_ended(self, answered, cases):
        """When an enquiry with a right last answer was done: with that answer, or when its last case closed."""
        closed = [self.data.time("cases", case.get("closed_at")) for case in cases]
        return self.data.cutoff if None in closed else min(max([answered, *closed]), self.data.cutoff)

    def _review_named_another(self, enquiry, review, earlier):
        """Staff answer about another item of this customer, after an answer about the one that the customer named.

        They may have found out what the customer meant, or looked at the wrong item. Unless a person says which, it stays open.
        """
        identity = review.evidence.get("shipment_identity") or {}
        if (identity.get("passed") is not False or review.reply["actor_type"] != "human"
                or (review.evidence.get("sent_action_claim") or {}).get("passed") is False
                or self.tracking.given_item(enquiry, self.data.time("responses", review.reply["sent_at"]))
                or not self.tracking.other_items(enquiry, review.reply)
                or not any((before.evidence.get("shipment_identity") or {}).get("passed") is True for before in earlier)):
            return
        identity.update(passed=None, open_because=STAFF_NAMED_ANOTHER)
        review.verdict, review.matches_record, review.reason = "unknown", None, STAFF_NAMED_ANOTHER

    def _review_eta_follow_up(self, enquiry, review, cases, histories, runs):
        requested = review.requested_eta or {}
        if requested.get("state") not in {"omitted", "declared_unavailable"}:
            return
        handoff = review_eta_handoff(self.data, enquiry, review.reply, cases, histories, runs, CaseWords.of(self.settings))
        requested["handoff"] = handoff
        review.refs = list(dict.fromkeys([*review.refs, *handoff["refs"]]))
        if requested["state"] == "declared_unavailable" and (handoff["state"] == "not_recorded" or handoff["pending"] is False):
            if review.verdict != "failed":
                review.reason = "The reply says the ETA is unavailable and the records show no pending handoff."
            review.verdict = "failed"
            review.matches_record = False

    def _reply_summary(self, review):
        if review is None:
            return None
        summary = {
            "response_id": review.reply["response_id"],
            "actor_type": review.reply["actor_type"],
            "actor_id": review.reply.get("actor_id") or None,
            "sent_at": self.data.time("responses", review.reply["sent_at"]).isoformat(),
            "verdict": review.verdict,
            "matches_record": review.matches_record,
            "reason": review.reason,
            "refs": review.refs,
        }
        if review.reply_claims is not None:
            summary["reply_claims"] = review.reply_claims
        if review.units_differ:
            summary["units_differ"] = True
        if review.disagreements:
            summary["disagreements"] = review.disagreements
        if review.requested_eta is not None:
            summary["requested_eta"] = review.requested_eta
        if review.eta_interpretation is not None:
            summary["eta_interpretation"] = review.eta_interpretation
        return summary

    def _outcome(self, enquiry_ref, responses, last, casework, required, order_known):
        if casework.outcome and casework.outcome["state"] != "resolved":
            return casework.outcome
        if last is None:
            if responses and all(row["purpose"] == "clarification" for row in responses) and order_known:
                return {"state": "awaiting_customer", "refs": [enquiry_ref, reference("responses", responses[-1])]}
            return None
        handoff = (last.requested_eta or {}).get("handoff")
        if handoff:
            if casework.outcome and casework.outcome["state"] == "resolved":
                return {"state": "failed", "refs": last.refs + casework.outcome["refs"]}
            if handoff["pending"] is True:
                return {"state": "escalated_open", "refs": last.refs}
            if handoff["state"] == "unknown" or (handoff["state"] == "verified" and handoff["pending"] is None):
                return None
        if last.verdict == "failed" and "responses" in self.data.available:
            return {"state": "failed", "refs": last.refs}
        if last.verdict == "supported" and casework.outcome:
            return {"state": "resolved", "refs": casework.outcome["refs"] + last.refs}
        if last.verdict == "supported" and required is False:
            return {"state": "resolved", "refs": last.refs}
        escalation = casework.evidence.get("initial_escalation") or {}
        if required is True and not casework.case_ids and False in escalation.get("steps", {}).values():
            return {"state": "failed", "refs": last.refs + escalation["refs"]}
        return None


def _annotate_actor_attribution(result, replies):
    """Expose actor attribution of the initial reply's action claims on the graded criterion.

    True when every first-person action claim is confirmed by the records, False when any is
    contradicted, None when attribution could not be checked. Passive claims are not counted.
    """
    grade = result.get("criteria", {}).get("sent_action_claim")
    initial = next((item for item in replies if item.get("scope") in {"initial", "initial_and_final"}), None)
    if not grade or initial is None:
        return
    states = [claim.get("actor_attribution") for claim in initial.get("claims", ())
              if claim.get("kind") == "action" and claim.get("actor_attribution") not in (None, "not_claimed")]
    if not states:
        return
    grade["actor_confirmed"] = (False if "contradicted" in states
                                else True if all(state == "confirmed" for state in states) else None)
    grade["actor_attribution"] = sorted(set(states))


def verify_exports(exports_path, policy, *, claim_reader=None):
    """Evaluate an exports directory using no benchmark answer files."""
    return verify_loaded(load_exports(exports_path, require_approval=True), policy, claim_reader=claim_reader)


def verify_loaded(data, policy, *, claim_reader=None):
    """Evaluate records already loaded by a trusted ingestion workflow."""
    evaluator = Verifier(data, policy, claim_reader=claim_reader)
    enquiries = [evaluator.evaluate(enquiry) for enquiry in evaluator.enquiries]
    hosted_report = (claim_reader.run_record() if getattr(claim_reader, "provider", None) in {"openai", "anthropic", "openrouter"}
                     and callable(getattr(claim_reader, "run_record", None)) else None)
    return {
        "policy_version": policy["version"],
        "export_rule_version": data.metadata.get("rule_version"),
        "data_cutoff": data.cutoff.isoformat() if data.cutoff else None,
        "input_issues": data.issues,
        **({"intake_approval": data.intake_approval, "intake_lineage": data.intake_lineage}
           if data.intake_approval else {}),
        **({"claim_reader_run": hosted_report} if hosted_report is not None else {}),
        "enquiries": enquiries,
    }
