"""Pages for two separate labellers, their shared label and the comparison with the evaluator."""

import json
from pathlib import Path

import pytest

from test_conversation_results import FakeModel, _exports
from validation import label_measure as measuring
from validation import label_sheet as sheet

ROOT = Path(__file__).resolve().parents[1]
YES = {"asks": "yes"}
# What two careful people would say about the hand-worked conversations of test_conversation_results.
TRUTH = {
    "A1": {**YES, "topic": "delay", "handling": "answered"}, "A3": {"asks": "no"},
    "B1": {**YES, "topic": "baggage", "handling": "moves_to_private"},
    "C1": {**YES, "topic": "delay", "handling": "none"}, "C3": {**YES, "topic": "delay", "handling": "answered"},
    "D1": {**YES, "topic": "booking", "handling": "no_reply"}, "E1": {**YES, "topic": "baggage", "handling": "no_reply"},
    "F1": {**YES, "topic": "baggage", "handling": "answered"},  # the evaluator reads only a courtesy or a promise
    "G1": {**YES, "topic": "status", "handling": "answered"}, "G3": {"asks": "no"},
    "H1": {**YES, "topic": "other", "handling": "none"},
}


@pytest.fixture
def setting(tmp_path):
    """Exports, a drawn sample, both pages and a way to write someone's labels."""
    _exports(tmp_path / "data" / "TestAir")
    rows = [{"company": "TestAir", "conversation_id": name} for name in "ABCDEFGH"]
    sample = tmp_path / "sample.json"
    sample.write_text(json.dumps({"seed": 1, "excluded": [], "improve": rows, "final_test": rows}), encoding="utf-8")
    counts = sheet.make(tmp_path / "data", sample, tmp_path / "pages")
    assert counts == {part: {"conversations": 8, "customer_messages": 11} for part in ("improve", "final_test")}

    def labels(name, part="improve", finished=True, page_id=None, **changes):
        page = sheet.read_page(tmp_path / "pages" / f"{part}.html")
        ids = {message["id"].rsplit("#", 1)[-1]: message["id"] for talk in page["conversations"] for message in talk["messages"]}
        path = tmp_path / f"{name}_{part}.json"
        path.write_text(json.dumps({
            "page_id": page_id or page["page_id"], "part": part, "name": name, "finished": finished, "seconds": {"TestAir/A": 80},
            "labels": {ids[key]: value for key, value in {**TRUTH, **changes}.items()}}), encoding="utf-8")
        return path

    return tmp_path, sample, labels


def _measure(setting, first, second, monkeypatch, **options):
    folder, sample, _ = setting
    monkeypatch.setattr(measuring, "ConversationReader", FakeModel)
    return measuring.measure(folder / "data", sample, first, second, folder / "answers.jsonl", model="local-test", **options)


def test_the_page_holds_the_whole_conversation_and_no_evaluator_answer(setting):
    folder, _, _ = setting
    text = (folder / "pages" / "improve.html").read_text(encoding="utf-8")
    page = sheet.read_page(folder / "pages" / "improve.html")
    first = page["conversations"][0]
    assert [message["text"] for message in first["messages"]] == ["Is my flight delayed?", "It leaves at 7:45 from gate B.", "Thanks!"]
    assert "baggage" in first["topics"] and set(page["questions"]["handling"]["choices"]) == {*sheet.HANDLING, "unclear"}
    assert not any("seen" in message or "questions" in message for talk in page["conversations"] for message in talk["messages"])
    assert "http" not in text and "src=" not in text  # nothing is loaded from or sent to a network


def test_message_text_cannot_break_out_of_the_page(tmp_path):
    _exports(tmp_path / "data" / "TestAir", {"A": [(0, "C", "</script><script>alert(1)</script>")]})
    rows = [{"company": "TestAir", "conversation_id": "A"}]
    sample = tmp_path / "sample.json"
    sample.write_text(json.dumps({"improve": rows, "final_test": []}), encoding="utf-8")
    sheet.make(tmp_path / "data", sample, tmp_path / "pages")
    assert "<script>alert" not in (tmp_path / "pages" / "improve.html").read_text(encoding="utf-8")
    assert sheet.read_page(tmp_path / "pages" / "improve.html")["conversations"][0]["messages"][0]["text"].endswith("</script>")


def test_pages_stay_outside_the_repository_and_are_never_replaced(setting):
    folder, sample, _ = setting
    with pytest.raises(ValueError, match="outside the repository"):
        sheet.make(folder / "data", sample, ROOT / "runs" / "pages")
    with pytest.raises(ValueError, match="labels belong to one page"):
        sheet.make(folder / "data", sample, folder / "pages")


def test_only_differing_questions_come_back(setting):
    folder, _, labels = setting
    first = labels("Ana")
    second = labels("Ben", A3={**YES, "topic": "other", "handling": "no_reply"}, G1={**TRUTH["G1"], "topic": "delay"})
    assert sheet.differences(first, second, folder / "pages") == {"messages_with_a_difference": 2, "conversations": 2}
    page = sheet.read_page(folder / "pages" / "improve_differences.html")
    asked = {message["id"].rsplit("#", 1)[-1]: message["questions"] for talk in page["conversations"] for message in talk["messages"]
             if message["side"] == "customer"}
    assert asked == {"A1": [], "A3": ["asks", "topic", "handling"], "G1": ["topic"], "G3": []}
    assert page["conversations"][0]["messages"][2]["seen"]["Ana"] == {"asks": "no"}


def test_two_equal_labellers_and_the_evaluator_are_compared(setting, monkeypatch):
    _, _, labels = setting
    result = _measure(setting, labels("Ana"), labels("Ben"), monkeypatch)
    assert result["people"]["asks"] == {"same": 11, "of": 11, "share": 1, "kappa": 1}
    assert (result["customer_messages"], result["questions_without_a_shared_label"]) == (11, {})
    ai = result["evaluator"]
    assert (ai["requests_missed"]["count"], ai["requests_missed"]["of"]) == (0, 9)
    assert ai["reply_judged_the_same"]["of"] + ai["sent_to_review"]["count"] == 9  # a request is judged or sent to a person
    assert ai["reply_judged_the_same"]["of"] - ai["reply_judged_the_same"]["count"] == 1  # F1
    assert ai["seen_where_people_see_no_request"]["count"] == 0
    assert result["rules_alone"]["sent_to_review"]["count"] == 0
    assert result["targets"]["requests_missed"] == {"target": "at most 10%", "met": True}
    same = result["reply_on_the_same_messages"]  # the rules get no credit or blame for replies that the AI left to a person
    assert same["evaluator"] == ai["reply_judged_the_same"] and same["rules_alone"]["of"] == same["evaluator"]["of"]
    assert not {"text", "quote"} & set(json.dumps(result))
    assert "flight" not in json.dumps(result)  # counts only


def test_a_message_without_a_shared_label_is_left_out_until_both_decide(setting, monkeypatch):
    folder, _, labels = setting
    first = labels("Ana")
    second = labels("Ben", D1={"asks": "no"}, B1={**TRUTH["B1"], "handling": "unclear"})
    result = _measure(setting, first, second, monkeypatch)
    assert result["questions_without_a_shared_label"] == {"asks": 1, "handling": 1}
    assert result["evaluator"]["requests_missed"]["of"] == 8 and result["people"]["asks"]["same"] == 10

    sheet.differences(first, second, folder / "pages")
    page = sheet.read_page(folder / "pages" / "improve_differences.html")
    ids = [message["id"] for talk in page["conversations"] for message in talk["messages"] if message.get("questions")]
    decided = folder / "decided.json"
    decided.write_text(json.dumps({"page_id": page["page_id"], "part": page["part"], "name": "Both", "finished": True, "seconds": {}, "labels": {
        name: {"handling": "moves_to_private"} if "#B1" in name else TRUTH["D1"] for name in ids}}), encoding="utf-8")
    result = _measure(setting, first, second, monkeypatch, decided_path=decided)
    assert result["questions_without_a_shared_label"] == {} and result["evaluator"]["requests_missed"]["of"] == 9
    assert result["people"]["asks"]["same"] == 10  # deciding together does not raise the agreement between the two


def test_labels_that_cannot_be_compared_are_refused(setting, monkeypatch):
    _, _, labels = setting
    first = labels("Ana")
    for second, message in ((labels("Ben", finished=False), "not finished"), (labels("Cem", page_id="other"), "another page"), (first, "same name")):
        with pytest.raises(ValueError, match=message):
            _measure(setting, first, second, monkeypatch)


def test_the_final_test_is_used_once(setting, monkeypatch):
    folder, _, labels = setting
    files = labels("Ana", part="final_test"), labels("Ben", part="final_test")
    _measure(setting, *files, monkeypatch)
    with pytest.raises(ValueError, match="already used"):
        _measure(setting, *files, monkeypatch)
    _measure(setting, *files, monkeypatch, again="The first run stopped.")
    assert [use["reason"] for use in json.loads((folder / "final_test_used.json").read_text(encoding="utf-8"))] == [
        "first use", "The first run stopped."]


def test_a_stopped_model_gives_no_result_and_does_not_use_up_the_final_test(setting, monkeypatch):
    folder, sample, labels = setting

    class Stopped(FakeModel):
        def _ready(self):
            return False

    monkeypatch.setattr(measuring, "ConversationReader", Stopped)
    files = labels("Ana", part="final_test"), labels("Ben", part="final_test")
    with pytest.raises(ValueError, match="stopped answering"):
        measuring.measure(folder / "data", sample, *files, folder / "answers.jsonl", model="local-test")
    assert not (folder / "final_test_used.json").exists()


def test_agreement_takes_out_chance():
    first = {str(number): {"asks": "yes" if number < 8 else "no"} for number in range(10)}
    second = {key: {"asks": "yes"} for key in first}
    assert measuring.agreement(first, second, "asks") == {"same": 8, "of": 10, "share": 0.8, "kappa": pytest.approx(0)}


def test_the_interval_follows_whole_conversations():
    alone = measuring._share([(str(number), number % 2 == 0) for number in range(40)])
    together = measuring._share([(str(number // 10), number // 10 % 2 == 0) for number in range(40)])
    assert alone["share"] == together["share"] == 0.5
    assert together["interval"][1] - together["interval"][0] > alone["interval"][1] - alone["interval"][0]
