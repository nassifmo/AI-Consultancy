"""The company's answers about a booking with several containers: which one gives its status, and when a question is repeated.

Scenario S32 as in test_container_matching: the booking holds SYNU9000015 and SYNU9000020, the vessel arrived on 15 March at
09:20 UTC, and the reply is sent at 13:01 UTC. The repeats use S28 with a second container.
"""

from datetime import UTC, datetime
import json

import pytest

from evaluator.analysis import analyze_loaded
from evaluator.company_criteria import load_criteria
from evaluator.exports import load_exports
from evaluator.findings import open_questions, units_that_differ, units_then_the_whole
from evaluator.recommend import missing_answers
from evaluator.tracking import Tracking
from evaluator.verification import Verifier
from reviewed_fixture import reviewed_fixture
from test_analysis import install_assignment
from test_container_matching import AFTER, ASKED, BEFORE, BOOKING, SIBLING, _exports, _first, _run
from test_kpi_definitions import POLICY, PROJECT, assigned, continuation, read_csv, write_csv

CRITERIA = PROJECT / "fields" / "shipping" / "criteria.example.yaml"
SENT = datetime(2026, 3, 15, 13, 1, tzinfo=UTC)
ONE_UNLOADED, BOTH_UNLOADED = {ASKED: AFTER, SIBLING: BEFORE}, {ASKED: BEFORE, SIBLING: BEFORE}


def _policy(**rules):
    return {**POLICY, "verification": {**POLICY["verification"], **{name: rule for name, rule in rules.items() if rule is not None}}}


def _status(tmp_path, rule, status, *, discharged=ONE_UNLOADED, stated=BOOKING, **options):
    exports = _exports(tmp_path, stated=stated, reply=f"Shipment {BOOKING} is currently {status}.", discharged=discharged,
                       status=status, company=False, **options)
    return _run(exports, policy=_policy(status_if_units_differ=rule))


# ---------------------------------------------------------------- the status of a booking whose containers differ


@pytest.mark.parametrize(("rule", "status", "verdict"), [
    (None, "discharged", "unknown"), (None, "arrived", "unknown"),
    ("newest", "discharged", "supported"), ("newest", "arrived", "failed"),
    ("slowest", "discharged", "failed"), ("slowest", "arrived", "supported"),
])
def test_the_company_says_which_container_gives_the_status(tmp_path, rule, status, verdict):
    first = _first(_status(tmp_path, rule, status))
    assert first["verdict"] == verdict and first.get("units_differ", False) is (rule is None)


@pytest.mark.parametrize("rule", ["newest", "slowest"])
@pytest.mark.parametrize(("discharged", "stated", "status", "verdict"), [
    (BOTH_UNLOADED, BOOKING, "discharged", "supported"),   # the containers agree: there is nothing to choose
    (BOTH_UNLOADED, BOOKING, "arrived", "failed"),
    (ONE_UNLOADED, ASKED, "discharged", "failed"),         # the customer named the container: it alone counts
    (ONE_UNLOADED, SIBLING, "discharged", "supported"),
])
def test_the_answer_changes_nothing_where_the_containers_agree_or_one_is_named(tmp_path, rule, discharged, stated, status, verdict):
    assert _first(_status(tmp_path, rule, status, discharged=discharged, stated=stated))["verdict"] == verdict


@pytest.mark.parametrize("rule", ["newest", "slowest"])
@pytest.mark.parametrize("containers", [f"{SIBLING};{ASKED};not a number", SIBLING])
def test_a_list_that_may_miss_a_container_stays_unknown(tmp_path, rule, containers):
    """One entry cannot be read, or the tracking shows a container that is not on the list."""
    first = _first(_status(tmp_path, rule, "discharged", discharged={ASKED: BEFORE, SIBLING: BEFORE}, containers=containers))
    assert first["verdict"] == "unknown" and "units_differ" not in first


@pytest.mark.parametrize(("rule", "status"), [("newest", "discharged"), ("slowest", "arrived")])
def test_a_container_without_events_of_its_own_has_the_status_of_the_vessel(tmp_path, rule, status):
    first = _first(_status(tmp_path, rule, status, discharged=BOTH_UNLOADED, containers=f"{SIBLING};{ASKED};SYNU9000099"))
    assert first["verdict"] == "supported"


@pytest.mark.parametrize(("rule", "settled", "times"), [(None, False, 1), ("newest", True, 1), ("slowest", True, 0)])
def test_a_past_event_that_only_some_containers_reached(tmp_path, rule, settled, times):
    """Unloaded at 11:30 for one of two: unclear, unloaded, or not unloaded yet."""
    exports = _exports(tmp_path, stated=BOOKING, reply="x", discharged=ONE_UNLOADED)
    tracking = Tracking(load_exports(exports))
    tracking.use_company_rules({"status_if_units_differ": rule})
    known, found, refs = tracking.happened(tracking.resolve(BOOKING), SENT, "discharged")
    assert (known, len(found)) == (settled, times) and refs == ["tracking_events.json#E-CM-1"]


@pytest.mark.parametrize("rule", [None, "newest", "slowest"])
def test_the_arrival_estimate_does_not_depend_on_the_answer(tmp_path, rule):
    tracking = Tracking(load_exports(_exports(tmp_path, stated=BOOKING, reply="x", discharged=ONE_UNLOADED)))
    before = tracking.snapshot(tracking.resolve(BOOKING), SENT)
    tracking.use_company_rules({"status_if_units_differ": rule})
    after = tracking.snapshot(tracking.resolve(BOOKING), SENT)
    assert (before.eta, before.eta_refs) == (after.eta, after.eta_refs)
    assert after.status == {None: None, "newest": "discharged", "slowest": "arrived"}[rule]


# ---------------------------------------------------------------- one container first, then the whole booking


WHOLE, UNIT, NEXT_DAY = "BKG-T-D24", "SYNU9000003", "2026-03-10T09:00:00+00:00"
SAME, OTHER = "When will the vessel arrive at Rotterdam?", "Has the vessel departed?"


@pytest.fixture
def asked(tmp_path):
    def run(first, later, message=SAME, containers="SYNU9000003;SYNU9000044", **rules):
        exports, (root,) = assigned(tmp_path, "S28")
        root["stated_reference"] = first
        write_csv(exports / "enquiries.csv", [root, {**continuation(root, "LATER", NEXT_DAY, message), "stated_reference": later}])
        write_csv(exports / "shipments.csv", [{**row, **({"container_refs": containers} if row["booking_ref"] == WHOLE else {})}
                                              for row in read_csv(exports / "shipments.csv")])
        data, policy = load_exports(reviewed_fixture(exports), analysis=True), _policy(**rules)
        result = analyze_loaded(data, policy)
        episode, = result["episodes"]
        enquiry = next(row for row in result["enquiries"] if row["enquiry_id"] == "ENQ-S28")
        assert enquiry["outcome"]["state"] == episode["outcome"]["state"]  # alone and as a chain of contacts
        return episode, result, Verifier(data, policy)
    return run


@pytest.mark.parametrize(("rule", "state"), [(None, "unknown"), (True, "failed"), (False, "resolved")])
def test_the_company_says_whether_the_whole_booking_after_one_container_is_a_repeat(asked, rule, state):
    episode, result, verifier = asked(UNIT, WHOLE, unit_then_whole_is_repeat=rule)
    assert episode["outcome"]["state"] == state
    assert units_then_the_whole(result) == (rule is None)
    assert [row["check"] for row in open_questions(result, verifier)] == (["asked_again"] if rule is None else [])


@pytest.mark.parametrize("rule", [None, True, False])
def test_one_container_after_the_whole_booking_is_always_about_the_same(asked, rule):
    """Who asks about the booking asks about each of its containers."""
    assert asked(WHOLE, UNIT, unit_then_whole_is_repeat=rule)[0]["outcome"]["state"] == "failed"


@pytest.mark.parametrize("rule", [None, True, False])
@pytest.mark.parametrize(("first", "later", "message", "containers", "state"), [
    (UNIT, WHOLE, SAME, UNIT, "failed"),                          # the booking has one container: both names mean the same
    (UNIT, "SYNU9000044", SAME, "SYNU9000003;SYNU9000044", "resolved"),  # the other container
    (UNIT, WHOLE, OTHER, "SYNU9000003;SYNU9000044", "resolved"),  # another question
    (WHOLE, WHOLE, SAME, "SYNU9000003;SYNU9000044", "failed"),
])
def test_the_answer_decides_nothing_else(asked, rule, first, later, message, containers, state):
    assert asked(first, later, message, containers, unit_then_whole_is_repeat=rule)[0]["outcome"]["state"] == state


# ---------------------------------------------------------------- the questions on the page


def test_the_page_asks_about_the_whole_booking(asked):
    _, result, _ = asked(UNIT, WHOLE)
    note, = missing_answers(result, load_criteria(CRITERIA))
    assert "In 1 enquiries the customer asked about one container and then the same about the whole shipment" in note


def test_the_page_asks_which_container_counts(tmp_path):
    exports, _ = install_assignment(tmp_path / "a", "S32")
    _exports(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} is currently discharged.", discharged=ONE_UNLOADED, company=False)
    for name in ("responses.csv", "tracking_events.json", "shipments.csv"):
        (exports / name).write_bytes((tmp_path / "exports" / name).read_bytes())
    write_csv(exports / "enquiries.csv", [{**row, "stated_reference": BOOKING} for row in read_csv(exports / "enquiries.csv")])
    data = load_exports(reviewed_fixture(exports), analysis=True)
    result, criteria = json.loads(json.dumps(analyze_loaded(data, _policy()))), load_criteria(CRITERIA)
    assert units_that_differ(result) == 1
    note, = [text for text in missing_answers(result, criteria) if "status_if_units_differ" in text]
    assert note.startswith("In 1 enquiries the containers of a shipment were in different states")
    assert units_that_differ(analyze_loaded(data, _policy(status_if_units_differ="newest"))) == 0
