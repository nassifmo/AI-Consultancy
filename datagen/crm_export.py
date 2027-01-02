"""Turn a generated dataset into files shaped like a Salesforce Service Cloud export.

    python -m datagen.crm_export --dataset datagen/datasets/tiny --out <folder> [--phrases unseen] [--replies first] [--platform]

`<folder>/source` holds what a company could send: Account, Case, EmailMessage, LiveChatTranscript,
CaseComment, CaseHistory and User from the CRM, plus shipments and tracking from the tracking system.
There is no enquiry type, reply purpose, claimed status or claimed ETA column.
With --platform it also holds what the AI platform, the phone and case desk and finance record: the group of
each case, the AI runs, the working time (AgentWork), the bill and the stated costs.
`<folder>/ground_truth` holds the answers, for scoring only.

Facts (shipments, tracking, reply content, times) come unchanged from the generated dataset.
Only the wording, the record layout and the reference loop below are added:
some customers forget their reference, the first reply asks for it, and the customer then sends it.
With --replies the company answers in the customer's language, in varied words (`phrases/replies.json`).
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
import random
import re
import shutil

PHRASES = Path(__file__).resolve().parent / "phrases"
SUBJECTS = {"en": ["Shipment", "Question", "RE: our cargo", "Urgent", "Request", ""],
            "fr": ["Expédition", "Question", "RE: notre marchandise", "Urgent", "Demande", ""],
            "ar": ["شحنة", "سؤال", "عاجل", "طلب", ""]}
SIGNATURES = ["\n\nBest regards,\nOperations Desk\nTel. +000 00 000 000", "\n\nRegards", "\n\nSent from my phone", "\n\nThanks", ""]
ASK_REFERENCE = {
    "en": ["Thank you for contacting us. Could you please share your booking, B/L or container number?",
           "Happy to help. Please send us the booking or container number so we can check."],
    "fr": ["Merci de nous avoir contactés. Pouvez-vous nous communiquer votre numéro de réservation ou de conteneur ?"],
    "ar": ["شكرا لتواصلكم معنا. يرجى تزويدنا برقم الحجز أو رقم الحاوية."],
}
SEND_REFERENCE = {"en": ["It is {ref}", "{ref}", "Sorry, forgot it. Booking {ref}"],
                  "fr": ["Voici le numéro : {ref}", "{ref}"], "ar": ["الرقم هو {ref}", "{ref}"]}
REPEAT = {"en": ["Hello, still no news about {ref}. Any update?", "Following up on {ref}, please advise where it is."],
          "fr": ["Bonjour, toujours pas de nouvelles pour {ref}. Avez-vous une mise à jour ?"],
          "ar": ["مرحبا، ما زلت أنتظر تحديثا عن الشحنة {ref}."]}
STATUS_WORDS = {"booked": "is booked", "gated_in": "has gated in at the terminal", "loaded": "has been loaded",
                "departed": "has departed", "arrived": "has arrived", "discharged": "has been discharged",
                "released": "has been released", "gated_out": "has gated out"}
MISSING_REFERENCE_SHARE = 0.25
# How a customer gets a number wrong, and how often it is a container number. Both are assumptions, like the other shares.
# A mistake that changes nothing, such as two equal neighbours swapped, is drawn again. So swaps are rarer in the files.
MISTAKES = {"changed": 0.4, "missing": 0.2, "added": 0.15, "swapped": 0.15, "two_mistakes": 0.1}
WRONG_CONTAINER_SHARE = 0.3
FOLLOW_UP_SHARES = {"again": 0.7, "something_else": 0.2, "nothing": 0.1}
DATE_ONLY_SHARE = 0.10
DATE_ONLY_SHARE_VARIED = 0.25  # an assumption: we do not know how often a company gives a date without an hour
PORTS = {"LBBEY": ("Beirut", "Beyrouth", "بيروت"), "AEJEA": ("Jebel Ali", "Jebel Ali", "جبل علي"), "SAJED": ("Jeddah", "Djeddah", "جدة"),
         "EGPSD": ("Port Said", "Port-Saïd", "بورسعيد"), "FRMRS": ("Marseille", "Marseille", "مرسيليا"),
         "CNSHA": ("Shanghai", "Shanghai", "شنغهاي"), "SGSIN": ("Singapore", "Singapour", "سنغافورة"),
         "NLRTM": ("Rotterdam", "Rotterdam", "روتردام")}
LANGUAGES = ("en", "fr", "ar")
MONTHS = {"fr": ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"),
          "ar": ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")}
EXACT = {"en": ("%d %b %Y %H:%M UTC", "%d %B %Y at %H:%M UTC", "%B %d, %Y at %H:%M UTC", "%Y-%m-%d %H:%M UTC", "%A %d %B, %H:%M UTC"),
         "fr": ("%d {month} %Y à %Hh%M UTC", "%d/%m/%Y à %H:%M UTC"), "ar": ("%d {month} %Y الساعة %H:%M بتوقيت UTC", "%d/%m/%Y %H:%M UTC")}
DATE_ONLY = {"en": ("%d %b %Y", "%d %B", "%A %d %B"), "fr": ("%d {month} %Y", "%d/%m/%Y"), "ar": ("%d {month} %Y", "%d/%m/%Y")}
AFTER_ARRIVAL = {"arrived", "discharged", "released", "gated_out"}
# Already in our own format, because a company would fill our request for them. Only the case ID is the CRM's.
PLATFORM_FILES = ("agent_runs.json", "allocations.csv", "rollout_log.csv", "experiment_manifest.json", "ai_invoice.csv", "cost_parameters.json")


def read_table(path: Path) -> list[dict]:
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_table(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def load_phrases(name: str) -> dict:
    return json.loads((PHRASES / f"{name}.json").read_text(encoding="utf-8"))["customer"]


def follow_up(rng: random.Random, bank: dict, language: str, usual: str) -> tuple[str, str]:
    """What a customer writes who contacts again. Returns the kind of the message and its words.

    The shares are an assumption: nobody has published how often a later contact asks for something else.
    """
    kind = rng.choices(list(FOLLOW_UP_SHARES), FOLLOW_UP_SHARES.values())[0]
    return kind, usual if kind == "again" and rng.random() < 0.5 else rng.choice(bank[kind][language])


def mistyped(rng: random.Random, shipment: dict, others: set[str]) -> tuple[str, str]:
    """A number of this shipment with a typing mistake that gives no other number of this customer, and the kind of mistake."""
    right = rng.choice(shipment["container_refs"].split(";")) if rng.random() < WRONG_CONTAINER_SHARE else shipment["booking_ref"]
    digits = [place for place, char in enumerate(right) if char.isdigit()]
    while True:
        kind, wrong = rng.choices(list(MISTAKES), MISTAKES.values())[0], right
        for place in rng.sample(digits[:-1], 2 if kind == "two_mistakes" else 1):
            char, after = wrong[place], wrong[place + 1]
            other = rng.choice([digit for digit in "0123456789" if digit != char])
            written = {"missing": after, "added": char + char + after, "swapped": after + char}.get(kind, other + after)
            wrong = wrong[:place] + written + wrong[place + 2:]
        if wrong != right and wrong not in others:
            return wrong, kind


def truth_of_repeats(enquiries: list[dict], truth: dict, kinds: dict) -> dict:
    """Who really asked again: another contact about the same shipment inside 7 days that asks for news about it too."""
    asked, by_shipment = {}, {}
    for row in enquiries:
        if row["enquiry_type"] in {"status", "delay"} and kinds.get(row["enquiry_id"], "again") == "again":
            by_shipment.setdefault((row["customer_id"], truth[row["enquiry_id"]]["true_booking_ref"]), []).append(datetime.fromisoformat(row["received_at"]))
    for row in enquiries:
        known, at = truth[row["enquiry_id"]], datetime.fromisoformat(row["received_at"])
        again = any(timedelta(0) < later - at <= timedelta(days=7) for later in by_shipment.get((row["customer_id"], known["true_booking_ref"]), ()))
        asked[row["enquiry_id"]] = again, ("failed" if again and known["outcome_without_repeats"] in {"resolved", "escalated_open"}
                                           else known["outcome_without_repeats"])
    return asked


def without_reference(text: str) -> str:
    """Drop the reference and the words that only introduce it."""
    for lead in ("booking number ", "booking ", "container number ", "container ", "shipment ", "ref ", "réservation ",
                 "conteneur ", "الحجز رقم ", "الحاوية رقم ", ""):
        if lead + "{ref}" in text:
            keep = {"container ": "container", "shipment ": "shipment", "conteneur ": "conteneur"}.get(lead, "")
            return " ".join(text.replace(lead + "{ref}", keep).split())
    return text


def varied_reply(rng: random.Random, row: dict, language: str, bank: dict, ports: tuple[str, str], channel: str) -> tuple[str, str, str, str]:
    """The same facts in the customer's language and in varied words. Returns the same as ``reply_text``."""
    status = row["claimed_status"] or "booked"
    names = {place: PORTS[code][LANGUAGES.index(language)] if code in PORTS else code
             for place, code in zip(("origin", "destination"), ports)}

    def say(texts, **values):
        return rng.choice(texts).format(ref=row["shipment_reference"], **names, **values)

    stated = say(bank["status"][status][language])
    if row["claimed_eta"]:
        eta = datetime.fromisoformat(row["claimed_eta"])
        precision = "date_only" if rng.random() < DATE_ONLY_SHARE_VARIED else "exact"
        pattern = rng.choice((DATE_ONLY if precision == "date_only" else EXACT)[language])
        # strftime gets the codes only: Windows refuses Arabic letters in a pattern.
        written = re.sub(r"%\w", lambda code: eta.strftime(code[0]), pattern)
        written = written.replace("{month}", MONTHS[language][eta.month - 1]) if language in MONTHS else written
        past = status in AFTER_ARRIVAL and eta <= datetime.fromisoformat(row["sent_at"])
        arrival = say(bank["arrival" if past else "eta"][language], eta=written)
    else:
        precision, arrival = "unavailable", say(bank["no_eta"][language])
    lead = [rng.choice(bank["lead"][language])] + ([rng.choice(bank["correction"][language])] if row["purpose"] == "correction" else [])
    parts = [" ".join(filter(None, lead)), f"{stated} {arrival}", rng.choice(bank["close"][language])]
    return ("\n\n" if channel == "email" else " ").join(filter(None, parts)), precision, stated, arrival


def reply_text(rng: random.Random, row: dict) -> tuple[str, str, str, str]:
    """Word a reply from its recorded facts. Returns the text, how precisely it gives the ETA, and the two sentences."""
    text = row["message_text"]
    reference, status = row["shipment_reference"], row["claimed_status"]
    if not reference or not text.startswith("Shipment "):
        return text, "as_generated", "", ""
    lead = rng.choice(["Hello, ", "Thank you for your message. ", "Dear customer, ", ""])
    if row["purpose"] == "correction":
        lead += rng.choice(["Please disregard our previous message. ", "Correction to our earlier reply: ", ""])
    stated = f"Shipment {reference} {STATUS_WORDS.get(status, 'is booked')}."
    if not row["claimed_eta"]:
        precision, arrival = "unavailable", rng.choice(["The estimated arrival is not yet available.", "Estimated arrival: not yet available."])
    else:
        eta = datetime.fromisoformat(row["claimed_eta"])
        if rng.random() < DATE_ONLY_SHARE:
            precision, arrival = "date_only", f"The ETA is {eta:%d %b %Y}."
        else:
            precision, arrival = "exact", rng.choice([f"Estimated arrival: {eta:%d %b %Y %H:%M} UTC.", f"The ETA is {eta:%d %B %Y at %H:%M} UTC.",
                                                      f"The current ETA is {eta:%d %b %Y %H:%M} UTC."])
    return f"{lead}{stated} {arrival}", precision, stated, arrival


def build(dataset: Path, out: Path, phrases: str = "dev", seed: int = 7, *, replies: str | None = None, follow_ups: str | None = None,
          untidy_numbers: bool = False, platform: bool = False) -> dict:
    rng, bank = random.Random(f"{seed}:{phrases}"), load_phrases(phrases)
    follow_up_bank = json.loads((PHRASES / "followups.json").read_text(encoding="utf-8"))[follow_ups] if follow_ups else None
    kinds = {}  # later contact -> what it really asks for
    reply_bank = json.loads((PHRASES / "replies.json").read_text(encoding="utf-8"))[replies] if replies else None
    exports = dataset / "exports"
    tables = {name: read_table(exports / name) for name in
              ("customers.csv", "enquiries.csv", "responses.csv", "cases.csv", "case_history.csv")}
    shipments = {row["booking_ref"]: row for row in read_table(exports / "shipments.csv")}
    ports = {booking: (row["origin"], row["destination"]) for booking, row in shipments.items()}
    answers: dict[str, list[dict]] = {}
    for row in tables["responses.csv"]:
        answers.setdefault(row["enquiry_id"], []).append(row)
    truth_rows = {row["enquiry_id"]: row for row in read_table(dataset / "ground_truth" / "true_outcome.csv")}
    case_parent = {row["case_id"]: row["enquiry_id"] for row in tables["cases.csv"]}

    cases, emails, chats, comments, users, enquiry_truth, reply_truth = [], [], [], [], {}, [], []
    mistakes = {}
    if untidy_numbers:  # the generator always changes one digit of a booking number
        own = {}
        for row in shipments.values():
            own.setdefault(row["customer_id"], set()).update((row["booking_ref"], row["bl_ref"], *row["container_refs"].split(";")))
        for row in tables["enquiries.csv"]:
            if row["stated_reference"] not in own.get(row["customer_id"], ()):
                row["stated_reference"], mistakes[row["enquiry_id"]] = mistyped(
                    random.Random(f"{seed}:number:{row['enquiry_id']}"), shipments[truth_rows[row["enquiry_id"]]["true_booking_ref"]], own[row["customer_id"]])
    sent_texts = {}  # (enquiry, time) -> the words that were sent, for the run log of the AI platform
    for number, enquiry in enumerate(tables["enquiries.csv"], start=1):
        key, language, kind = enquiry["enquiry_id"], enquiry["language"], enquiry["enquiry_type"]
        case_id, received = f"500{number:012d}", datetime.fromisoformat(enquiry["received_at"])
        channel, reference = enquiry["channel"], enquiry["stated_reference"]
        sent = sorted(answers.get(key, []), key=lambda row: row["sent_at"])
        repeated = bool(truth_rows[key]["repeat_of"])
        wording = rng.choice(REPEAT[language] if repeated and rng.random() < 0.5 else bank[kind][language])
        if follow_up_bank and repeated:  # its own random numbers, so that every other message stays the same
            kinds[key], wording = follow_up(random.Random(f"{seed}:{follow_ups}:{key}"), follow_up_bank, language, wording)
        gap, facts = datetime.fromisoformat(sent[0]["sent_at"]) - received if sent else timedelta(0), {}
        # A reference loop needs room before the first real answer, and a written channel.
        asks = channel != "voice" and gap > timedelta(minutes=3) and rng.random() < MISSING_REFERENCE_SHARE
        first = without_reference(wording) if asks else wording.replace("{ref}", reference)
        thread = [(received, "in", None, first, None)]
        if asks:
            thread += [(received + timedelta(seconds=round(gap.total_seconds() * 0.3)), "out", sent[0], rng.choice(ASK_REFERENCE[language]), "clarification"),
                       (received + timedelta(seconds=round(gap.total_seconds() * 0.6)), "in", None, rng.choice(SEND_REFERENCE[language]).replace("{ref}", reference), None)]
        for row in sent:
            facts[row["response_id"]] = worded = reply_text(rng, row)
            if reply_bank and worded[2]:
                facts[row["response_id"]] = worded = varied_reply(
                    random.Random(f"{seed}:{replies}:{row['response_id']}"), row, language, reply_bank, ports[row["shipment_reference"]], channel)
            sent_texts[key, row["sent_at"]] = worded[0]
            thread.append((datetime.fromisoformat(row["sent_at"]), "out", row, *worded[:2]))

        subject = rng.choice(SUBJECTS[language])
        for _, direction, row, _, _ in thread:
            if direction == "out":
                bot = row["actor_type"] == "ai_agent"
                users[row["actor_id"]] = {"Id": row["actor_id"], "UserType": "AutomatedProcess" if bot else "Standard",
                                          "Title": "AI assistant" if bot else "Customer care agent"}
        previous = ""
        for position, (at, direction, row, text, note) in enumerate(thread):
            message_id = f"{case_id}-{position:02d}"
            if channel == "email":
                body = text + (rng.choice(SIGNATURES) if direction == "in" else "\n\nCustomer Care")
                if previous and rng.random() < 0.8:
                    body += "\n\nOn " + thread[position - 1][0].strftime("%d %b %Y at %H:%M") + ", wrote:\n" + previous
                emails.append({"Id": message_id, "ParentId": case_id, "MessageDate": at.isoformat(),
                               "Incoming": str(direction == "in").lower(), "Subject": subject, "TextBody": body,
                               "CreatedById": row["actor_id"] if row else ""})
                previous = "\n".join("> " + line for line in body.splitlines())
            elif channel == "voice" and direction == "out":
                comments.append({"Id": message_id, "ParentId": case_id, "CreatedDate": at.isoformat(), "IsPublished": "false",
                                 "CreatedById": row["actor_id"], "CommentBody": "Call note. Told customer: " + text})
            if direction == "out":
                asked = note == "clarification"
                reply_truth.append({"message_id": f"570{number:012d}#{position}" if channel == "chat" else message_id,
                                    "case_id": case_id, "enquiry_id": key, "channel": channel, "language": language,
                                    "response_id": "" if asked else row["response_id"],
                                    "claimed_status": "" if asked else row["claimed_status"], "claimed_eta": "" if asked else row["claimed_eta"],
                                    "status_text": "" if asked else facts[row["response_id"]][2],
                                    "eta_text": "" if asked else facts[row["response_id"]][3],
                                    "purpose": "clarification" if note == "clarification" else row["purpose"],
                                    "shipment_reference": "" if note == "clarification" else row["shipment_reference"],
                                    "eta_precision": note})
        if channel == "chat":
            # Salesforce keeps the whole chat as one text field with offsets from the start.
            lines = []
            for at, direction, row, text, _ in thread:
                seconds = round((at - received).total_seconds())
                speaker = "Visitor" if direction == "in" else row["actor_id"]
                lines.append(f"( {seconds // 60}m {seconds % 60}s ) {speaker}: " + " ".join(text.split()))
            chats.append({"Id": f"570{number:012d}", "CaseId": case_id, "StartTime": received.isoformat(),
                          "EndTime": thread[-1][0].isoformat(), "Body": "\n".join(lines)})
        cases.append({"Id": case_id, "CaseNumber": f"{number:08d}", "ParentId": "", "AccountId": enquiry["customer_id"],
                      "Subject": subject if channel == "email" else "", "Origin": {"voice": "Phone"}.get(channel, channel.title()),
                      # Phone agents type a short note; written channels keep the text in the message.
                      "Description": ("Customer called: " + first) if channel == "voice" else "",
                      "Reason": "", "Priority": "Medium", "OwnerId": sent[-1]["actor_id"] if sent else "",
                      "Language": language, "CreatedDate": enquiry["received_at"], "ClosedDate": ""})
        enquiry_truth.append({"case_id": case_id, "enquiry_id": key, "channel": channel, "language": language,
                              "enquiry_type": kind, "stated_reference": reference, "reference_missing_at_first": asks,
                              "repeat_wording": "{ref}" in wording and wording in REPEAT[language],
                              **({"typing_mistake": mistakes.get(key, "")} if untidy_numbers else {}),
                              "true_outcome": truth_rows[key]["true_outcome"]})

    if follow_up_bank:
        asked = truth_of_repeats(tables["enquiries.csv"], truth_rows, kinds)
        for row in enquiry_truth:
            row["follow_up"], (row["repeat_contact"], row["true_outcome"]) = kinds.get(row["enquiry_id"], ""), asked[row["enquiry_id"]]
    by_enquiry = {row["enquiry_id"]: row for row in enquiry_truth}
    children = {row["case_id"]: "501" + row["case_id"].split("-")[1].zfill(12) for row in tables["cases.csv"]}
    for number, row in enumerate(tables["cases.csv"], start=len(cases) + 1):
        parent = by_enquiry[case_parent[row["case_id"]]]["case_id"]
        cases.append({"Id": children[row["case_id"]], "CaseNumber": f"{number:08d}", "ParentId": parent,
                      "AccountId": "", "Subject": "", "Origin": "Internal", "Description": "", "Reason": row["reason"],
                      "Priority": row["priority"].title(), "OwnerId": row["owner_id"], "Language": "",
                      "CreatedDate": row["opened_at"], "ClosedDate": row["closed_at"]})
    history = [{"Id": row["history_id"], "CaseId": children[row["case_id"]], "CreatedDate": row["changed_at"],
                "Field": row["field"].title(), "OldValue": row["old_value"], "NewValue": row["new_value"],
                "CreatedById": row["changed_by"]} for row in tables["case_history.csv"]]

    source, truth = out / "source", out / "ground_truth"
    crm = {
        "Account": ([{"Id": r["customer_id"], "BillingCountry": r["country"]} for r in tables["customers.csv"]], ["Id", "BillingCountry"]),
        "Case": (cases, ["Id", "CaseNumber", "ParentId", "AccountId", "Subject", "Description", "Origin", "Reason", "Priority",
                         "OwnerId", "Language", "CreatedDate", "ClosedDate"]),
        "EmailMessage": (emails, ["Id", "ParentId", "MessageDate", "Incoming", "Subject", "TextBody", "CreatedById"]),
        "LiveChatTranscript": (chats, ["Id", "CaseId", "StartTime", "EndTime", "Body"]),
        "CaseComment": (comments, ["Id", "ParentId", "CreatedDate", "IsPublished", "CreatedById", "CommentBody"]),
        "CaseHistory": (history, ["Id", "CaseId", "CreatedDate", "Field", "OldValue", "NewValue", "CreatedById"]),
        "User": (list(users.values()), ["Id", "UserType", "Title"]),
    }
    for name, (rows, fields) in crm.items():
        write_table(source / f"{name}.csv", rows, fields)
    for name in ("shipments.csv", "tracking_events.json"):
        shutil.copyfile(exports / name, source / name)
    metadata = json.loads((exports / "export_metadata.json").read_text(encoding="utf-8"))
    notes = ({key: metadata[key] for key in ("dataset_origin", "study_period", "data_cutoff")}
             | {"tracking_creation_visibility_ref": "synthetic: recorded time is when staff could see the event"})
    if platform:
        case_of = {row["enquiry_id"]: row["case_id"] for row in enquiry_truth}
        _platform_files(exports, source, tables, case_of, children, sent_texts,
                        {row["enquiry_id"]: row["stated_reference"] for row in tables["enquiries.csv"] if row["enquiry_id"] in mistakes})
        notes |= {key: metadata[key] for key in ("billing_timezone", "agent_run_usage_complete") if key in metadata}
        notes["source_completeness"] = {name: "complete" for name in ("agent_runs", "allocations", "rollout_log", "agent_work", "ai_invoice",
                                                                          "ai_invoice_reconciliation")
                                        if name == "ai_invoice_reconciliation"
                                        or any((exports / f"{name}{ending}").is_file() for ending in (".csv", ".json"))}
    (source / "export_notes.json").write_text(json.dumps(notes, indent=2) + "\n", encoding="utf-8", newline="\n")
    write_table(truth / "enquiries.csv", enquiry_truth, list(enquiry_truth[0]))
    write_table(truth / "replies.csv", reply_truth, list(reply_truth[0]))
    return {"cases": len(cases), "emails": len(emails), "chats": len(chats), "call_notes": len(comments), "phrases": phrases}


def _platform_files(exports: Path, source: Path, tables: dict, case_of: dict, children: dict, sent_texts: dict, retyped: dict) -> None:
    """What the AI platform, the work timer and finance hold. No column says what a reply claimed."""
    for name in PLATFORM_FILES:
        if not (exports / name).is_file():
            continue  # an older dataset holds no experiment
        rows = read_table(exports / name)
        if name == "agent_runs.json":
            for run in rows:
                run["response_text"] = sent_texts.get((run["enquiry_id"], run["ended_at"]), run["response_text"])
                for step in run["steps"] if run["enquiry_id"] in retyped else ():
                    if step["tool_name"] == "lookup_shipment":  # the agent looked up the number that the customer gave
                        step["tool_input"] = retyped[run["enquiry_id"]]
                run["enquiry_id"] = case_of[run["enquiry_id"]]
                del run["claimed_status"], run["claimed_eta"]
        elif name == "allocations.csv":
            for number, row in enumerate(rows, start=1):
                row.update(enquiry_id=case_of[row["enquiry_id"]], allocation_id=f"ALLOC-{number:06d}", source_ref=f"synthetic-allocator#{number}")
        if name.endswith(".json"):
            (source / name).write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        else:
            write_table(source / name, rows, list(rows[0]))
    bill = read_table(exports / "ai_invoice.csv")
    write_table(source / "ai_invoice_reconciliation.csv", [
        {**{key: row[key] for key in ("period", "line_item", "currency")}, "expected_amount": row["amount"],
         "approved_by": "synthetic finance", "source_ref": f"synthetic-bill#{number}"} for number, row in enumerate(bill, start=1)],
        ["period", "line_item", "currency", "expected_amount", "approved_by", "source_ref"])
    routing = ("assigned_arm", "assignment_at", "assignment_method")
    if set(routing) <= set(tables["enquiries.csv"][0]):
        write_table(source / "case_routing.csv", [{"enquiry_id": case_of[row["enquiry_id"]], **{key: row[key] for key in routing}}
                                                  for row in tables["enquiries.csv"]], ["enquiry_id", *routing])
    write_table(source / "AgentWork.csv", [
        {"Id": row["work_id"], "WorkItemId": children[row["case_id"]] if row["case_id"] else case_of[row["enquiry_id"]], "UserId": row["agent_id"],
         "AcceptDateTime": row["accepted_at"], "CloseDateTime": row["closed_at"], "ActiveTime": row["active_seconds"], "HandleTime": row["handle_seconds"]}
        for row in read_table(exports / "agent_work.csv")],
        ["Id", "WorkItemId", "UserId", "AcceptDateTime", "CloseDateTime", "ActiveTime", "HandleTime"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--phrases", choices=["dev", "unseen"], default="dev")
    parser.add_argument("--replies", choices=["first", "second"], help="varied replies in the customer's language, from this set")
    parser.add_argument("--platform", action="store_true", help="also write the AI runs, working time, bill and groups")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    print(json.dumps(build(args.dataset, args.out, args.phrases, args.seed, replies=args.replies, platform=args.platform)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
