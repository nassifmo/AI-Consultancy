"""Numbers with a typing mistake: a hint without the company's rule, one certain item with it, and never a proof against a reply.

Scenario S28: customer CUS-T1 asks about BKG-T-D24 and gets a right answer a minute later. CUS-T1 also holds BKG-T-D24P.
"""

import json

import pytest

from evaluator.analysis import analyze_loaded
from evaluator.company_criteria import load_criteria, policy_for
from evaluator.exports import load_exports
from evaluator.findings import Findings, mistyped_numbers, open_questions, read_findings, sheet
from evaluator.recommend import missing_answers
from evaluator.tracking import one_typing_mistake
from evaluator.verification import Verifier
from pilot.salesforce import References
from reviewed_fixture import reviewed_fixture
from test_kpi_definitions import POLICY, PROJECT, assigned, continuation, read_csv, write_csv

RIGHT, WRONG, NEXT_DAY = "BKG-T-D24", "BKG-T-DD24", "2026-03-10T09:00:00+00:00"
SAME = "When will the vessel arrive at Rotterdam?"
CRITERIA = PROJECT / "fields" / "shipping" / "criteria.example.yaml"


def _policy(**rules):
    return {**POLICY, "verification": {**POLICY["verification"], **rules}}


class Run:
    def __init__(self, exports, rules):
        self.policy, self.data = _policy(**rules), load_exports(reviewed_fixture(exports), analysis=True)
        self.result = analyze_loaded(self.data, self.policy)
        self.enquiry = next(row for row in self.result["enquiries"] if row["enquiry_id"] == "ENQ-S28")
        self.episode = next(row for row in self.result["episodes"] if row["root_enquiry_id"] == "ENQ-S28")
        self.identity, self.state = self.enquiry["criteria"]["shipment_identity"], self.enquiry["outcome"]["state"]

    def questions(self):
        return open_questions(self.result, Verifier(self.data, self.policy))

    def answered(self, path, **answers):
        """The same records after a person filled in the sheet."""
        rows = self.questions()
        for row in rows:
            if row["check"] in answers:
                row.update(answer=answers[row["check"]], checked_in="booking system", by="Reviewer")
        path.write_bytes(sheet(rows, Findings(), self.data))
        result = json.loads(json.dumps(analyze_loaded(self.data, self.policy, findings=read_findings(path, self.data))))
        return next(row for row in result["enquiries"] if row["enquiry_id"] == "ENQ-S28")


@pytest.fixture
def run(tmp_path):
    def build(typed=WRONG, *, later=None, reply=None, again=None, shipments=(), complete=True, first=None, **rules):
        (folder := tmp_path / f"run{len(list(tmp_path.iterdir()))}").mkdir()
        exports, (root,) = assigned(folder, "S28")
        rows = [{**root, "stated_reference": typed, **(first or {})}]
        if later:
            rows.append({**continuation(root, "LATER", NEXT_DAY, SAME), "related_enquiry_id": "", "contact_relation": "initial", **later})
        write_csv(exports / "enquiries.csv", [{**dict.fromkeys(key for one in rows for key in one), **row} for row in rows])
        if reply:
            sent = read_csv(exports / "responses.csv")
            write_csv(exports / "responses.csv", [{**row, **text} for text in (reply, again) if text for row in sent])
        if shipments:
            write_csv(exports / "shipments.csv", [*(known := read_csv(exports / "shipments.csv")), *({**known[0], **row} for row in shipments)])
        if not complete:
            path = exports / "export_metadata.json"
            metadata = json.loads(path.read_text(encoding="utf-8"))
            tables = ("customers", "shipments", "tracking_events", "enquiries", "responses", "agent_runs", "cases", "case_history", "agent_work")
            metadata["source_completeness"] = {**dict.fromkeys(tables, "complete"), "shipments": "partial"}
            path.write_text(json.dumps(metadata), encoding="utf-8")
        return Run(exports, rules)
    return build


# ---------------------------------------------------------------- what one typing mistake is


@pytest.mark.parametrize(("typed", "expected"), [
    ("BKG000100299", False),   # the number itself
    ("BKG000700299", True),    # one digit changed
    ("BKG00010299", True),     # one missing
    ("BKG0001002999", True),   # one added at the end
    ("BKG0000100299", True),   # one doubled
    ("BKG000102099", True),    # two neighbours swapped
    ("BKX000100299", True),    # a letter changed
    ("BKG000700288", False),   # two changed
    ("BKG000102909", False),   # two changed, not neighbours
    ("BKG0001299", False),     # two missing
    ("BKG00100299", True),
    ("GBK000100299", False),
    ("", False),
])
def test_one_typing_mistake(typed, expected):
    assert one_typing_mistake(typed, "BKG000100299") is expected is one_typing_mistake("BKG000100299", typed)


# ---------------------------------------------------------------- with and without the company's rule


@pytest.mark.parametrize("rules", [{}, {"mistyped_numbers": False}])
def test_without_the_rule_the_number_is_only_a_hint(run, rules):
    found = run(**rules)
    assert (found.state, found.identity["status"]) == ("unknown", "unknown")
    assert found.enquiry["verification"]["mistyped_number"] == {"given": WRONG, "near": [RIGHT], "of_another_customer": False, "read_as": None}
    question, = [row for row in found.questions() if row["check"] == "asked_item"]
    assert "One typing mistake away: BKG-T-D24." in question["why_open"]
    assert mistyped_numbers(found.result) == 1


def test_with_the_rule_every_check_runs_and_the_result_says_why(run):
    found = run(mistyped_numbers=True)
    assert (found.state, found.identity["status"], found.identity["read_as"]) == ("resolved", "met", RIGHT)
    assert found.questions() == [] and mistyped_numbers(found.result) == 0
    note, = missing_answers(found.result, load_criteria(CRITERIA).model_copy(update={"mistyped_numbers": True}))
    assert note.endswith("as the company allows: ENQ-S28 (BKG-T-DD24 as BKG-T-D24).")


def test_a_right_number_is_never_read_as_another_one(run):
    """BKG-T-D24 and BKG-T-D24P are one typing mistake apart. Both exist, so the number means what it says."""
    plain, ruled = run(RIGHT), run(RIGHT, mistyped_numbers=True)
    assert plain.enquiry == ruled.enquiry and "mistyped_number" not in ruled.enquiry["verification"]


@pytest.mark.parametrize("options", [
    {"typed": "BKG-T-D24X"},                                                          # two shipments fit
    {"typed": "BKG-T-TD42"},                                                          # two mistakes: nothing fits
    {"typed": "D245"},                                                                # too short to say anything
    {"typed": ""},
    {"shipments": [{"booking_ref": WRONG, "bl_ref": "X", "container_refs": "SYNU9000999", "customer_id": "CUS-T2"}]},  # a real number of somebody else
    {"complete": False},                                                              # the right shipment may be missing from the files
    {"first": {"confirmed_reference": "BKG-T-DELAY", "reference_confirmed_at": "2026-03-12T09:00:00+00:00"}},  # staff found another one later
])
def test_the_rule_stays_out_of_every_doubtful_case(run, options):
    found = run(mistyped_numbers=True, **options)
    assert found.state == "unknown" and "read_as" not in found.identity


def test_the_same_number_confirmed_later_does_not_stop_the_rule(run):
    found = run(mistyped_numbers=True, first={"confirmed_reference": RIGHT, "reference_confirmed_at": "2026-03-12T09:00:00+00:00"})
    assert (found.state, found.identity["read_as"]) == ("resolved", RIGHT)


def test_a_number_that_we_read_never_proves_a_reply_about_the_wrong_shipment(run):
    """The typed number may have meant the shipment of the reply after all. Only an exact number proves a failure."""
    other = {"shipment_reference": "BKG-T-DELAY", "message_text": "BKG-T-DELAY has departed."}
    assert run(RIGHT, reply=other).identity["status"] == "unmet"


def test_that_reply_stays_open_if_the_number_was_mistyped(run):
    found = run(mistyped_numbers=True, reply={"shipment_reference": "BKG-T-DELAY", "message_text": "BKG-T-DELAY has departed."})
    assert found.identity["status"] == "unknown" and found.state != "failed"


# ---------------------------------------------------------------- the customer named another shipment of their own


OTHER = {"shipment_reference": "BKG-T-D24", "message_text": "BKG-T-D24 has departed. The current Rotterdam ETA is 16 March at 11:00 local time."}


def test_a_person_can_say_which_shipment_was_meant(run, tmp_path):
    found = run("BKG-T-ONTIME", reply=OTHER)
    assert (found.state, found.identity["status"]) == ("failed", "unmet")  # as long as nobody looks it up
    question, = found.questions()
    assert question["check"] == "meant_item" and "The reply is about BKG-T-D24." in question["why_open"]
    assert found.answered(tmp_path / "a.csv", meant_item="BKG-T-D24")["outcome"]["state"] == "resolved"


def test_two_such_replies_raise_one_question(run, tmp_path):
    found = run("BKG-T-ONTIME", reply=OTHER, again={**OTHER, "response_id": "RSP-2", "sent_at": "2026-03-09T09:30:00+00:00"})
    assert [row["check"] for row in found.questions()] == ["meant_item"]
    assert found.answered(tmp_path / "a.csv", meant_item="BKG-T-D24")["outcome"]["state"] == "resolved"


@pytest.mark.parametrize("answer", ["BKG-T-ONTIME", "cannot tell"])
def test_the_reply_stays_failed_if_the_number_was_right(run, tmp_path, answer):
    assert run("BKG-T-ONTIME", reply=OTHER).answered(tmp_path / "a.csv", meant_item=answer)["outcome"]["state"] == "failed"


FIRST = {"message_text": "BKG-T-ONTIME has departed.", "shipment_reference": "BKG-T-ONTIME"}
STAFF = {**OTHER, "response_id": "RSP-2", "sent_at": "2026-03-09T09:30:00+00:00", "actor_type": "human", "actor_id": "HUM-T1"}


def test_staff_who_name_another_shipment_after_an_answer_leave_it_open_which_one_was_meant(run, tmp_path):
    """Two answers of the company contradict each other. Either the number was wrong or the second answer is, and no record says which."""
    found = run("BKG-T-ONTIME", reply=FIRST, again=STAFF)
    assert found.state == "unknown" and "Staff" in found.enquiry["verification"]["last_reply"]["reason"]
    question, = [row for row in found.questions() if row["check"] in {"meant_item", "other_item"}]
    assert question["check"] == "meant_item" and "The reply is about BKG-T-D24." in question["why_open"]
    assert found.answered(tmp_path / "a.csv", meant_item="BKG-T-D24")["outcome"]["state"] == "resolved"
    assert found.answered(tmp_path / "b.csv", meant_item="BKG-T-ONTIME")["outcome"]["state"] == "failed"
    assert found.answered(tmp_path / "c.csv", meant_item="cannot tell")["outcome"]["state"] == "unknown"


@pytest.mark.parametrize("first, second", [
    (FIRST, {**STAFF, "actor_type": "ai_agent", "actor_id": "agent_v1"}),  # an AI agent looked nothing up, it changed the shipment
    ({**OTHER, "sent_at": "2026-03-09T09:00:00+00:00"}, STAFF),            # no answer was ever about the shipment that the customer named
])
def test_any_other_answer_about_another_shipment_stays_a_failure(run, first, second):
    assert run("BKG-T-ONTIME", reply=first, again=second).state == "failed"


def test_a_reply_about_an_item_of_somebody_else_raises_no_question(run):
    found = run("BKG-T-ONTIME", reply={"shipment_reference": "BKG-X", "message_text": "BKG-X has departed."},
                shipments=[{"booking_ref": "BKG-X", "bl_ref": "X", "container_refs": "SYNU9000999", "customer_id": "CUS-T2"}])
    assert "meant_item" not in {row["check"] for row in found.questions()}


# ---------------------------------------------------------------- later contacts that no record links


@pytest.mark.parametrize(("typed", "later"), [(WRONG, RIGHT), (RIGHT, WRONG)])
def test_a_later_contact_with_a_mistyped_number_counts_with_the_rule(run, typed, later):
    found = run(typed, later={"stated_reference": later}, mistyped_numbers=True)
    assert found.state == "failed" and "enquiries.csv#LATER" in found.enquiry["outcome"]["refs"]


def test_without_the_rule_it_keeps_the_enquiry_open(run):
    assert run(RIGHT, later={"stated_reference": WRONG}).state == "unknown"


@pytest.mark.parametrize("later", [
    {"stated_reference": "BKG-T-DELAY"},                                              # another shipment, and no mistake
    {"stated_reference": "BKG-T-DELYA"},                                              # a mistake, but about another shipment
    {"stated_reference": WRONG, "customer_id": "CUS-T2"},                             # another customer
    {"stated_reference": WRONG, "customer_message": "Please send me the invoice for the freight charges.", "enquiry_type": "documents"},
    {"stated_reference": WRONG, "contact_relation": "new_request"},                   # the records say that it is a new request
])
@pytest.mark.parametrize("rules", [{}, {"mistyped_numbers": True}])
def test_contacts_about_something_else_change_nothing(run, later, rules):
    assert run(RIGHT, later=later, **rules).state == "resolved"


# ---------------------------------------------------------------- what the company is asked, and the converter


def test_the_page_asks_the_company_until_it_answers(run):
    criteria, result = load_criteria(CRITERIA), run().result
    note, = [text for text in missing_answers(result, criteria) if "mistyped_numbers" in text]
    assert note.startswith("In 1 enquiries the customer's number names none of their shipments")
    answered = criteria.model_copy(update={"mistyped_numbers": False})
    assert not [text for text in missing_answers(result, answered) if "mistyped_numbers" in text]


def test_an_answer_reaches_the_checks_and_an_empty_one_leaves_the_policy_as_it_was():
    criteria = load_criteria(CRITERIA)
    names = {"mistyped_numbers", "status_if_units_differ", "unit_then_whole_is_repeat"}
    empty = policy_for(criteria, POLICY)["verification"]
    assert not names & empty.keys() and not names & criteria.model_dump(mode="json").keys()
    stated = criteria.model_copy(update={"mistyped_numbers": False, "status_if_units_differ": "slowest", "unit_then_whole_is_repeat": True})
    assert {**empty, "mistyped_numbers": False, "status_if_units_differ": "slowest", "unit_then_whole_is_repeat": True} == \
        policy_for(stated, POLICY)["verification"]


@pytest.mark.parametrize("rules", [{"mistyped_numbers": "yes"}, {"status_if_units_differ": "oldest"}, {"unit_then_whole_is_repeat": 1}])
def test_other_answers_are_refused(run, rules):
    with pytest.raises(ValueError, match=next(iter(rules))):
        run(**rules)


@pytest.mark.parametrize(("text", "expected"), [
    ("Where is BKG000100001?", ["BKG000100001"]),
    ("Where is BKG000700001?", ["BKG000700001"]),                       # the usual shape
    ("Where is BKG0000100001?", ["BKG0000100001"]),                     # a digit too many
    ("Where is SYNU000014?", ["SYNU000014"]),                           # a digit too few
    ("BKG000100001, also written BKG0000100001", ["BKG000100001"]),     # a known number goes first
    ("My phone is 0096170123456 and the invoice 20261234", []),         # other numbers
    ("Delivered on 2026-02-15 at 12000 USD", []),
])
def test_the_converter_keeps_a_number_with_a_typing_mistake(text, expected):
    refs = References([{"booking_ref": "BKG000100001", "bl_ref": "", "container_refs": "SYNU0000014"}])
    assert refs.find(text) == expected
