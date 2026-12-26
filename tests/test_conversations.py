"""Whole conversations: every message once, in order, and nothing changes when none are supplied."""

import csv
import json
from pathlib import Path
import shutil

import pytest

from datagen.crm_export import build
from evaluator.analysis import analyze_exports
from evaluator.conversations import read_conversations
from evaluator.exports import load_exports
from evaluator.verification import verify_loaded
from pilot.approval import approve_exports, read_approval
from pilot.salesforce import convert, split_chat
from validation.public_conversations import convert as convert_public


PROJECT = Path(__file__).resolve().parents[1]
TINY = PROJECT / "datagen" / "datasets" / "tiny"
POLICY = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
FIELDS = ["message_id", "conversation_id", "sent_at", "sender_side", "sender_kind", "sender_id", "message_text"]
ONE = ["M1", "C1", "2026-01-01T10:00:00+00:00", "customer", "", "P1", "Where is it?"]
TWO = ["M2", "C1", "2026-01-01T10:05:00+00:00", "company", "ai_agent", "bot", "It has departed."]


def _rows(path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _load(tmp_path, *messages, header=FIELDS, metadata=None):
    exports = tmp_path / "exports"
    exports.mkdir()
    with (exports / "messages.csv").open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([header, *messages])
    (exports / "export_metadata.json").write_text(json.dumps(
        {"data_cutoff": "2026-01-31T00:00:00+00:00", **(metadata or {})}), encoding="utf-8")
    return load_exports(exports)


def _changed(row, **values):
    return [values.get(name, value) for name, value in zip(FIELDS, row)]


# ---------------------------------------------------------------- the loader


def test_messages_come_back_in_time_order_and_ties_keep_the_file_order(tmp_path):
    later = [_changed(TWO, message_id=f"M{n}", message_text=str(n)) for n in (11, 10, 9)]
    found = read_conversations(_load(tmp_path, *later, ONE)).by_id["C1"]
    assert [message.message_id for message in found] == ["M1", "M11", "M10", "M9"]
    assert found[0].kind is None and found[1].kind == "ai_agent"
    assert found[0].ref == "messages.csv#M1"


@pytest.mark.parametrize(("bad", "reason"), [
    (_changed(TWO, sent_at="yesterday"), "message_time_unreadable"),
    (_changed(TWO, sender_side="supplier"), "sender_not_recognized"),
    (_changed(TWO, sender_kind="robot"), "sender_not_recognized"),
    (_changed(TWO, message_id=""), "message_without_id"),
    (_changed(ONE, message_text="Another text for the same ID"), "message_versions_disagree_or_malformed"),
])
def test_a_conversation_with_an_unusable_message_is_set_aside_whole(tmp_path, bad, reason):
    result = read_conversations(_load(tmp_path, ONE, bad, _changed(ONE, message_id="M9", conversation_id="C2")))
    assert result.set_aside == {"C1": reason}
    assert list(result.by_id) == ["C2"]


def test_duplicates_count_once_and_messages_after_the_cutoff_are_not_seen(tmp_path):
    result = read_conversations(_load(tmp_path, ONE, ONE, _changed(TWO, sent_at="2026-02-01T00:00:00+00:00")))
    assert [message.message_id for message in result.by_id["C1"]] == ["M1"]


def test_an_unnamed_sender_kind_is_unknown_not_guessed(tmp_path):
    found = read_conversations(_load(tmp_path, ONE, _changed(TWO, sender_kind=""))).by_id["C1"]
    assert found[1].kind == "unknown"


def test_no_file_is_normal_but_a_declared_missing_file_is_reported(tmp_path):
    shutil.copytree(TINY / "exports", tmp_path / "exports")
    data = load_exports(tmp_path / "exports")
    assert not read_conversations(data).supplied and "messages.csv" not in data.files
    path = tmp_path / "exports" / "export_metadata.json"
    metadata = json.loads(path.read_text(encoding="utf-8")) | {"source_completeness": {"messages": "complete"}}
    path.write_text(json.dumps(metadata), encoding="utf-8")
    assert {"table": "messages", "code": "missing_file", "detail": "messages.csv"} in load_exports(path.parent).issues


# ---------------------------------------------------------------- the CRM converter


@pytest.fixture(scope="module")
def crm(tmp_path_factory):
    folder = tmp_path_factory.mktemp("crm")
    build(TINY, folder)
    return folder, convert(folder / "source", folder / "exports")


def test_every_crm_message_is_present_once_and_in_order(crm):
    folder, report = crm
    expected = {row["Id"] for row in _rows(folder / "source" / "EmailMessage.csv")}
    for row in _rows(folder / "source" / "LiveChatTranscript.csv"):
        expected |= {f"{row['Id']}#{number}" for number in range(len(split_chat(row)))}
    written = [row["message_id"] for row in _rows(folder / "exports" / "messages.csv")]
    assert len(written) == len(set(written)) == report["messages"] and set(written) == expected
    result = read_conversations(load_exports(folder / "exports"))
    assert not result.set_aside and sum(map(len, result.by_id.values())) == len(expected)
    assert all(a.at <= b.at for thread in result.by_id.values() for a, b in zip(thread, thread[1:]))


def test_later_customer_messages_are_kept_and_agree_with_the_judged_replies(crm):
    folder, _ = crm
    threads = read_conversations(load_exports(folder / "exports")).by_id
    assert any(sum(message.side == "customer" for message in thread) > 1 for thread in threads.values())
    by_id = {message.message_id: message for thread in threads.values() for message in thread}
    for reply in _rows(folder / "exports" / "responses.csv"):
        message = by_id[reply["response_id"]]
        assert (message.text, message.at.isoformat(), message.kind) == (
            reply["message_text"], reply["sent_at"], reply["actor_type"])


def test_the_messages_file_does_not_change_any_verdict(crm, tmp_path):
    folder, _ = crm
    shutil.copytree(folder / "exports", tmp_path / "exports")
    (tmp_path / "exports" / "messages.csv").unlink()
    judge = lambda path: verify_loaded(load_exports(path), POLICY)["enquiries"]  # noqa: E731
    assert judge(folder / "exports") == judge(tmp_path / "exports")


def test_the_approval_and_the_analysis_cover_the_messages_file(crm, tmp_path):
    folder, report = crm
    approved = approve_exports(folder / "exports", tmp_path, reviewer="Test reviewer", note="Checked for this test.")
    approved = Path(approved["exports_path"])
    assert "messages.csv" in read_approval(approved)["input_files"]
    files = analyze_exports(approved, POLICY, {"bootstrap_resamples": 100})["input_quality"]["files"]
    listed, = [item for item in files if item["table"] == "messages"]
    assert (listed["status"], listed["input_rows"], listed["issue_count"]) == ("loaded", report["messages"], 0)


def test_chat_lines_in_the_same_second_stay_in_order_and_child_case_mail_is_kept(tmp_path):
    build(TINY, tmp_path)
    source = tmp_path / "source"
    chats, cases = _rows(source / "LiveChatTranscript.csv"), _rows(source / "Case.csv")
    chats[0]["Body"] = "\n".join(["( 1s ) Visitor: Where is it?", *(f"( 2s ) Visitor: line {n}" for n in range(12))])
    child = next(row for row in cases if row["ParentId"])
    emails = _rows(source / "EmailMessage.csv")
    emails += [{**emails[0], "Id": "childmail", "ParentId": child["Id"]}, {**emails[0], "Id": "orphan", "ParentId": "gone"}]
    for name, rows in (("LiveChatTranscript", chats), ("EmailMessage", emails)):
        with (source / f"{name}.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    report = convert(source, tmp_path / "exports")
    data = load_exports(tmp_path / "exports")
    threads = read_conversations(data).by_id
    assert [m.text for m in threads[chats[0]["CaseId"]]][1:] == [f"line {n}" for n in range(12)]
    assert "childmail" in {message.message_id for message in threads[child["ParentId"]]}
    assert {"record": "gone", "reason": "messages_without_a_customer_case"} in report["issues"]
    assert data.completeness_state("messages") == "partial"


# ---------------------------------------------------------------- the public set (invented rows)


def test_public_threads_become_conversations_and_unclear_ones_are_counted(tmp_path):
    day = "Tue Oct 31 22:{:02d}:00 +0000 2017"
    posts = [
        ("1", "77", "True", day.format(1), "Has flight 12 left?", ""), ("2", "Delta", "False", day.format(2), "Yes.", "1.0"),
        ("3", "77", "True", day.format(3), "When does it land?", "2.0"),
        ("4", "78", "True", day.format(1), "Hello", ""), ("5", "79", "True", day.format(2), "Me too", "4"),
        ("6", "Delta", "False", day.format(3), "Hi", "5"),
        ("7", "Delta", "False", day.format(4), "Sorry to hear that", "999"),
        ("8", "Delta", "False", day.format(4), "We are open", ""), ("9", "80", "True", day.format(5), "ok", "8"),
    ]
    source = tmp_path / "twcs.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([["tweet_id", "author_id", "inbound", "created_at", "text", "in_response_to_tweet_id"], *posts])
    totals = convert_public(source, tmp_path / "out", ("Delta",))["Delta"]
    assert totals == {"conversations": 1, "messages": 3, "set aside": {
        "several customers": 1, "first message is not in the set": 1, "company wrote first": 1}}
    data = load_exports(tmp_path / "out" / "Delta" / "exports")
    thread = read_conversations(data).by_id["1"]
    assert [(m.side, m.kind, m.text) for m in thread] == [
        ("customer", None, "Has flight 12 left?"), ("company", "unknown", "Yes."), ("customer", None, "When does it land?")]
    assert data.metadata["field"] == "airline"


def test_public_rows_are_never_written_inside_the_repository(tmp_path):
    with pytest.raises(ValueError, match="outside the repository"):
        convert_public(tmp_path / "twcs.csv", PROJECT / "validation" / "rows", ("Delta",))
