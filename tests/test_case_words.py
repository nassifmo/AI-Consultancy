"""The company says what the words in its case records mean, and a delay that is recorded after the right answer.

Scenario S2 as a company's file: the shipment is 48 hours late, an AI answers at 09:01, a case is passed on at 09:02, a
person updates the customer at 15:00, and the case ends three days later. The words of the case are the company's own.
"""

from copy import deepcopy
import json
import shutil
from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from evaluator.case_words import CaseWords
from evaluator.company_criteria import load_criteria, policy_for
from evaluator.exports import load_exports
from evaluator.findings import unexplained_case_words
from evaluator.recommend import missing_answers
from evaluator.sentence_reader import EXPECTED, NONE
from evaluator.verification import Verifier, verify_exports
from pilot.approval import approve_exports
from test_claim_verification import POLICY, _declare_company_scenario, _read, _write
from test_company_criteria import BASE, EXAMPLE, _edited
from test_sentence_reading import Listed

SCENARIO = EXAMPLE.parents[2] / "datagen" / "datasets" / "scenarios" / "S2" / "exports"
RIGHT = "Shipment BKG-T-DELAY has departed. Estimated arrival: {}."
WORDS = {"passed_on": ["Forwarded"], "solved": ["Done"], "not_solved": ["Gave up"]}


def _checked(tmp_path, *, words=WORDS, passed="Forwarded", end="Done", code="", reason="other", closed=True,
             stated="17 March 2026 12:00 UTC", change=None):
    """``change`` edits the tables of the company before they are approved: it gets a dict of row lists."""
    exports = shutil.copytree(SCENARIO, tmp_path / "exports")
    names = ("responses", "cases", "case_history")
    tables, fields = {}, {}
    for name in names:
        tables[name], fields[name] = _read(exports / f"{name}.csv")
    for reply in tables["responses"]:
        reply["message_text"] = RIGHT.format(stated)
    tables["cases"][0].update(reason=reason, closure_code=code)
    history = tables["case_history"]
    history[2]["new_value"], history[3]["old_value"], history[4]["new_value"] = passed, passed, end
    if not closed:
        tables["cases"][0]["closed_at"] = ""
        history.pop()
    tracking = exports / "tracking_events.json"
    tables["events"] = json.loads(tracking.read_text(encoding="utf-8"))
    if change:
        change(tables)
    for name in names:
        _write(exports / f"{name}.csv", tables[name], [*fields[name], *({key for row in tables[name] for key in row} - set(fields[name]))])
    tracking.write_text(json.dumps(tables["events"]), encoding="utf-8")
    _declare_company_scenario(exports)
    approved = approve_exports(exports, tmp_path / "approved", reviewer="Test reviewer", note="Reviewed the synthetic evidence fixture.")["exports_path"]
    policy = deepcopy(POLICY)
    policy["verification"].update({} if words is None else {"case_words": words})
    reader = Listed({"has departed": ("departed", EXPECTED), "Estimated arrival": (NONE, EXPECTED)})
    result, = verify_exports(approved, policy, claim_reader=reader)["enquiries"]
    return result


def _state(result):
    return result["outcome"]["state"], result["verification"].get("unexplained_case_words")


@pytest.mark.parametrize(("words", "state", "asked"), [
    (WORDS, "resolved", None),
    ({"passed_on": [" FORWARDED "], "solved": ["done"]}, "resolved", None),     # capital letters and spaces do not matter
    (None, "unknown", {"passed_on": ["Done", "Forwarded"]}),                    # nobody has said what they mean
    ({"solved": ["Done"]}, "unknown", {"passed_on": ["Forwarded"]}),
    ({"passed_on": ["Forwarded"]}, "unknown", {"ending": ["Done"]}),
])
def test_only_the_company_can_say_what_its_words_mean(tmp_path, words, state, asked):
    assert _state(_checked(tmp_path, words=words)) == (state, asked)


@pytest.mark.parametrize(("case", "state", "asked"), [
    ({"end": "GAVE UP"}, "closed_unresolved", None),
    ({"end": "Closed"}, "unknown", {"ending": ["Closed"]}),              # "closed" does not say whether it was solved
    ({"end": "Closed", "code": "Done"}, "resolved", None),               # the closing code says more than the status
    ({"end": "Closed", "code": "Gave up"}, "closed_unresolved", None),
    ({"end": "Done", "code": "customer_unreachable"}, "closed_unresolved", None),  # a code of our own format keeps its meaning
    ({"closed": False}, "escalated_open", None),
])
def test_how_a_case_ended(tmp_path, case, state, asked):
    assert _state(_checked(tmp_path, **case)) == (state, asked)


def _ends_twice(second):
    def change(tables):
        first = tables["case_history"][-1]
        tables["case_history"].append({**first, "history_id": "CH-S2-6", "changed_at": "2026-03-14T10:00:00+00:00", "old_value": "Done", "new_value": second})
        tables["cases"][0]["closed_at"] = first["changed_at"]
    return change


def test_solved_and_later_closed_are_one_ending(tmp_path):
    """Many systems close a solved case by themselves some days later. Opening it again is different."""
    words = {**WORDS, "solved": ["Done", "Closed"]}
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    assert _state(_checked(tmp_path / "a", words=words, change=_ends_twice("Closed"))) == ("resolved", None)
    assert _checked(tmp_path / "b", words=words, change=_ends_twice("In work"))["outcome"]["state"] == "escalated_open"


@pytest.mark.parametrize(("queue", "deadline"), [("Operations", "on_time"), ("forwarded", "on_time"), ("Invoicing", None)])
def test_a_recorded_team_says_more_than_the_status(tmp_path, queue, deadline):
    result = _checked(tmp_path, change=lambda tables: tables["case_history"][2].update(destination_queue=queue))
    assert result["criteria"]["escalation_deadline"].get("deadline_state") == deadline


def test_an_unexplained_word_is_never_proof_that_nothing_happened(tmp_path):
    """The case has the reason that our own format uses. Without the company's answer, "Forwarded" may be the passing on."""
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    open_case = _checked(tmp_path / "a", words=None, reason="delay_investigation")
    assert open_case["criteria"]["escalation_deadline"]["status"] == "unknown"
    # Once the company has named its words for passing on, every other word means something else.
    missed = _checked(tmp_path / "b", words={"passed_on": ["Sent to Operations"]}, reason="delay_investigation")
    assert missed["criteria"]["escalation_deadline"]["deadline_state"] == "missed"


# ---------------------------------------------------------------- a delay that is recorded after the right answer

ORIGINAL = "15 March 2026 10:00 UTC"


def _later(*, case=None, known="2026-03-09T20:00:00+00:00"):
    """The delay is recorded in the evening, hours after the answer. ``case``: opened at once and closed at this time."""
    def change(tables):
        for event in tables["events"]:
            if event["event_id"] == "E-D5":
                event["event_created_datetime"] = known
        tables["responses"] = tables["responses"][:1]
        tables["case_history"], tables["cases"] = [], []
        if case:
            tables["cases"] = [{"case_id": "CAS-X", "enquiry_id": "ENQ-S02", "opened_at": "2026-03-09T09:01:30+00:00", "reason": "other",
                                "owner_id": "HUM-T1", "closed_at": case}]
    return change


@pytest.mark.parametrize(("change", "stated", "outcome", "needed"), [
    (_later(), ORIGINAL, "resolved", False),                       # answered rightly, nothing open: the later delay is a new matter
    (_later(), "19 March 2026 12:00 UTC", "unknown", True),        # the answer was wrong, so the enquiry was not done
    (_later(case="2026-03-09T12:00:00+00:00"), ORIGINAL, "resolved", False),  # the case was closed before the delay
    (_later(case="2026-03-10T12:00:00+00:00"), ORIGINAL, "unknown", True),    # somebody was still working on it
    (_later(known="2026-03-09T08:00:00+00:00"), "17 March 2026 12:00 UTC", "unknown", True),  # the delay was known, and nobody passed it on
])
def test_an_enquiry_that_was_done_does_not_wait_for_a_later_delay(tmp_path, change, stated, outcome, needed):
    result = _checked(tmp_path, stated=stated, change=change)
    assert result["verification"]["escalation"]["required"] is needed
    assert (result["outcome"]["state"] == "resolved") is (outcome == "resolved")


# ---------------------------------------------------------------- the criteria document


def test_an_empty_entry_changes_nothing(tmp_path):
    empty = load_criteria(EXAMPLE)
    assert "passed_on" in EXAMPLE.read_text(encoding="utf-8")
    assert empty.cases is None and "case" not in json.dumps([list(empty.model_dump(mode="json")), list(policy_for(empty, BASE)["verification"])])
    stated = policy_for(load_criteria(_edited(tmp_path, ("passed_on: []", "passed_on: [Forwarded, تم التحويل]"))), BASE)
    assert stated["verification"]["case_words"] == {"passed_on": ["Forwarded", "تم التحويل"], "solved": [], "not_solved": []}
    assert stated["version"] != policy_for(empty, BASE)["version"]


@pytest.mark.parametrize(("pairs", "message"), [
    ([("  solved: [] ", "  solved: [Done] "), ("not_solved: [] ", "not_solved: [DONE] ")], "one meaning only"),
    ([("passed_on: []", "passed_on: Forwarded")], "valid list"),
    ([("passed_on: []", "sent_on: []")], "Extra inputs"),
])
def test_each_word_has_one_meaning(tmp_path, pairs, message):
    with pytest.raises(ValidationError, match=message):
        load_criteria(_edited(tmp_path, *pairs))


@pytest.mark.parametrize("words", [["Done"], {"solved": "Done"}, {"finished": ["Done"]}, {"solved": [" "]}])
def test_settings_with_a_mistake_are_refused(words):
    policy = deepcopy(POLICY)
    policy["verification"]["case_words"] = words
    with pytest.raises(ValueError, match="case_words"):
        Verifier(load_exports(SCENARIO), policy)


def test_the_page_asks_the_company_about_its_words():
    """Three enquiries wait for two answers. The one outside the comparison is not counted."""
    def enquiry(name, words, eligible=True):
        check = {"verification": {"replies": [], **({"unexplained_case_words": words} if words else {})}}
        episode = {"root_enquiry_id": name, "all_contacts": [name], "assigned_arm": "agent_v1", "eligible": eligible, "exclusion_reasons": [] if eligible else ["out_of_scope"]}
        return {"enquiry_id": name, "checkpoint_result": check}, episode

    found = [enquiry("E1", {"passed_on": ["Forwarded"]}), enquiry("E2", {"ending": ["Closed"]}), enquiry("E3", {"ending": ["Done"], "passed_on": ["Forwarded"]}),
             enquiry("E4", None), enquiry("E5", {"ending": ["Archived"]}, eligible=False)]
    analysis = {"enquiries": [row for row, _ in found], "episodes": [episode for _, episode in found], "data_readiness": {}}
    assert unexplained_case_words(analysis) == (3, {"ending": ["Closed", "Done"], "passed_on": ["Forwarded"]})
    stated = SimpleNamespace(limits=SimpleNamespace(eta_failed_after_hours=6), field="shipping", mistyped_numbers=False, status_if_units_differ="newest")
    note, = missing_answers(analysis, stated)
    assert note == ("In 3 enquiries the case records use words that only the company can explain. Was the request settled when a case ended with these "
                    "words: Closed, Done? Which of these words mean that a case was passed on to the team that solves it: Forwarded? "
                    "(cases in the criteria document)")
    analysis = {"enquiries": [], "episodes": [], "data_readiness": {"possible_follow_ups": [{"enquiry_id": f"E{n}"} for n in range(7)]}}
    note, = missing_answers(analysis, stated)
    assert note.startswith("7 contacts have no group") and "E0, E1, E2, E3, E4 and 2 more." in note


def test_every_other_word_is_an_open_one_once_the_endings_are_named():
    unknown, named = CaseWords(), CaseWords.of({"case_words": WORDS})
    assert (unknown.is_open("In work"), named.is_open("In work"), named.is_open("done"), named.is_open("")) == (False, True, False, False)
    assert unknown.closes("Closed") and named.closes("gave up") and named.ending("Closed") is None
