"""Short questions about each sentence of a reply, and what the records say about the answers."""

import csv
import json

import pytest

from evaluator.claim_reader import EtaReading, OllamaClaimReader, ReplyClaims
from evaluator.company_criteria import criteria_sha256, load_criteria, policy_for
from evaluator.sentence_reader import EXPECTED, HAPPENED, NONE, OTHER_STEP, OTHER_TIME, UNSURE, Questions, read_sentences, sentences
from evaluator.stated_times import stated_times
from evaluator.verification import verify_exports
from fields import get_field
from test_claim_verification import POLICY, PROJECT, _declare_company_scenario, _exports, _read, _write
from pilot.approval import approve_exports

SETUP = get_field()
# In scenario S28 the ship left on 1 March and is expected in Rotterdam on 16 March, 10:00 UTC. The reply is of 9 March.
GONE, DUE = "She is riding the waves now.", "Look out for her on 16 March 2026 at 10:00 UTC."


class Listed:
    """Answers from a list: words of the sentence -> (status, what its time stands for).

    ``refuses``: the second answer is no. ``empty``: sentences that say nothing about the shipment, for the third question.
    """

    max_reads = 100

    def __init__(self, known, *, refuses=(), empty=(), question="other", claims=ReplyClaims()):
        self.known, self.refuses, self.empty, self.question, self.claims, self.asked = known, refuses, empty, question, claims, []

    def __call__(self, message):
        return self.claims

    def interpret_eta(self, question, message):
        return EtaReading(intent=self.question, request_quote=question)

    def short_answer(self, question, sentence, original):
        self.asked.append((question.kind, sentence))
        words = next((words for words in self.known if words in original), None)
        status, time = self.known.get(words, (NONE, OTHER_TIME))
        if question.kind in {"nothing", "only_asks"}:
            return "yes" if words in self.empty else "no"
        if question.kind.startswith("confirm"):
            return "no" if words in self.refuses else "yes"
        return status if question.kind == "status" else time


def _checked(tmp_path, message, reader, *, events=None, policy=POLICY):
    """The result for one reply, checked against the records of a company."""
    exports = _exports(tmp_path, message)
    _declare_company_scenario(exports)
    if events:
        path = exports / "tracking_events.json"
        path.write_text(json.dumps(events(json.loads(path.read_text(encoding="utf-8")))), encoding="utf-8")
    approved = approve_exports(exports, tmp_path / "approved", reviewer="Test reviewer", note="Reviewed the synthetic evidence fixture.")["exports_path"]
    result, = verify_exports(approved, policy, claim_reader=reader)["enquiries"]
    return result


def _state(result, check):
    return result["criteria"].get(check, {}).get("status")


# ---------------------------------------------------------------- one sentence, one question


def test_a_reply_is_split_into_sentences_and_a_time_stays_whole():
    text = "Hello,\nIt left at 10:00 a.m. UTC on 5 March 2026. All good? نعم؟ Yes"
    times = stated_times(text, _sent())
    assert [text[start:end] for start, end in sentences(text, times)] == ["Hello,", "It left at 10:00 a.m. UTC on 5 March 2026.", "All good?", "نعم؟", "Yes"]
    wrapped = "This line of an e-mail is long enough to be wrapped by the program\nand goes on here.\nNext one."
    assert len(sentences(wrapped)) == 2
    assert sentences(" \n--\n") == []
    headed = "Correction to our last reply:\n\nIt sails.\nRegards:"
    assert [headed[start:end] for start, end in sentences(headed)] == ["Correction to our last reply:\n\nIt sails.", "Regards:"]


def _sent():
    from datetime import datetime
    return datetime.fromisoformat("2026-03-06T12:00:00+00:00")


def test_the_ai_sees_roles_instead_of_references_places_and_times():
    message = "BKG000001 left Port Said on 5 March 2026 at 10:00 UTC, next stop Marseille, then Beirut by 9 March."
    reader = Listed({"left": ("departed", HAPPENED)})
    read_sentences(reader, message, stated_times(message, _sent()), SETUP, references=["BKG000001"],
                   places={"Port Said": "port of loading", "Beirut": "port of destination", "Marseille": "another place"})
    assert reader.asked[0] == ("status", "[shipment] left [port of loading] on [time], next stop [another place], then [port of destination] by [time].")
    assert ("time", "[shipment] left [port of loading] on [another time], next stop [another place], then [port of destination] by [time].") in reader.asked


def test_a_statement_needs_two_equal_answers():
    message = "It sails. It waits. Hello."
    known = {"sails": ("departed", None), "waits": (UNSURE, None)}
    both = read_sentences(Listed(known), message, [], SETUP)
    assert [(one.value, one.agreed) for one in both.statements] == [("departed", True), (None, False)] and both.available
    refused = read_sentences(Listed(known, refuses=["sails"]), message, [], SETUP)
    assert [(one.value, one.agreed) for one in refused.statements] == [("departed", False), (None, False)]


def test_an_unsure_answer_is_settled_only_if_the_sentence_says_nothing_about_the_shipment():
    known = {"no date yet": (UNSURE, None), "waits": (UNSURE, None), "sails": ("departed", None)}
    reader = Listed(known, empty=["no date yet", "sails"], refuses=["sails"])
    reading = read_sentences(reader, "There is no date yet. It waits. It sails.", [], SETUP)
    assert [(one.sentence, one.agreed) for one in reading.statements] == [("It waits.", False), ("It sails.", False)]


def test_a_question_without_an_answer_leaves_the_reading_incomplete():
    reader = Listed({})
    reader.short_answer = lambda *_: None
    reading = read_sentences(reader, "It sails.", [], SETUP)
    assert not reading.available and [(one.value, one.agreed) for one in reading.statements] == [(None, False)]


def test_the_questions_name_every_status_and_no_company_words():
    asked = Questions(SETUP)
    assert asked.status.choices == (*SETUP.statuses, NONE, UNSURE)
    question = asked.confirm_status("arrived")
    assert SETUP.status_meanings["arrived"][0] + "?" in question.prompt and question.about == "arrived"


def test_a_field_without_descriptions_reads_whole_replies_only():
    assert OllamaClaimReader("local:instruct").short_answer is not None
    reader = OllamaClaimReader("local:instruct", setup=get_field("airline"))
    assert not get_field("airline").status_meanings and reader.short_answer is None and "sentence_prompt_version" not in reader.run_record()


def test_the_local_model_must_answer_from_the_list(monkeypatch):
    answers, question = iter(['{"answer": "yes"}', '{"answer": "maybe"}', '{"reply": "yes"}']), Questions(SETUP).confirm_status("arrived")
    monkeypatch.setattr(OllamaClaimReader, "_structured_chat", lambda *_, **__: next(answers))
    monkeypatch.setattr(OllamaClaimReader, "_ready", lambda self: True)
    reader = OllamaClaimReader("local:instruct", max_reads=3)
    assert [reader.short_answer(question, text, text) for text in ("a", "a", "b", "c", "d")] == ["yes", "yes", None, None, None]
    assert (reader.reads, reader.cache_hits, dict(reader.failures)) == (3, 1, {"malformed_schema": 2, "budget_exhausted": 1})


# ---------------------------------------------------------------- against the records


def test_an_unknown_wording_is_checked_after_two_equal_answers(tmp_path):
    result = _checked(tmp_path, f"{GONE} {DUE}", Listed({GONE: ("departed", None), DUE: (NONE, EXPECTED)}))
    assert (_state(result, "milestone_status"), _state(result, "eta_accuracy")) == ("met", "met")
    assert result["outcome"]["state"] == "resolved"


def test_a_wrong_statement_in_an_unknown_wording_is_found(tmp_path):
    result = _checked(tmp_path, f"{GONE} {DUE}", Listed({GONE: ("arrived", None), DUE: (NONE, EXPECTED)}))
    assert _state(result, "milestone_status") == "unmet" and result["outcome"]["state"] == "failed"


@pytest.mark.parametrize(("known", "refuses"), [
    ({GONE: ("departed", None), DUE: (NONE, EXPECTED)}, [GONE]),       # the second answer differs
    ({GONE: (UNSURE, None), DUE: (NONE, EXPECTED)}, []),               # the AI is not sure
    ({GONE: ("departed", None), DUE: (NONE, EXPECTED)}, [DUE]),
    ({GONE: ("departed", None), DUE: (NONE, UNSURE)}, []),
    ({GONE: ("departed", None), DUE: (NONE, OTHER_STEP)}, []),         # nobody can check the time of another step
])
def test_an_open_sentence_keeps_the_reply_unknown(tmp_path, known, refuses):
    result = _checked(tmp_path, f"{GONE} {DUE}", Listed(known, refuses=refuses))
    assert result["outcome"]["state"] == "unknown"


def test_a_time_that_is_not_about_the_shipment_is_left_aside(tmp_path):
    known = {GONE: ("departed", None), DUE: (NONE, EXPECTED), "office": (NONE, OTHER_TIME)}
    result = _checked(tmp_path, f"{GONE} {DUE} Our office opens at 08:00.", Listed(known))
    assert result["outcome"]["state"] == "resolved"


@pytest.mark.parametrize("when", ["16 March 2026 at 10:00 UTC", "16 March 2026"])
def test_a_step_cannot_have_happened_at_a_time_that_lies_ahead(tmp_path, when):
    """"Our system shows arrival on 16 March" of 9 March announces an arrival, also if the AI takes it for one that took place."""
    message, known = f"{GONE} Our system shows arrival on {when}.", {"riding": ("departed", OTHER_TIME)}
    announced = _checked(tmp_path / "a", message, Listed({**known, "system": ("arrived", EXPECTED)}))
    assert announced["outcome"]["state"] == "resolved" and _state(announced, "milestone_status") == _state(announced, "eta_accuracy") == "met"
    impossible = _checked(tmp_path / "b", message, Listed({**known, "system": ("arrived", HAPPENED)}))
    assert impossible["outcome"]["state"] == "unknown"
    refused = _checked(tmp_path / "c", message, Listed({**known, "system": ("arrived", EXPECTED)}, refuses=["system"]))
    assert refused["outcome"]["state"] == "unknown"


def test_a_clear_word_for_the_step_is_not_dropped_with_the_date(tmp_path):
    """The ship is still at sea. The AI takes the date of the delivery for the expected arrival of the ship."""
    found = _checked(tmp_path, "The ship has arrived, your delivery is expected on 16 March 2026 at 10:00 UTC.", Listed({"ship": ("arrived", EXPECTED)}))
    assert found["outcome"]["state"] == "unknown"
    assert [(one["rules"], one["ai"]) for one in found["verification"]["last_reply"]["disagreements"]] == [("arrived", "not_stated")]


def test_a_step_at_a_time_that_has_passed_is_still_checked(tmp_path):
    for name, stands_for in (("a", EXPECTED), ("b", HAPPENED)):
        found = _checked(tmp_path / name, "Our system shows arrival on 8 March 2026 at 10:00 UTC.", Listed({"system": ("arrived", stands_for)}))
        claim, = found["verification"]["last_reply"]["reply_claims"]["findings"]
        assert claim["value"] == "arrived" and claim["verdict"] != "supported" and found["outcome"]["state"] != "resolved"


@pytest.mark.parametrize("text, lies_ahead", [
    ("6 March 2026 at 12:01 UTC", True), ("6 March 2026 at 12:00 UTC", False), ("6 March 2026 at 10:00 UTC", False),
    ("8 March 2026", True), ("7 March 2026", False), ("5 March 2026", False),  # where the day starts first it may be 7 March already
    ("around 20 March 2026", False)])
def test_a_time_lies_ahead_only_if_it_does_everywhere(text, lies_ahead):
    time, = stated_times(text, _sent())
    assert time.after(_sent()) is lies_ahead


def test_a_rough_time_names_its_reason(tmp_path):
    result = _checked(tmp_path, f"{GONE} Look out for her around 16 March.", Listed({GONE: ("departed", None), "Look out": (NONE, EXPECTED)}))
    assert _state(result, "eta_accuracy") == "unknown" and result["criteria"]["eta_accuracy"]["reason"] == "It gives a range or a rough time."


def test_two_arrival_times_stay_open(tmp_path):
    result = _checked(tmp_path, f"{GONE} {DUE} Then watch on 17 March 2026 at 10:00 UTC.",
                      Listed({GONE: ("departed", None), "Look out": (NONE, EXPECTED), "watch": (NONE, EXPECTED)}))
    assert _state(result, "eta_accuracy") == "unknown" and "several arrival times" in result["criteria"]["eta_accuracy"]["reason"]


def test_an_unread_time_keeps_a_reply_open_without_the_ai_too(tmp_path):
    result = _checked(tmp_path, "Your booking is with us. Look out for it on 16 March 2026 at 10:00 UTC.", None)
    assert result["outcome"]["state"] == "unknown" and "not checked" in result["criteria"]["eta_accuracy"]["reason"]


def test_the_fixed_rules_and_the_ai_must_not_read_a_time_differently(tmp_path):
    message = "The current ETA is 2026-03-16T10:00Z."
    result = _checked(tmp_path, message, Listed({"ETA": (NONE, OTHER_TIME)}))
    assert _state(result, "eta_accuracy") == "unknown" and "differently" in result["criteria"]["eta_accuracy"]["reason"]


@pytest.mark.parametrize("update, refuses, outcome, last", [
    (f"{GONE} {DUE}", (), "resolved", "RSP-LATER"),  # staff put it right in words that no list of ours knows
    (f"{GONE} {DUE}", ["riding"], "unknown", "RSP-LATER"),  # it says something, but nobody can tell whether it is right
    ("Thank you for waiting.", (), "failed", None),  # no news, so the wrong answer stays the last one
])
def test_a_later_message_of_staff_counts_in_any_wording(tmp_path, update, refuses, outcome, last):
    exports = _exports(tmp_path, "She is resting at the quay.")
    _declare_company_scenario(exports)
    rows, fields = _read(exports / "responses.csv")
    _write(exports / "responses.csv", [*rows, {**rows[0], "response_id": "RSP-LATER", "actor_type": "human", "actor_id": "HUM-T1", "purpose": "case_update",
                                               "sent_at": "2026-03-09T15:00:00+00:00", "message_text": update}], fields)
    approved = approve_exports(exports, tmp_path / "approved", reviewer="Test reviewer", note="Reviewed the synthetic evidence fixture.")["exports_path"]
    reader = Listed({"resting": ("gated_in", None), "riding": ("departed", None), "Look out": (NONE, EXPECTED)}, refuses=refuses)
    result, = verify_exports(approved, POLICY, claim_reader=reader)["enquiries"]
    assert result["outcome"]["state"] == outcome
    assert result["verification"]["last_reply"]["response_id"] == (last or rows[0]["response_id"])
    assert result["verification"]["initial_reply"]["verdict"] == "failed"  # the first answer stays wrong


def _then_arrived(events):
    """The same shipment, whose ship arrived and whose container was unloaded before the reply."""
    departure = next(event for event in events if event["booking_ref"] == "BKG-T-D24" and event["event_type_code"] == "DEPA" and event["classifier"] == "ACT")

    def event(number, kind, code, hour, container=None):
        return {**departure, "event_id": f"EVT-X{number}", "event_type": kind, "event_type_code": code, "container_ref": container, "location": "NLRTM",
                "event_datetime": f"2026-03-05T0{hour}:00:00+00:00", "event_created_datetime": f"2026-03-05T0{hour}:01:00+00:00"}

    return [*events, event(1, "TRANSPORT", "ARRI", 1), event(2, "EQUIPMENT", "DISC", 3, "SYNU9000003")]


LANDED, OFF = "She came in on 5 March 2026 at 01:00 UTC.", "Your box is off her."


def test_a_past_event_is_compared_with_the_record_of_that_event(tmp_path):
    result = _checked(tmp_path, f"{OFF} {LANDED}", Listed({OFF: ("discharged", None), LANDED: ("arrived", HAPPENED)}), events=_then_arrived)
    assert (_state(result, "milestone_status"), _state(result, "eta_accuracy")) == ("met", "met"), result["verification"]["last_reply"]


@pytest.mark.parametrize(("when", "status"), [("5 March 2026 at 03:00", "met"), ("4 March 2026 at 03:00", "unmet"),
                                             ("5 March 2026", "met"), ("4 March 2026", "unmet"), ("early 5 March 2026", "unknown")])
def test_the_time_of_a_past_event_has_to_fit(tmp_path, when, status):
    text = f"Your box came off her on {when}{' UTC' if ':' in when else ''}."
    result = _checked(tmp_path, text, Listed({"came off": ("discharged", HAPPENED)}), events=_then_arrived)
    assert _state(result, "milestone_status") == status


def test_a_missing_record_of_an_earlier_step_is_unknown_and_not_wrong(tmp_path):
    def unloaded_only(events):
        return [event for event in _then_arrived(events) if event["event_id"] != "EVT-X1"]

    result = _checked(tmp_path, f"{OFF} {LANDED}", Listed({OFF: ("discharged", None), LANDED: ("arrived", HAPPENED)}), events=unloaded_only)
    findings = {one["value"]: one["verdict"] for one in result["verification"]["last_reply"]["reply_claims"]["findings"]}
    assert findings == {"discharged": "supported", "arrived": "unknown"} and result["outcome"]["state"] == "unknown"


def test_an_event_that_was_never_recorded_is_a_wrong_statement(tmp_path):
    text = "Your box came off her on 5 March 2026 at 03:00 UTC."
    assert _state(_checked(tmp_path, text, Listed({"came off": ("discharged", HAPPENED)})), "milestone_status") == "unmet"


def test_an_exact_word_for_another_status_blocks_two_equal_answers(tmp_path):
    """The model sometimes calls "unloaded" an arrival, twice. The word itself then sends the reply to a person."""
    text = "Your box has been unloaded."
    result = _checked(tmp_path, text, Listed({"unloaded": ("arrived", None)}), events=_then_arrived)
    assert _state(result, "milestone_status") == "unknown"


def test_what_is_still_to_be_done_blocks_nothing(tmp_path):
    result = _checked(tmp_path, "She is in, your box is still to be unloaded.", Listed({"unloaded": ("arrived", None)}))
    assert _state(result, "milestone_status") == "unmet"  # the records show the ship at sea


# ---------------------------------------------------------------- what the company states once


def test_the_company_names_its_places_and_the_order_of_day_and_month(tmp_path):
    example = (PROJECT / "fields" / "shipping" / "criteria.example.yaml").read_text(encoding="utf-8")
    (tmp_path / "old.yaml").write_text(example, encoding="utf-8")
    (tmp_path / "new.yaml").write_text(example.replace("timezone: Europe/Amsterdam}", "timezone: Europe/Amsterdam, also: [روتردام]}")
                                       .replace("day_first: ", "day_first: true "), encoding="utf-8")
    old, new = load_criteria(tmp_path / "old.yaml"), load_criteria(tmp_path / "new.yaml")
    assert "also" not in old.model_dump(mode="json")["places"]["NLRTM"] and "day_first" not in old.model_dump(mode="json")
    assert criteria_sha256(old) != criteria_sha256(new)
    settings = policy_for(new, POLICY)["verification"]
    assert settings["port_other_names"] == {"NLRTM": ["روتردام"]} and settings["day_first"] is True
    assert not {"port_other_names", "day_first"} & set(policy_for(old, POLICY)["verification"])
    message = f"{GONE} Look out for her in روتردام on 12/03/2026 10:00 UTC."
    reader = Listed({GONE: ("departed", None), "Look out": (NONE, EXPECTED)})
    result = _checked(tmp_path, message, reader, policy=policy_for(new, POLICY))
    assert _state(result, "eta_accuracy") in {"measured", "unmet"} and ("status", "Look out for her in [port of destination] on [time].") in reader.asked
