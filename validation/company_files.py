"""Measure the whole system on files that look like a company's, at each data level.

    python -m validation.company_files --out <new folder outside the repository> --readings <file> [--seeds 1]

``whole_system`` gives the evaluator our own export, in which a column says what each reply stated. A company
has no such column. Here each synthetic company is first written as a CRM would export it: varied replies in
the customer's language, unclear cases, phone calls with only a note, and no helper column. Our converter
then reads these files, and the local AI reads the messages. The truth stays the same as in ``whole_system``.

``--readings`` keeps every answer of the model, so a second run asks nothing twice. To show where an error
comes from, level 3 is measured with fixed rules only, with the local AI, with a reader that makes no
mistake, and with our own columns in place of the text. The last one shows what the records allow. The
reader without mistakes is measured again with parts of each reply in our own plain wording. This shows how
much each group of our checks keeps open, whatever model reads.
"""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import time

import yaml

from datagen import crm_export
from datagen.crm_export import AFTER_ARRIVAL, STATUS_WORDS
from evaluator.analysis import analyze_loaded
from evaluator.claim_reader import BoundedClaimReader, EtaReading, OllamaClaimReader, ReplyClaims, StatusClaim
from evaluator.company_criteria import load_criteria, policy_for
from evaluator.exports import NOT_JUDGED, load_exports
from evaluator.openrouter import answer_key
from evaluator.sentence_reader import AGAIN, EXPECTED, HAPPENED, NONE, SOMETHING_ELSE, sentences
from evaluator.value import value
from fields import get_field
from pilot.salesforce import convert
from pilot.topic_reader import TopicReader
from validation import recalculate
from validation.whole_system import ROOT, STAFF, WORLDS, Truth, build, conclusions, prices

MODEL = "qwen2.5:7b-instruct"
MONEY = ("ai_invoice.csv", "ai_invoice_reconciliation.csv", "cost_parameters.json")
GROUPS = ("case_routing.csv", "allocations.csv", "experiment_manifest.json", "rollout_log.csv")
PER_CASE = ("AgentWork.csv", "agent_runs.json")
# What the company leaves out at each level of docs/COMPANY_DATA_PROFILE.md, section 3.
LEVELS = {
    "3, every file": (), "3, only what we ask for": PER_CASE, "2, no money": PER_CASE + MONEY,
    "1, no groups": PER_CASE + MONEY + GROUPS, "1, latest tracking only": PER_CASE + MONEY + GROUPS,
}
# A reader without mistakes, and the parts of each reply that are put in our own plain wording first.
PLAIN = {"perfect reader": (), "perfect reader, any status wording": ("status",), "perfect reader, any exact time": ("exact",),
         "perfect reader, both": ("status", "exact"), "perfect reader, both and dates without an hour": ("status", "exact", "date_only")}
READERS = ("fixed rules", "local AI", *PLAIN, "our columns")
RUNS = [("3, every file", reader) for reader in READERS] + [(level, "local AI") for level in list(LEVELS)[1:]]
VERDICT = {"resolved": "solved", "failed": "failed", "closed_unresolved": "failed", "escalated_open": "still open"}


# ---------------------------------------------------------------- the readers


class Saved:
    """Keeps each raw answer of the model, with the time it took. Every check on the answer still runs.

    With ``ask=False`` it only reads the file, which may then hold the answers of a hosted model (``compare_models``).
    """

    def keep(self, path, ask=True):
        self.path, self.may_ask, self.answers = Path(path), ask, {}
        self.used, self.missing = {}, 0
        for line in self.path.read_text(encoding="utf-8").split("\n") if self.path.is_file() else ():
            if line:
                entry = json.loads(line)
                self.answers[entry["key"]] = entry
        return self

    def _check_name(self, model):
        """A name that no local model has is refused by ``check_ready``, before the first question."""

    def _ready(self):
        return not self.may_ask or super()._ready()

    def _structured_chat(self, message, prompt, schema, *, num_predict, options=None):
        key = answer_key(self.model, prompt, schema, num_predict, options, message)
        if key not in self.answers:
            if not self.may_ask:
                self.missing += 1
                raise ValueError("The model was never asked about this text.")
            start = time.time()
            try:
                answer = super()._structured_chat(message, prompt, schema, num_predict=num_predict, options=options)
            except ValueError:  # an answer that breaks the format is an answer; a lost connection is not
                answer = None
            self.answers[key] = {"key": key, "answer": answer, "seconds": round(time.time() - start, 2)}
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(self.answers[key], ensure_ascii=False) + "\n")
        self.used[key] = self.answers[key]["seconds"]
        if self.answers[key]["answer"] is None:
            raise ValueError("The answer did not follow the format.")
        return self.answers[key]["answer"]


class SavedReplies(Saved, OllamaClaimReader):
    pass


class SavedTopics(Saved, TopicReader):
    pass


class PerfectReader(BoundedClaimReader):
    """Quotes the sentences that the generator wrote. Shows what today's checks do with a reader without mistakes."""

    provider, max_reads_allowed = "answer key", 100_000

    def __init__(self, replies, setup, no_repeats=()):
        """``no_repeats`` holds the later messages that do not ask for the same thing again."""
        super().__init__("none", max_reads=self.max_reads_allowed, setup=setup)
        self.no_repeats = {" ".join(message.split()) for message in no_repeats}
        self.known = {" ".join(row["message_text"].split()): row for row in replies}
        self.sentences = {}  # sentence -> (the status that it states, what its time stands for)
        for row in replies:
            for start, end in sentences(row["message_text"]):
                sentence = " ".join(row["message_text"][start:end].split())
                if row["claimed_status"] and row["status_text"] and self._same(sentence, row["status_text"]):
                    self.sentences[sentence] = (row["claimed_status"], None)
                elif row["claimed_eta"] and row["eta_text"] and self._same(sentence, row["eta_text"]):
                    self.sentences[sentence] = ("arrived", HAPPENED) if row["reports_arrival"] else (NONE, EXPECTED)

    @staticmethod
    def _same(sentence, passage):
        """Whether one of them holds the other: a greeting may stand before it, and a passage may have two sentences."""
        sentence, passage = sentence.rstrip(". "), " ".join(passage.split()).rstrip(". ")
        return passage in sentence or sentence in passage

    def short_answer(self, question, sentence, original):
        if question.kind in {"follow_up", "one_answer", "asks_news"}:
            again = " ".join(original.rpartition("LATER MESSAGE:")[2].split()) not in self.no_repeats
            return {"follow_up": AGAIN if again else SOMETHING_ELSE}.get(question.kind, "yes" if again else "no")
        status, time = self.sentences.get(" ".join(original.split()), (NONE, None))
        return {"status": status, "time": time or HAPPENED, "confirm_time": "yes", "nothing": "yes" if status == NONE else "no",
                "only_asks": "yes" if status == NONE else "no",
                "confirm_status": "yes" if question.about == status else "no"}[question.kind]

    def _subject(self, sentence):
        """The thing that the sentence speaks about, in the names of the field setup. A booking number alone names the shipment."""
        named = [name for name, words in self.setup.subject_terms.items() if re.search(rf"\b{words}\b", sentence, re.IGNORECASE)]
        return named[0] if len(named) == 1 else "shipment"

    def _row(self, message):
        return self.known.get(" ".join(message.split()))

    def _read(self, message):
        row = self._row(message)
        if not row or not row["status_text"] or not row["claimed_status"]:
            return ReplyClaims()
        reference = row["shipment_reference"] if row["shipment_reference"] in row["status_text"] else None
        claims = [StatusClaim(row["claimed_status"], self._subject(row["status_text"]), row["status_text"], reference)]
        if row["reports_arrival"] and row["claimed_status"] != "arrived":  # "It arrived on 7 February." is a statement too
            claims.append(StatusClaim("arrived", self._subject(row["eta_text"]), row["eta_text"]))
        return ReplyClaims(status_claims=tuple(claims))

    def _read_eta(self, question, message):
        row = self._row(message)
        if not row or not row["claimed_eta"]:
            return EtaReading(intent="other", request_quote=question[:500])
        if row["reports_arrival"]:  # the task says that a past arrival is not an estimate
            return EtaReading(intent="arrival_time", request_quote=question[:500])
        return EtaReading(intent="arrival_time", response="provided", request_quote=question[:500], reply_quote=row["eta_text"])


# ---------------------------------------------------------------- a company and its files


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def write_criteria(path):
    """The example document, with the names of all ports in the languages of the replies and the order of day and month."""
    zones = {"LBBEY": "Asia/Beirut", "AEJEA": "Asia/Dubai", "SAJED": "Asia/Riyadh", "EGPSD": "Africa/Cairo", "FRMRS": "Europe/Paris",
             "CNSHA": "Asia/Shanghai", "SGSIN": "Asia/Singapore", "NLRTM": "Europe/Amsterdam"}
    entries = yaml.safe_load((ROOT / "fields" / "shipping" / "criteria.example.yaml").read_text(encoding="utf-8"))
    entries["places"] = {code: {"name": crm_export.PORTS[code][0], "timezone": zone, "also": list(crm_export.PORTS[code][1:])}
                         for code, zone in zones.items()}
    entries["day_first"] = True  # the two questions that a company has to answer about its dates: before 03/04 can be read,
    entries["dates_in"] = "UTC"  # and what a date without an hour means. The invented replies use the date in UTC
    entries["limits"]["eta_failed_after_hours"] = 6  # the hours from which the same company's price sentence counts an error
    entries["limits"]["repeat_counts_after_news"] = True  # it counts every customer who asks for the same thing again
    # It reads a number with one typing mistake as the shipment that fits, describes a booking by its newest event, and counts
    # a question about the whole booking after one about its container as the same request.
    entries.update(mistyped_numbers=True, status_if_units_differ="newest", unit_then_whole_is_repeat=True)
    # How the same company names the steps of a case. Its CRM also shows "closed" when the customer could not be reached.
    entries["cases"] = {"passed_on": ["Escalated"], "solved": ["Closed"], "not_solved": []}
    path.write_text(yaml.safe_dump(entries, allow_unicode=True, sort_keys=False), encoding="utf-8")


def latest_only(path):
    """Tracking that overwrites itself: only the last record of each event is left."""
    last = {}
    for event in sorted(json.loads(path.read_text(encoding="utf-8")), key=lambda event: event["event_created_datetime"]):
        last[event["booking_ref"], event["container_ref"], event["event_type"], event["event_type_code"]] = event
    path.write_text(json.dumps(list(last.values())), encoding="utf-8")


def make(out, world, seed, replies):
    """The CRM files of one synthetic company at every level. Returns its folder."""
    folder = Path(out) / f"{world}_{seed}"
    build(folder, world, seed)
    crm_export.build(folder / "seen", folder / "crm", phrases="unseen", seed=seed, replies=replies, follow_ups=replies,
                     untidy_numbers=True, platform=True)
    write_criteria(folder / "criteria.yaml")
    for level, left_out in LEVELS.items():
        shutil.copytree(folder / "crm" / "source", folder / level / "crm", ignore=shutil.ignore_patterns(*left_out))
        if "latest" in level:
            latest_only(folder / level / "crm" / "tracking_events.json")
    return folder


def ask(folder, model, readings):
    """Convert each level and let the local model read every message once. The only part that needs the model."""
    topics = SavedTopics(model, max_reads=SavedTopics.max_reads_allowed).keep(readings)
    for level in LEVELS:
        convert(folder / level / "crm", folder / level / "exports", topics)
    reader = SavedReplies(model, max_reads=SavedReplies.max_reads_allowed, setup=get_field()).keep(readings)
    if problem := reader.check_ready():
        raise SystemExit(problem)
    for level in LEVELS:
        data, policy, _ = opened(folder, level)
        analyze_loaded(data, policy, claim_reader=reader)  # it also looks at each enquiry as it stood after the first reply
        if reader.failures["transport_error"]:
            raise SystemExit("The local model stopped answering. Start it and run the same command again.")
    return {"topic_reads": len(topics.used), "reply_reads": len(reader.used),
            "seconds": round(sum(topics.used.values()) + sum(reader.used.values()))}


def opened(folder, level, without=()):
    """The files of one level with the limits of the company. ``without`` names limits that it has not stated."""
    criteria = load_criteria(folder / "criteria.yaml")
    policy = policy_for(criteria, json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8")))
    for name in without:
        del policy["verification"][name]
    return load_exports(folder / level / "exports", analysis=True, require_approval=False), policy, criteria


# ---------------------------------------------------------------- the truth, by the case numbers of the CRM


class CaseTruth(Truth):
    def __init__(self, folder):
        super().__init__(folder / "seen")
        cases = rows(folder / "crm" / "ground_truth" / "enquiries.csv")
        self.case = {row["enquiry_id"]: row["case_id"] for row in cases}
        self.contact = {row["case_id"]: row for row in cases}
        self.answers = {row["message_id"]: row for row in rows(folder / "crm" / "ground_truth" / "replies.csv")}
        self.follow_ups = {row["enquiry_id"]: row["follow_up"] for row in cases if row.get("follow_up")}
        for row in cases:  # a later contact that asks for something else is no repeat
            if "repeat_contact" in row:
                self.rows[row["enquiry_id"]].update(repeat_contact=row["repeat_contact"], true_outcome=row["true_outcome"])
        for row in self.tables["enquiries"]:
            if self.follow_ups.get(row["enquiry_id"]) == "something_else":
                row.update(enquiry_type="other", root_enquiry_id=row["enquiry_id"])
        # What was said on the phone is not in the files, so its errors are not part of the value that we look for.
        spoken = {row["enquiry_id"] for row in cases if row["channel"] == "voice"}
        written = {**self.tables, "responses": [row for row in self.tables["responses"] if row["enquiry_id"] not in spoken]}
        self.all_costs = {self.case[root]: (group, recalculate.total(amounts))
                          for root, (group, amounts) in recalculate.costs(written, settle=True).items()}

    def only(self, judged):
        self.costs = {case: cost for case, cost in self.all_costs.items() if case in judged}


# ---------------------------------------------------------------- one level, one reader


def why_open(result):
    """The checks that keep one contact unknown, in plain words."""
    last, found = result["verification"]["last_reply"], []
    if last is None:
        return ["no reply that answers"]
    reply = next(one for one in result["verification"]["replies"] if one["response_id"] == last["response_id"])
    unknown = {name: one for name, one in reply["criteria"].items() if one["status"] == "unknown"}
    if "shipment_identity" in unknown:
        found.append("which shipment was asked about")
    elif last["verdict"] != "supported" and not unknown and not any(one["status"] in {"unmet", "measured"} for one in reply["criteria"].values()):
        found.append("nothing in the reply could be checked")
    else:
        if reply["claim_read_state"] not in {None, "extracted"}:
            found.append("the AI could not read the reply")
        if "milestone_status" in unknown:
            found.append("the status in the reply")
        if {"eta_accuracy", "eta_request_answered"} & set(unknown):
            found.append("the arrival time in the reply")
        if "sent_action_claim" in unknown:
            found.append("an action in the reply")
        if any(name == "eta_accuracy" and one["status"] in {"unmet", "measured"} for name, one in reply["criteria"].items()):
            found.append("whether a difference in the arrival time matters")
    if last["verdict"] == "supported":
        steps = [one["status"] for name, one in result["criteria"].items() if name in {"initial_escalation", "escalation_deadline", "follow_up_deadline"}]
        if result["verification"]["escalation"]["required"] is None:
            found.append("whether the case had to be passed on")
        elif result["verification"]["escalation"]["required"]:
            found.append("how the case that was passed on ended" if steps and set(steps) == {"met"} else "whether the case was passed on in time")
        if result["verification"]["repeat_contact"].get("same_unresolved_request") is None:
            found.append("whether the customer asked again")
    return found or ["something else"]


def use_our_columns(data, truth):
    """Give the replies our own columns and tidy wording again, as in the trials of stage 3."""
    sent = {row["response_id"]: truth.answers[row["response_id"]] for row in data.tables["responses"]}
    for row in data.tables["responses"]:
        known = sent[row["response_id"]]
        row.update({key: known[key] for key in ("claimed_status", "claimed_eta", "shipment_reference")})
        if known["response_id"]:
            tidy = truth.replies[known["response_id"]]["message_text"]
            for run in data.tables.get("agent_runs", ()):
                if run["enquiry_id"] == row["enquiry_id"] and run["response_text"] == row["message_text"]:
                    run["response_text"] = tidy
            row["message_text"] = tidy
    data.reviewed_synthetic_fixture = "our columns"


def reports_arrival(answer, sent_at):
    """True if the second sentence says that the ship arrived. Before that it gives an estimate."""
    return bool(answer["claimed_eta"] and answer["eta_text"] and answer["claimed_status"] in AFTER_ARRIVAL
                and datetime.fromisoformat(answer["claimed_eta"]) <= datetime.fromisoformat(sent_at))


def never_checked(result, answer):
    """The facts in the last reply that no check settled, although the enquiry counts as solved."""
    last = result["verification"]["last_reply"]
    criteria = next(one for one in result["verification"]["replies"] if one["response_id"] == last["response_id"])["criteria"]
    return [name for name, check, stated in (("status", "milestone_status", answer["claimed_status"]), ("arrival time", "eta_accuracy", answer["claimed_eta"]))
            if stated and criteria.get(check, {}).get("status") not in {"met", "unmet", "measured"}]


def in_plain_words(data, truth, parts):
    """Rewrite these parts of each reply in our own plain wording. Returns the answer key of the new texts."""
    known = []
    for row in data.tables["responses"]:
        answer, old, new = dict(truth.answers[row["response_id"]]), row["message_text"], row["message_text"]
        changes = {}
        if "status" in parts and answer["claimed_status"] and answer["status_text"]:
            changes["status_text"] = f"Shipment {answer['shipment_reference']} {STATUS_WORDS.get(answer['claimed_status'], 'is booked')}."
        if answer["eta_precision"] in parts and answer["claimed_eta"] and answer["eta_text"]:
            changes["eta_text"] = f"The estimated arrival is {answer['claimed_eta']}."
        for name, plain in changes.items():
            new = new.replace(answer[name], plain)
        for run in data.tables.get("agent_runs", ()):
            if run["enquiry_id"] == row["enquiry_id"] and run["response_text"] == old:
                run["response_text"] = new
        row["message_text"] = new
        known.append({**answer, **changes, "message_text": new,
                      "reports_arrival": "eta_text" not in changes and reports_arrival(answer, row["sent_at"])})
    return known


def measure(folder, world, level, who, model, readings, without=()):
    start, (data, policy, criteria), truth, reader = time.time(), opened(folder, level, without), CaseTruth(folder), None
    report = json.loads((folder / level / "exports" / "conversion_report.json").read_text(encoding="utf-8"))
    if who == "local AI":
        reader = SavedReplies(model, max_reads=SavedReplies.max_reads_allowed, setup=get_field()).keep(readings, ask=False)
    elif who in PLAIN:
        other = [row["customer_message"] for row in data.tables["enquiries"]
                 if truth.follow_ups.get(truth.contact[row["enquiry_id"]]["enquiry_id"], "again") != "again"]
        reader = PerfectReader(in_plain_words(data, truth, PLAIN[who]), get_field(), other)
    elif who == "our columns":
        use_our_columns(data, truth)
    judged = {row["enquiry_id"]: row for row in data.tables["enquiries"] if row["enquiry_type"] in {"status", "delay"}}
    truth.only(judged)
    today = WORLDS[world].get("today", STAFF)
    if "case_routing.csv" not in LEVELS[level]:
        analysis, worth = conclusions(data, policy, criteria, today, None, truth, reader)
    else:  # no file names a group, so there is nothing to compare
        analysis = json.loads(json.dumps(analyze_loaded(data, policy, claim_reader=reader)))
        try:
            value(analysis, prices(), today=today, evidence="illustrative")
        except ValueError as refusal:
            worth = {"options": {}, "inside": {}, "ranking": {"next_step": f"refused: {refusal}"}}
    if reader is not None and getattr(reader, "missing", 0):
        raise RuntimeError(f"{reader.missing} texts at level {level} were never shown to the model.")
    contacts, last_reply = [], {}
    for row in sorted(data.tables["responses"], key=lambda row: row["sent_at"]):
        if row["purpose"] != "clarification":
            last_reply[row["enquiry_id"]] = truth.answers[row["response_id"]]
    for result in analysis["enquiries"]:
        case, state = result["enquiry_id"], result["outcome"]["state"]
        if case not in judged:
            continue
        known, answer = truth.contact[case], last_reply.get(case, {})
        verdict = VERDICT.get(state, "unknown")
        contacts.append({
            "case": case, "verdict": verdict, "state": state, "language": known["language"], "arrival": answer.get("eta_precision", "no answer"),
            "truth": VERDICT[known["true_outcome"]] if known["enquiry_type"] in {"status", "delay"} else "out of scope",
            "asked_again": truth.rows[known["enquiry_id"]]["repeat_contact"] == "True", "found_again": result["verification"]["repeat_contact"]["same_unresolved_request"],
            "why": why_open(result) if verdict == "unknown" else [],
            "never_checked": never_checked(result, truth.answers[result["verification"]["last_reply"]["response_id"]]) if verdict == "solved" else []})
    read = reading(analysis, truth, {row["response_id"]: row["sent_at"] for row in data.tables["responses"]}) if who == "local AI" else None
    return {"level": level, "reader": who, "reading": read, "seconds": round(time.time() - start, 1), "cases": report["customer_cases"],
            "not_judged": report["needs_review_by_reason"], "contacts": contacts, "worth": worth,
            "comparisons": {f"{one['comparator']} to {one['candidate']}": one["validation"]["status"] for one in analysis["comparison_records"]}}


def reading(analysis, truth, sent_at):
    """What the AI and the checks on its answers made of each status and exact time, against the answer key.

    ``open`` is a sentence without two equal answers, or one that our word lists contradict. A reply such as "Unloading is
    finished. It arrived on 7 February." states two things. Both are right, but only if "arrived" was read in the sentence
    about the arrival: read in "It has left the terminal", it is wrong. The results keep the time that was read for the first
    reply only, so times are counted there.
    """
    def plain(text):
        return " ".join((text or "").split())

    found = Counter()
    for result in analysis["enquiries"]:
        checked = result.get("verification") or {}
        criteria = {one["response_id"]: one["criteria"] for one in checked.get("replies", ())}
        for reply in {one["response_id"]: one for one in (checked.get("initial_reply"), checked.get("last_reply")) if one}.values():
            known, claims = truth.answers[reply["response_id"]], reply.get("reply_claims")
            if not known["claimed_status"] or claims is None or criteria[reply["response_id"]].get("shipment_identity", {}).get("status") != "met":
                continue
            stated = [one for one in claims["findings"] if one["kind"] == "status"]
            arrival = plain(known["eta_text"]) if reports_arrival(known, sent_at[reply["response_id"]]) and known["claimed_status"] != "arrived" else None
            values = {one["value"] for one in stated if not one.get("review")
                      and not (arrival and one["value"] == "arrived" and arrival in plain(one["quote"]))}
            found["status", known["language"], "wrong" if values - {known["claimed_status"]} else "open" if not values
                  or any(one.get("review") for one in stated) else "right"] += 1
            if known["eta_precision"] == "exact" and reply["response_id"] == checked["initial_reply"]["response_id"]:
                time = result["criteria"].get("eta_accuracy", {}).get("observed_at")
                found["exact time", known["language"], "open" if time is None else "right" if datetime.fromisoformat(time).replace(second=0)
                      == datetime.fromisoformat(known["claimed_eta"]).replace(second=0) else "wrong"] += 1
            elif known["eta_precision"] == "date_only" and reply["response_id"] == checked["initial_reply"]["response_id"]:
                day = result["criteria"].get("eta_accuracy", {}).get("stated_day")
                found["date", known["language"], "open" if day is None else "right" if day == known["claimed_eta"][:10] else "wrong"] += 1
    return {", ".join(key): count for key, count in sorted(found.items())}


# ---------------------------------------------------------------- the table


def table(trials):
    """One row per level and reader, over all trials."""
    lines = []
    for level, who in RUNS:
        runs = [run for trial in trials for run in trial["runs"] if (run["level"], run["reader"]) == (level, who)]
        contacts = [one for run in runs for one in run["contacts"] if one["truth"] != "out of scope"]
        count = Counter((one["verdict"], one["truth"]) for one in contacts)
        missed = [one for one in contacts if (one["verdict"], one["truth"]) == ("solved", "failed")]
        why, alone = Counter(), Counter()
        for one in contacts:
            why.update(one["why"])
            alone.update(one["why"] if len(one["why"]) == 1 else ())
        options = [{"option": name, **{key: found.get(key) for key in ("status", "reason", "finding", "saving", "true_saving", "not_settled_because")}}
                   for run in runs for name, found in run["worth"]["options"].items()]
        lines.append({
            "level": level, "reader": who, "judged": len(contacts), "out_of_scope_judged": sum(len(run["contacts"]) for run in runs) - len(contacts),
            "right": sum(one["verdict"] == one["truth"] for one in contacts), "false_alarm": count["failed", "solved"],
            "solved_with_a_fact_never_checked": sum(bool(one["never_checked"]) for one in contacts),
            "never_checked": dict(Counter(name for one in contacts for name in one["never_checked"])),
            "missed_failure": len(missed), "missed_and_asked_again": sum(one["asked_again"] for one in missed),
            "unknown": sum(one["verdict"] == "unknown" for one in contacts), "verdict_and_truth": {" / ".join(key): number for key, number in count.most_common()},
            "true_failures": sum(one["truth"] == "failed" for one in contacts), "true_failures_found": count["failed", "failed"],
            "why_unknown": dict(why.most_common()), "only_reason": dict(alone.most_common()),
            "costs_inside": dict(sum((Counter(run["worth"]["inside"]) for run in runs), Counter())),
            "options": options, "next_step": [run["worth"]["ranking"]["next_step"] for run in runs], "comparisons": [run["comparisons"] for run in runs]})
        for key, values in (("language", ("en", "fr", "ar")), ("arrival", ("exact", "date_only", "unavailable"))):
            lines[-1][key] = {value: dict(Counter("right" if one["verdict"] == one["truth"] else "unknown" if one["verdict"] == "unknown" else "wrong"
                                                  for one in contacts if one[key] == value)) for value in values}
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="New folder outside the repository.")
    parser.add_argument("--readings", type=Path, required=True, help="File that keeps the answers of the model.")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--worlds", nargs="+", choices=WORLDS, default=["as_demo", "clearly_better"])
    parser.add_argument("--seeds", type=int, default=1)
    parser.add_argument("--first-seed", type=int, default=20000)
    parser.add_argument("--replies", choices=["first", "second"], default="first", help="Set of reply wordings. The second is for the final test only.")
    parser.add_argument("--processes", type=int, default=5)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    trials = [{"world": world, "seed": args.first_seed + number} for number in range(args.seeds) for world in args.worlds]
    start = time.time()
    with ProcessPoolExecutor(args.processes) as pool:
        folders = list(pool.map(make, *zip(*((args.out, trial["world"], trial["seed"], args.replies) for trial in trials))))
    print(f"{len(trials)} companies after {time.time() - start:.0f} s", flush=True)
    for trial, folder in zip(trials, folders):
        trial["asked"] = ask(folder, args.model, args.readings)
        print(f"{folder.name}: {trial['asked']}, {time.time() - start:.0f} s", flush=True)
    with ProcessPoolExecutor(args.processes) as pool:
        for trial, folder in zip(trials, folders):
            trial["jobs"] = [pool.submit(measure, folder, trial["world"], level, who, args.model, args.readings) for level, who in RUNS]
        for trial in trials:
            trial["runs"] = [job.result() for job in trial.pop("jobs")]
    lines = table(trials)
    (args.out / "result.json").write_text(json.dumps({"table": lines, "trials": trials}, indent=1, ensure_ascii=False), encoding="utf-8")
    for trial in trials:
        first = trial["runs"][0]
        print(json.dumps({"world": trial["world"], "seed": trial["seed"], "cases": first["cases"], NOT_JUDGED: first["not_judged"],
                          "asked": trial["asked"], "reading": next(run["reading"] for run in trial["runs"] if run["reader"] == "local AI")}))
    for line in lines:
        print(json.dumps(line, ensure_ascii=False))
    print(f"{time.time() - start:.0f} s")


if __name__ == "__main__":
    main()
