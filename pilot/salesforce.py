"""Convert Salesforce Service Cloud export files into the evaluator's exports.

    python -m pilot.salesforce --source <company files> --out <new folder>

Reads Account, Case, EmailMessage, LiveChatTranscript, CaseComment, CaseHistory and User, plus
shipments.csv, tracking_events.json and export_notes.json. It splits threads into messages, removes
quoted history, finds the shipment reference in the text and derives the enquiry type and reply purpose.

Nothing is guessed. A case whose topic is unclear is listed in `conversion_report.json`, with its reason
and source record. So is a phone case: a call note is what the agent wrote down, not what the customer
was told. In `enquiries.csv` such a case has the type `not_judged`. The evaluator never judges it, but
its working time, its AI use and the fact that the customer came back still count.

Optional files make levels 2 and 3 possible. `AgentWork.csv` is the work timer of Salesforce. The others
are in our own format with the case ID as enquiry ID: `case_routing.csv` (the group of each case),
`agent_runs.json`, `allocations.csv`, `experiment_manifest.json`, `rollout_log.csv`, `ai_invoice.csv`,
`ai_invoice_reconciliation.csv`, `staffing.csv` and `cost_parameters.json`. `export_notes.json` says which of
them are complete. A missing file is never filled.

`messages.csv` holds every readable message of every customer case, also of the cases kept out for
review. Its conversation ID is the customer case ID, which is the enquiry ID of a converted case.
"""

import argparse
from collections import Counter
import csv
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re

from evaluator.claim_checks import mentions_status
from evaluator.exports import NOT_JUDGED
from evaluator.senders import identify_sender
from evaluator.tracking import MIN_MISTYPED, one_typing_mistake
from fields import get_field
from pilot.crm_labels import IN_SCOPE, classify_enquiry, classify_reply

SETUP = get_field("shipping")  # this converter reads shipping cases only
REPEAT_WINDOW = timedelta(days=7)
CRM_FILES = ("Account", "Case", "EmailMessage", "LiveChatTranscript", "CaseComment", "CaseHistory", "User")
REQUIRED = {"Case": ("Id", "ParentId", "AccountId", "Origin", "CreatedDate"),
            "EmailMessage": ("Id", "ParentId", "MessageDate", "Incoming", "TextBody", "CreatedById"),
            "LiveChatTranscript": ("Id", "CaseId", "StartTime", "Body"),
            "User": ("Id", "UserType")}
OUR_FORMAT = ("agent_runs.json", "allocations.csv", "experiment_manifest.json", "rollout_log.csv", "ai_invoice.csv",
              "ai_invoice_reconciliation.csv", "staffing.csv", "cost_parameters.json")
ROUTING = ("assigned_arm", "assignment_at", "assignment_method")
_QUOTED = re.compile(
    r"^(?:>|On .{4,120}wrote:\s*$|Le .{4,120}a écrit\s*:\s*$|-{2,}\s*(?:Original Message|Message d'origine)|في .{4,120}كتب.*:\s*$)",
    re.IGNORECASE | re.MULTILINE)
_SIGNATURE = re.compile(
    r"^(?:--\s*|(?:best |kind |warm )?regards,?\s*|thanks,?\s*|cordialement,?\s*|sent from my .*|customer care\s*)$",
    re.IGNORECASE | re.MULTILINE)
_CHAT_LINE = re.compile(r"^\(\s*(?:(\d+)h\s+)?(?:(\d+)m\s+)?(\d+)s\s*\)\s*([^:\n]{1,80}):\s?(.*)$")
_WORD = re.compile(r"[A-Za-z0-9]+(?:[/-][A-Za-z0-9]+)*")


def own_text(body):
    """The words written in this message: quoted history and a closing signature are dropped."""
    body = (body or "").replace("\r\n", "\n")
    if match := _QUOTED.search(body):
        body = body[:match.start()]
    if (match := _SIGNATURE.search(body)) and body[:match.start()].strip():
        body = body[:match.start()]
    return body.strip()


def split_chat(transcript):
    """Yield (time, speaker, text) for each line. A line without a time stamp continues the previous one."""
    start, messages = datetime.fromisoformat(transcript["StartTime"]), []
    for line in (transcript["Body"] or "").splitlines():
        if match := _CHAT_LINE.match(line):
            hours, minutes, seconds = (int(part or 0) for part in match.groups()[:3])
            messages.append([start + timedelta(hours=hours, minutes=minutes, seconds=seconds), match[4].strip(), match[5]])
        elif messages:
            messages[-1][2] += "\n" + line
        elif line.strip():
            raise ValueError("chat text starts without a recognized time stamp")
    return messages


class References:
    """Find shipment references by looking up words in the shipment list."""

    def __init__(self, shipments):
        self.booking = {}
        for row in shipments:
            for value in (row["booking_ref"], row.get("bl_ref"), *(row.get("container_refs") or "").split(";")):
                if value and value.strip():
                    self.booking[value.strip().upper()] = row["booking_ref"]
        # Words shaped like known references are mistyped or belong to a shipment we were not given. One character may be
        # missing, added or wrong. What such a number stands for is decided later, with the customer's own shipments.
        self.shapes = {re.sub(r"\d", "0", key) for key in self.booking if re.search(r"\d{4}", key)}

    def find(self, text):
        words = [word.upper() for word in _WORD.findall(text or "")]
        known = list(dict.fromkeys(word for word in words if word in self.booking))
        shaped = {word: re.sub(r"\d", "0", word) for word in words if re.search(r"\d{4}", word) and len(word) >= MIN_MISTYPED}
        return (known or [word for word, shape in shaped.items() if shape in self.shapes]
                or [word for word, shape in shaped.items() if any(one_typing_mistake(shape, known) for known in self.shapes)])

    def bookings(self, found):
        return {self.booking.get(value, value) for value in found}


def _read(source, name, issues):
    path = source / f"{name}.csv"
    if not path.is_file():
        issues.append({"record": name, "reason": "file_missing"})
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if missing := set(REQUIRED.get(name, ())) - set(reader.fieldnames or ()):
            raise ValueError(f"{name}.csv has no column {', '.join(sorted(missing))}.")
        return list(reader)


def _optional(source, name, columns):
    """The rows of a file that a company may leave out."""
    path = source / name
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if missing := set(columns) - set(reader.fieldnames or ()):
            raise ValueError(f"{name} has no column {', '.join(sorted(missing))}.")
        return list(reader)


def _write(path, rows, fields):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _threads(tables, issues):
    """Messages per case as (time, message ID, incoming, sender ID, text), oldest first."""
    threads, broken = {}, set()
    for row in tables["EmailMessage"]:
        try:
            incoming = {"true": True, "false": False, "1": True, "0": False}[row["Incoming"].strip().lower()]
            at = datetime.fromisoformat(row["MessageDate"])
            if at.utcoffset() is None:
                raise ValueError("no UTC offset")
        except (KeyError, ValueError):
            issues.append({"record": row["Id"], "reason": "unreadable_email_row"})
            broken.add(row["ParentId"])
            continue
        threads.setdefault(row["ParentId"], []).append((at, row["Id"], incoming, row["CreatedById"], own_text(row["TextBody"])))
    for row in tables["LiveChatTranscript"]:
        try:
            lines = split_chat(row)
        except (KeyError, ValueError):
            issues.append({"record": row["Id"], "reason": "unreadable_chat"})
            broken.add(row["CaseId"])
            continue
        for number, (at, speaker, text) in enumerate(lines):
            visitor = speaker.lower() in {"visitor", "customer"}
            threads.setdefault(row["CaseId"], []).append(
                (at, f"{row['Id']}#{number}", visitor, "" if visitor else speaker, text.strip()))
    # Chat lines are already in order, and one second can hold several of them.
    return {case: sorted(items, key=lambda item: (item[0], item[1].partition("#")[0]))
            for case, items in threads.items()}, broken


def _account_kind(sender, bots, people):
    return "ai_agent" if sender in bots else "human" if sender in people else "unknown"


def _messages(cases, threads, broken, bots, people, issues):
    """Every readable message, under the customer's own case. Returns rows and the cases set aside."""
    parent = {row["Id"]: row["ParentId"] for row in cases}

    def customer_case(case):
        seen = set()
        while case in parent and parent[case] and case not in seen:
            seen.add(case)
            case = parent[case]
        return case if case in parent and not parent[case] else None

    grouped, set_aside = {}, {customer_case(case) or case for case in broken}
    for case, thread in threads.items():
        root = customer_case(case)
        if root is None:
            issues.append({"record": case, "reason": "messages_without_a_customer_case"})
            continue
        grouped.setdefault(root, []).append(thread)
    rows = []
    for root in sorted(grouped):
        if root in set_aside:
            continue
        thread = sorted((item for part in grouped[root] for item in part), key=lambda item: item[0])
        for at, message_id, incoming, sender, text in thread:
            kind = "" if incoming else _account_kind(sender, bots, people)
            rows.append({"message_id": message_id, "conversation_id": root, "sent_at": at.isoformat(),
                         "sender_side": "customer" if incoming else "company", "sender_kind": kind,
                         "sender_id": sender, "message_text": text})
    return rows, set_aside


def _link_contacts(contacts, routing, references):
    """Link a later contact about the same shipment to the first one. The CRM does not do this.

    ``contacts`` holds (row of enquiries.csv, topic). A contact with its own, different assignment stays a new
    enquiry: it was handled as one. Without an assignment of its own it gets the one of the first contact, because
    many companies list only first contacts. A contact without a known shipment is never linked. Returns how many
    contacts got their group this way.
    """
    latest, taken_over = {}, 0
    for row, topic in sorted(contacts, key=lambda item: (datetime.fromisoformat(item[0]["received_at"]), item[0]["enquiry_id"])):
        given = routing.get(row["enquiry_id"], {})
        row.update({key: given.get(key, "") for key in ROUTING}, root_enquiry_id=row["enquiry_id"], related_enquiry_id="",
                   contact_relation="initial", assignment_unit_id=row["enquiry_id"] if given else "")
        key = (row["customer_id"], references.booking.get((row["stated_reference"] or row["confirmed_reference"]).upper()))
        received = datetime.fromisoformat(row["received_at"])
        if key[1] is None or (topic is not None and topic not in IN_SCOPE):
            continue
        if key in latest and received - latest[key][0] <= REPEAT_WINDOW:
            before = latest[key][1]
            row["related_enquiry_id"] = before["enquiry_id"]
            if not given and before["assigned_arm"]:
                row.update({name: before[name] for name in ROUTING})
                taken_over += 1
            if all(row[name] == before[name] for name in ROUTING):
                row.update(contact_relation="continuation", root_enquiry_id=before["root_enquiry_id"],
                           assignment_unit_id=before["assignment_unit_id"])
        latest[key] = (received, row)
    return taken_over


def convert(source, out, topic_reader=None):
    """Write the exports and return the report. `topic_reader` labels what the fixed rules cannot."""
    source, out = Path(source), Path(out)
    if any(part.casefold() == "ground_truth" for part in source.resolve().parts):
        raise ValueError("Benchmark answer directories cannot supply company records.")
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose a new or empty output folder.")
    issues = []
    tables = {name: _read(source, name, issues) for name in CRM_FILES}
    with (source / "shipments.csv").open(encoding="utf-8-sig", newline="") as handle:
        shipments = list(csv.DictReader(handle))
    references = References(shipments)
    notes = json.loads((source / "export_notes.json").read_text(encoding="utf-8"))
    bots = {row["Id"] for row in tables["User"] if row["UserType"] == "AutomatedProcess"}
    people = {row["Id"] for row in tables["User"]} - bots
    threads, broken = _threads(tables, issues)
    messages, messages_set_aside = _messages(tables["Case"], threads, broken, bots, people, issues)

    children = {}
    for row in tables["Case"]:
        if row["ParentId"]:
            children.setdefault(row["ParentId"], []).append(row)
    contacts, responses, cases, review, labels, senders = [], [], [], [], [], []

    for case in sorted((row for row in tables["Case"] if not row["ParentId"]), key=lambda row: (row["CreatedDate"], row["Id"])):
        case_id, thread = case["Id"], threads.get(case["Id"], [])

        linked = sorted(children.get(case_id, []), key=lambda row: row["CreatedDate"])
        cases += [{"case_id": row["Id"], "enquiry_id": case_id, "opened_at": row["CreatedDate"], "reason": row.get("Reason", ""),
                   "owner_id": row.get("OwnerId", ""), "priority": row.get("Priority", ""), "closed_at": row["ClosedDate"],
                   "closure_code": ""} for row in linked]

        def contact(received, kind, text, stated="", confirmed="", confirmed_at="", topic=None):
            contacts.append(({
                "enquiry_id": case_id, "customer_id": case["AccountId"], "channel": case["Origin"].lower(),
                "received_at": received, "stated_reference": stated, "confirmed_reference": confirmed,
                "reference_confirmed_at": confirmed_at, "enquiry_type": kind, "language": case.get("Language", ""),
                "customer_message": text}, topic))

        def hold(reason, quote=None):
            """Not judged, but still a contact: who, when, and which shipment if exactly one is named."""
            review.append({"case_id": case_id, "origin": case["Origin"], "reason": reason, "quote": quote})
            text = next((item[4] for item in thread if item[2] and item[4]), "") or case.get("Description") or ""
            found = references.find(text)
            contact(case["CreatedDate"], NOT_JUDGED, text, stated=found[0] if len(references.bookings(found)) == 1 else "",
                    topic=classify_enquiry(text).value)

        if case["Origin"].lower() == "phone":
            hold("phone_no_record_of_the_words_said")
            continue
        if case_id in broken:
            hold("unreadable_message_in_thread")
            continue
        first = next((item for item in thread if item[2] and item[4]), None)
        if first is None:
            hold("no_customer_message")
            continue
        label = classify_enquiry(first[4])
        if label.value is None and topic_reader is not None:
            label = topic_reader.classify(first[4])
        if label.value is None:
            hold(label.reason, first[4][:200])
            continue

        # The reference may come in a later message, so it counts only from the time it was sent.
        stated, confirmed, confirmed_at = "", "", ""
        for at, message_id, incoming, _, text in thread:
            found = references.find(text) if incoming else []
            if not found:
                continue
            if len(references.bookings(found)) > 1:
                stated = None
            elif message_id == first[1]:
                stated = found[0]
            else:
                confirmed, confirmed_at = found[0], at.isoformat()
            break
        if stated is None:
            hold("several_shipments_in_one_message", ", ".join(found))
            continue
        contact(first[0].isoformat(), label.value, first[4], stated, confirmed, confirmed_at, topic=label.value)
        labels.append({"record": first[1], "label": label.value, "reason": label.reason, "quote": label.quote})

        answered, by_ai = False, False
        for at, message_id, incoming, sender, text in thread:
            if incoming:
                continue
            found = references.find(text)
            writer = identify_sender(_account_kind(sender, bots, people), text)
            opened = [row for row in linked if datetime.fromisoformat(row["CreatedDate"]) <= at
                      and (not row["ClosedDate"] or at <= datetime.fromisoformat(row["ClosedDate"]))]
            purpose = classify_reply(text, states_facts=mentions_status(text, SETUP) or bool(SETUP.eta_mention.search(text)),
                                     answered_before=answered, answered_by_ai=by_ai, by_human=writer.kind == "human",
                                     open_case=bool(opened))
            responses.append({
                "response_id": message_id, "enquiry_id": case_id,
                "case_id": opened[-1]["Id"] if opened and purpose.value in {"case_update", "correction"} else "",
                "sent_at": at.isoformat(), "actor_type": writer.kind, "actor_id": sender,
                "purpose": purpose.value,
                "shipment_reference": found[0] if len(references.bookings(found)) == 1 else "", "message_text": text})
            labels.append({"record": message_id, "label": purpose.value, "reason": purpose.reason, "quote": purpose.quote})
            senders.append({"record": message_id, "account": sender, "kind": writer.kind, "reason": writer.reason,
                            "quote": writer.quote})
            if purpose.value in {"answer", "correction"}:
                answered, by_ai = True, writer.kind == "ai_agent"

    routing = {row["enquiry_id"]: row for row in _optional(source, "case_routing.csv", ("enquiry_id", *ROUTING))}
    taken_over = _link_contacts(contacts, routing, references)
    enquiries = [row for row, _ in contacts]
    parent = {row["Id"]: row["ParentId"] for row in tables["Case"]}
    work = [{"work_id": row["Id"], "enquiry_id": parent.get(row["WorkItemId"]) or row["WorkItemId"],
             "case_id": row["WorkItemId"] if parent.get(row["WorkItemId"]) else "", "agent_id": row["UserId"],
             "accepted_at": row["AcceptDateTime"], "closed_at": row["CloseDateTime"], "active_seconds": row["ActiveTime"],
             "handle_seconds": row.get("HandleTime", ""), "measurement_method": "logged"}
            for row in _optional(source, "AgentWork.csv", ("Id", "WorkItemId", "UserId", "AcceptDateTime", "CloseDateTime", "ActiveTime"))]
    kept = {row["case_id"] for row in cases}
    history = [{"history_id": row["Id"], "case_id": row["CaseId"], "changed_at": row["CreatedDate"], "field": row["Field"].lower(),
                "old_value": row["OldValue"], "new_value": row["NewValue"], "changed_by": row["CreatedById"]}
               for row in tables["CaseHistory"] if row["CaseId"] in kept]
    total = sum(not row["ParentId"] for row in tables["Case"])
    problems = {issue["record"] for issue in issues}
    completeness = {
        "enquiries": "complete",  # every customer case is listed, also the ones that are not judged
        "responses": "complete", "customers": "complete" if "Account" not in problems else "unknown",
        "cases": "complete", "case_history": "complete" if "CaseHistory" not in problems else "unknown",
        "shipments": "complete", "tracking_events": "complete",
        "messages": "partial" if messages_set_aside or not {"EmailMessage", "LiveChatTranscript"}.isdisjoint(problems)
        or any(issue["reason"] == "messages_without_a_customer_case" for issue in issues) else "complete"}

    out.mkdir(parents=True, exist_ok=True)
    _write(out / "customers.csv", [{"customer_id": row["Id"], "country": row.get("BillingCountry", "")} for row in tables["Account"]],
           ["customer_id", "country"])
    _write(out / "enquiries.csv", enquiries, ["enquiry_id", "customer_id", "channel", "received_at", "stated_reference",
                                              "confirmed_reference", "reference_confirmed_at", "enquiry_type", "language",
                                              "customer_message", *ROUTING, "assignment_unit_id", "root_enquiry_id",
                                              "related_enquiry_id", "contact_relation"])
    _write(out / "responses.csv", responses, ["response_id", "enquiry_id", "case_id", "sent_at", "actor_type", "actor_id",
                                              "purpose", "shipment_reference", "message_text"])
    _write(out / "messages.csv", messages, ["message_id", "conversation_id", "sent_at", "sender_side", "sender_kind",
                                            "sender_id", "message_text"])
    _write(out / "cases.csv", cases, ["case_id", "enquiry_id", "opened_at", "reason", "owner_id", "priority", "closed_at", "closure_code"])
    _write(out / "case_history.csv", history, ["history_id", "case_id", "changed_at", "field", "old_value", "new_value", "changed_by"])
    for name in ("shipments.csv", "tracking_events.json"):
        (out / name).write_bytes((source / name).read_bytes())
    supplied = [name for name in OUR_FORMAT if (source / name).is_file()]
    for name in supplied:
        (out / name).write_bytes((source / name).read_bytes())
    if (source / "AgentWork.csv").is_file():
        supplied.append("agent_work.csv")
        _write(out / "agent_work.csv", work, ["work_id", "enquiry_id", "case_id", "agent_id", "accepted_at", "closed_at",
                                              "active_seconds", "handle_seconds", "measurement_method"])
    # Only the company can say that these files are complete.
    stated = notes.pop("source_completeness", None) or {}
    completeness |= {table: stated.get(table, "unknown") for table in (name.partition(".")[0] for name in supplied)
                     if table not in {"experiment_manifest", "cost_parameters"}}
    metadata = {"schema_version": "1.0", "source_completeness": completeness, **notes}
    (out / "export_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8", newline="\n")
    report = {
        "source_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(source.iterdir()) if path.is_file()},
        "customer_cases": total, "converted": len(enquiries) - len(review), "needs_review": len(review),
        "later_contacts": sum(row["contact_relation"] == "continuation" for row in enquiries),
        **({"later_contacts_with_the_group_of_the_first": taken_over} if taken_over else {}),
        "messages": len(messages), "conversations": len({row["conversation_id"] for row in messages}),
        "conversations_set_aside": sorted(messages_set_aside),
        "needs_review_by_reason": dict(sorted(Counter(row["reason"].split(":")[0] for row in review).items())),
        "reply_senders": dict(sorted(Counter(f"{row['kind']}:{row['reason']}" for row in senders).items())),
        "issues": issues, "review": review, "labels": labels, "senders": senders}
    (out / "conversion_report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reader", metavar="OLLAMA_MODEL", help="label unclear messages with this local model")
    args = parser.parse_args(argv)
    reader = None
    if args.reader:
        from pilot.topic_reader import TopicReader
        reader = TopicReader(args.reader, max_reads=TopicReader.max_reads_allowed)
        if problem := reader.check_ready():
            parser.error(problem)
    report = convert(args.source, args.out, reader)
    print(json.dumps({key: report[key] for key in ("customer_cases", "converted", "needs_review", "needs_review_by_reason", "issues")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
