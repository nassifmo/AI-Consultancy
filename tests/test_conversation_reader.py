"""The conversation reader: two readers per question, exact quotes, nothing guessed, work saved between runs."""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import time

import pytest
import requests

from evaluator import conversation_rules as rules
from evaluator.claim_reader import BoundedClaimReader, OllamaClaimReader
from evaluator.conversation_reader import ConversationReader, exact_quote, questions, summary
from evaluator.conversations import Message
from evaluator.senders import Sender
from fields import AVAILABLE, get_field
from validation.label_sample import draw, reserved_ids

AIRLINE = get_field("airline")


class Scripted(ConversationReader):
    """The real reader with the model replaced by a function of (question, text)."""

    def __init__(self, model_answer, **options):
        super().__init__("local-test", setup=options.pop("setup", AIRLINE), **options)
        self.model_answer = model_answer
        self.names = {prompt: name for name, (prompt, _) in self.questions.items()}
        self.seen = []

    def _ready(self):
        return True

    def _structured_chat(self, message, prompt, schema, *, num_predict):
        name = self.names[prompt]
        self.seen.append((name, message))
        answer = self.model_answer(name, message)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)


def _talk(*lines):
    """("C"|"S", text) in order."""
    return tuple(Message(f"M{n}", datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=n),
                         "customer" if side == "C" else "company",
                         None if side == "C" else Sender("ai_agent", "account_type", None, None),
                         None, text, f"messages.csv#M{n}") for n, (side, text) in enumerate(lines, 1))


def _answers(**given):
    default = {"request": {"kind": "none", "quote": ""}, "topic": {"topic": "other", "quote": ""},
               "reply": {"action": "none", "quote": ""}, "promise": {"promises": False, "quote": ""},
               "again": {"same_issue": False, "quote": ""},
               "contradiction": {"contradicts": False, "quote": "", "earlier_quote": ""}}
    return lambda name, text: given.get(name, default[name])


def _first(reader, *lines):
    return reader.read("C1", _talk(*lines))


ASK = {"kind": "question", "quote": "Is my flight delayed?"}
DELAY = {"topic": "delay", "quote": "flight delayed"}


def test_agreement_is_accepted_with_both_quotes_and_the_reply_it_got():
    reader = Scripted(_answers(request=ASK, topic=DELAY, reply={"action": "gives_answer", "quote": "It leaves at 7:45"},
                               promise={"promises": True, "quote": "We'll keep you posted"}))
    result = _first(reader, ("C", "Is my flight delayed?"), ("S", "It leaves at 7:45."), ("S", "We'll keep you posted."))
    message, turn = result.customer[0], result.company[0]
    assert (message.asks.state, message.asks.value, message.asks.rule_quote) == ("accepted", "question", "Is my flight delayed?")
    assert (message.topic.value, message.topic.rule_quote) == ("delay", "delayed")
    reply = message.replies[0]
    assert (reply.did.state, reply.did.value, len(message.replies)) == ("accepted", "gives_answer", 1)
    assert reply.refs == turn.refs == ("messages.csv#M2", "messages.csv#M3"), "a split reply is one reply"
    assert (turn.sender, turn.promise.value) == ("ai_agent", "yes")


@pytest.mark.parametrize(("answer", "text", "reason"), [
    ({"kind": "none", "quote": ""}, "Where is my bag?", "only_the_rules_see_a_request"),
    ({"kind": "problem", "quote": "Sick."}, "Paid for overnight and got tomorrow. Sick.", "only_the_ai_sees_a_request"),
    ({"kind": "question", "quote": "Where is my dog?"}, "Where is my bag?", "quote_not_in_message"),
])
def test_disagreement_or_a_wrong_quote_goes_to_a_person_and_reads_no_further(answer, text, reason):
    reader = Scripted(_answers(request=answer))
    message = _first(reader, ("C", text), ("S", "Hello.")).customer[0]
    assert (message.asks.state, message.asks.value, message.asks.reason) == ("review", None, reason)
    assert message.topic is None and message.replies == ()


def test_a_topic_word_in_a_thank_you_is_no_request():
    result = _first(Scripted(_answers()), ("C", "Lovely crew, my reservation was perfect!"))
    assert (result.customer[0].asks.state, result.customer[0].asks.value) == ("accepted", "none")


def test_topics_that_differ_go_to_a_person():
    reader = Scripted(_answers(request={"kind": "question", "quote": "Where is my bag?"},
                               topic={"topic": "booking", "quote": "my bag"}))
    topic = _first(reader, ("C", "Where is my bag?")).customer[0].topic
    assert (topic.state, topic.reason, topic.rule_quote) == ("review", "topics_differ", "baggage: bag")


@pytest.mark.parametrize(("reply", "action", "quote", "state", "value"), [
    ("Please DM your record locator.", "asks_details", "DM your record locator", "accepted", "moves_to_private"),
    ("What is your flight number?", "asks_details", "What is your flight number?", "accepted", "asks_details"),
    ("Are you on the 6:28 PM flight?", "asks_details", "Are you on the 6:28 PM flight?", "accepted", "asks_details"),
    ("You will need to talk to your travel agent.", "sends_elsewhere", "talk to your travel agent", "accepted", "sends_elsewhere"),
    ("It left at noon.", "sends_elsewhere", "It left at noon.", "review", None),
    ("We value your feedback.", "asks_details", "We value your feedback.", "review", None),
    ("We are so sorry for the delay.", "gives_answer", "We are so sorry for the delay.", "review", None),
    ("We are so sorry for the delay.", "none", "", "accepted", "none"),
    ("Please DM us.", "none", "", "review", None),
    ("Crew arrives at 6. Please DM us.", "gives_answer", "Crew arrives at 6.", "accepted", "gives_answer"),
    ("Crew arrives at 6. Please DM us.", "gives_answer", "Please DM us.", "review", None),
])
def test_what_a_reply_did(reply, action, quote, state, value):
    reader = Scripted(_answers(request=ASK, topic=DELAY, reply={"action": action, "quote": quote}))
    reading = _first(reader, ("C", "Is my flight delayed?"), ("S", reply)).customer[0].replies[0].did
    assert (reading.state, reading.value) == (state, value)


def test_no_later_company_message_is_no_reply_without_asking_the_model():
    reader = Scripted(_answers(request=ASK, topic=DELAY))
    result = _first(reader, ("C", "Is my flight delayed?"), ("C", "Hello?"))
    assert [reply.did.value for message in result.customer for reply in message.replies] == ["no_reply"]
    assert "reply" not in [name for name, _ in reader.seen]


def _by_text(name, text):
    if name == "request":
        last = text.split("LAST CUSTOMER MESSAGE:\n")[-1]
        return {"kind": "request", "quote": last} if "?" in last else {"kind": "none", "quote": ""}
    if name == "topic":
        return {"topic": "other", "quote": text}
    reply = text.split("REPLY:\n")[-1]
    if name == "reply":
        return {"action": "asks_details" if "?" in reply else "gives_answer", "quote": reply}
    return {"promises": False, "quote": ""}


def test_a_request_is_followed_until_it_is_answered():
    result = _first(Scripted(_by_text), ("C", "Is it late?"), ("S", "Which flight?"), ("C", "The one to Austin"),
                    ("S", "It left at 7:45."), ("C", "Thanks"), ("S", "It landed."))
    first, *later = result.customer
    assert [(reply.did.value, reply.refs) for reply in first.replies] == [
        ("asks_details", ("messages.csv#M2",)), ("gives_answer", ("messages.csv#M4",))]
    assert all(message.replies == () for message in later)


def test_a_later_reply_is_not_credited_when_the_customer_asked_something_new():
    result = _first(Scripted(_by_text), ("C", "Is it late?"), ("S", "Which flight?"), ("C", "Do you serve food?"),
                    ("S", "Yes, on every flight."))
    assert [[reply.did.value for reply in message.replies] for message in result.customer] == [["asks_details"], ["gives_answer"]]


def test_a_message_with_only_a_reference_is_a_detail_and_needs_no_call():
    reader = Scripted(_by_text)
    asks = _first(reader, ("C", "@SkyHelp BKG000100022")).customer[0].asks
    assert (asks.value, asks.reason) == ("none", "only_a_reference") and not reader.seen
    assert not rules.only_references("BKG000100022?") and not rules.only_references("Where BKG000100022")


def test_a_promise_needs_both_readers():
    promise = {"promises": True, "quote": "We'll call you"}
    for text, answer, expected in (("We'll call you tomorrow.", promise, ("accepted", "yes")),
                                   ("We'll call you tomorrow.", {"promises": False, "quote": ""}, ("review", None)),
                                   ("The gate is B4.", {"promises": True, "quote": "The gate is B4."}, ("review", None)),
                                   ("The gate is B4.", {"promises": False, "quote": ""}, ("accepted", "no"))):
        reading = _first(Scripted(_answers(promise=answer)), ("S", text)).company[0].promise
        assert (reading.state, reading.value) == expected


LATE = "Still nothing. Is my flight delayed?"


@pytest.mark.parametrize(("later", "again", "state", "value", "reason"), [
    (LATE, {"same_issue": True, "quote": "Is my flight delayed?"}, "accepted", "yes", "agreed"),
    (LATE, {"same_issue": False, "quote": ""}, "review", None, "only_the_rules_see_a_repeat"),
    (LATE, {"same_issue": True, "quote": "not there"}, "review", None, "quote_not_in_message"),
    ("Is my flight delayed? Where is my bag?", {"same_issue": False, "quote": ""}, "accepted", "no", "agreed"),
])
def test_coming_back_to_the_same_issue_needs_both_readers(later, again, state, value, reason):
    reader = Scripted(_answers(request=ASK, topic=DELAY, again=again))
    message = _first(reader, ("C", "Is my flight delayed?"), ("S", "Sorry!"), ("C", later)).customer[0]
    assert (message.again.state, message.again.value, message.again.reason) == (state, value, reason)


def test_without_a_reply_or_after_a_question_for_details_nobody_comes_back():
    reader = Scripted(_answers(request=ASK, topic=DELAY, reply={"action": "asks_details", "quote": "What is your flight number?"}))
    assert _first(reader, ("C", "Is my flight delayed?")).customer[0].again is None
    details = _first(reader, ("C", "Is my flight delayed?"), ("S", "What is your flight number?"), ("C", "Is my flight delayed?"))
    assert details.customer[0].again is None and "again" not in {name for name, _ in reader.seen}


def test_a_reply_after_an_unclear_message_is_not_credited_to_the_first_request():
    def model(name, text):
        if name == "request":
            return ASK if text.endswith("delayed?") else {"kind": "problem", "quote": "Lovely service"}
        return _answers(topic=DELAY, reply={"action": "gives_answer", "quote": "It leaves at 7"} if "leaves at 7" in text
                        else {"action": "none", "quote": ""})(name, text)

    message = _first(Scripted(model), ("C", "Is my flight delayed?"), ("S", "Sorry!"), ("C", "Lovely service"),
                     ("S", "It leaves at 7.")).customer[0]
    assert [(reply.did.state, reply.did.reason) for reply in message.replies] == [
        ("accepted", "agreed"), ("review", "unclear_message_in_between")]


@pytest.mark.parametrize(("answer", "state", "reason"), [
    ({"contradicts": True, "quote": "It was cancelled", "earlier_quote": "It leaves at 7"}, "review", "possible_contradiction"),
    ({"contradicts": True, "quote": "It was cancelled", "earlier_quote": "It left"}, "review", "quote_not_in_message"),
    ({"contradicts": False, "quote": "", "earlier_quote": ""}, "accepted", "only_the_ai"),
    ({"contradicts": "yes", "quote": "", "earlier_quote": ""}, "unread", "no_model_answer"),
    ({"contradicts": True, "quote": "It was cancelled"}, "unread", "no_model_answer"),
])
def test_a_contradiction_is_never_decided_by_the_model(answer, state, reason):
    result = _first(Scripted(_answers(contradiction=answer)), ("S", "It leaves at 7."), ("C", "Thanks"), ("S", "It was cancelled."))
    first, second = result.company
    assert first.contradiction is None
    assert (second.contradiction.state, second.contradiction.reason) == (state, reason)


def test_an_apology_is_not_compared_with_other_replies():
    reader = Scripted(_answers())
    result = _first(reader, ("S", "Sorry!"), ("C", "Thanks"), ("S", "It leaves at 7."), ("C", "Thanks"), ("S", "Thank you!"))
    assert [turn.contradiction for turn in result.company] == [None, None, None]


@pytest.mark.parametrize("failure", [requests.ConnectionError(), ValueError("cut off")])
def test_a_model_that_does_not_answer_leaves_the_message_unread(failure):
    reader = Scripted(lambda name, text: failure)
    result = _first(reader, ("C", "Where is my bag?"), ("S", "We'll check."))
    assert result.customer[0].asks.state == "unread" and result.company[0].promise.state == "unread"
    assert result.customer[0].asks.value is None and not reader.answers, "a failure is not saved as an answer"


@pytest.mark.parametrize("bad", [{"kind": "rumour", "quote": "bag"}, {"kind": "question", "quote": 5}])
def test_an_answer_outside_the_format_is_not_used(bad):
    reader = Scripted(_answers(request=bad))
    assert _first(reader, ("C", "Where is my bag?")).customer[0].asks.state == "unread"


def test_empty_and_very_long_messages_go_to_a_person_without_a_call():
    reader = Scripted(_answers())
    result = _first(reader, ("C", ""), ("C", "word " * 2000))
    assert [message.asks.reason for message in result.customer] == ["no_text", "text_too_long"] and not reader.seen


def test_earlier_messages_are_context_and_are_cut_before_the_message_is():
    reader = Scripted(_answers())
    long = "a" * 5_900
    _first(reader, ("C", long), ("S", "b" * 300), ("C", "Where is my bag? " + "c" * 100))
    _, text = [item for item in reader.seen if item[0] == "request"][-1]
    assert text.endswith("Where is my bag? " + "c" * 100) and "company: b" in text and len(text) < 6_100


def test_finished_answers_are_kept_and_a_half_written_line_is_read_again(tmp_path):
    saved, lines = tmp_path / "readings.jsonl", (("C", "Is my flight delayed?"), ("S", "It leaves at 7:45."))
    script = _answers(request=ASK, topic=DELAY, reply={"action": "gives_answer", "quote": "It leaves at 7:45"})
    first = Scripted(script, saved=saved)
    result = _first(first, *lines)
    assert first.reads == 4
    again = Scripted(script, saved=saved)
    assert _first(again, *lines) == result and (again.reads, again.cache_hits) == (0, 4)
    text = saved.read_text(encoding="utf-8")
    saved.write_text(text[:-20], encoding="utf-8")
    cut = Scripted(script, saved=saved)
    assert _first(cut, *lines) == result and cut.reads == 1
    other = Scripted(script, saved=saved, setup=get_field("shipping"))
    _first(other, *lines)
    assert other.reads == 4, "answers to another field's questions are not reused"


def test_after_a_half_written_line_new_answers_are_still_readable(tmp_path):
    saved = tmp_path / "readings.jsonl"
    saved.write_text('{"key": "abc", "ans', encoding="utf-8")
    _first(Scripted(_answers(), saved=saved), ("C", "Thanks!"))
    assert len(Scripted(_answers(), saved=saved).answers) == 1


def test_the_quote_must_be_in_the_text_and_is_given_as_written():
    text = "Hi,\nthere’s been no  update"
    assert exact_quote("there's been no update", text) == "there’s been no  update"
    assert exact_quote("there has been no update", text) is None
    assert exact_quote("", text) is None and exact_quote(None, text) is None


@pytest.mark.parametrize(("quote", "text", "found"), [
    ("because of Alaska. Still waiting", "late because of Alaska . Still  waiting here", "because of Alaska . Still  waiting"),
    ("no pilots, on tarmac", "w no pilots,on tarmac", "no pilots,on tarmac"),
    ("It leaves at 7:45", "It leaves at 7:54", None),
    ("in Lewiston", "inLewiston", None),
    ("inLewiston", "in Lewiston", None),
    ("the bag is lost", "the bag is not lost", None),
    ("Your bag.", "Your bag", None),
    ("...", "Well ...", "..."),
])
def test_only_spacing_around_punctuation_may_differ(quote, text, found):
    assert exact_quote(quote, text) == found


@pytest.mark.parametrize("text", [
    "Where is it?", "Please send the invoice", "I need help", "Still no answer from you", "Pouvez-vous vérifier la date",
    "Merci d'envoyer le connaissement",
    "أين الشحنة؟", "يرجى إرسال الفاتورة", "My bag isn't here"])
def test_requests_in_three_languages(text):
    assert rules.request_words(text)


@pytest.mark.parametrize("text", ["Thanks, great crew!", "Merci beaucoup", "شكرا جزيلا", "Landed in Boston"])
def test_thanks_are_no_request(text):
    assert rules.request_words(text) is None


def test_promise_words_leave_out_opening_hours():
    assert rules.promise_words("We will be open tomorrow") is None
    assert rules.promise_words("Our team will check this") and rules.promise_words("Nous allons vérifier")


def test_the_rules_stay_fast_on_long_text():
    started = time.monotonic()
    for text in ("we " * 2000, "sorry for the delay " * 300 + "x1", "a" * 6000, "will be " * 700, "please " * 800):
        rules.request_words(text), rules.only_courtesy(text), rules.promise_words(text), rules.asks_details(text)
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("name", AVAILABLE)
def test_every_field_supplies_its_own_topics_and_words(name):
    setup = get_field(name)
    built = questions(setup)
    assert list(built) == ["request", "topic", "reply", "promise", "again", "contradiction"]
    assert all(topic.description in built["topic"][0] for topic in setup.topics.values())
    assert setup.item in built["promise"][0] and setup.business in built["request"][0]


def test_only_a_local_reader_may_make_more_than_500_calls():
    assert ConversationReader("local-test", setup=AIRLINE, max_reads=5_000).max_reads == 5_000
    assert OllamaClaimReader("local-test", max_reads=5_000).max_reads == 5_000
    with pytest.raises(ValueError, match="between 1 and 500"):
        BoundedClaimReader("any-provider", max_reads=501)
    with pytest.raises(ValueError, match="between 1 and 100000"):
        OllamaClaimReader("local-test", max_reads=100_001)
    with pytest.raises(ValueError, match="local Ollama"):
        ConversationReader("some-model:cloud", setup=AIRLINE)


def test_the_summary_holds_counts_and_no_message_text():
    text = "Is my flight delayed?"
    result = _first(Scripted(_answers(request=ASK, topic=DELAY)), ("C", text), ("C", "Where is my bag, Sam?"))
    counts = summary([result])
    assert counts["asks"]["accepted"] == {"question": 1} and sum(counts["asks"]["review"].values()) == 1
    assert "Sam" not in json.dumps(counts) and text not in json.dumps(counts)


def test_the_label_sample_is_fixed_and_keeps_every_drawn_conversation_reserved(tmp_path):
    for company, count in (("Delta", 150), ("UPSHelp", 100)):
        exports = tmp_path / company / "exports"
        exports.mkdir(parents=True)
        (exports / "messages.csv").write_text(
            "conversation_id\n" + "".join(f"{company}{n}\n" for n in range(count)), encoding="utf-8")
    sample = draw(tmp_path, ["Delta1"])
    assert sample == draw(tmp_path, ["Delta1"])
    ids = [row["conversation_id"] for part in ("improve", "final_test") for row in sample[part]]
    assert (len(sample["improve"]), len(sample["final_test"]), len(set(ids))) == (60, 140, 200) and "Delta1" not in ids
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    assert reserved_ids(path) == {*ids, "Delta1"}
