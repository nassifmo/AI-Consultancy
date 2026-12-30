"""The CRM-shaped export and its conversion back into evaluator exports."""

import csv
import json
from pathlib import Path

import pytest

from datagen.crm_export import build
from evaluator.exports import NOT_JUDGED
from pilot.crm_labels import classify_enquiry, classify_reply
from pilot.salesforce import References, convert, own_text, split_chat
from pilot.topic_reader import TopicReader

TINY = Path(__file__).resolve().parents[1] / "datagen" / "datasets" / "tiny"


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def crm(tmp_path_factory):
    folder = tmp_path_factory.mktemp("crm")
    build(TINY, folder)
    return folder, convert(folder / "source", folder / "exports")


def test_source_files_hold_no_answers(crm):
    folder, _ = crm
    columns = {name.lower() for path in (folder / "source").glob("*.csv") for name in rows(path)[0]}
    assert not columns & {"enquiry_type", "purpose", "claimed_status", "claimed_eta", "true_outcome", "stated_reference"}


def test_every_customer_case_is_in_the_export_and_the_ones_not_judged_are_listed_with_a_reason(crm):
    folder, report = crm
    truth = {row["case_id"] for row in rows(folder / "ground_truth" / "enquiries.csv")}
    kinds = {row["enquiry_id"]: row["enquiry_type"] for row in rows(folder / "exports" / "enquiries.csv")}
    listed = {row["case_id"] for row in report["review"]}
    assert set(kinds) == truth and {case for case, kind in kinds.items() if kind == NOT_JUDGED} == listed
    assert listed and all(row["reason"] for row in report["review"])
    assert report["customer_cases"] == len(truth) == report["converted"] + report["needs_review"]


def test_phone_cases_are_never_treated_as_sent_replies(crm):
    folder, _ = crm
    phone = {row["case_id"] for row in rows(folder / "ground_truth" / "enquiries.csv") if row["channel"] == "voice"}
    assert phone and not phone & {row["enquiry_id"] for row in rows(folder / "exports" / "responses.csv")}


def test_late_reference_counts_only_from_when_it_was_sent(crm):
    folder, _ = crm
    truth = {row["case_id"]: row for row in rows(folder / "ground_truth" / "enquiries.csv")}
    late = [row for row in rows(folder / "exports" / "enquiries.csv")
            if truth[row["enquiry_id"]]["reference_missing_at_first"] == "True"]
    assert late
    for row in late:
        assert row["stated_reference"] == "" and row["reference_confirmed_at"] > row["received_at"]
        assert row["confirmed_reference"] == truth[row["enquiry_id"]]["stated_reference"]


def test_answer_folders_are_refused(crm, tmp_path):
    folder, _ = crm
    with pytest.raises(ValueError, match="answer"):
        convert(folder / "ground_truth", tmp_path / "out")


def test_unknown_reply_senders_are_kept_as_unknown(tmp_path):
    build(TINY, tmp_path)
    path = tmp_path / "source" / "User.csv"
    path.write_text("Id,UserType,Title\n", encoding="utf-8")
    report = convert(tmp_path / "source", tmp_path / "exports")
    assert report["converted"] > 0 and set(report["reply_senders"]) == {"unknown:not_stated"}


def test_quoted_history_and_signature_are_dropped():
    body = "Where is BKG1?\n\nBest regards,\nAnna\n\nOn 02 Jan 2026 at 10:00, wrote:\n> it has arrived"
    assert own_text(body) == "Where is BKG1?"
    assert own_text("> only quoted") == ""


def test_chat_without_time_stamps_is_an_error():
    with pytest.raises(ValueError):
        split_chat({"StartTime": "2026-01-01T00:00:00+00:00", "Body": "Visitor: hello"})


def test_mistyped_reference_is_kept_as_written():
    refs = References([{"booking_ref": "BKG000100001", "bl_ref": "", "container_refs": "SYNU0000014"}])
    assert refs.find("where is bkg000100009?") == ["BKG000100009"]
    assert refs.bookings(refs.find("BKG000100001 / SYNU0000014")) == {"BKG000100001"}


@pytest.mark.parametrize("text, expected", [
    ("where is BKG000100001", "status"), ("BKG000100001 is delayed, why?", "delay"),
    ("please send the invoice", "documents"), ("I want to cancel", "other"),
    ("the container is late and I also want a refund", None), ("hello", None),
])
def test_enquiry_topics(text, expected):
    assert classify_enquiry(text).value == expected


def test_reply_purposes():
    place = dict(states_facts=True, answered_before=False, answered_by_ai=False, by_human=True, open_case=False)
    assert classify_reply("It has departed.", **place).value == "answer"
    assert classify_reply("Please send your booking number?", **(place | {"states_facts": False})).value == "clarification"
    assert classify_reply("Please disregard our previous message.", **(place | {"answered_before": True})).value == "correction"
    assert classify_reply("It has arrived.", **(place | {"answered_before": True, "open_case": True})).value == "case_update"


@pytest.mark.parametrize("answer, expected", [
    ({"topic": "delay", "quote": "two weeks and nothing"}, ("delay", "local_reader")),
    ({"topic": "delay", "quote": "invented words"}, (None, "reader_quote_not_in_message")),
    ({"topic": "unclear", "quote": ""}, (None, "reader_unclear")),
])
def test_reader_label_needs_a_verbatim_quote(monkeypatch, answer, expected):
    reader = TopicReader("local-model")
    monkeypatch.setattr(reader, "_ready", lambda: True)
    monkeypatch.setattr(reader, "_structured_chat", lambda *args, **kwargs: json.dumps(answer))
    label = reader.classify("two weeks and nothing, come on")
    assert (label.value, label.reason) == expected
