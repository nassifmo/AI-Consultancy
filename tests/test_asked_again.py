"""Customers who ask for the same thing again.

Scenario S28: a customer asks on 9 March at 09:00 when the vessel arrives at Rotterdam, and gets a right answer a minute
later. The records change only on 8 March, before the question. Each test adds one later contact.
"""

import json

import pytest

from evaluator.analysis import analyze_loaded
from evaluator.exports import load_exports
from evaluator.findings import open_questions, repeats_after_news
from evaluator.recommend import missing_answers
from evaluator.sentence_reader import AGAIN, NOTHING_ASKED, SOMETHING_ELSE, UNSURE, asks_again
from evaluator.verification import Verifier
from evaluator.company_criteria import load_criteria, policy_for
from fields import get_field
from reviewed_fixture import reviewed_fixture
from test_kpi_definitions import POLICY, PROJECT, assigned, continuation, human_reply, read_csv, s28_without_eta, write_csv
from test_sentence_reading import Listed

SAME, OTHER, NEXT_DAY = "When will the vessel arrive at Rotterdam?", "Has the vessel departed?", "2026-03-10T09:00:00+00:00"
UNCLEAR = "Hallo, ich frage wegen meiner Ladung."  # no rule knows these words
MOVED = {"classifier": "EST", "event_datetime": "2026-03-18T10:00:00+00:00", "event_created_datetime": "2026-03-09T20:00:00+00:00"}


class Pairs(Listed):
    """A reader that answers the questions about two messages from a table."""

    def __init__(self, wanted=None, confirmed="yes"):
        super().__init__({})
        self.wanted, self.confirmed, self.pairs = wanted, confirmed, []

    def short_answer(self, question, sentence, original=None):
        if question.kind == "follow_up":
            self.pairs.append(sentence)
            return self.wanted
        return self.confirmed if question.kind in {"one_answer", "asks_news"} else super().short_answer(question, sentence, original)


@pytest.fixture
def asked(tmp_path):
    """The first enquiry after one later contact: (episode, result of the enquiry itself, analysis, verifier)."""
    def run(message, *, at=NEXT_DAY, event=None, counts=None, reader=None, answered=True, days=7, first=None, findings=None, **later):
        exports, (root,) = assigned(tmp_path, "S28") if answered else (s28_without_eta(tmp_path)[0], [read_csv(tmp_path / "exports" / "enquiries.csv")[0]])
        if first is not None:
            root["customer_message"] = first
        write_csv(exports / "enquiries.csv", [root, {**continuation(root, "LATER", at, message), **later}])
        if event:
            path = exports / "tracking_events.json"
            events = json.loads(path.read_text(encoding="utf-8"))
            old = next(row for row in events if row["booking_ref"] == "BKG-T-D24" and row["classifier"] == "EST")
            path.write_text(json.dumps([*events, {**old, "event_id": "NEWS", **event}]), encoding="utf-8")
        policy = {**POLICY, "verification": {**POLICY["verification"], **({} if counts is None else {"repeat_counts_after_news": counts})}}
        data = load_exports(reviewed_fixture(exports), analysis=True)
        result = analyze_loaded(data, policy, {"comparison_followup_days": days}, claim_reader=reader)
        episode, = result["episodes"]
        return episode, next(row for row in result["enquiries"] if row["enquiry_id"] == "ENQ-S28"), result, Verifier(data, policy)
    return run


def _found(episode):
    return episode["repeat_contact"], episode["repeat_contact_detail"]["reason"], episode["outcome"]["state"]


# ---------------------------------------------------------------- was there anything new?


def test_the_same_question_after_a_right_answer_and_without_news_counts(asked):
    episode, enquiry, _, _ = asked(SAME)
    assert _found(episode) == (True, "same_request_nothing_new", "failed")
    assert enquiry["outcome"]["state"] == "failed" and episode["resolved_at"] is None
    assert episode["first_answer_correct"] is True  # the reply itself was right, and stays right
    assert "enquiries.csv#LATER" in episode["outcome"]["refs"]


@pytest.mark.parametrize(("counts", "expected"), [
    (None, (None, "asked_again_after_news", "unknown")), (True, (True, "asked_again_after_news", "failed")), (False, (False, None, "resolved"))])
def test_after_news_the_company_decides(asked, counts, expected):
    episode, _, result, _ = asked(SAME, event=MOVED, counts=counts)
    assert _found(episode) == expected
    assert repeats_after_news(result) == (counts is None)


def test_the_page_asks_the_company_once(asked):
    _, _, result, _ = asked(SAME, event=MOVED)
    note, = missing_answers(result, load_criteria(PROJECT / "fields" / "shipping" / "criteria.example.yaml"))
    assert note.startswith("In 1 enquiries the customer asked for the same thing again after the shipment had news.") and "repeat_counts_after_news" in note


@pytest.mark.parametrize(("event", "news"), [
    ({**MOVED, "event_created_datetime": "2026-03-09T08:00:00+00:00"}, False),  # known before the question
    ({**MOVED, "event_created_datetime": "2026-03-10T10:00:00+00:00"}, False),  # recorded after the customer asked again
    ({**MOVED, "event_datetime": "2026-03-16T10:00:30+00:00"}, False),          # the same arrival time again, half a minute apart
    ({"booking_ref": "BKG-T-DELAY", **MOVED}, False),                           # another shipment
    ({**MOVED, "event_type_code": "DEPA", "classifier": "ACT", "event_datetime": "2026-03-01T11:00:00+00:00"}, False),  # a departure known already
    ({**MOVED, "event_type_code": "????"}, False),                              # a code without a meaning changes neither status nor time
    ({**MOVED, "event_type_code": ""}, None),                                   # nobody knows what it was
])
def test_what_counts_as_news(asked, event, news):
    message_time, answer_time = "2026-03-10T09:00:00+00:00", "2026-03-09T09:01:00+00:00"
    _, _, _, verifier = asked(SAME, event=event)
    time = verifier.data.time
    assert verifier.tracking.news_between(verifier.enquiries_by_id["ENQ-S28"], time("responses", answer_time), time("enquiries", message_time), 60) is news


def test_an_incomplete_tracking_history_cannot_show_that_there_was_no_news(asked):
    _, _, _, verifier = asked(SAME)
    verifier.data.metadata["source_completeness"] = {"tracking_events": "partial"}
    first = verifier.enquiries_by_id["ENQ-S28"]
    assert verifier.tracking.news_between(first, verifier.data.time("enquiries", first["received_at"]), verifier.data.cutoff, 60) is None


def test_a_customer_who_says_that_it_is_still_open_counts_even_after_news(asked):
    episode, _, _, _ = asked("I am still waiting. " + SAME, event=MOVED, counts=False)
    assert _found(episode) == (True, "explicit_follow_up", "failed")


def test_asking_again_before_a_right_answer_counts_even_after_news(asked):
    episode, _, _, _ = asked(SAME, answered=False, event=MOVED, counts=False)
    assert _found(episode)[:2] == (True, "same_request_while_unresolved") and episode["outcome"]["state"] != "resolved"


def test_a_right_answer_to_the_second_question_does_not_make_the_first_one_solved(asked, tmp_path):
    """The Fall report counts an enquiry as solved only if the customer did not have to ask again."""
    exports, root, replies = s28_without_eta(tmp_path / "late")
    write_csv(exports / "enquiries.csv", [root, continuation(root, "LATER", NEXT_DAY, SAME)])
    write_csv(exports / "responses.csv", [*replies, human_reply(replies[0], "R2", "LATER", "2026-03-10T09:05:00+00:00",
                                                                "The current Rotterdam ETA is 16 March at 11:00 local time.", "2026-03-16T11:00:00+01:00")])
    result = analyze_loaded(load_exports(reviewed_fixture(exports), analysis=True), POLICY)
    episode, = result["episodes"]
    assert episode["continuation_review"][0]["credited"]  # that the second reply answered it stays visible
    assert _found(episode)[::2] == (True, "failed")


# ---------------------------------------------------------------- which contacts matter


@pytest.mark.parametrize("change", [
    {"message": OTHER},                                             # another question
    {"at": "2026-03-16T09:00:01+00:00", "days": 9},                 # a second after the seven days
    {"stated_reference": "BKG-T-OTHER"},                            # another shipment
])
def test_what_is_no_repeat(asked, change):
    message = change.pop("message", SAME)
    episode, _, _, _ = asked(message, **change)
    assert _found(episode) == (False, None, "resolved")


def test_the_last_moment_of_the_seven_days_still_counts(asked):
    assert _found(asked(SAME, at="2026-03-16T09:00:00+00:00")[0])[0] is True


@pytest.mark.parametrize(("confirmed", "at", "expected"), [
    ("BKG-T-D24", "2026-03-10T09:20:00+00:00", (True, "failed")),       # staff noted the shipment 20 minutes after the message
    ("BKG-T-OTHER", "2026-03-10T09:20:00+00:00", (False, "resolved")),
    ("BKG-T-D24", "2026-03-10T08:00:00+00:00", (None, "unknown")),      # a note from before the message cannot be about it
    ("BKG-T-D24", "2026-03-25T09:00:00+00:00", (None, "unknown")),      # after the last day of the records
])
def test_a_shipment_that_staff_confirmed_later_still_links_the_contacts(asked, confirmed, at, expected):
    episode, enquiry, _, _ = asked(SAME, stated_reference="", confirmed_reference=confirmed, reference_confirmed_at=at)
    assert (episode["repeat_contact"], episode["outcome"]["state"]) == expected
    assert (enquiry["verification"]["repeat_contact"]["same_unresolved_request"], enquiry["outcome"]["state"]) == expected


@pytest.mark.parametrize("change", [{"message": UNCLEAR}, {"message": ""}, {"first": ""}, {"stated_reference": ""}])
def test_a_later_contact_that_nobody_can_judge_keeps_the_enquiry_open(asked, change):
    message = change.pop("message", SAME)
    episode, _, result, verifier = asked(message, **change)
    assert (episode["repeat_contact"], episode["outcome"]["state"]) == (None, "unknown")
    assert [row["check"] for row in open_questions(result, verifier)] == ["asked_again"]  # a person can settle it, also without a price


# ---------------------------------------------------------------- what the AI adds


@pytest.mark.parametrize(("wanted", "confirmed", "expected"), [
    (AGAIN, "yes", True), (AGAIN, "no", None), (AGAIN, UNSURE, None), (UNSURE, "yes", None), (None, None, None),
    (SOMETHING_ELSE, "no", False), (SOMETHING_ELSE, "yes", None), (NOTHING_ASKED, "no", False), (NOTHING_ASKED, UNSURE, None)])
def test_two_separate_answers_must_agree(wanted, confirmed, expected):
    assert asks_again(Pairs(wanted, confirmed), "Where is it?", "And now?", get_field()) is expected


def test_without_an_ai_or_without_words_nothing_is_read():
    assert asks_again(None, "Where is it?", "And now?", get_field()) is None
    assert asks_again(Pairs(AGAIN), " ", "And now?", get_field()) is None


def test_the_ai_sees_roles_instead_of_references():
    reader = Pairs(AGAIN)
    asks_again(reader, "Where is BKG000001?", "SYNU0000001, any news?", get_field(), ["BKG000001", "SYNU0000001", "", None])
    assert reader.pairs == ["EARLIER MESSAGE:\nWhere is [shipment]?\n\nLATER MESSAGE:\n[shipment], any news?"]


def test_the_run_record_shows_when_a_question_changed():
    """The run record holds one fingerprint of every question, so two runs with other questions are told apart."""
    from dataclasses import replace
    from evaluator.claim_reader import OllamaClaimReader
    setup = get_field()
    one, other = (OllamaClaimReader("qwen2.5:7b-instruct", setup=found).run_record() for found in (setup, replace(setup, one_request="Each request is its own.")))
    assert one["sentence_prompts_sha256"] != other["sentence_prompts_sha256"]


def test_the_ai_settles_what_no_rule_can_read(asked):
    assert _found(asked(UNCLEAR, reader=Pairs(AGAIN))[0])[0] is True


def test_a_contact_that_asks_for_something_else_is_no_repeat(asked):
    episode, _, _, _ = asked(UNCLEAR, reader=Pairs(SOMETHING_ELSE, "no"), enquiry_type="not_judged")
    assert episode["repeat_contact"] is False


def test_the_ai_cannot_deny_a_question_that_the_topic_of_the_contact_names(asked):
    """The contact counts as a status enquiry of its own, so it does ask about the shipment."""
    assert asked(UNCLEAR, reader=Pairs(SOMETHING_ELSE, "no"))[0]["repeat_contact"] is None


def test_the_rules_and_the_ai_must_not_contradict_each_other(asked):
    assert asked(OTHER, reader=Pairs(AGAIN))[0]["repeat_contact"] is None


def test_a_new_subject_that_the_customer_names_needs_no_ai(asked):
    reader = Pairs(AGAIN)
    episode, _, _, _ = asked("I received a new schedule update. Could you confirm the newly published ETA?", reader=reader)
    assert episode["repeat_contact"] is False and reader.pairs == []


# ---------------------------------------------------------------- the answer of the company


@pytest.mark.parametrize(("entry", "expected"), [("", None), ("true", True), ("false", False)])
def test_the_criteria_document_holds_the_answer(tmp_path, entry, expected):
    text = (PROJECT / "fields" / "shipping" / "criteria.example.yaml").read_text(encoding="utf-8")
    line = next(one for one in text.splitlines() if "repeat_counts_after_news:" in one)
    path = tmp_path / "criteria.yaml"
    path.write_text(text.replace(line, f"  repeat_counts_after_news: {entry}"), encoding="utf-8")
    assert policy_for(load_criteria(path), POLICY)["verification"].get("repeat_counts_after_news") is expected


def test_the_policy_refuses_another_answer(asked):
    with pytest.raises(ValueError, match="repeat_counts_after_news must be true, false or absent"):
        asked(SAME, counts="sometimes")
