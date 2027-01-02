"""What a person finds out about the checks that the records leave open, and how it goes back into a run.

A run writes one row per open question into a sheet (``open_checks.csv``). A person fills in three cells:
the answer, where they looked, and who they are. The next run reads the sheet.

* **A fact, not a grade.** The person supplies what is missing, for example the item that the customer asked
  about. Code then repeats every check. The sheet does not name the group of an enquiry.
* **The records win.** An answer fills only what the records leave open. Otherwise it is listed as not used.
  One question goes further: if a reply is about another item of the same customer than their number says, either
  can be wrong. The reply counts as failed until a person finds out which item the customer meant.
* **An answer belongs to exact records.** The question ID is made from them. If they change, the answer is refused.
* **No group is favoured.** The rows are ordered by their ID, which mixes the groups, so a half-filled sheet
  is still a fair sample of the open checks.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re

from fields import setup_for

from .asked_again import AFTER_NEWS, NEWS_UNKNOWN, NOT_SETTLED, WHOLE_ITEM
from .exports import reference
from .grading import ETA_NOT_SETTLED, NO_RECORDED_TIME, NONE, ONE_ZONE_ONLY
from .quantities import _escalation, _groups
from .reporting import _csv
from .tracking import Tracking

COLUMNS = ("question_id", "check", "enquiry_id", "reply_id", "question", "how_to_answer", "customer_message", "asked_about",
           "reply", "received_at", "sent_at", "why_open", "records", "answer", "checked_in", "by")
TO_FILL = ("answer", "checked_in", "by")
MAX_BYTES = 20 * 1024 * 1024
CANNOT_TELL = "cannot tell"
YES_NO = {"yes": True, "no": False}
ESCALATION = {"in time": "in_time", "late or never": "late_or_never", "not needed": "not_needed"}


@dataclass(frozen=True)
class Question:
    text: str
    how: str
    about_reply: bool = True
    may_be_none: bool = False


_YES_NO, _TIME = "yes or no", "a time with its time zone, for example 2026-01-30 15:59 UTC"
QUESTIONS = {
    "asked_item": Question("Which {item} did the customer ask about?", "its reference as in the {item} records", False),
    "meant_item": Question("The reply is about another {item} of this customer than the number that they gave. Which {item} did they mean?",
                           "its reference as in the {item} records", False),
    "other_item": Question("Does the reply describe another {item} than the one that the customer asked about?", _YES_NO),
    "status": Question("Was the status in the reply right when it was sent?", f"{_YES_NO}. Write none if it gives no status", may_be_none=True),
    "action": Question("Had the action that the reply claims really been done when it was sent?",
                       f"{_YES_NO}. Write none if it claims no action", may_be_none=True),
    "decision": Question("Was the reply right about the time limit that the customer named?", _YES_NO),
    "stated_arrival": Question("Which arrival time does the reply give?", f"{_TIME}, or only the date if it gives no hour. Write none if it gives no time", may_be_none=True),
    "recorded_arrival": Question("Which arrival time did the records show when the reply was sent?", _TIME),
    "escalation": Question("Was this delay passed on to the operations team?",
                           "in time, late or never, or not needed", False),
    "asked_again": Question("Did the customer ask for the same thing again in a later contact?", _YES_NO, False),
    "solved": Question("Was the customer's request solved within {days} days?", _YES_NO, False),
}
REPLY_CHECKS = {"milestone_status": "status", "sent_action_claim": "action", "arrival_decision": "decision"}


@dataclass(frozen=True)
class Finding:
    """One answer of a person. ``value`` None: they looked and cannot tell."""

    question_id: str
    check: str
    enquiry_id: str
    reply_id: str | None
    value: object
    answer: str
    checked_in: str
    by: str

    @property
    def ref(self):
        return f"findings#{self.question_id}"


def question_id(check, enquiry, reply=None) -> str:
    """The ID of a question about exactly these records."""
    content = json.dumps([check, enquiry, reply], sort_keys=True, ensure_ascii=False, default=str)
    return "Q-" + sha256(content.encode("utf-8")).hexdigest()[:12]


class Findings:
    """The answers of one sheet. ``take`` is asked only where the records leave a check open."""

    def __init__(self, findings=(), fingerprint=None):
        self.by_key = {(found.check, found.reply_id or found.enquiry_id): found for found in findings}
        self.sha256 = fingerprint
        self.used = set()

    def __iter__(self):
        return iter(self.by_key.values())

    def take(self, check, record_id):
        """The person's answer to this open check, or None."""
        found = self.by_key.get((check, record_id))
        if found is None or found.value is None:
            return None
        self.used.add(found.question_id)
        return found

    def asked_before(self, check, record_id):
        return (check, record_id) in self.by_key

    def report(self):
        """What became of each answer."""
        rows = []
        for found in sorted(self, key=lambda found: found.question_id):
            state = "cannot_tell" if found.value is None else "used" if found.question_id in self.used else "records_settle_it"
            rows.append({"question_id": found.question_id, "check": found.check, "enquiry_id": found.enquiry_id,
                         "reply_id": found.reply_id, "answer": found.answer, "checked_in": found.checked_in,
                         "by": found.by, "state": state})
        return {"sheet_sha256": self.sha256, "answers": rows}


# ---------------------------------------------------------------- reading a filled sheet


def _time(text):
    text = text.strip()
    if text.upper().endswith("UTC"):
        text = text[:-3].strip() + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f"write {_TIME}") from None
    if moment.utcoffset() is None:
        raise ValueError("add the time zone, for example UTC or +02:00")
    return moment.astimezone(timezone.utc)


def _value(check, answer, enquiry, tracking):
    text = " ".join(answer.casefold().split())
    if text == CANNOT_TELL:
        return None
    if check in {"asked_item", "meant_item"}:
        if tracking.resolve(answer.strip(), enquiry.get("customer_id")) is None:
            raise ValueError(f"the records of this customer hold no single {tracking.setup.item} {answer.strip()!r}")
        return answer.strip()
    if text == NONE and QUESTIONS[check].may_be_none:
        return NONE
    if check == "stated_arrival" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    if check in {"stated_arrival", "recorded_arrival"}:
        return _time(answer)
    options = ESCALATION if check == "escalation" else YES_NO
    if text not in options:
        raise ValueError(f"write {', '.join(options)} or {CANNOT_TELL}")
    return options[text]


def _rows(contents):
    try:
        text = contents.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Save the sheet of open checks as CSV UTF-8.") from None
    header = text.partition("\n")[0]
    reader = csv.DictReader(StringIO(text, newline=""), delimiter=";" if header.count(";") > header.count(",") else ",")
    if missing := set(COLUMNS) - set(reader.fieldnames or ()):
        raise ValueError(f"The sheet of open checks misses the columns {', '.join(sorted(missing))}.")
    return list(reader)


def read_findings(path, data) -> Findings:
    """The filled rows of a sheet, each checked against the export it is about."""
    contents = Path(path).read_bytes()
    if len(contents) > MAX_BYTES:
        raise ValueError("The sheet of open checks is too large.")
    tracking = Tracking(data)
    enquiries = {row["enquiry_id"]: row for row in data.tables["enquiries"]}
    replies = {row["response_id"]: row for row in data.tables["responses"]}
    found, problems, seen = [], [], set()
    for number, row in enumerate(_rows(contents), 2):
        cells = {name: (row.get(name) or "").strip() for name in COLUMNS}
        if not cells["answer"]:
            continue
        check, enquiry = cells["check"], enquiries.get(cells["enquiry_id"])
        reply = replies.get(cells["reply_id"]) if cells["reply_id"] else None
        try:
            if check not in QUESTIONS or QUESTIONS[check].about_reply is not bool(cells["reply_id"]):
                raise ValueError("this is not a question of the evaluator")
            if enquiry is None or question_id(check, enquiry, reply) != cells["question_id"]:
                raise ValueError("its records are not in this export or have changed since the question was asked")
            if cells["question_id"] in seen:
                raise ValueError("this question is in the sheet twice")
            if not cells["by"] or not cells["checked_in"]:
                raise ValueError("name who answered and where they looked")
            value = _value(check, cells["answer"], enquiry, tracking)
        except ValueError as error:
            problems.append(f"row {number}: {error}")
            continue
        seen.add(cells["question_id"])
        found.append(Finding(cells["question_id"], check, cells["enquiry_id"], cells["reply_id"] or None, value,
                             cells["answer"], cells["checked_in"], cells["by"]))
    if problems:
        more = f" and {len(problems) - 5} more" if len(problems) > 5 else ""
        raise ValueError(f"The sheet of open checks cannot be used. {'; '.join(problems[:5])}{more}.")
    return Findings(found, sha256(contents).hexdigest())


# ---------------------------------------------------------------- writing the open questions


def open_questions(analysis, verifier, *, priced=()) -> list[dict]:
    """One row for each fact that would settle an open check in the compared enquiries.

    Some questions come first: while it is not known which item the customer asked about, nothing else about
    that contact can be checked. The next run asks what is then still open.
    """
    data, setup, asked = verifier.data, setup_for(verifier.data), verifier.findings
    results = {row["enquiry_id"]: row.get("checkpoint_result") for row in analysis["enquiries"]}
    replies = {row["response_id"]: row for row in data.tables["responses"]}
    days = analysis["analysis_config"]["comparison_followup_days"]
    rows = []

    def ask(check, contact, reply_id=None, why="", refs=()):
        if asked.asked_before(check, reply_id or contact):
            return False
        enquiry, reply = verifier.enquiries_by_id[contact], replies.get(reply_id)
        question = QUESTIONS[check]
        words = {"item": setup.item, "days": days}
        rows.append({
            "question_id": question_id(check, enquiry, reply), "check": check, "enquiry_id": contact, "reply_id": reply_id or "",
            "question": question.text.format(**words), "how_to_answer": f"{question.how.format(**words)}, or {CANNOT_TELL}",
            "customer_message": enquiry.get("customer_message") or "",
            "asked_about": enquiry.get("confirmed_reference") or enquiry.get("stated_reference") or "",
            "reply": (reply or {}).get("message_text") or "", "received_at": enquiry.get("received_at") or "",
            "sent_at": (reply or {}).get("sent_at") or "", "why_open": why, "records": "; ".join(refs), **dict.fromkeys(TO_FILL, "")})
        return True

    for episodes in _groups(analysis)[0].values():
        for episode in episodes:
            root, before = episode["root_enquiry_id"], len(rows)
            reviews = [(contact, results[contact]) for contact in episode["all_contacts"] if results.get(contact)]
            for contact, review in reviews:
                _ask_about_contact(ask, verifier, contact, review, replies, "late_escalations" in priced)
            if episode["repeat_contact"] is None and ("repeat_contacts" in priced or (
                    episode["repeat_contact_detail"].get("refs") and episode["outcome"]["state"] == "unknown")):
                ask("asked_again", root, why="Another contact of this customer may belong to this enquiry. No record links them."
                    if episode.get("possible_contacts") else "The later contacts do not show whether it was the same request.",
                    refs=episode["repeat_contact_detail"].get("refs") or ())
            if len(rows) == before and episode["outcome"]["state"] == "unknown":
                one_zone = any(check.get("reason") == ONE_ZONE_ONLY for _, review in reviews for reply in review["verification"]["replies"]
                               for check in reply["criteria"].values())
                ask("solved", root, why=ONE_ZONE_ONLY if one_zone else ETA_NOT_SETTLED if any(_wrong_time(review) for _, review in reviews)
                    else "No single check is open, and the records still do not show the result.",
                    refs=[reference("responses", replies[reply["response_id"]]) for _, review in reviews
                          for reply in review["verification"]["replies"]])
    return sorted(rows, key=lambda row: row["question_id"])


def _wrong_time(review) -> bool:
    """Whether the last reply is open only because nobody has said if its wrong arrival time makes it a failed one."""
    return (review["verification"].get("last_reply") or {}).get("reason") == ETA_NOT_SETTLED


def wrong_times_without_a_limit(analysis) -> int:
    """How many compared enquiries stay open with such a reply."""
    results = {row["enquiry_id"]: row.get("checkpoint_result") for row in analysis["enquiries"]}
    return sum(episode["outcome"]["state"] == "unknown" and episode["outcome"].get("reason") != NOT_SETTLED
               and any(results.get(contact) and _wrong_time(results[contact]) for contact in episode["all_contacts"])
               for episodes in _groups(analysis)[0].values() for episode in episodes)


def repeats_after_news(analysis) -> int:
    """How many compared enquiries wait for the company's answer whether asking again after news counts."""
    return sum(episode.get("repeat_contact") is None and (episode.get("repeat_contact_detail") or {}).get("reason") in {AFTER_NEWS, NEWS_UNKNOWN}
               for episodes in _groups(analysis)[0].values() for episode in episodes)


def _waiting(analysis, kept_open) -> int:
    """How many compared enquiries without a result hold a contact for which this is true."""
    results = {row["enquiry_id"]: row.get("checkpoint_result") for row in analysis["enquiries"]}
    return sum(episode["outcome"]["state"] == "unknown" and any(
        results.get(contact) and kept_open(results[contact]["verification"]) for contact in episode["all_contacts"])
        for episodes in _groups(analysis)[0].values() for episode in episodes)


def mistyped_numbers(analysis) -> int:
    """How many compared enquiries wait because the customer's number is one typing mistake away from exactly one of their items."""
    return _waiting(analysis, lambda checked: (typed := checked.get("mistyped_number")) and len(typed["near"]) == 1
                    and not typed["of_another_customer"] and not typed["read_as"])


def numbers_read_as_mistyped(analysis) -> list[str]:
    """The compared enquiries with a number that the company's rule reads as another one."""
    groups = {contact for episodes in _groups(analysis)[0].values() for episode in episodes for contact in episode["all_contacts"]}
    return [f"{row['enquiry_id']} ({typed['given']} as {typed['read_as']})" for row in analysis["enquiries"]
            if row["enquiry_id"] in groups and (typed := (row.get("verification") or {}).get("mistyped_number")) and typed["read_as"]]


def units_that_differ(analysis) -> int:
    """How many compared enquiries wait because the units of the item were in different states."""
    return _waiting(analysis, lambda checked: (checked.get("last_reply") or {}).get("units_differ"))


def units_then_the_whole(analysis) -> int:
    """How many compared enquiries wait because the customer first asked about one unit and then about the whole item."""
    return sum(episode.get("repeat_contact") is None and (episode.get("repeat_contact_detail") or {}).get("reason") == WHOLE_ITEM
               for episodes in _groups(analysis)[0].values() for episode in episodes)


def unexplained_case_words(analysis) -> tuple[int, dict]:
    """How many compared enquiries wait for the meaning of a word in the case records, and the words of each kind."""
    results = {row["enquiry_id"]: row.get("checkpoint_result") for row in analysis["enquiries"]}
    waiting, words = 0, {}
    for episodes in _groups(analysis)[0].values():
        for episode in episodes:
            asked = [details for contact in episode["all_contacts"] if results.get(contact)
                     and (details := results[contact]["verification"].get("unexplained_case_words"))]
            waiting += bool(asked)
            for details in asked:
                for kind, found in details.items():
                    words.setdefault(kind, set()).update(found)
    return waiting, {kind: sorted(found) for kind, found in sorted(words.items())}


def _ask_about_contact(ask, verifier, contact, review, replies, escalation_priced):
    data, enquiry = verifier.data, verifier.enquiries_by_id[contact]
    details, others = review["verification"], {}  # the other items that replies name -> the records of these replies
    for reply in details["replies"]:
        checks, reply_id = reply["criteria"], reply["response_id"]
        state = {name: check["status"] for name, check in checks.items()}
        refs = {name: check.get("refs") or reply["refs"] for name, check in checks.items()}
        if state.get("shipment_identity") == "unknown":
            sent = data.time("responses", replies[reply_id]["sent_at"])
            if verifier.tracking.for_request(enquiry, sent) is None:
                ask("asked_item", contact, why=f"The reference of the customer matches no single {verifier.setup.item} of theirs."
                    + _hint(verifier.tracking.mistyped(enquiry, data.cutoff)), refs=refs["shipment_identity"])
                return  # one answer opens every other check of this contact
            ask("other_item", contact, reply_id, reply.get("reason") or "", refs["shipment_identity"])
            continue
        if state.get("shipment_identity") == "unmet":  # a failure, unless the customer gave the wrong number
            others.update(dict.fromkeys(_other_items(verifier.tracking, enquiry, replies[reply_id]), refs["shipment_identity"]))
            continue
        for name, check in REPLY_CHECKS.items():
            if state.get(name) == "unknown":
                ask(check, contact, reply_id, checks[name].get("reason") or "", refs[name])
        for name in ("eta_accuracy", "coordination_eta"):
            if state.get(name) == "unknown" and checks[name].get("reason") != ONE_ZONE_ONLY:  # the criteria document settles that
                why = checks[name].get("reason") or ""
                ask("recorded_arrival" if why == NO_RECORDED_TIME else "stated_arrival", contact, reply_id, why, refs[name])
    if others:  # one question for the contact, also when several replies name another item
        ask("meant_item", contact, why=f"The reply is about {', '.join(others)}. Either the customer gave a wrong number, "
            f"or the reply is about the wrong {verifier.setup.item}.", refs=sorted({ref for refs in others.values() for ref in refs}))
    if "escalation" not in details:  # nobody could tell what this contact was about, so only its handling was read
        return
    required = details["escalation"]["required"]
    initial = (review["criteria"].get("initial_escalation") or {}).get("status")
    late, _, refs = _escalation([(contact, review)]) if escalation_priced else (False, None, None)
    if required is not False and (initial == "unknown" or late is None):
        known = details["escalation"]["trigger_at"]
        ask("escalation", contact, refs=refs or details["escalation"]["refs"],
            why=f"The delay became known at {known}." if known else "The records do not show whether a delay had to be escalated.")


def _hint(typed) -> str:
    """What the customer may have meant. It is a hint for the person who looks it up, and no result."""
    if not typed:
        return ""
    return (" It is the number of another customer." if typed["of_another_customer"] else "") + \
        f" One typing mistake away: {', '.join(typed['near'])}."


def _other_items(tracking, enquiry, reply) -> list[str]:
    """The items of the same customer that the reply names in place of the one that the customer's number names."""
    account, named = enquiry.get("customer_id"), [reply.get("shipment_reference"), *tracking.references_in_text(reply.get("message_text"))]
    asked = tracking.for_request(enquiry, tracking.data.cutoff)
    found = [target.shipment["booking_ref"] for value in named if value and (target := tracking.resolve(value, account)) is not None]
    return [item for item in dict.fromkeys(found) if asked is None or item != asked.shipment["booking_ref"]]


def sheet(rows, findings: Findings, data) -> bytes:
    """The open questions and every answer so far, so the newest sheet is always the complete one."""
    replies = {row["response_id"]: row for row in data.tables["responses"]}
    enquiries = {row["enquiry_id"]: row for row in data.tables["enquiries"]}
    item, answered = setup_for(data).item, []
    for found in findings:
        enquiry, reply = enquiries[found.enquiry_id], replies.get(found.reply_id)
        answered.append({
            "question_id": found.question_id, "check": found.check, "enquiry_id": found.enquiry_id, "reply_id": found.reply_id or "",
            "question": QUESTIONS[found.check].text.format(item=item, days="the agreed number of"), "how_to_answer": "answered",
            "customer_message": enquiry.get("customer_message") or "",
            "asked_about": enquiry.get("confirmed_reference") or enquiry.get("stated_reference") or "",
            "reply": (reply or {}).get("message_text") or "", "received_at": enquiry.get("received_at") or "",
            "sent_at": (reply or {}).get("sent_at") or "", "why_open": "", "records": "",
            "answer": found.answer, "checked_in": found.checked_in, "by": found.by})
    return _csv(sorted([*rows, *answered], key=lambda row: row["question_id"]), COLUMNS)

