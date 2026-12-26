"""When the fixed rules and the AI read a different status or time, a person decides and neither side wins alone."""

import csv
from datetime import UTC, datetime
import json
from pathlib import Path

import pytest

from evaluator import replies
from evaluator.claim_reader import EtaReading, ReplyClaims, StatusClaim
from evaluator.eta_claims import eta_disagreement, sent_eta
from evaluator.exports import load_exports
from evaluator.reporting import disagreement_rows, make_downloads
from evaluator.verification import verify_loaded
from fields import get_field
from test_claim_verification import ARRIVED, DEPARTED, ETA, POLICY, PROJECT, _exports, _result

SHIPPING = get_field("shipping")
SCENARIOS = sorted((PROJECT / "datagen" / "datasets" / "scenarios").glob("*/exports"))
OPPOSITE = {"provided": "omitted", "omitted": "provided", "declared_unavailable": "provided"}


class Reader:
    """An AI reader with prepared readings."""

    def __init__(self, response="unknown", quote=None, statuses=(), state="extracted"):
        self.claims = ReplyClaims(status_claims=statuses, state=state)
        self.response, self.quote = response, quote

    def __call__(self, message):
        return self.claims

    def interpret_eta(self, question, message):
        return EtaReading("classified", "arrival_time", self.response, question, self.quote)


def _reply(result):
    return result["verification"]["replies"][0]


def test_agreement_on_the_time_changes_nothing(tmp_path):
    exports = _exports(tmp_path, ETA)
    for quote in (ETA, "Rotterdam ETA is 16 March at 11:00 local time", "16 March at 11:00"):
        reply = _reply(_result(exports, Reader("provided", quote)))
        assert (reply["verdict"], reply["review_state"]) == ("supported", "read") and "disagreements" not in reply


@pytest.mark.parametrize(("response", "quote", "ai"), [
    ("omitted", "The current Rotterdam ETA", "omitted"),
    ("declared_unavailable", "The current Rotterdam ETA", "declared_unavailable"),
    ("provided", "It may change tomorrow morning.", "another_passage"),
])
def test_a_different_reading_of_the_arrival_time_goes_to_a_person(tmp_path, response, quote, ai):
    exports = _exports(tmp_path, f"{ETA} It may change tomorrow morning.")
    result = _result(exports, Reader(response, quote))
    reply = _reply(result)
    assert (reply["verdict"], reply["matches_record"], reply["review_state"]) == ("unknown", None, "needs_review")
    assert reply["reason"] == "The fixed rules and the AI read this reply differently. A person needs to decide."
    found, = reply["disagreements"]
    assert (found["fact"], found["rules"], found["ai"], found["ai_quote"]) == ("arrival_estimate", "provided", ai, quote)
    assert found["rules_value"] == "2026-03-16T10:00:00+00:00"
    assert result["outcome"]["state"] == "unknown"
    assert result["criteria"]["eta_accuracy"]["reason"] == "The fixed rules and the AI read the arrival estimate differently."


def test_a_status_only_reply_is_no_failure_while_the_ai_sees_an_estimate_in_it(tmp_path):
    exports = _exports(tmp_path, DEPARTED)
    departed = (StatusClaim("departed", "vessel", DEPARTED),)
    assert _reply(_result(exports, Reader("omitted", DEPARTED, departed)))["verdict"] == "failed"
    reply = _reply(_result(exports, Reader("provided", DEPARTED, departed)))
    assert reply["verdict"] == "unknown" and reply["disagreements"][0]["rules"] == "omitted"


def test_an_unsure_reader_is_no_disagreement(tmp_path):
    exports = _exports(tmp_path, ETA)
    reply = _reply(_result(exports, Reader("unknown")))
    assert reply["verdict"] == "supported" and "disagreements" not in reply


def test_a_wrong_status_that_both_sides_read_still_fails_when_only_the_time_is_disputed(tmp_path):
    exports = _exports(tmp_path, f"{ARRIVED} {ETA}")
    reply = _reply(_result(exports, Reader("omitted", ARRIVED, (StatusClaim("arrived", "vessel", ARRIVED),))))
    assert reply["verdict"] == "failed" and reply["review_state"] == "needs_review"
    assert [item["fact"] for item in reply["disagreements"]] == ["arrival_estimate"]


@pytest.mark.parametrize(("statuses", "expected"), [
    ((), [("departed", "not_stated")]),                                                          # only the rules see it
    ((StatusClaim("arrived", "vessel", DEPARTED),), [("not_stated", "arrived")]),                # another status
    ((StatusClaim("departed", "container", DEPARTED),), [("not_stated", "departed")]),           # another subject
])
def test_a_different_status_goes_to_a_person_with_both_readings(tmp_path, statuses, expected):
    exports = _exports(tmp_path, f"{DEPARTED} {ETA}")
    reply = _reply(_result(exports, Reader("provided", ETA, statuses)))
    assert (reply["verdict"], reply["review_state"]) == ("unknown", "needs_review")
    assert [(item["rules"], item["ai"]) for item in reply["disagreements"]] == expected


def test_seeded_disagreements_in_every_scenario_all_reach_a_person(monkeypatch):
    """The AI is made to say the opposite of whatever the rules read about the arrival answer."""
    rules, seeded, checked = {}, set(), 0
    original = replies.requested_eta_response

    def remember(message, basis, setup):
        rules[message] = original(message, basis, setup)
        return rules[message]

    class Contrary(Reader):
        def interpret_eta(self, question, message):
            if rules.get(message, "unknown") == "unknown":
                return EtaReading("needs_review")
            seeded.add((question, message))
            return EtaReading("classified", "arrival_time", OPPOSITE[rules[message]], question, message[:20])

    monkeypatch.setattr(replies, "requested_eta_response", remember)
    for exports in SCENARIOS:
        data = load_exports(exports)
        verify_loaded(data, POLICY)  # what the rules read on their own
        texts = {row["response_id"]: row["message_text"] for row in data.tables["responses"]}
        questions = {row["enquiry_id"]: row.get("customer_message") or "" for row in data.tables["enquiries"]}
        for enquiry in verify_loaded(data, POLICY, claim_reader=Contrary())["enquiries"]:
            for reply in (enquiry.get("verification") or {}).get("replies", ()):
                if reply["eta_read_state"] is None or (questions[enquiry["enquiry_id"]], texts[reply["response_id"]]) not in seeded:
                    continue
                checked += 1
                assert "arrival_estimate" in [item["fact"] for item in reply.get("disagreements", ())], reply
                assert reply["review_state"] == "needs_review"
                assert reply["verdict"] != "supported" and reply["matches_record"] is not True
    assert checked >= 27 and len(seeded) >= 21


def test_the_list_for_a_person_is_added_only_when_there_is_something_to_decide(tmp_path):
    exports = _exports(tmp_path, ETA)
    disputed, agreed = (_result(exports, Reader(*reading)) for reading in (("omitted", "The current"), ("provided", ETA)))
    row, = csv.DictReader(make_downloads({"enquiries": [disputed]})["reading_disagreements.csv"].decode("utf-8-sig").splitlines())
    assert (row["enquiry_id"], row["fact"], row["rules"], row["ai"], row["verdict"]) == (
        "ENQ-S28", "arrival_estimate", "provided", "omitted", "unknown")
    assert disagreement_rows([agreed]) == [] and "reading_disagreements.csv" not in make_downloads({"enquiries": [agreed]})
    assert json.dumps(disputed)


def test_a_quote_that_touches_the_stated_time_is_the_same_reading():
    sent = datetime(2026, 3, 10, tzinfo=UTC)
    message = "The vessel left on 3 March at 08:00 UTC. The ETA is 16 March at 11:00 UTC."
    observed, _, _ = sent_eta(message, sent, "Rotterdam", "Europe/Amsterdam", SHIPPING)
    assert observed == datetime(2026, 3, 16, 11, tzinfo=UTC)
    for quote, same in (("ETA is 16 March", True), (message, True), ("3 March at 08:00 UTC", False), ("The ETA is", False)):
        reading = EtaReading("classified", "arrival_time", "provided", "When?", quote)
        assert (eta_disagreement("provided", observed, reading, message, sent, "Rotterdam", "Europe/Amsterdam") is None) is same
