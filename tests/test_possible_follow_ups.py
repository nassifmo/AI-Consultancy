"""Contacts without a group that may follow up on an earlier enquiry. Nobody links them by a guess: they widen the result.

Scenario S8: customer CUS-T1 asks on 5 March and gets a right answer. The same customer writes again on 10 March.
Only the first contact is on the list of groups.
"""

import json

import pytest

from evaluator.analysis import analyze_loaded
from evaluator.exports import NOT_JUDGED, load_exports
from evaluator.findings import open_questions
from evaluator.quantities import count_quantities
from evaluator.verification import Verifier
from pilot.salesforce import ROUTING, References, _link_contacts
from reviewed_fixture import reviewed_fixture
from test_analysis import POLICY, install_assignment, read_csv, write_csv
from test_attribution import balanced, codes

FIRST, SECOND = "ENQ-S08A", "ENQ-S08B"


@pytest.fixture
def analyzed(tmp_path):
    """The analysis after an edit of the second contact. Empty ``assigned``: it has no assignment of its own."""
    def run(*, assigned="", listed=(FIRST,), days=7, replies=None, **second):
        exports, _ = install_assignment(tmp_path, "S8")
        contacts = read_csv(exports / "enquiries.csv")
        contacts[1].update(assigned_arm="agent_v1" if assigned else "", assignment_method="randomized" if assigned else "", assignment_at=assigned)
        contacts[1].update(second)
        write_csv(exports / "enquiries.csv", contacts)
        write_csv(exports / "allocations.csv", [
            {"allocation_id": f"A-{key}", "experiment_id": "EXP-1", "block_id": "B1", "enquiry_id": key, "assigned_policy": "agent_v1",
             "assigned_at": contacts[0]["received_at"], "source_ref": f"log#{key}"} for key in listed])
        if replies:
            sent = read_csv(exports / "responses.csv")
            sent[1].update(replies)
            write_csv(exports / "responses.csv", sent)
        metadata = json.loads((exports / "export_metadata.json").read_text(encoding="utf-8"))
        metadata["study_period"] = ["2026-03-01T00:00:00+00:00", "2026-03-31T00:00:00+00:00"]
        (exports / "export_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        data = load_exports(reviewed_fixture(exports), analysis=True)
        result = analyze_loaded(data, POLICY, {"comparison_followup_days": days})
        return result, {row["root_enquiry_id"]: row for row in result["episodes"]}, data
    return run


def test_a_contact_without_a_group_opens_the_repeat_of_the_earlier_enquiry(analyzed):
    result, episodes, data = analyzed()
    first, second = episodes[FIRST], episodes[SECOND]
    assert first["eligible"] and first["possible_contacts"] == [SECOND]
    assert (first["repeat_contact"], first["repeat_contact_detail"]["reason"]) == (None, "ambiguous_contact_link")
    assert first["contacts"] == first["all_contacts"] == [FIRST]                       # not linked
    assert (second["eligible"], second["may_follow_up_on"]) == (False, [FIRST])        # and not an enquiry of its own either
    assert "possible_follow_up" in second["exclusion_reasons"]
    assert result["data_readiness"]["possible_follow_ups"] == [{"enquiry_id": SECOND, "may_follow_up_on": [FIRST]}]
    repeat = count_quantities(result)["groups"]["agent_v1"]["lines"]["repeat_contacts"]
    assert (repeat["low"], repeat["high"]) == ("0", "1")
    asked = [row for row in open_questions(result, Verifier(data, POLICY), priced=("repeat_contacts",)) if row["check"] == "asked_again"]
    assert [row["why_open"] for row in asked] == ["Another contact of this customer may belong to this enquiry. No record links them."]


@pytest.mark.parametrize(("second", "found"), [
    ({}, True),
    ({"assigned": "2026-03-05T09:00:00+00:00"}, True),                 # the assignment of the first contact
    ({"assigned": "2026-03-04T09:00:00+00:00"}, False),                # an earlier one, but of no enquiry on the list
    ({"assigned": "2026-03-10T09:00:00+00:00"}, False),                # assigned when it came in: a new enquiry that the list forgot
    ({"assigned": "not a time"}, False),
    ({"customer_id": "CUS-T2"}, False),
    ({"customer_id": ""}, False),                                      # an unknown customer is nobody's
    ({"days": 4}, False),                                              # after the follow-up time
    ({"days": 5}, True),
    ({"enquiry_type": "other"}, False),                                # another topic
    ({"enquiry_type": NOT_JUDGED}, True),                              # nobody knows the topic
    ({"listed": ()}, False),                                           # without a list of groups nothing is missing from it
    ({"listed": (FIRST, SECOND)}, False),
])
def test_which_contacts_may_be_follow_ups(analyzed, second, found):
    if second.get("listed") == ():
        second = {**second, "listed": ("ENQ-OTHER",), "customer_id": "CUS-T2"}
    result, episodes, _ = analyzed(**second)
    assert ("possible_follow_ups" in result["data_readiness"]) is found
    assert ("possible_contacts" in episodes[FIRST]) is found


def test_what_the_contact_cost_is_possible_and_never_proven(analyzed):
    """The second reply names a wrong status. If the contact belongs to the first enquiry, it is a wrong reply of that enquiry."""
    wrong = {"message_text": "Shipment BKG-T-ONTIME is arrived.", "claimed_status": "arrived"}
    result, episodes, _ = analyzed(replies=wrong)
    line = count_quantities(result)["groups"]["agent_v1"]["lines"]["wrong_replies"]
    assert (line["low"], line["high"]) == ("0", "1")
    assert episodes[FIRST]["outcome"]["state"] == "unknown"   # the customer may have asked for the same thing again
    assert episodes[FIRST]["initial_failure"] is False        # and its first reply was right


# ---------------------------------------------------------------- the comparison of two groups


def _without_group(fixture, number, *, assigned=None):
    for _ in range(number):
        fixture.add("agent_v1", allocate=False)
        fixture.episodes[-1].update(eligible=False, exclusion_reasons=["possible_follow_up"], assignment_at=assigned)
    return fixture.record("human_baseline", "agent_v1")


def test_a_few_of_them_do_not_block_a_comparison():
    record = _without_group(balanced(), 3)
    assert record["validation"]["status"] == "decision_grade" and record["allocation"]["roster_complete"] is True
    assert len(record["allocation"]["possible_follow_up_ids"]) == 3 and record["allocation"]["missing_allocation_ids"] == []


def test_many_of_them_do():
    """60 and 60 enquiries. If 60 forgotten ones all belonged to one group, the planned half and half would no longer fit."""
    record = _without_group(balanced(), 60)
    assert "too_many_contacts_without_a_group" in codes(record) and record["validation"]["status"] != "decision_grade"
    # With the assignment of an earlier enquiry each of them is a follow-up, whatever their number.
    assert "too_many_contacts_without_a_group" not in codes(_without_group(balanced(), 60, assigned="2026-03-01T00:00:00+00:00"))


def test_one_that_is_an_enquiry_of_its_own_still_blocks():
    fixture = balanced()
    fixture.add("agent_v1", allocate=False)
    record = _without_group(fixture, 2)
    assert "missing_allocation" in codes(record) and record["validation"]["status"] == "blocked"
    assert len(record["allocation"]["missing_allocation_ids"]) == 1


# ---------------------------------------------------------------- the conversion of CRM files

GROUP = {"assigned_arm": "agent_v1", "assignment_at": "2026-03-05T09:00:00+00:00", "assignment_method": "randomized"}


def _linked(second, routing, *, topic="status"):
    """Two contacts about one shipment, 5 days apart, linked the way the conversion of CRM files does it."""
    first = {"enquiry_id": "1", "customer_id": "C", "received_at": "2026-03-05T09:00:00+00:00", "stated_reference": "BKG-1", "confirmed_reference": ""}
    contacts = [(first, "status"), ({**first, "enquiry_id": "2", "received_at": "2026-03-10T09:00:00+00:00", **second}, topic)]
    taken_over = _link_contacts(contacts, {key: {**dict.fromkeys(ROUTING, ""), **row} for key, row in routing.items()},
                                References([{"booking_ref": "BKG-1", "container_refs": "CONT-1"}, {"booking_ref": "BKG-2"}]))
    return taken_over, contacts[1][0]


@pytest.mark.parametrize(("second", "routing", "taken_over", "relation", "arm"), [
    ({}, {"1": GROUP}, 1, "continuation", "agent_v1"),                              # many companies list only first contacts
    ({"stated_reference": "cont-1"}, {"1": GROUP}, 1, "continuation", "agent_v1"),  # the same shipment under its other number
    ({}, {"1": GROUP, "2": GROUP}, 0, "continuation", "agent_v1"),
    ({}, {"1": GROUP, "2": {**GROUP, "assigned_arm": "agent_v2"}}, 0, "initial", "agent_v2"),  # its own group: a new enquiry
    ({"stated_reference": "BKG-2"}, {"1": GROUP}, 0, "initial", ""),                # another shipment
    ({"stated_reference": "BKG-9"}, {"1": GROUP}, 0, "initial", ""),                # mistyped: nobody guesses
    ({"customer_id": "D"}, {"1": GROUP}, 0, "initial", ""),
    ({"received_at": "2026-03-13T09:00:00+00:00"}, {"1": GROUP}, 0, "initial", ""), # eight days later
    ({}, {}, 0, "continuation", ""),                                                # no groups at all
])
def test_a_later_contact_gets_the_group_of_the_first_one(second, routing, taken_over, relation, arm):
    count, row = _linked(second, routing)
    assert (count, row["contact_relation"], row["assigned_arm"]) == (taken_over, relation, arm)
    assert (row["root_enquiry_id"], row["assignment_unit_id"]) == (("1", "1" if arm else "") if relation == "continuation" else ("2", "2" if arm else ""))
