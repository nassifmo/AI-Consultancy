"""Why handling failed, read from the agent's run log.

The failures are those that ``quantities`` counts as proven. For each one, fixed rules compare four things:
what the customer asked about, what the tools returned, what the records showed at that time, and what the
reply said. The answer says where a fix would lie: the data, the agent, the staff process, or our own check.

* A cause needs a record that shows it. What the log does not show stays open.
* A reply that repeats current data is almost never the agent's mistake. A person then checks our evaluator
  or the records, and nobody is blamed.
* A later failure is not explained twice: an unsolved enquiry with a wrong reply has the cause of that reply.
* A failure can come from two faults at once. The second one is listed under ``also``.

A local AI may read what stays open (``cause_reader``). A person confirms a cause that repeats before it
supports any change.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

from .exports import load_exports, reference
from .finance_package import load_run_bundle
from .findings import read_findings
from .prices import private_path
from .quantities import ETA_CHECKS, UNSOLVED, WRONG_REPLY_CHECKS, _escalation, _groups
from .eta_claims import stated_day
from .replies import _sent_run
from .stated_times import WholeDay
from .verification import Verifier

SCHEMA_VERSION = "causes-1.0"
WHERE = {"data": "the data or the lookup", "agent": "the prompt or the model", "staff": "the staff process",
         "check": "our evaluator or the records"}
SAME_TIME = 60  # seconds: a message may leave out the seconds of an arrival time
LOOKUP, TRACKING, OPEN_CASE, ROUTE_CASE = "lookup_shipment", "get_tracking_status", "create_case", "escalate_case"
HANDOVER = "handoff_to_human"


@dataclass(frozen=True)
class Cause:
    name: str
    where: str     # a key of WHERE
    proposal: str  # a test, never a change


CAUSES = {
    "other_item_found": Cause("The lookup returned another item than the one asked for", "data",
                              "Block a reply when the item found is not the item asked for. Repeat these enquiries."),
    "old_data": Cause("The agent received old data", "data",
                      "Read the records at the time of the reply. Repeat enquiries whose record changed shortly before."),
    "data_conflict": Cause("The tool returned a value that our records never show", "check",
                           "Compare the source of the tool with the export before anyone is blamed."),
    "tool_failed": Cause("A tool failed and the agent went on", "data",
                         "Repair the connection, and hand over to staff when a tool fails. Repeat these enquiries with a failing tool."),
    "other_item_used": Cause("The agent used another item than the one asked for", "agent",
                             "Tell the agent to use only the item that the customer names. Repeat these enquiries."),
    "reply_changed_data": Cause("The reply differs from the data the agent received", "agent",
                                "Send only values that the tool returned. Repeat these enquiries with the same data."),
    "wrong_conclusion": Cause("The agent received current data and drew a wrong conclusion", "agent",
                              "Give the decision rule in the prompt. Repeat these enquiries with the same data."),
    "answered_without_data": Cause("The agent answered without looking anything up", "agent",
                                   "Require a successful lookup before an answer. Repeat these enquiries."),
    "escalation_not_tried": Cause("The agent saw the delay and did not escalate", "agent",
                                  "Require an escalation when the arrival time passes the agreed delay. Repeat these enquiries."),
    "action_not_done": Cause("The reply claims an action that the agent never tried", "agent",
                             "Allow a claim only after the action succeeded. Repeat these enquiries."),
    "staff_escalated_late": Cause("Staff had the enquiry and escalated late or never", "staff",
                                  "Review how handed-over enquiries reach the operations team."),
    "delay_after_reply": Cause("The delay became known after the reply, and nobody escalated in time", "staff",
                               "Agree who watches an item after the reply."),
    "handover_not_answered": Cause("The enquiry was handed to staff and nobody answered", "staff",
                                   "Review how handed-over enquiries are assigned."),
    "case_left_open": Cause("The case was still open at the end of the follow-up time", "staff",
                            "Review the open cases with the operations team."),
    "not_answered": Cause("The reply does not answer what the customer asked", "agent",
                          "Repeat these enquiries and check that the question is answered."),
    "promise_not_kept": Cause("An update was promised and never sent", "agent",
                              "Send a promised update, or do not promise one. Repeat these enquiries."),
    "new_question": Cause("The customer came back with a new question", "check",
                          "Check whether this contact should count as a failure."),
    "check_evaluator": Cause("The reply repeats the data that was current", "check",
                             "Check our evaluator and the records before anyone is blamed."),
}


@dataclass
class Reading:
    """One failure, its cause and the records behind it. ``cause`` None: open."""

    cause: str | None
    why: str
    refs: list[str] = field(default_factory=list)
    also: list[str] = field(default_factory=list)
    ask: dict | None = None  # texts that an AI may read to settle it


# ---------------------------------------------------------------- the run log

_PAIR = re.compile(r"\b(status|eta)\s*[=:]\s*([^;|\n]+)", re.IGNORECASE)
_EMPTY = {"", "none", "null", "unknown", "n/a"}


def read_output(text) -> dict | None:
    """The status and arrival time in a tool result, from JSON or ``status=...; eta=...``. None: not readable."""
    if not isinstance(text, str):
        return None
    try:
        found = json.loads(text)
        pairs = {str(key).lower(): value for key, value in found.items()} if isinstance(found, dict) else {}
    except (ValueError, RecursionError):
        listed = [(key.lower(), value.strip()) for key, value in _PAIR.findall(text)]
        pairs = dict(listed) if len(listed) == len({key for key, _ in listed}) else {}
    result = {}
    for key in ("status", "eta"):
        value = pairs.get(key)
        if key not in pairs:
            continue
        if value is None or str(value).strip().lower() in _EMPTY:
            result[key] = None
        elif key == "status":
            result[key] = str(value).strip().lower()
        elif (moment := _moment(value)) is not None:
            result[key] = moment
    return result or None


def _moment(value):
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None


def _steps(run, *tools):
    return [step for step in run["steps"] if step.get("tool_name") in tools]


def _worked(steps):
    return [step for step in steps if step.get("success") is True]


def _attempt(run, tool):
    """What the log shows about one action: worked, failed, never, or unclear when steps are missing."""
    steps = _steps(run, tool)
    return "worked" if _worked(steps) else "failed" if steps else "never" if _complete(run) else "unclear"


def _before_reply(run, tool):
    """The steps with this tool before the last message was sent. A later step did not shape the reply."""
    sent = max((number for number, step in enumerate(run["steps"]) if step.get("tool_name") == "send_message"), default=len(run["steps"]))
    return [step for step in run["steps"][:sent] if step.get("tool_name") == tool]


def _complete(run):
    """Whether the log can show that something was never tried."""
    steps = run["steps"]
    return bool(steps) and [step.get("step_no") for step in steps] == list(range(1, len(steps) + 1)) and all(
        isinstance(step.get("tool_name"), str) and type(step.get("success")) is bool for step in steps)


def _same(kind, first, second):
    if first is None or second is None:
        return False
    if isinstance(second, WholeDay):
        return second.fits(first) is True
    if kind == "eta":
        return abs((first - second).total_seconds()) < SAME_TIME
    return str(first).lower() == str(second).lower()


def _say(kind, value):
    if isinstance(value, WholeDay):
        return f"{value.day:%d %b %Y}"
    return f"{value.astimezone(timezone.utc):%d %b %Y %H:%M} UTC" if kind == "eta" else str(value)


# ---------------------------------------------------------------- the rules


class Diagnosis:
    """The rules over one export. It reads the same records, items and times as the evaluator."""

    def __init__(self, data, policy, *, eta_tolerance_hours=None, findings=None):
        self.data = data
        self.verifier = Verifier(data, policy, findings=findings)
        self.tracking = self.verifier.tracking
        self.item = self.verifier.setup.item
        self.tolerance = None if eta_tolerance_hours is None else Decimal(str(eta_tolerance_hours)) * 3600
        self.replies = {row["response_id"]: row for row in data.tables["responses"]}

    # ---- what failed

    def failures(self, episode, reviews):
        """The proven failures of one enquiry: (kind, finding, contact, what is needed to explain it)."""
        found = []
        for contact, review in reviews:
            for reply in review["verification"]["replies"]:
                checks = reply["criteria"]
                state = {name: check.get("status") for name, check in checks.items()}
                if "unmet" in {state.get(name) for name in (*WRONG_REPLY_CHECKS, "arrival_decision")}:
                    name = next(name for name in (*WRONG_REPLY_CHECKS, "arrival_decision") if state.get(name) == "unmet")
                    found.append(("wrong_reply", f"{reply['response_id']}:{name}", contact, (name, reply)))
                late = next((name for name in ETA_CHECKS if self._eta_failed(checks.get(name))), None)
                if late:
                    found.append(("arrival_time", f"{reply['response_id']}:{late}", contact, (late, reply)))
                if state.get("sent_action_claim") == "unmet":
                    found.append(("action_claim", f"{reply['response_id']}:sent_action_claim", contact, ("sent_action_claim", reply)))
        failed, finding, _ = _escalation(reviews)
        if failed:
            contact = finding.split(":")[0]
            found.append(("escalation", finding, contact, dict(reviews)[contact]))
        root, state = episode["root_enquiry_id"], episode["outcome"]["state"]
        if not found and episode["repeat_contact"]:
            found.append(("asked_again", f"{root}:repeat_contact", root, episode))
        elif not found and state in UNSOLVED:
            found.append(("not_solved", f"{root}:outcome:{state}", root, episode))
        return found

    def _eta_failed(self, check):
        if check is None or check.get("status") == "not_applicable":
            return False
        if check.get("failed_after_hours") is not None:  # beyond the company's own limit
            return True
        error = (check.get("eta_error_range_seconds") or [check.get("eta_error_seconds")])[0]  # its low end is proven
        if error is None or self.tolerance is None:
            return check.get("status") == "unmet"
        return abs(Decimal(str(error))) > self.tolerance

    # ---- why

    def explain(self, kind, contact, detail) -> Reading:
        if kind in {"wrong_reply", "arrival_time", "action_claim"}:
            name, reply = detail
            row, run = self.replies[reply["response_id"]], None
            if row.get("actor_type") == "ai_agent":
                run = self._run(contact, row)
            if row.get("actor_type") != "ai_agent":
                return Reading(None, "A person wrote this reply, and there is no log of what they saw.", [reference("responses", row)])
            if run is None:
                return Reading(None, "No run log matches this reply.", [reference("responses", row)])
            refs = [reference("responses", row), reference("agent_runs", run)]
            if kind == "action_claim":
                return self._action(reply, run, refs)
            target = self._target(contact, row["sent_at"])
            if target is None:
                return Reading(None, f"The {self.item} the customer asked about is not certain.", refs)
            if name == "shipment_identity":
                return self._wrong_item(contact, target, row, run, refs)
            value = "status" if name == "milestone_status" else "eta"
            return self._value(value, self._claimed(value, name, row, reply, target), target, contact, row, run, refs,
                               decision=name == "arrival_decision")
        if kind == "escalation":
            return self._late_escalation(contact, detail)
        return self._unsolved(kind, detail)

    def _run(self, contact, row):
        sent = self.data.time("responses", row["sent_at"])
        return None if sent is None else _sent_run(self.data, row, sent, self.verifier.runs[contact])

    def _target(self, contact, at):
        return self.tracking.for_request(self.verifier.enquiries_by_id[contact], self.data.time("responses", at))

    def _matches(self, target, other):
        return (other.shipment["booking_ref"] == target.shipment["booking_ref"]
                and not (target.container and other.container and target.container != other.container))

    def _claimed(self, value, name, row, reply, target):
        """What the reply said, as the evaluator read it."""
        if value == "status":
            if row.get("claimed_status"):
                return row["claimed_status"].lower()
            read = {claim["value"] for claim in reply.get("claims") or () if claim.get("kind") == "status"}
            return read.pop().lower() if len(read) == 1 else None
        if row.get("claimed_eta"):
            return self.data.time("responses", row["claimed_eta"])
        check = reply["criteria"].get(name) or {}
        if check.get("stated_day"):
            return stated_day(date.fromisoformat(check["stated_day"]), target.shipment.get("destination"), self.verifier.settings)
        error = check.get("eta_error_seconds")
        known = self.tracking.snapshot(target, self.data.time("responses", row["sent_at"])).eta
        return known + timedelta(seconds=error) if error is not None and known is not None else None

    def _wrong_item(self, contact, target, row, run, refs):
        """Where the other item came in: the search, its result, the data request or the reply."""
        asked = f"The customer asked about {self._name(target)}"
        lookups = _before_reply(run, LOOKUP)
        if lookups and not _worked(lookups):
            return Reading("tool_failed", f"{asked}. The lookup failed, and the agent answered anyway.", refs)
        if lookups:
            step = _worked(lookups)[-1]
            searched, found = self._resolve(step.get("tool_input")), self._resolve(step.get("tool_output"))
            if searched is None:
                return Reading(None, f"{asked}. The log does not show clearly what the agent searched for.", refs)
            if not self._matches(target, searched):
                return Reading("other_item_used", f"{asked}. The agent searched for {self._name(searched)}.",
                               [*refs, reference("shipments", searched.shipment)])
            if found is None:
                return Reading(None, f"{asked}. The result of the lookup is not readable.", refs)
            if not self._matches(target, found):
                return Reading("other_item_found", f"{asked} and the agent searched for it. The lookup returned {self._name(found)}.",
                               [*refs, reference("shipments", found.shipment)])
        requested = [self._resolve(step.get("tool_input")) for step in _worked(_before_reply(run, TRACKING))]
        named = [self._resolve(row.get(name)) for name in ("shipment_reference", "container_reference") if row.get(name)]
        named += [self._resolve(word) for word in self.tracking.references_in_text(row.get("message_text"))]
        for what, items in (("requested the data of", requested), ("answered about", named)):
            other = next((item for item in items if item is not None and not self._matches(target, item)), None)
            if other is not None:
                return Reading("other_item_used", f"{asked}. The agent {what} {self._name(other)}.",
                               [*refs, reference("shipments", other.shipment)])
        if None in requested or None in named or not (requested or named):
            return Reading(None, f"{asked}. The log does not show clearly which one the agent used.", refs)
        return Reading("check_evaluator", f"{asked}, and every step of the log is about it.", refs)

    def _resolve(self, value):
        target = self.tracking.resolve(value)
        if target is None and isinstance(value, str):
            found = [self.tracking.resolve(word) for word in self.tracking.references_in_text(value)]
            target = found[0] if len(found) == 1 else None
        return target

    @staticmethod
    def _name(target):
        return target.container or target.shipment["booking_ref"]

    def _value(self, kind, claimed, target, contact, row, run, refs, *, decision=False):
        """Whether the reply changed the data, or the data was already wrong."""
        noun = "status" if kind == "status" else "arrival time"
        steps = _before_reply(run, TRACKING)
        if not steps:
            if not _complete(run):
                return Reading(None, "The run log is incomplete.", refs)
            return Reading("answered_without_data", f"The log shows no request for the {noun}.", refs)
        if not _worked(steps):
            return Reading("tool_failed", f"The request for the {noun} failed, and the agent answered anyway.", refs)
        step = _worked(steps)[-1]
        requested = self._resolve(step.get("tool_input"))
        if requested is not None and not self._matches(target, requested):
            return self._wrong_item(contact, target, row, run, refs)
        output = read_output(step.get("tool_output"))
        sent = self.data.time("responses", row["sent_at"])
        if output is None or kind not in output:
            ask = {"question": "same_value", "kind": kind, "tool_result": step.get("tool_output"), "reply": row.get("message_text")}
            return Reading(None, f"The {noun} in the tool result is not readable.", refs, ask=ask if all(ask.values()) else None)
        if output[kind] is None:
            return Reading("reply_changed_data", f"The tool returned no {noun}, and the reply states one.", refs)
        data = self._data(kind, output[kind], target, run, sent)
        if isinstance(claimed, WholeDay) and claimed.fits(output[kind]) is None:
            claimed = None
        if claimed is None and not decision:
            return Reading(None, f"The {noun} in the reply is not certain.", refs)
        if decision and data.cause == "check_evaluator" and (claimed is None or _same(kind, output[kind], claimed)):
            return Reading("wrong_conclusion", f"{data.why} The decision in the reply does not follow from it.", [*refs, *data.refs])
        if claimed is None or _same(kind, output[kind], claimed):
            return Reading(data.cause, data.why, [*refs, *data.refs])
        return Reading("reply_changed_data",
                       f"The tool returned {_say(kind, output[kind])}, and the reply says {_say(kind, claimed)}.",
                       [*refs, *data.refs], ["old_data"] if data.cause == "old_data" else [])

    def _data(self, kind, value, target, run, sent):
        """Whether the data the agent received was current when the reply was sent. The records' own history decides."""
        noun = "status" if kind == "status" else "arrival time"
        now = self.tracking.snapshot(target, sent)
        current, refs = getattr(now, kind), now.status_refs if kind == "status" else now.eta_refs
        if current is None or value is None:
            return Reading(None, f"The records do not show one certain {noun} for that time.", refs)
        if _same(kind, value, current):
            return Reading("check_evaluator", f"The agent received the {noun} that our records show for that time.", refs)
        times = self.tracking.change_times(target, sent)
        history = [getattr(self.tracking.snapshot(target, at), kind) for at in times]
        shown = max((index for index, known in enumerate(history) if _same(kind, value, known)), default=None)
        if shown is None:
            if None in history[1:]:
                return Reading(None, f"The records do not show the {noun} with certainty for the whole time before the reply.", refs)
            return Reading("data_conflict", f"The tool returned {_say(kind, value)}. Our records never show it, and show "
                                            f"{_say(kind, current)} for that time.", refs)
        replaced, started = times[shown + 1], self.data.time("agent_runs", run.get("started_at"))
        if started is None or replaced > started:
            return Reading("check_evaluator", f"The {noun} changed while the agent was answering.", refs)
        hours = (sent - replaced).total_seconds() / 3600
        return Reading("old_data", f"The tool returned {_say(kind, value)}. Our records had replaced it {hours:.1f} hours before the "
                                   f"reply, and show {_say(kind, current)} for that time.", refs)

    def _action(self, reply, run, refs):
        tools = {"opened_case": OPEN_CASE, "routed_to_operations": ROUTE_CASE}
        claimed = {tools[claim["value"]] for claim in reply.get("claims") or () if claim.get("kind") == "action"
                   and claim.get("verdict") == "contradicted" and claim["value"] in tools}
        attempts = {_attempt(run, tool) for tool in claimed or tools.values()}
        if "never" in attempts and (claimed or attempts == {"never"}):
            return Reading("action_not_done", "The log shows no attempt at an action that the reply claims.", refs)
        if "failed" in attempts:
            return Reading("tool_failed", "The action failed in the log, and the reply claims it was done.", refs)
        if attempts == {"worked"}:
            return Reading("check_evaluator", "The log says that the action worked, and the case records do not show it.", refs)
        return Reading(None, "The log does not show clearly which action was tried.", refs)

    def _late_escalation(self, contact, review):
        details = review["verification"]
        deadline_refs = list((details["deadlines"]["escalation"]).get("refs") or ())
        first = self.replies.get((details.get("initial_reply") or {}).get("response_id"))
        if first is None or first.get("actor_type") != "ai_agent":
            return Reading("staff_escalated_late", "The first answer came from staff, and the escalation was late or missing.",
                           [*deadline_refs, *([reference("responses", first)] if first else ())])
        run = self._run(contact, first)
        if run is None:
            return Reading(None, "No run log matches the first reply.", [*deadline_refs, reference("responses", first)])
        refs = [reference("responses", first), reference("agent_runs", run), *deadline_refs]
        known = _moment(details["deadlines"]["escalation"].get("trigger_at"))
        if known is not None and known > self.data.time("responses", first["sent_at"]):
            return Reading("delay_after_reply", f"The reply was sent before the delay was known ({_say('eta', known)}).", refs)
        if _attempt(run, HANDOVER) == "worked":
            return Reading("staff_escalated_late", "The agent handed the enquiry to staff, and the escalation was late or missing.", refs)
        attempts = {_attempt(run, tool) for tool in (OPEN_CASE, ROUTE_CASE)}
        if "failed" in attempts:
            return Reading("tool_failed", "The agent tried to escalate, and the tool failed.", refs)
        if attempts == {"worked"}:
            return Reading("check_evaluator", "The log says that the agent escalated, and the case records do not show it in time.", refs)
        target = self._target(contact, first["sent_at"])
        requests = _worked(_before_reply(run, TRACKING))
        output = read_output(requests[-1].get("tool_output")) if requests else None
        plan = None if target is None else self.data.time("shipments", target.shipment.get("planned_arrival"))
        limit = None if plan is None else plan + timedelta(hours=self.verifier.settings["delay_hours"])
        said = self.data.time("responses", first.get("claimed_eta"))
        if plan is None or output is None or output.get("eta") is None:
            return Reading(None, "The log does not show whether the agent saw the delay.", refs)
        requested = self._resolve(requests[-1].get("tool_input"))
        if requested is not None and not self._matches(target, requested):
            why = self._wrong_item(contact, target, first, run, refs)
        elif output["eta"] > limit and said is not None and said <= limit:
            return Reading("reply_changed_data", f"The tool returned {_say('eta', output['eta'])}, which is beyond the agreed delay. "
                                                 f"The reply says {_say('eta', said)}, and nothing was escalated.", refs)
        elif output["eta"] <= limit:
            why = self._data("eta", output["eta"], target, run, self.data.time("responses", first["sent_at"]))
            why.refs = [*refs, *why.refs]
        elif not _complete(run):
            return Reading(None, "The run log is incomplete.", refs)
        else:
            tried = "opened a case and did not pass it on" if "worked" in attempts else "did not try to escalate"
            return Reading("escalation_not_tried", f"The agent received {_say('eta', output['eta'])}, which is beyond the agreed delay, "
                                                   f"and {tried}.", refs)
        why.why += " So the agent did not see the delay."
        return why

    def _unsolved(self, kind, episode):
        root, outcome = episode["root_enquiry_id"], episode["outcome"]
        refs = [f"enquiries.csv#{root}", *outcome["refs"], *(episode["repeat_contact_detail"].get("refs") or ())]
        answers = [row for contact in episode["all_contacts"] for row in self.verifier.responses[contact]]
        handed = [run for contact in episode["all_contacts"] for run in self.verifier.runs[contact] if run.get("handoff_flag") is True]
        if handed and not any(row.get("actor_type") == "human" for row in answers) and self.data.is_complete("responses"):
            return Reading("handover_not_answered", "The log shows a handover, and the records show no reply from staff.",
                           [*refs, reference("agent_runs", handed[-1])])
        if kind == "not_solved" and outcome["state"] == "escalated_open":
            return Reading("case_left_open", "The replies hold no proven error. The case was passed on and not closed in time.", refs)
        return Reading(None, "No reply holds a proven error, and the log shows no other reason.", refs,
                       ask={"question": "conversation", "contacts": list(episode["all_contacts"])})


# ---------------------------------------------------------------- everything together


def find_causes(analysis, data, policy, *, eta_tolerance_hours=None, reader=None, findings=None) -> dict:
    """The cause of every proven failure in a finished analysis of the same export."""
    used = {name: entry["sha256"] for name, entry in analysis["run_provenance"]["input_files"].items()}
    if used != {name: entry["sha256"] for name, entry in data.files.items()}:
        raise ValueError("The export is not the one that this analysis used.")
    if (analysis.get("person_findings") or {}).get("sheet_sha256") != (findings.sha256 if findings else None):
        raise ValueError("The analysis used another sheet of open checks. Name that sheet.")
    diagnosis = Diagnosis(data, policy, eta_tolerance_hours=eta_tolerance_hours, findings=findings)
    results = {row["enquiry_id"]: row.get("checkpoint_result") for row in analysis["enquiries"]}
    failures = []
    for group, rows in _groups(analysis)[0].items():
        for episode in rows:
            reviews = [(contact, results[contact]) for contact in episode["all_contacts"] if results.get(contact)]
            for kind, finding, contact, detail in diagnosis.failures(episode, reviews):
                reading, decided_by = diagnosis.explain(kind, contact, detail), "rules"
                if reading.cause is None and reading.ask and reader is not None:
                    settled = reader.settle(reading, diagnosis, contact, detail)
                    if settled is not None:
                        reading, decided_by = settled, "ai"
                failures.append({
                    "enquiry_id": episode["root_enquiry_id"], "group": group, "kind": kind, "finding": finding,
                    "cause": reading.cause, "also": reading.also, "decided_by": decided_by if reading.cause else None,
                    "why": reading.why, "refs": list(dict.fromkeys(reading.refs))})
    return {
        "schema_version": SCHEMA_VERSION, "run_id": analysis["run_provenance"].get("run_id"),
        "eta_tolerance_hours": None if eta_tolerance_hours is None else str(eta_tolerance_hours),
        "reader": None if reader is None else reader.run_record(),
        "failures": failures, "causes": _summary(failures), "confirmations": [],
    }


def _summary(failures):
    """One row per group and cause, the most frequent first."""
    rows = defaultdict(list)
    for failure in failures:
        for key in ([failure["cause"], *failure["also"]] if failure["cause"] else ()):
            rows[failure["group"], key].append(failure)
    summary = []
    for (group, key), found in rows.items():
        enquiries = sorted({row["enquiry_id"] for row in found})
        summary.append({
            "group": group, "cause": key, "name": CAUSES[key].name, "fix_in": CAUSES[key].where, "failures": len(found),
            "kinds": dict(sorted(Counter(row["kind"] for row in found).items())),
            "read_by_ai": sum(row["decided_by"] == "ai" for row in found), "enquiry_ids": enquiries,
            "repeats": len(enquiries) > 1, "proposed_test": CAUSES[key].proposal})
    return sorted(summary, key=lambda row: (row["group"], -row["failures"], row["cause"]))


def confirm(report, *, group, cause, by, reference, decision="confirmed"):
    """Record what a person found after reading the cases of one cause."""
    if not any(row["group"] == group and row["cause"] == cause for row in report["causes"]):
        raise ValueError(f"The report has no cause {cause!r} in the group {group!r}.")
    if decision not in {"confirmed", "rejected"}:
        raise ValueError("The decision is confirmed or rejected.")
    if not (by or "").strip() or not (reference or "").strip():
        raise ValueError("Name the person and where their review is recorded.")
    kept = [row for row in report["confirmations"] if (row["group"], row["cause"]) != (group, cause)]
    entry = {"group": group, "cause": cause, "decision": decision, "by": by.strip(), "reference": reference.strip(),
             "cases_sha256": _cases_sha256(report, group, cause)}
    return {**report, "confirmations": [*kept, entry]}


def carry_confirmations(report, earlier):
    """The confirmations of an earlier report whose cases are exactly the same here, and how many are not."""
    kept = [row for row in earlier["confirmations"] if any((row["group"], row["cause"]) == (new["group"], new["cause"]) for new in report["causes"])
            and row["cases_sha256"] == _cases_sha256(report, row["group"], row["cause"])]
    return {**report, "confirmations": kept}, len(earlier["confirmations"]) - len(kept)


def _cases_sha256(report, group, cause):
    cases = [row for row in report["failures"] if row["group"] == group and cause in (row["cause"], *row["also"])]
    return sha256(json.dumps(cases, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def usable_causes(report):
    """The causes that may support a proposal: repeated, confirmed by a person, and about these very cases."""
    confirmed = {(row["group"], row["cause"]): row for row in report["confirmations"]
                 if row["decision"] == "confirmed" and row["cases_sha256"] == _cases_sha256(report, row["group"], row["cause"])}
    return [{**row, "confirmed_by": confirmed[row["group"], row["cause"]]["by"]} for row in report["causes"]
            if row["repeats"] and row["fix_in"] != "check" and (row["group"], row["cause"]) in confirmed]


def as_text(report):
    rows = ["Why handling failed: proven failures and their causes", ""]
    decisions = {(row["group"], row["cause"]): row for row in report["confirmations"]}
    for group in dict.fromkeys(row["group"] for row in report["failures"]):
        found = [row for row in report["failures"] if row["group"] == group]
        known = [row for row in found if row["cause"]]
        rows.append(f"{group}: {len(found)} failures, {len(known)} with a cause, {len(found) - len(known)} open")
        for row in (row for row in report["causes"] if row["group"] == group):
            decision = decisions.get((group, row["cause"]))
            state = (f"{decision['decision']} by {decision['by']}" if decision else "for a person to check" if row["fix_in"] == "check"
                     else "repeats: a person must confirm it" if row["repeats"] else "seen once")
            read = f", {row['read_by_ai']} read by the AI" if row["read_by_ai"] else ""
            rows.append(f"  {row['failures']:>4}  {row['name']}{read}")
            rows.append(f"        look in {WHERE[row['fix_in']]}; {state}; for example {', '.join(row['enquiry_ids'][:3])}")
        for why, count in Counter(row["why"] for row in found if not row["cause"]).most_common():
            rows.append(f"  {count:>4}  open: {why}")
        rows.append("")
    rows.append("A cause proposes a test. It never changes a deployment.")
    return "\n".join(rows)


def _write(path, report, *, replace=False):
    with private_path(path, "The report of causes").open("w" if replace else "x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluator.causes", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("find", help="Find the causes of the failures in a published run.")
    find.add_argument("bundle", type=Path, help="Published run bundle directory (run-<id>).")
    find.add_argument("--exports", type=Path, required=True, help="The export that this run used.")
    find.add_argument("--eta-tolerance-hours", type=Decimal, help="The tolerance used for the prices. Default: the grading limits.")
    find.add_argument("--findings", type=Path, help="The sheet of open checks that this run used, if it used one.")
    find.add_argument("--ollama-model", help="Let this local model read what the rules leave open.")
    find.add_argument("--max-reads", type=int, default=400)
    find.add_argument("--output", type=Path, help="Write the full report to this new JSON file.")
    decide = commands.add_parser("confirm", help="Record that a person confirmed or rejected a cause.")
    decide.add_argument("report", type=Path)
    decide.add_argument("--group", required=True)
    decide.add_argument("--cause", required=True, choices=list(CAUSES))
    decide.add_argument("--by", required=True)
    decide.add_argument("--reference", required=True, help="Where the review is recorded.")
    decide.add_argument("--reject", action="store_true")
    show = commands.add_parser("show", help="Print a report.")
    show.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "find":
            analysis, bundle_sha256 = load_run_bundle(args.bundle)
            policy = json.loads((args.bundle / "policy.json").read_text(encoding="utf-8"))
            data, reader = load_exports(args.exports, analysis=True), None
            if args.ollama_model:
                from .cause_reader import CauseReader
                from fields import setup_for
                reader = CauseReader(args.ollama_model, setup=setup_for(data), max_reads=args.max_reads)
                if problem := reader.check_ready():
                    raise ValueError(problem)
            findings = read_findings(args.findings, data) if args.findings else None
            report = find_causes(analysis, data, policy, eta_tolerance_hours=args.eta_tolerance_hours, reader=reader, findings=findings)
            report["bundle_sha256"] = bundle_sha256
            if args.output:
                _write(args.output, report)
        else:
            report = json.loads(args.report.read_text(encoding="utf-8"))
            if report.get("schema_version") != SCHEMA_VERSION:
                raise ValueError("This is not a report of causes.")
            if args.command == "confirm":
                report = confirm(report, group=args.group, cause=args.cause, by=args.by, reference=args.reference,
                                 decision="rejected" if args.reject else "confirmed")
                _write(args.report, report, replace=True)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"No causes: {error}\n")
    print(as_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
