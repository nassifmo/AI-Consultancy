"""Turn a generated dataset into files shaped like a Salesforce Service Cloud export.

    python -m datagen.crm_export --dataset datagen/datasets/tiny --out <folder> [--phrases unseen]

`<folder>/source` holds what a company could send: Account, Case, EmailMessage, LiveChatTranscript,
CaseComment, CaseHistory and User from the CRM, plus shipments and tracking from the tracking system.
There is no enquiry type, reply purpose, claimed status or claimed ETA column.
`<folder>/ground_truth` holds the answers, for scoring only.

Facts (shipments, tracking, reply content, times) come unchanged from the generated dataset.
Only the wording, the record layout and the reference loop below are added:
some customers forget their reference, the first reply asks for it, and the customer then sends it.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
import random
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
DATE_ONLY_SHARE = 0.10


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


def without_reference(text: str) -> str:
    """Drop the reference and the words that only introduce it."""
    for lead in ("booking number ", "booking ", "container number ", "container ", "shipment ", "ref ", "réservation ",
                 "conteneur ", "الحجز رقم ", "الحاوية رقم ", ""):
        if lead + "{ref}" in text:
            keep = {"container ": "container", "shipment ": "shipment", "conteneur ": "conteneur"}.get(lead, "")
            return " ".join(text.replace(lead + "{ref}", keep).split())
    return text


def reply_text(rng: random.Random, row: dict) -> tuple[str, str]:
    """Word a reply from its recorded facts. Returns the text and how precisely it gives the ETA."""
    text = row["message_text"]
    reference, status = row["shipment_reference"], row["claimed_status"]
    if not reference or not text.startswith("Shipment "):
        return text, "as_generated"
    lead = rng.choice(["Hello, ", "Thank you for your message. ", "Dear customer, ", ""])
    if row["purpose"] == "correction":
        lead += rng.choice(["Please disregard our previous message. ", "Correction to our earlier reply: ", ""])
    body = f"{lead}Shipment {reference} {STATUS_WORDS.get(status, 'is booked')}."
    if not row["claimed_eta"]:
        return body + rng.choice([" The estimated arrival is not yet available.", " Estimated arrival: not yet available."]), "unavailable"
    eta = datetime.fromisoformat(row["claimed_eta"])
    if rng.random() < DATE_ONLY_SHARE:
        return body + f" The ETA is {eta:%d %b %Y}.", "date_only"
    return body + rng.choice([f" Estimated arrival: {eta:%d %b %Y %H:%M} UTC.", f" The ETA is {eta:%d %B %Y at %H:%M} UTC.",
                              f" The current ETA is {eta:%d %b %Y %H:%M} UTC."]), "exact"


def build(dataset: Path, out: Path, phrases: str = "dev", seed: int = 7) -> dict:
    rng, bank = random.Random(f"{seed}:{phrases}"), load_phrases(phrases)
    exports = dataset / "exports"
    tables = {name: read_table(exports / name) for name in
              ("customers.csv", "enquiries.csv", "responses.csv", "cases.csv", "case_history.csv")}
    replies: dict[str, list[dict]] = {}
    for row in tables["responses.csv"]:
        replies.setdefault(row["enquiry_id"], []).append(row)
    truth_rows = {row["enquiry_id"]: row for row in read_table(dataset / "ground_truth" / "true_outcome.csv")}
    case_parent = {row["case_id"]: row["enquiry_id"] for row in tables["cases.csv"]}

    cases, emails, chats, comments, users, enquiry_truth, reply_truth = [], [], [], [], {}, [], []
    for number, enquiry in enumerate(tables["enquiries.csv"], start=1):
        key, language, kind = enquiry["enquiry_id"], enquiry["language"], enquiry["enquiry_type"]
        case_id, received = f"500{number:012d}", datetime.fromisoformat(enquiry["received_at"])
        channel, reference = enquiry["channel"], enquiry["stated_reference"]
        sent = sorted(replies.get(key, []), key=lambda row: row["sent_at"])
        repeated = bool(truth_rows[key]["repeat_of"])
        wording = rng.choice(REPEAT[language] if repeated and rng.random() < 0.5 else bank[kind][language])
        gap = datetime.fromisoformat(sent[0]["sent_at"]) - received if sent else timedelta(0)
        # A reference loop needs room before the first real answer, and a written channel.
        asks = channel != "voice" and gap > timedelta(minutes=3) and rng.random() < MISSING_REFERENCE_SHARE
        first = without_reference(wording) if asks else wording.replace("{ref}", reference)
        thread = [(received, "in", None, first, None)]
        if asks:
            thread += [(received + timedelta(seconds=round(gap.total_seconds() * 0.3)), "out", sent[0], rng.choice(ASK_REFERENCE[language]), "clarification"),
                       (received + timedelta(seconds=round(gap.total_seconds() * 0.6)), "in", None, rng.choice(SEND_REFERENCE[language]).replace("{ref}", reference), None)]
        for row in sent:
            text, precision = reply_text(rng, row)
            thread.append((datetime.fromisoformat(row["sent_at"]), "out", row, text, precision))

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
                reply_truth.append({"message_id": message_id, "case_id": case_id, "enquiry_id": key, "channel": channel,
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
                              "true_outcome": truth_rows[key]["true_outcome"]})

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
    (source / "export_notes.json").write_text(json.dumps(
        {key: metadata[key] for key in ("dataset_origin", "study_period", "data_cutoff")}
        | {"tracking_creation_visibility_ref": "synthetic: recorded time is when staff could see the event"},
        indent=2) + "\n", encoding="utf-8", newline="\n")
    write_table(truth / "enquiries.csv", enquiry_truth, list(enquiry_truth[0]))
    write_table(truth / "replies.csv", reply_truth, list(reply_truth[0]))
    return {"cases": len(cases), "emails": len(emails), "chats": len(chats), "call_notes": len(comments), "phrases": phrases}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--phrases", choices=["dev", "unseen"], default="dev")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    print(json.dumps(build(args.dataset, args.out, args.phrases, args.seed)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
