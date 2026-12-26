"""Results from messages alone, against eight conversations worked out by hand."""

import csv
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys

import pytest

import evaluator.__main__ as command
from evaluator import conversation_results as results
from evaluator.analysis import analyze_exports
from evaluator.conversation_reader import ConversationReader
from evaluator.reporting import make_downloads
from fields import get_field
from pilot.__main__ import main as pilot
from pilot.inspection import inspect_exports

FIELDS = ["message_id", "conversation_id", "sent_at", "sender_side", "sender_kind", "sender_id", "message_text"]
AI, HUMAN, UNKNOWN = "ai_agent", "human", ""
START = datetime(2026, 1, 1, 10, tzinfo=UTC)

# (minutes after the start, who, text). "C" is the customer; anything else is the kind of company sender.
TALKS = {
    "A": [(0, "C", "Is my flight delayed?"), (5, AI, "It leaves at 7:45 from gate B."), (9, "C", "Thanks!")],
    "B": [(0, "C", "Where is my bag?"), (60, HUMAN, "Please send us a direct message.")],
    "C": [(0, "C", "Is my flight cancelled?"), (10, AI, "Sorry to hear that."),
          (40, "C", "Still waiting. Is my flight cancelled?"), (100, AI, "It is cancelled.")],
    "D": [(0, "C", "Can I change my seat?")],
    "E": [(29 * 1440, "C", "Where is my bag now?")],  # one day before the end of the data
    "F": [(0, "C", "My bag is damaged."), (20, UNKNOWN, "We will call you back tomorrow.")],
    "G": [(0, "C", "When does my flight leave?"), (30, AI, "It leaves at 9. We will send an update."),
          (35, "C", "OK, thanks"), (50, AI, "Your flight was cancelled yesterday.")],
    "H": [(0, "C", "Great job leaving me here"), (1, HUMAN, "Sorry!")],
}

# What the model says about each message; everything not listed is "nothing there".
REQUESTS = {
    "Is my flight delayed?": ("question", "delay"), "Where is my bag?": ("question", "baggage"),
    "Is my flight cancelled?": ("question", "delay"), "Still waiting. Is my flight cancelled?": ("question", "delay"),
    "Can I change my seat?": ("request", "booking"), "Where is my bag now?": ("question", "baggage"),
    "My bag is damaged.": ("problem", "baggage"), "When does my flight leave?": ("question", "status"),
    "Great job leaving me here": ("problem", "other"),
}
REPLIES = {
    "It leaves at 7:45 from gate B.": "gives_answer", "Please send us a direct message.": "moves_to_private",
    "It is cancelled.": "gives_answer", "It leaves at 9. We will send an update.": "gives_answer",
}
PROMISES = {"We will call you back tomorrow.", "It leaves at 9. We will send an update."}


def _model(name, message):
    text = message.rsplit(":\n", 1)[-1]
    if name == "request":
        kind = REQUESTS.get(text, ("none", ""))[0]
        return {"kind": kind, "quote": "" if kind == "none" else text}
    if name == "topic":
        return {"topic": REQUESTS[text][1], "quote": text}
    if name == "reply":
        action = REPLIES.get(text, "none")
        return {"action": action, "quote": "" if action == "none" else text}
    if name == "promise":
        return {"promises": text in PROMISES, "quote": text if text in PROMISES else ""}
    if name == "again":
        return {"same_issue": text.startswith("Still"), "quote": text}
    different = "cancelled yesterday" in text
    return {"contradicts": different, "quote": text, "earlier_quote": "It leaves at 9."}


class FakeModel(ConversationReader):
    """The real reader without Ollama."""

    answer = staticmethod(_model)

    def check_ready(self):
        return None

    def _ready(self):
        return True

    def _structured_chat(self, message, prompt, schema, *, num_predict):
        name = next(name for name, question in self.questions.items() if question[0] == prompt)
        return json.dumps(self.answer(name, message))


def _exports(folder, talks=TALKS, **metadata):
    exports = folder / "exports"
    exports.mkdir(parents=True)
    with (exports / "messages.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        for name, lines in talks.items():
            for number, (minutes, who, text) in enumerate(lines, 1):
                writer.writerow([f"{name}{number}", name, (START + timedelta(minutes=minutes)).isoformat(),
                                 "customer" if who == "C" else "company", "" if who == "C" else who, "", text])
    (exports / "export_metadata.json").write_text(json.dumps({
        "field": "airline", "data_cutoff": "2026-01-31T10:00:00+00:00", "dataset_origin": "synthetic",
        "study_period": ["2026-01-01T00:00:00+00:00", "2026-01-31T00:00:00+00:00"],
        "source_completeness": {"messages": "complete"}, **metadata}), encoding="utf-8")
    return exports


def _approved(exports, folder, capsys):
    pilot(["approve", "--source", str(exports), "--output", str(folder), "--reviewer", "Tester", "--note", "Test data"])
    return json.loads(capsys.readouterr().out)["exports_path"]


def _run(monkeypatch, capsys, *arguments, reader=FakeModel):
    monkeypatch.setattr(results, "ConversationReader", reader)
    monkeypatch.setattr(sys, "argv", ["evaluator", *map(str, arguments)])
    assert command.main() == 0
    printed = capsys.readouterr()
    return json.loads(printed.out), Path(printed.err.strip().splitlines()[-1])


@pytest.fixture
def bundle(tmp_path, monkeypatch, capsys):
    approved = _approved(_exports(tmp_path / "company"), tmp_path / "approved", capsys)
    printed, path = _run(monkeypatch, capsys, "--exports", approved, "--conversations", "--ollama-model", "local-test",
                         "--output-dir", tmp_path / "out")
    return printed, path, json.loads((path / "conversation_results.json").read_text(encoding="utf-8"))


def _measure(result, key):
    return next(item for group in result["measures"].values() for item in group if item["key"] == key)


def _ids(items):
    return {item.rsplit("#", 1)[-1] for item in items}


def test_each_rate_matches_the_count_made_by_hand(bundle):
    _, _, result = bundle
    counted = {key: (_measure(result, key)["numerator"], _measure(result, key)["denominator"], _measure(result, key)["unknown"])
               for key in ("request_rate", "topic_delay", "topic_baggage", "topic_booking", "topic_status", "topic_other",
                           "handling_answered", "handling_moves_to_private", "handling_none", "handling_no_reply",
                           "handling_asks_details", "no_reply_rate", "asked_again_rate", "promise_rate",
                           "promise_without_message_rate")}
    assert counted == {
        "request_rate": (8, 10, 1),       # H1 is unclear; A3 and G3 are thanks
        "topic_delay": (3, 8, 1), "topic_baggage": (3, 8, 1), "topic_booking": (1, 8, 1), "topic_status": (1, 8, 1),
        "topic_other": (0, 8, 1),
        "handling_answered": (3, 7, 2),   # A1, C3 and G1; unknown: E1 may still get a reply, H1 may be no request
        "handling_moves_to_private": (1, 7, 2), "handling_none": (2, 7, 2), "handling_no_reply": (1, 7, 2),
        "handling_asks_details": (0, 7, 2),
        "no_reply_rate": (1, 7, 1),       # D; unknown: E
        "asked_again_rate": (1, 6, 1),    # C1
        "promise_rate": (2, 8, 0),        # F2 and G2
        "promise_without_message_rate": (1, 2, 0),
    }
    answered = _measure(result, "handling_answered")
    assert answered["bounds"] == [3 / 9, 5 / 9] and answered["bounds_kind"] == "missing_evidence"
    assert _ids(answered["numerator_ids"]) == {"A1", "C3", "G1"} and _ids(answered["unknown_ids"]) == {"E1", "H1"}
    assert _ids(_measure(result, "asked_again_rate")["numerator_ids"]) == {"C1"}
    assert _ids(_measure(result, "promise_without_message_rate")["numerator_ids"]) == {"F2"}


def test_waiting_times_are_medians_of_what_was_seen(bundle):
    _, _, result = bundle
    first, answer = _measure(result, "first_reply_minutes"), _measure(result, "answer_minutes")
    assert (first["value"], first["observed"]) == (15, 6)     # 1, 5, 10, 20, 30, 60
    assert (answer["value"], answer["observed"]) == (30, 3)   # 5, 30, 60


def test_senders_are_shown_apart_only_where_known(bundle):
    _, _, result = bundle
    groups = {group["sender"]: (group["requests"], *(item["numerator"] for item in group["measures"]))
              for group in result["by_first_sender"]}
    assert groups == {"ai_agent": (4, 3, 0, 1), "human": (1, 0, 1, 0), "unknown": (1, 0, 0, 0)}


def test_truth_and_solution_are_not_checkable_and_contradictions_wait_for_a_person(bundle):
    printed, path, result = bundle
    assert [item["result"] for item in result["not_checkable"]] == [
        "Whether each reply was true", "Whether the problem was solved", "Whether a promise was kept"]
    assert result["data_statement"]["level"] == "messages"
    assert result["contradictions"] == {"replies_compared": 1, "for_a_person": 1, "unread": 0}
    with (path / "review.csv").open(encoding="utf-8-sig", newline="") as stream:
        review = list(csv.DictReader(stream))
    assert [(row["conversation_id"], row["question"]) for row in review] == [
        ("G", results.QUESTIONS["contradiction"]), ("H", results.QUESTIONS["asks"])]
    assert (review[0]["earlier_quote"], review[0]["ai_quote"]) == ("It leaves at 9.", "Your flight was cancelled yesterday.")
    assert printed["for_a_person"] == 2 and printed["not_read"] == 0


def test_customer_words_stay_in_the_review_list_and_the_saved_answers(bundle):
    printed, path, _ = bundle
    shared = json.dumps(printed) + "".join((path / name).read_text(encoding="utf-8-sig") for name in (
        "summary.html", "conversation_results.json", "conversation_results.csv", "manifest.json"))
    assert not [text for lines in TALKS.values() for _, _, text in lines if text in shared]
    assert "Not checkable from messages" in shared and (path.parent / results.READINGS_FILE).exists()


def test_a_second_run_uses_the_saved_answers_and_gives_the_same_bundle(tmp_path, monkeypatch, capsys):
    approved = _approved(_exports(tmp_path / "company"), tmp_path / "approved", capsys)
    arguments = ("--exports", approved, "--conversations", "--ollama-model", "local-test", "--output-dir", tmp_path / "out")
    first, path = _run(monkeypatch, capsys, *arguments)
    again, same = _run(monkeypatch, capsys, *arguments)
    assert path == same and first["model_calls"] > 0 and again["model_calls"] == 0


def test_a_model_that_answers_nothing_leaves_everything_unknown(tmp_path, monkeypatch, capsys):
    class Silent(FakeModel):
        answer = staticmethod(lambda name, message: {})

    approved = _approved(_exports(tmp_path / "company"), tmp_path / "approved", capsys)
    printed, path = _run(monkeypatch, capsys, "--exports", approved, "--conversations", "--ollama-model", "local-test",
                         "--output-dir", tmp_path / "out", reader=Silent)
    result = json.loads((path / "conversation_results.json").read_text(encoding="utf-8"))
    for key in ("request_rate", "handling_answered", "asked_again_rate", "promise_rate"):
        item = _measure(result, key)
        assert item["value"] is None and item["bounds"] == [0, 1] and item["unknown"] == item["population"] > 0
    assert _measure(result, "first_reply_minutes")["value"] == 15, "times need no model"
    assert printed["for_a_person"] == 0 and "Unavailable" in (path / "summary.html").read_text(encoding="utf-8")


def _one(tmp_path, monkeypatch, capsys, *lines):
    approved = _approved(_exports(tmp_path / "company", {"X": lines}), tmp_path / "approved", capsys)
    _, path = _run(monkeypatch, capsys, "--exports", approved, "--conversations", "--ollama-model", "local-test",
                   "--output-dir", tmp_path / "out")
    return json.loads((path / "conversation_results.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("lines", "counted"), [
    # sent one day before the end of the data: a later message may still come
    ([(29 * 1440, AI, "We will call you back tomorrow.")], (0, 0, 1)),
    # the talk moves to a private channel, where we cannot see it
    ([(0, AI, "We will call you back tomorrow."), (0, AI, "Please send us a direct message.")], (0, 0, 1)),
    # the next message comes after eight days
    ([(0, AI, "We will call you back tomorrow."), (5, "C", "Thanks!"), (8 * 1440, AI, "Hello")], (1, 1, 0)),
    ([(0, AI, "We will call you back tomorrow."), (5, "C", "Thanks!"), (6 * 1440, AI, "Hello")], (0, 1, 0)),
])
def test_a_promise_counts_as_silent_only_when_we_could_have_seen_a_message(tmp_path, monkeypatch, capsys, lines, counted):
    # Both company lines at minute 0 are one reply, so the model is asked about the joined text.
    joined = "\n".join(text for minutes, who, text in lines if who == AI and minutes in (0, 29 * 1440))
    monkeypatch.setitem(globals(), "PROMISES", {joined, joined.split("\n")[-1], *PROMISES})
    item = _measure(_one(tmp_path, monkeypatch, capsys, *lines), "promise_without_message_rate")
    assert (item["numerator"], item["denominator"], item["unknown"]) == counted


def test_a_customer_near_the_end_of_the_data_may_still_come_back(tmp_path, monkeypatch, capsys):
    late = 29 * 1440
    result = _one(tmp_path, monkeypatch, capsys, (late, "C", "Is my flight delayed?"), (late + 5, AI, "It leaves at 7:45 from gate B."))
    assert _measure(result, "handling_answered")["numerator"] == 1, "an answer is final"
    assert _measure(result, "asked_again_rate")["unknown"] == 1


def test_an_export_with_messages_alone_can_be_approved_but_not_analysed_as_enquiries(tmp_path, capsys):
    exports = _exports(tmp_path / "company")
    assert inspect_exports(exports)["blocking_reasons"] == []
    approved = _approved(exports, tmp_path / "approved", capsys)
    policy = json.loads((Path(command.__file__).with_name("policy.json")).read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="--conversations"):
        analyze_exports(approved, policy)


def test_neither_enquiries_nor_readable_conversations_is_still_refused(tmp_path, capsys):
    exports = _exports(tmp_path / "company", {})
    assert "readable conversation" in inspect_exports(exports)["blocking_reasons"][0]
    with pytest.raises(SystemExit):
        pilot(["approve", "--source", str(exports), "--output", str(tmp_path / "approved"), "--reviewer", "T", "--note", "T"])
    (exports / "messages.csv").unlink()
    with pytest.raises(SystemExit):
        pilot(["approve", "--source", str(exports), "--output", str(tmp_path / "approved"), "--reviewer", "T", "--note", "T"])
    assert "enquiries.csv or messages.csv" in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [
    ["--conversations", "--exports", "x"],
    ["--conversations", "--exports", "x", "--ollama-model", "m", "--output-dir", "o", "--analyze"],
    ["--conversations", "--exports", "x", "--ollama-model", "m", "--output-dir", "o", "--claim-provider", "openai"],
])
def test_the_command_needs_a_local_model_and_runs_alone(arguments, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["evaluator", *arguments])
    with pytest.raises(SystemExit):
        command.main()
    assert "--conversations" in capsys.readouterr().err


def test_unapproved_files_and_tracked_folders_are_refused(tmp_path, monkeypatch, capsys):
    exports = _exports(tmp_path / "company")
    inside = Path(__file__).resolve().parent / "conversation_output"
    for target, message in ((tmp_path / "out", "reviewed and approved"), (inside, "outside the code folder")):
        monkeypatch.setattr(sys, "argv", ["evaluator", "--exports", str(exports), "--conversations", "--ollama-model", "m",
                                          "--output-dir", str(target)])
        with pytest.raises(SystemExit):
            command.main()
        assert message in capsys.readouterr().err and not target.exists()


def test_every_review_reason_and_topic_has_plain_words():
    source = Path(results.__file__).with_name("conversation_reader.py").read_text(encoding="utf-8")
    used = {part.split('"')[1] for part in source.split('Reading("review", None, ')[1:] if part.startswith('"')}
    waiting_for_another_message = {"unclear_message_in_between", "next_message_is_unclear"}
    assert used - waiting_for_another_message <= results.REASONS.keys()
    assert not waiting_for_another_message & results.REASONS.keys()
    assert all(topic.description for topic in get_field("airline").topics.values())


def test_the_shipment_report_keeps_its_page(tmp_path):
    page = make_downloads({"limitations": ["One & two"]})["summary.html"].decode("utf-8")
    assert page.startswith("<!doctype html>") and page.count("<h1>Shipment AI value evaluation</h1>") == 1
    assert "One &amp; two" in page and page.endswith("</html>\n")
