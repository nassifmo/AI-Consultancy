"""A person's answers to open checks: they fill a gap in the records, never overrule them, and favour no group."""

import csv
from io import StringIO
import json

import pytest

from evaluator.analysis import analyze_loaded
from evaluator.causes import find_causes
from evaluator.exports import load_exports
from evaluator.findings import COLUMNS, QUESTIONS, Findings, open_questions, question_id, read_findings, sheet
from evaluator.quantities import count_quantities
from evaluator.verification import Verifier
from test_quantities import POLICY, _scenario
from test_reply_grounding import _read, _write

PRICED = ("late_escalations", "repeat_contacts")


class Case:
    """One hand-written scenario, its open questions, and the run with a person's answers."""

    def __init__(self, tmp_path, name):
        self.folder = tmp_path
        self.before = _scenario(tmp_path, name)
        self.data = load_exports(tmp_path / "exports", analysis=True, require_approval=True)
        self.path = tmp_path / "open_checks.csv"
        self.questions = self.ask(self.before)

    def ask(self, analysis, findings=None):
        return open_questions(analysis, Verifier(self.data, POLICY, findings=findings), priced=PRICED)

    def fill(self, answers, rows=None):
        rows = [dict(row) for row in rows or self.questions]
        for row in rows:
            if row["check"] in answers:
                row.update(answer=answers[row["check"]], checked_in="tracking system, screen 4", by="Reviewer")
        self.path.write_bytes(sheet(rows, Findings(), self.data))
        return self

    def run(self, **answers):
        if answers:
            self.fill(answers)
        findings = read_findings(self.path, self.data)
        result = json.loads(json.dumps(analyze_loaded(self.data, POLICY, findings=findings)))
        self.findings = findings
        return result


@pytest.fixture
def case(tmp_path):
    return lambda name: Case(tmp_path, name)


def _checks(analysis, number=0):
    reply = analysis["enquiries"][0]["checkpoint_result"]["verification"]["replies"][number]
    return {name: check["status"] for name, check in reply["criteria"].items()}


def _episode(analysis):
    return next(row for row in analysis["episodes"] if row["root_enquiry_id"] == row["all_contacts"][0])


def _states(analysis):
    return {row["check"]: row["state"] for row in analysis["person_findings"]["answers"]}


# ---------------------------------------------------------------- one question for each kind of gap


@pytest.mark.parametrize(("name", "expected"), [
    ("S1", []),                                       # everything is in the records
    ("S13", ["asked_item"]),                          # the reference matches two items: nothing else is asked yet
    ("S9", ["escalation", "recorded_arrival", "status"]),
    ("S31", ["stated_arrival"]),
    ("B5", ["escalation"]),
    ("B9", ["asked_again"]),
    ("B1", ["solved"]),                               # no single check is open
])
def test_each_gap_becomes_the_question_that_fills_it(case, name, expected):
    found = case(name).questions
    assert sorted(row["check"] for row in found) == expected
    for row in found:
        assert row["question"] and "cannot tell" in row["how_to_answer"] and row["why_open"]
        assert (row["answer"], row["checked_in"], row["by"]) == ("", "", "")


def test_the_sheet_does_not_name_the_group(case):
    found = case("S9")
    assert found.data.tables["responses"][0]["actor_id"] == "agent_v1"
    text = sheet(found.questions, Findings(), found.data).decode("utf-8-sig")
    assert "agent_v1" not in text and "assigned_arm" not in text


@pytest.mark.parametrize(("name", "expected"), [
    ("B7", []),                # the late escalation changes only a price
    ("B9", ["asked_again"]),   # asking again also decides whether the first enquiry was solved
])
def test_checks_without_a_price_are_not_asked_only_for_their_price(case, name, expected):
    found = case(name)
    assert [row["check"] for row in found.questions] == (expected or ["escalation"])
    assert [row["check"] for row in open_questions(found.before, Verifier(found.data, POLICY))] == expected


# ---------------------------------------------------------------- the answers in the next run


def test_the_item_that_was_asked_about_opens_the_other_checks(case):
    """A mistyped reference: before the answer nothing is known, after it every check of the reply runs."""
    found = case("S9")
    found.data.tables["enquiries"][0]["stated_reference"] = "BKG-T-ONTIEM"
    found.questions = found.ask(analyze_loaded(found.data, POLICY))
    assert [row["check"] for row in found.questions] == ["asked_item"]
    right = found.run(asked_item="BKG-T-ONTIME")
    assert _checks(right)["shipment_identity"] == "met" and _states(right) == {"asked_item": "used"}
    assert {row["check"] for row in found.ask(right, found.findings)} == {"escalation", "recorded_arrival", "status"}
    assert _checks(found.run(asked_item="BKG-T-DELAY"))["shipment_identity"] == "unmet"


def test_a_reply_that_only_asks_back(case):
    """It names no item, no status and no time, so no such check can fail. The later answer settles the enquiry."""
    found, answers = case("S13"), {"asked_item": "BKG-T-ONTIME", "other_item": "no", "status": "none", "stated_arrival": "none"}
    findings, result = None, found.before
    for _ in range(4):
        rows = found.ask(result, findings)
        if not rows:
            break
        found.fill(answers, list(csv.DictReader(StringIO(sheet(rows, findings or Findings(), found.data).decode("utf-8-sig")))))
        result, findings = found.run(), found.findings
    assert {name: state for name, state in _checks(result).items() if state != "not_applicable"} == {"shipment_identity": "met"}
    assert _episode(result)["initial_failure"] is False and rows == []


@pytest.mark.parametrize(("answer", "state"), [("yes", "met"), ("no", "unmet"), ("cannot tell", "unknown")])
def test_a_status_that_no_record_shows(case, answer, state):
    result = case("S9").run(status=answer)
    assert _checks(result)["milestone_status"] == state
    assert _states(result) == {"status": "cannot_tell" if answer == "cannot tell" else "used"}


def test_a_recorded_arrival_time_gives_the_error_in_hours(case):
    found = case("S9")
    claimed = found.data.tables["responses"][0]["claimed_eta"]
    assert _checks(found.before)["eta_accuracy"] == "unknown"
    assert _checks(found.run(recorded_arrival=claimed))["eta_accuracy"] == "met"
    late = found.run(recorded_arrival="2026-05-01 12:00 +02:00")
    assert _checks(late)["eta_accuracy"] == "unmet"


def test_a_reply_without_an_arrival_time_has_no_error_in_hours(case):
    found = case("S31")
    before, = count_quantities(found.before, eta_tolerance_hours=6)["groups"].values()
    result = found.run(stated_arrival="none")
    after, = count_quantities(result, eta_tolerance_hours=6)["groups"].values()
    assert before["lines"]["eta_hours"]["high"] is None
    assert after["lines"]["eta_hours"]["high"] == after["lines"]["eta_hours"]["low"]
    assert "stated_arrival" not in {row["check"] for row in found.ask(result, found.findings)}


@pytest.mark.parametrize(("answer", "count"), [("in time", "0"), ("not needed", "0"), ("late or never", "1")])
def test_an_escalation_that_the_records_do_not_show(case, answer, count):
    found = case("B5")
    group, = count_quantities(found.run(escalation=answer))["groups"].values()
    line = group["lines"]["late_escalations"]
    assert (str(line["low"]), str(line["high"])) == (count, count)


@pytest.mark.parametrize("complete", [True, False])
@pytest.mark.parametrize(("answer", "expected", "state"), [("yes", True, "failed"), ("no", False, "resolved")])
def test_a_contact_about_the_same_request(case, answer, expected, state, complete):
    """The answer also counts while the list of contacts is incomplete. Otherwise the same question would come back."""
    found = case("B9")
    if not complete:
        found.data.metadata["source_completeness"] = {"enquiries": "partial", "responses": "complete", "tracking_events": "complete"}
    result = found.run(asked_again=answer)
    episode = _episode(result)
    enquiry = next(row for row in result["enquiries"] if row["enquiry_id"] == episode["root_enquiry_id"])
    assert (episode["repeat_contact"], episode["outcome"]["state"]) == (expected, state)
    assert (enquiry["verification"]["repeat_contact"]["same_unresolved_request"], enquiry["outcome"]["state"]) == (expected, state)


@pytest.mark.parametrize(("answer", "state"), [("yes", "resolved"), ("no", "failed")])
def test_the_result_when_no_single_check_is_open(case, answer, state):
    found = case("B1")
    assert _episode(found.before)["outcome"]["state"] == "unknown"
    result = found.run(solved=answer)
    outcome = _episode(result)["outcome"]
    assert outcome["state"] == state and any(ref.startswith("findings#Q-") for ref in outcome["refs"])


def test_the_records_win_over_a_person(tmp_path, case):
    """An answer to a question that the records settle changes nothing, and the report says so."""
    found = case("S1")
    enquiry, reply = found.data.tables["enquiries"][0], found.data.tables["responses"][0]
    row = dict.fromkeys(COLUMNS, "") | {"question_id": question_id("status", enquiry, reply), "check": "status",
                                        "enquiry_id": enquiry["enquiry_id"], "reply_id": reply["response_id"]}
    result = found.fill({"status": "no"}, [row]).run()
    assert _states(result) == {"status": "records_settle_it"}
    assert result["episodes"] == json.loads(json.dumps(found.before["episodes"]))


# ---------------------------------------------------------------- what binds an answer


def test_without_a_sheet_nothing_changes_and_with_one_the_run_has_another_number(case):
    found = case("S9")
    plain = analyze_loaded(found.data, POLICY)
    assert plain == found.before and "person_findings" not in plain
    answered = found.run(status="yes")
    assert answered["run_provenance"]["run_id"] != plain["run_provenance"]["run_id"]
    assert "A person answered 1 check that" in " ".join(answered["limitations"])
    with pytest.raises(ValueError, match="another sheet of open checks"):
        find_causes(answered, found.data, POLICY)
    assert find_causes(answered, found.data, POLICY, findings=found.findings)["run_id"] == answered["run_provenance"]["run_id"]


def test_an_answer_is_refused_when_its_records_have_changed(tmp_path, case):
    found = case("S9").fill({"status": "yes"})
    rows, fields = _read(tmp_path / "exports" / "responses.csv")
    rows[0]["message_text"] = "Another text."
    _write(tmp_path / "exports" / "responses.csv", rows, fields)
    with pytest.raises(ValueError, match="have changed since the question was asked"):
        read_findings(found.path, load_exports(tmp_path / "exports", analysis=True))


@pytest.mark.parametrize(("change", "message"), [
    ({"by": ""}, "name who answered"),
    ({"checked_in": " "}, "where they looked"),
    ({"answer": "maybe"}, "write yes, no or cannot tell"),
    ({"check": "grade"}, "not a question of the evaluator"),
    ({"enquiry_id": "ENQ-X"}, "not in this export"),
])
def test_an_answer_that_cannot_be_used_is_refused(case, change, message):
    found = case("S9")
    row = next(dict(row) for row in found.questions if row["check"] == "status")
    row |= {"answer": "yes", "checked_in": "system", "by": "Reviewer"} | change
    found.path.write_bytes(sheet([row], Findings(), found.data))
    with pytest.raises(ValueError, match=message):
        read_findings(found.path, found.data)


@pytest.mark.parametrize(("check", "answer", "message"), [
    ("recorded_arrival", "tomorrow", "write a time with its time zone"),
    ("recorded_arrival", "2026-03-15 10:00", "add the time zone"),
    ("recorded_arrival", "none", "write a time"),
    ("escalation", "yes", "write in time, late or never, not needed"),
])
def test_an_answer_in_another_form_is_refused(case, check, answer, message):
    found = case("S9").fill({check: answer})
    with pytest.raises(ValueError, match=message):
        read_findings(found.path, found.data)


def test_an_item_of_nobody_is_refused(case):
    found = case("S13").fill({"asked_item": "BKG-UNKNOWN"})
    with pytest.raises(ValueError, match="hold no single shipment 'BKG-UNKNOWN'"):
        read_findings(found.path, found.data)


def test_a_sheet_from_a_spreadsheet_program(case):
    """Another separator is fine. The same question twice, a missing column or another encoding is not."""
    found = case("S9").fill({"status": "Yes "})
    rows = list(csv.DictReader(StringIO(found.path.read_bytes().decode("utf-8-sig"))))
    text = StringIO()
    writer = csv.DictWriter(text, COLUMNS, delimiter=";")
    writer.writeheader()
    writer.writerows(rows)
    found.path.write_text(text.getvalue(), encoding="utf-8-sig")
    assert [answer.value for answer in read_findings(found.path, found.data)] == [True]
    found.path.write_bytes(sheet([*rows, *rows], Findings(), found.data))
    with pytest.raises(ValueError, match="in the sheet twice"):
        read_findings(found.path, found.data)
    found.path.write_text("question_id,answer\nQ-1,yes\n", encoding="utf-8")
    with pytest.raises(ValueError, match="misses the columns"):
        read_findings(found.path, found.data)
    found.path.write_bytes("question_id,by\nQ-1,Zoé\n".encode("cp1252"))
    with pytest.raises(ValueError, match="CSV UTF-8"):
        read_findings(found.path, found.data)


def test_the_next_sheet_keeps_every_answer(case):
    """The newest sheet is complete, and what a person could not tell is not asked again."""
    found = case("S9")
    result = found.run(status="cannot tell", escalation="not needed")
    left = found.ask(result, found.findings)
    assert "status" not in {row["check"] for row in left} and "escalation" not in {row["check"] for row in left}
    found.path.write_bytes(sheet(left, found.findings, found.data))
    again = read_findings(found.path, found.data)
    assert {(answer.check, answer.answer, answer.by) for answer in again} == {
        ("status", "cannot tell", "Reviewer"), ("escalation", "not needed", "Reviewer")}


def test_every_question_can_be_worded():
    for question in QUESTIONS.values():
        assert question.text.format(item="shipment", days=7).endswith("?") and question.how.format(item="shipment")
