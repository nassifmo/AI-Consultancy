"""Results that messages alone can give, each with its unknown part.

usage: python -m evaluator --exports <exports> --conversations --ollama-model <model> --output-dir runs
The bundle holds customer words (review.csv), so keep it on the team's machines and out of the repository.

Three things stay apart: did a reply deal with the request (from messages), was it true (needs records) and
did it solve the problem (needs both). The last two are reported as not checkable here, never guessed.

A message that the reader is unsure about counts as unknown. It may hold a request or not, so it widens the
bounds of every rate and never moves the rate itself.
"""

from collections import Counter
from datetime import timedelta
from hashlib import sha256
from html import escape
from pathlib import Path

from fields import setup_for

from . import conversation_rules as rules
from .analysis import _intake_provenance, _provenance
from .conversation_reader import PROMPT_VERSION, ConversationReader, summary
from .conversations import read_conversations
from .data_level import data_statement
from .exports import load_exports
from .metrics import _assessable_rate, _duration
from .reporting import (_csv, _data_statement_html, _html_table, _json, format_measure, html_page,
                        publish_bundle)

FOLLOW_UP_DAYS = 7
READINGS_FILE = "conversation_answers.jsonl"  # kept beside the bundles; holds customer words
HANDLING = {
    "answered": "Answered (the answer may still be wrong)",
    "moves_to_private": "Moved to a private channel, out of our sight",
    "sends_elsewhere": "Sent to someone else",
    "asks_details": "Asked for details, no answer seen after that",
    "none": "Only an apology, thanks or greeting",
    "no_reply": "No reply",
}
SENDERS = {"ai_agent": "AI agent", "human": "Person", "unknown": "Unknown sender"}
QUESTIONS = {
    "asks": "Does the customer ask for something?", "topic": "What is it about?", "reply": "What did the reply do?",
    "again": "Did the customer come back to the same issue?", "promise": "Does the reply promise something?",
    "contradiction": "Do two replies contradict each other?",
}
REASONS = {
    "only_the_rules_see_a_request": "Only the wording rules see a request.",
    "only_the_ai_sees_a_request": "Only the AI sees a request.",
    "topics_differ": "The wording rules and the AI name different topics.",
    "only_the_rules_see_an_action": "Only the wording rules see an action.",
    "only_the_ai_sees_an_action": "Only the AI sees this action.",
    "quote_is_not_an_answer": "The quoted words are an apology or a question, not an answer.",
    "only_the_rules_see_a_promise": "Only the wording rules see a promise.",
    "only_the_ai_sees_a_promise": "Only the AI sees a promise.",
    "only_the_rules_see_a_repeat": "Only the wording rules see a repeat.",
    "only_the_ai_sees_a_repeat": "Only the AI sees a repeat.",
    "possible_contradiction": "The AI sees a contradiction. No rule can confirm it.",
    "quote_not_in_message": "The words quoted by the AI are not in the message.",
    "no_text": "The message has no text.",
    "text_too_long": "The text is too long to read whole.",
}
NOT_CHECKABLE = (
    ("Whether each reply was true", "Messages do not show it. It needs the tracking history or another record."),
    ("Whether the problem was solved", "Messages do not show it. It needs records and the case history."),
    ("Whether a promise was kept", "A later message shows only that the company wrote again."),
)
REVIEW_FIELDS = ("conversation_id", "messages", "question", "why", "rule_words", "ai_answer", "ai_quote",
                 "earlier_quote", "text")


def _handling(message, settled):
    """(outcome or None, the answer when there is one). An open request near the data cutoff can still change."""
    for reply in message.replies:
        if reply.did.state == "accepted" and reply.did.value == "gives_answer":
            return "answered", reply
    if any(reply.did.state != "accepted" for reply in message.replies):
        return None, None
    values = {reply.did.value for reply in message.replies}
    outcome = next(value for value in HANDLING if value in values)
    final = settled or outcome in {"moves_to_private", "sends_elsewhere"}
    return (outcome if final else None), None


def _rows(conversations, readings, cutoff, follow_up):
    """One row per customer message, company reply and conversation. None means unknown."""
    messages, turns, talks = [], [], []
    for reading in readings:
        talk = conversations[reading.conversation_id]
        by_ref = {message.ref: message for message in talk}
        sender = {turn.refs[0]: turn.sender for turn in reading.company}

        first = next((message for message in talk if message.side == "customer"), None)
        if first is not None:
            reply = next((message for message in talk[talk.index(first):] if message.side == "company"), None)
            talks.append({"root_enquiry_id": reading.conversation_id,
                          "no_reply": False if reply else True if first.at + follow_up <= cutoff else None,
                          "seconds": (reply.at - first.at).total_seconds() if reply else None})
        for item in reading.customer:
            asks = None if item.asks.state != "accepted" else item.asks.value != "none"
            row = {"root_enquiry_id": item.ref, "asks": asks, "topic": None, "handling": None, "again": None,
                   "answer_seconds": None, "first_sender": None}
            if asks:
                at = by_ref[item.ref].at
                settled = at + follow_up <= cutoff
                row["topic"] = item.topic.value if item.topic.state == "accepted" else None
                row["handling"], answer = _handling(item, settled)
                if row["handling"] == "answered":
                    row["answer_seconds"] = (by_ref[answer.refs[0]].at - at).total_seconds()
                row["again"] = ("not_applicable" if item.again is None else None if item.again.state != "accepted"
                                or (item.again.value == "no" and not settled) else item.again.value)
                row["first_sender"] = sender.get(item.replies[0].refs[0]) if item.replies[0].refs else None
            messages.append(row)
        for item in reading.company:
            made = None if item.promise.state != "accepted" else item.promise.value == "yes"
            sent, follow = by_ref[item.refs[-1]].at, None
            if made:
                if any(message.side == "company" and sent < message.at <= sent + follow_up for message in talk):
                    follow = "later_message"
                elif sent + follow_up <= cutoff and not any(rules.moves_to_private(by_ref[ref].text) for ref in item.refs):
                    follow = "none"
            turns.append({"root_enquiry_id": item.refs[0], "promise": made, "follow": follow})
    return messages, turns, talks


def _rate(key, label, rows, field, value, basis, window):
    record = _assessable_rate(key, rows, field, basis=basis, window=window, true_value=value)
    return {**record, "label": label}


def conversation_results(data, found, readings, reader, *, follow_up_days=FOLLOW_UP_DAYS, intake_audit=None):
    """Every result with its evidence IDs, the list for a person and what cannot be checked."""
    setup, window = setup_for(data), {"basis": "conversation", "follow_up_days": follow_up_days}
    messages, turns, talks = _rows(found.by_id, readings, data.cutoff, timedelta(days=follow_up_days))
    requests = [row for row in messages if row["asks"] is not False]  # includes messages that may be requests
    promises = [row for row in turns if row["promise"] is not False]
    replied = [row for row in requests if row["asks"] is None or row["handling"] != "no_reply"]

    def rate(*arguments):
        return _rate(*arguments, window)

    per_request = "Customer messages that ask for something"
    measures = {
        "requests": [rate("request_rate", "Customer messages that ask for something", messages, "asks", True,
                          "All customer messages")],
        "topics": [rate(f"topic_{name}", f"{name.capitalize()}: {topic.description}", requests, "topic", name, per_request)
                   for name, topic in setup.topics.items()],
        "handling": [rate(f"handling_{name}", label, requests, "handling", name, per_request)
                     for name, label in HANDLING.items()],
        "waiting": [
            rate("no_reply_rate", "Conversations that got no reply at all", talks, "no_reply", True,
                 f"Conversations with a customer message; unknown when it came less than {follow_up_days} days before "
                 "the end of the data"),
            {**_duration("first_reply_minutes", [row for row in talks if row["no_reply"] is False], "seconds",
                         window=window, basis="Conversations that got a reply"),
             "label": "Time to the first reply of any kind"},
            {**_duration("answer_minutes", [row for row in requests if row["handling"] == "answered"], "answer_seconds",
                         window=window, basis="Requests that got an answer"), "label": "Time from a request to its answer"}],
        "again": [rate("asked_again_rate", "Customer came back to the same issue after a reply", replied, "again", "yes",
                       "Requests with a reply, except where it asked for details")],
        "promises": [
            rate("promise_rate", "Replies that promise something for later", turns, "promise", True, "All replies"),
            rate("promise_without_message_rate", f"Promises with no later message within {follow_up_days} days", promises,
                 "follow", "none", "Replies that promise something; unknown when the talk moved to a private channel")],
    }
    by_sender = []
    for kind, label in SENDERS.items():
        group = [row for row in requests if row["asks"] and row["first_sender"] == kind]
        if group:
            by_sender.append({"sender": kind, "label": label, "requests": len(group), "measures": [
                rate(f"{kind}_answered", "Answered", group, "handling", "answered", "Requests first replied to by this sender"),
                rate(f"{kind}_private", "Moved to a private channel", group, "handling", "moves_to_private",
                     "Requests first replied to by this sender"),
                rate(f"{kind}_again", "Customer came back", group, "again", "yes", "Requests first replied to by this sender")]})

    review = _review(found.by_id, readings)
    checked = [turn.contradiction for reading in readings for turn in reading.company if turn.contradiction]
    findings = sha256(repr(list(readings)).encode("utf-8")).hexdigest()
    limitations = [
        "This describes what the messages say. It does not show that a reply was true or that a problem was solved.",
        "The local model can misread a message. Its accuracy on this company's messages is not measured yet.",
        "\"Answered\" rests on the model and its exact quote. No wording rule can confirm it.",
        "A customer who returns in another conversation or channel is not seen as coming back.",
        "Waiting times are clock time, with nights and weekends included.",
        "Differences between senders are not causes: an AI agent and a person may get different requests.",
    ]
    if found.set_aside:
        limitations.append(f"{len(found.set_aside):,} conversations were set aside because a message could not be read "
                           "or placed.")
    if data.metadata.get("dataset_origin") == "synthetic":
        limitations.append("Synthetic conversations represent a simulated workflow.")
    return {
        "schema_version": "1.0",
        "run_provenance": _provenance(data, {"version": PROMPT_VERSION}, {"follow_up_days": follow_up_days}, {
            "provider": reader.provider, "model": reader.model, "prompt_version": PROMPT_VERSION,
            "findings_sha256": findings}, intake_audit),
        "data_statement": data_statement(data),
        "scope": {"field": setup.name, "conversations": len(readings), "set_aside": dict(Counter(found.set_aside.values())),
                  "customer_messages": len(messages), "replies": len(turns), "study_period": data.metadata.get("study_period"),
                  "data_cutoff": data.cutoff.isoformat(), "dataset_origin": data.metadata.get("dataset_origin", "unconfirmed")},
        "measures": measures, "by_first_sender": by_sender,
        "contradictions": {"replies_compared": len(checked), "for_a_person": sum(item.state == "review" for item in checked),
                           "unread": sum(item.state == "unread" for item in checked)},
        "not_checkable": [{"result": name, "reason": reason} for name, reason in NOT_CHECKABLE],
        "review": review, "reading_summary": summary(readings), "limitations": limitations,
    }


def _review(conversations, readings):
    """What a person decides: both readings, their quotes and the text.

    A reading that is unsure only because of another unclear message is left out; deciding that message settles it.
    """
    rows = []

    def add(reading, talk, refs, question, item):
        if item is not None and item.state == "review" and item.reason in REASONS:
            rows.append({"conversation_id": reading.conversation_id, "messages": " ".join(refs),
                         "question": QUESTIONS[question], "why": REASONS[item.reason], "rule_words": item.rule_quote,
                         "ai_answer": item.ai_value, "ai_quote": item.ai_quote, "earlier_quote": item.earlier_quote,
                         "text": "\n".join(talk[ref] for ref in refs)})

    for reading in readings:
        talk = {message.ref: message.text for message in conversations[reading.conversation_id]}
        for message in reading.customer:
            add(reading, talk, (message.ref,), "asks", message.asks)
            add(reading, talk, (message.ref,), "topic", message.topic)
            for reply in message.replies:
                add(reading, talk, (message.ref, *reply.refs), "reply", reply.did)
            add(reading, talk, (message.ref,), "again", message.again)
        for turn in reading.company:
            add(reading, talk, turn.refs, "promise", turn.promise)
            add(reading, talk, turn.refs, "contradiction", turn.contradiction)
    return rows


# ---------------------------------------------------------------- report


def _measure_table(records):
    def row(item):
        shown = format_measure(item["value"], item["unit"])
        counted, span = f"{item['denominator']:,}", ""
        if item["numerator"] is not None:
            counted = f"{item['numerator']:,} of {counted}"
            span = " to ".join(format_measure(bound, item["unit"]) for bound in item["bounds"] or ())
        elif item["value"] is not None:
            shown += f"; 90% within {format_measure(item['p90'], item['unit'])}"
        return item["label"], shown, span, counted, f"{item['unknown']:,}", item["basis"]

    return _html_table(("Measure", "Result", "Could be, with the unknown ones", "Counted", "Unknown", "Basis"),
                       map(row, records))


def conversation_html(result):
    """Counts only. Customer words stay in ``review.csv``."""
    scope, measures = result["scope"], result["measures"]
    origin = "Synthetic demonstration" if scope["dataset_origin"] == "synthetic" else "Imported exports"
    titles = (("requests", "Requests"), ("topics", "What customers write about"), ("handling", "How each request was handled"),
              ("waiting", "Waiting time (median)"), ("again", "Customers who came back"), ("promises", "Promises"))
    sections = "".join(f"<h2>{title}</h2><div class=\"table\">{_measure_table(measures[key])}</div>" for key, title in titles)
    senders = _html_table(("First reply by", "Requests", "Answered", "Moved to private", "Customer came back"), [
        (group["label"], f"{group['requests']:,}", *(
            f"{format_measure(item['value'], item['unit'])}"
            + (f" ({item['unknown']:,} unknown)" if item["unknown"] else "") for item in group["measures"]))
        for group in result["by_first_sender"]]) if result["by_first_sender"] else "<p>No request got a reply.</p>"
    conflict = result["contradictions"]
    limits = "".join(f"<li>{escape(item)}</li>" for item in result["limitations"])
    return html_page("What the messages show", f"""<p><strong>{origin}</strong></p>
<p>{scope['conversations']:,} conversations, {scope['customer_messages']:,} customer messages, {scope['replies']:,} replies.
Field {escape(scope['field'])}. Run {escape(result['run_provenance']['run_id'])}.</p>
{_data_statement_html(result['data_statement'])}
<h2>Not checkable from messages</h2>
<div class="table">{_html_table(('Result', 'Why'), [(item['result'], item['reason']) for item in result['not_checkable']])}</div>
<p>In every table below, unknown messages are left out of the result. The third column shows how far they could move it.
It is not a sampling interval.</p>
{sections}
<h2>By who replied first</h2>
<div class="table">{senders}</div>
<h2>For a person to decide</h2>
<p>{len(result['review']):,} readings need a decision; they are in review.csv. The replies of a conversation were compared
{conflict['replies_compared']:,} times. {conflict['for_a_person']:,} possible contradictions are on that list. They are not
counted as errors.</p>
<h2>Limits of the evidence</h2><ul>{limits}</ul>""")


def write_conversation_bundle(output_dir, result):
    rows = [{**item, "group": group} for group, items in result["measures"].items() for item in items]
    rows += [{**item, "group": f"first reply by {group['label']}"} for group in result["by_first_sender"]
             for item in group["measures"]]
    fields = ("group", "label", "value", "unit", "numerator", "denominator", "assessable", "unknown", "coverage", "bounds",
              "basis", "reason")
    return publish_bundle(output_dir, {
        "conversation_results.json": _json({key: value for key, value in result.items() if key != "review"}),
        "conversation_results.csv": _csv([{key: row.get(key) for key in fields} for row in rows], fields),
        "review.csv": _csv(result["review"], REVIEW_FIELDS),
        "summary.html": conversation_html(result).encode("utf-8"),
    }, result)


def run_conversations(exports, output_dir, model, *, max_reads=None):
    """Read an approved export's conversations and publish the bundle. A stopped run continues from its saved answers."""
    from pilot.approval import audit_for_evaluation

    output, project = Path(output_dir).resolve(), Path(__file__).resolve().parents[1]
    if output.is_relative_to(project) and not output.is_relative_to(project / "runs"):
        raise ValueError("The results hold customer words. Write them to runs/ or outside the code folder.")
    audit = audit_for_evaluation(exports)
    data = load_exports(exports, analysis=True, require_approval=True)
    audit = _intake_provenance(data, audit)
    found = read_conversations(data)
    if not found.by_id:
        raise ValueError("The export has no readable conversations (messages.csv).")
    if data.cutoff is None:
        raise ValueError("The export needs a data cutoff.")
    output.mkdir(parents=True, exist_ok=True)
    limit = {} if max_reads is None else {"max_reads": max_reads}
    reader = ConversationReader(model, setup=setup_for(data), saved=output / READINGS_FILE, **limit)
    if problem := reader.check_ready():
        raise ValueError(f"The local AI reader cannot run. {problem}")
    readings = [reader.read(name, messages) for name, messages in found.by_id.items()]
    result = conversation_results(data, found, readings, reader, intake_audit=audit)
    path = write_conversation_bundle(output, result)
    return {"model_calls": reader.reads, "from_saved": reader.cache_hits, "failures": dict(reader.failures),
            "not_read": reader.skipped_reads, "readings": result["reading_summary"], "for_a_person": len(result["review"])}, path
