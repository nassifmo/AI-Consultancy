"""What the supplied data can and cannot show, and what only the company can tell us.

The levels follow ``docs/COMPANY_DATA_PROFILE.md``: messages only, 1 (minimum), 2 (comparison) and
3 (value). Each level needs everything in the levels before it. A result is listed on its own needs,
so one missing file removes the results that depend on it and nothing else.

This describes the data. It judges no reply, and "can show" does not mean that a result is good.
"""

from collections import Counter

from fields import setup_for

from .conversations import read_conversations
from .exports import ALL_TABLES
from .senders import KNOWN_KINDS
from .tracking import Tracking

LEVELS = (
    ("messages", "Messages only", ("requests", "replies")),
    ("1", "Level 1, minimum", ("cases", "references", "history")),
    ("2", "Level 2, comparison", ("senders", "versions", "dates")),
    ("3", "Level 3, value", ("work", "ai_cost", "hourly_cost")),
)
_CORRECT = ("requests", "replies", "references", "history")
RESULTS = (
    ("handling", "What customers asked and how each reply dealt with it", ("requests", "replies")),
    ("speed", "How long customers waited for a reply", ("requests", "replies")),
    ("correct", "Whether each reply was correct when it was sent", _CORRECT),
    ("solved", "Whether the problem was solved", (*_CORRECT, "cases")),
    ("ai_human", "AI replies apart from human replies", ("requests", "replies", "senders")),
    ("versions", "Differences between AI versions (a cause needs a random split)",
     (*_CORRECT, "senders", "versions", "dates")),
    ("cost", "Cost per solved enquiry and released staff time",
     (*_CORRECT, "cases", "senders", "work", "ai_cost", "hourly_cost")),
)
ACCOUNTS_SHOWN = 10


def _present(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _names(tables):
    return [ALL_TABLES[table][0] for table in tables]


def _need(label, tables, usable, total, *, incomplete=None, gap=None):
    if not usable:
        status, reason = "missing", gap or ("No usable record." if total else "Not supplied.")
    elif usable < total:
        status, reason = "partly", gap or f"Usable for {usable:,} of {total:,}."
    elif incomplete:
        status, reason = "partly", incomplete
    else:
        status, reason = "available", None
    return {"label": label, "files": tables, "status": status, "usable": usable, "total": total, "reason": reason}


def _company_messages(data, conversations):
    """(sender kind, account) of each company message, from the replies or else the conversations."""
    if data.tables.get("responses"):
        return [(row.get("actor_type"), row.get("actor_id")) for row in data.tables["responses"]]
    return [(message.kind, message.sender_id) for messages in conversations.by_id.values()
            for message in messages if message.side == "company"]


def _needs(data, item, conversations, senders):
    tables = data.tables
    enquiries, responses = tables.get("enquiries", ()), tables.get("responses", ())
    tracking = Tracking(data)

    def coverage(*names):
        """None when every file is confirmed complete, otherwise what is wrong."""
        open_files = [name for name in names if not data.is_complete(name)]
        if not open_files:
            return None
        known = all(data.completeness_state(name) == "partial" for name in open_files)
        return "The file leaves some records out." if known else "Not confirmed to be complete."

    def table_need(label, table, usable):
        return _need(label, _names([table]), sum(map(usable, tables.get(table, ()))), len(tables.get(table, ())),
                     incomplete=coverage(table))

    spoken = [message for messages in conversations.by_id.values() for message in messages]
    if enquiries or not conversations.supplied:
        requests = table_need("Customer requests", "enquiries", lambda row: (
            (_present(row.get("customer_message")) or _present(row.get("enquiry_type")))
            and data.time("enquiries", row.get("received_at")) is not None))
    else:
        asked = [message for message in spoken if message.side == "customer"]
        requests = _need("Customer requests", _names(["messages"]), sum(bool(message.text) for message in asked),
                         len(asked), incomplete=coverage("messages"))
    if responses or not conversations.supplied:
        replies = table_need("Replies with their text and time", "responses", lambda row: (
            _present(row.get("message_text")) and data.time("responses", row.get("sent_at")) is not None))
    else:
        said = [message for message in spoken if message.side == "company"]
        replies = _need("Replies with their text and time", _names(["messages"]),
                        sum(bool(message.text) for message in said), len(said), incomplete=coverage("messages"))

    # A company may have had no case at all, so an empty file that was read is an answer.
    case_files = ("cases", "case_history")
    read = [table for table in case_files if data.files.get(ALL_TABLES[table][0], {}).get("status")
            in {"loaded", "partially_valid"}]
    cases = _need("Cases and their history", _names(case_files), len(read) if "cases" in read else 0,
                  len(case_files),
                  incomplete=coverage(*case_files),
                  gap="Not supplied." if not read else "Not supplied: " + ", ".join(
                      _names(table for table in case_files if table not in read)) + ".")

    linked = sum(tracking.for_request(row, data.cutoff) is not None for row in enquiries) if data.cutoff else 0
    references = _need(f"Link from a request to its {item}", _names(["enquiries", "shipments"]), linked, len(enquiries),
                       incomplete=coverage("shipments"))
    events = [event for group in tracking.events.values() for event in group]
    seen = sum(event.available is not None for event in events)
    history = _need("Tracking history with the time each update could be seen", _names(["tracking_events"]),
                    seen, len(events), incomplete=coverage("tracking_events"),
                    gap="The company has not said when each update could be seen." if events and not seen else None)

    known = sum(kind in KNOWN_KINDS for kind, _ in senders)
    used = "responses" if responses or not conversations.supplied else "messages"
    rates = data.cost_parameters or {}
    assigned = sum(_present(row.get("assigned_arm")) and data.time("enquiries", row.get("assignment_at")) is not None
                   for row in enquiries)
    if assigned:
        dates = _need("Which version handled each request, or release dates", _names(["enquiries"]), assigned,
                      len(enquiries), incomplete=coverage("enquiries"))
    else:
        dates = table_need("Which version handled each request, or release dates", "rollout_log",
                           lambda row: _present(row.get("date")) and _present(row.get("agent_version")))
    return {
        "requests": requests, "replies": replies, "cases": cases, "references": references, "history": history,
        "senders": _need("Who wrote each reply, AI or human", _names([used]), known, len(senders)),
        "versions": table_need("AI version of each run", "agent_runs", lambda row: _present(row.get("agent_version"))),
        "dates": dates,
        "work": table_need("Staff time per enquiry", "agent_work", lambda row: _present(row.get("active_seconds"))),
        "ai_cost": table_need("AI bill", "ai_invoice", lambda row: _present(row.get("amount"))),
        "hourly_cost": _need("One average staff cost per hour", ["cost_parameters.json"],
                             int(_present(rates.get("labor_rate_per_hour"))), 1, gap="Not supplied."),
    }


def _questions(data, needs, senders):
    events = needs["history"]["total"]
    if not events:
        times = ("Do you keep past tracking updates with the time each was recorded, or only the latest status?",
                 "No tracking history was supplied.", "Supply tracking_events.json.")
    else:
        times = ("When could your staff or AI see each tracking update: at its recorded time, or later?",
                 f"{needs['history']['usable']:,} of {events:,} updates have a confirmed time.",
                 "If at its recorded time, name your confirmation in tracking_creation_visibility_ref. If later, add "
                 "event_available_datetime to each update. If only the latest status is kept, past replies cannot be checked.")
    supplied = [table for table, (filename, _) in ALL_TABLES.items()
                if data.files.get(filename, {}).get("status") in {"loaded", "partially_valid"}]
    # "partial" is an answer: the company knows that records are left out.
    unsure = [ALL_TABLES[table][0] for table in supplied
              if not data.is_complete(table) and data.completeness_state(table) != "partial"]
    unknown = [account for kind, account in senders if kind not in KNOWN_KINDS]
    accounts = [name for name, _ in Counter(filter(_present, unknown)).most_common()]
    named = ", ".join(accounts[:ACCOUNTS_SHOWN]) + (f" and {len(accounts) - ACCOUNTS_SHOWN:,} more"
                                                    if len(accounts) > ACCOUNTS_SHOWN else "")
    listed = [
        ("tracking_times", *times, not events or needs["history"]["usable"] < events, ["correct", "solved"]),
        ("complete_files", "Which files hold every record of the study period, and which leave some out?",
         f"Not confirmed: {', '.join(unsure)}." if unsure else "Every supplied file is answered for.",
         "Give complete or partial for each file in source_completeness.", bool(unsure), []),
        ("ai_accounts", "Which accounts belong to an AI agent, and which to a person?",
         "No company message was supplied." if not senders else
         f"The sender of {len(unknown):,} of {len(senders):,} company messages is unknown."
         + (f" Accounts: {named}." if named else ""),
         "List each account as ai_agent or human in sender_accounts.", not senders or bool(unknown), ["ai_human"]),
    ]
    return [{"id": key, "question": question, "found": found, "how_to_answer": how,
             "status": "open" if is_open else "answered", "needed_for": needed}
            for key, question, found, how, is_open, needed in listed]


def data_statement(data):
    """The level reached, each result with what holds it back, and the questions for the company.

    Load the exports with ``analysis=True``; otherwise the cost and release files count as not supplied.
    """
    conversations = read_conversations(data)
    senders = _company_messages(data, conversations)
    needs = _needs(data, setup_for(data).item, conversations, senders)

    level, title, partial = "none", "No usable messages", []
    for key, name, required in LEVELS:
        if any(needs[need]["status"] == "missing" for need in required):
            break
        level, title = key, name
        partial += [needs[need] for need in required if needs[need]["status"] == "partly"]

    results = []
    for key, name, required in RESULTS:
        gaps = [need for need in required if needs[need]["status"] != "available"]
        missing = [need for need in gaps if needs[need]["status"] == "missing"]
        reasons = {}  # reason -> what it applies to; once something is missing, the partial gaps do not matter
        for need in missing or gaps:
            reasons.setdefault(needs[need]["reason"], []).append(needs[need]["label"])
        results.append({"id": key, "result": name, "status": "no" if missing else "partly" if gaps else "yes",
                        "held_back_by": [f"{'; '.join(labels)}: {reason}" for reason, labels in reasons.items()]})
    results.append({"id": "cash", "result": "Cash saved", "status": "no",
                    "held_back_by": ["Released staff time is not cash. This needs spending records, which we do not request."]})
    notes = []
    weakest = min(partial, key=lambda need: need["usable"] / need["total"], default=None)
    if weakest and weakest["usable"] < weakest["total"]:
        notes.append(f"Weakest part of this level: {weakest['label']}. {weakest['reason']}")
    if conversations.set_aside:
        notes.append(f"{len(conversations.set_aside):,} conversations are set aside because a message in them "
                     "could not be read or placed.")
    if level == "messages":
        notes.append("Messages alone show how requests were handled, not whether a reply was true.")
    return {"schema_version": "1.0", "level": level, "level_title": title + (" (partly)" if partial else ""),
            "partly": bool(partial), "results": results, "notes": notes,
            "needs": [{"id": key, **need, "blocks": [name for _, name, required in RESULTS if key in required]
                       if need["status"] == "missing" else []} for key, need in needs.items()],
            "questions": _questions(data, needs, senders)}
