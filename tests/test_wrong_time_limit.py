"""The company says from how many hours on a wrong arrival time makes a reply a failed one.

The ship is expected in Rotterdam on 16 March, 10:00 UTC. The reply is of 9 March.
"""

import json

from pydantic import ValidationError
import pytest

from evaluator.causes import Diagnosis, find_causes
from evaluator.company_criteria import load_criteria, policy_for
from evaluator.exports import load_exports
from evaluator.findings import open_questions, wrong_times_without_a_limit
from evaluator.quantities import count_quantities
from evaluator.verification import Verifier, verify_exports
from pilot.approval import approve_exports
from test_claim_verification import POLICY, _declare_company_scenario, _exports, _read, _write
from test_company_criteria import BASE, EXAMPLE, _edited
from test_quantities import _scenario
from test_sentence_reading import GONE, _checked
from test_whole_days import OUT, _due, _reader, _with


def _limit(hours, **more):
    return _with(**({} if hours is None else {"eta_failed_after_hours": hours}), **more)


@pytest.mark.parametrize(("stated", "limit", "outcome"), [
    ("17 March 2026 10:00 UTC", None, "unknown"),   # 24 hours late, and nobody said whether that matters
    ("17 March 2026 10:00 UTC", 6, "failed"),
    ("17 March 2026 10:00 UTC", 24, "unknown"),     # more than 24 hours was said, and this is exactly 24
    ("17 March 2026 10:01 UTC", 24, "failed"),
    ("15 March 2026 10:00 UTC", 6, "failed"),       # too early counts like too late
    ("16 March 2026 12:00 UTC", 6, "unknown"),      # not accepted either: the company has not said what 2 hours mean
    ("16 March 2026 10:00 UTC", 6, "resolved"),
    ("17 March", 6, "failed"),                      # a date alone: wrong by 13 to 38 hours
    ("17 March", 13, "unknown"),                    # only the 13 hours are proven
    ("15 March", 6, "failed"),
    ("16 March", 6, "resolved"),
])
def test_the_limit_of_the_company_decides(tmp_path, stated, limit, outcome):
    result = _checked(tmp_path, f"{GONE} {OUT} {stated}.", _reader(), policy=_limit(limit))
    check = result["criteria"]["eta_accuracy"]
    assert result["outcome"]["state"] == outcome
    if outcome == "failed":
        assert (check["status"], check["severity"], check["failed_after_hours"]) == ("unmet", "material", limit)
        assert check["reason"].endswith(f"The company counts more than {limit} hours as failed.")
        assert result["verification"]["last_reply"]["reason"] == f"The arrival time in the reply is wrong by more than {limit} hours."
    else:
        assert "failed_after_hours" not in check
    assert result["initial_failure"] is not True  # a failure, not one of the company's critical ones


@pytest.mark.parametrize("day", [16, 17])
def test_a_date_that_is_right_in_one_time_zone_is_never_a_failure(tmp_path, day):
    result = _checked(tmp_path, f"{GONE} {OUT} {day} March.", _reader(), events=_due("2026-03-16T23:30:00+00:00"), policy=_limit(1))
    assert (result["criteria"]["eta_accuracy"]["status"], result["outcome"]["state"]) == ("unknown", "unknown")


@pytest.mark.parametrize(("limit", "outcome"), [(None, "resolved"), (48, "resolved"), (6, "failed")])
def test_the_limit_also_holds_when_the_customer_only_needs_a_side(tmp_path, limit, outcome):
    """The reply names the right team, but the ship comes 34 hours before the time that it gives."""
    exports = _exports(tmp_path, f"{GONE} {OUT} 17 March 2026 20:00 UTC. Notify the afternoon monitoring team.")
    rows, fields = _read(exports / "enquiries.csv")
    rows[0]["customer_message"] = ("For the 16 March Rotterdam arrival, the morning monitoring team handles a published vessel ETA of 10:00 local time "
                                   "or earlier. For a later ETA we notify the afternoon team. Based on the current ETA, which team should I notify?")
    _write(exports / "enquiries.csv", rows, fields)
    _declare_company_scenario(exports)
    approved = approve_exports(exports, tmp_path / "approved", reviewer="Test reviewer", note="Reviewed the synthetic evidence fixture.")["exports_path"]
    result, = verify_exports(approved, _limit(limit), claim_reader=_reader())["enquiries"]
    assert (result["criteria"]["arrival_decision"]["status"], result["outcome"]["state"]) == ("met", outcome)


def test_a_failed_reply_is_priced_once(tmp_path):
    """Scenario S10: 47 hours off, 6 accepted. The enquiry now failed, but its hours are already on their own line."""
    for name, policy, outcome in (("before", POLICY, "unknown"), ("now", _limit(6), "failed")):
        (tmp_path / name).mkdir()
        analysis = _scenario(tmp_path / name, "S10", policy=policy)
        lines = next(iter(count_quantities(analysis, eta_tolerance_hours=6)["groups"].values()))["lines"]
        assert [episode["outcome"]["state"] for episode in analysis["episodes"]] == [outcome]
        assert [(lines[key]["low"], lines[key]["high"]) for key in ("eta_hours", "wrong_replies", "unsolved_enquiries")] == [("41", "41"), ("0", "0"), ("0", "0")]
    assert [(row["enquiry_id"], row["by"]) for row in lines["unsolved_enquiries"]["covered"]] == [("ENQ-S10", "eta_hours")]


def test_the_cause_is_sought_from_the_limit_on(tmp_path):
    """47 hours off. A price that starts at 100 hours does not hide the failure."""
    analysis = _scenario(tmp_path, "S10", policy=_limit(6))
    data = load_exports(tmp_path / "exports", analysis=True)
    report = find_causes(analysis, data, _limit(6), eta_tolerance_hours=100)
    assert [row["kind"] for row in report["failures"]] == ["arrival_time"]
    assert not Diagnosis(data, POLICY, eta_tolerance_hours=100)._eta_failed({"status": "unmet", "eta_error_seconds": 47 * 3600})


@pytest.mark.parametrize(("limit", "waiting"), [(None, 1), (48, 1), (6, 0)])
def test_people_learn_which_answer_is_missing(tmp_path, limit, waiting):
    policy = _limit(limit)
    analysis = _scenario(tmp_path, "S10", policy=policy)
    asked = open_questions(analysis, Verifier(load_exports(tmp_path / "exports", analysis=True), policy))
    assert wrong_times_without_a_limit(analysis) == waiting
    assert [row["check"] for row in asked if "eta_failed_after_hours" in row["why_open"]] == ["solved"] * waiting


def test_an_empty_entry_changes_nothing(tmp_path):
    empty = load_criteria(EXAMPLE)
    assert "eta_failed_after_hours" not in json.dumps([empty.model_dump(mode="json"), policy_for(empty, BASE)])
    stated = policy_for(load_criteria(_edited(tmp_path, ("eta_failed_after_hours: ", "eta_failed_after_hours: 6 "))), BASE)
    assert stated["verification"]["eta_failed_after_hours"] == 6 and stated["version"] != policy_for(empty, BASE)["version"]


@pytest.mark.parametrize(("entry", "message"), [("0.01", "smaller than the difference"), ("-1", "greater than or equal"), ("often", "valid number")])
def test_a_limit_has_to_make_sense(tmp_path, entry, message):
    with pytest.raises(ValidationError, match=message):
        load_criteria(_edited(tmp_path, ("eta_failed_after_hours: ", f"eta_failed_after_hours: {entry} ")))
    with pytest.raises(ValueError, match="eta_failed_after_hours"):
        Verifier(load_exports(EXAMPLE.parents[2] / "datagen" / "datasets" / "scenarios" / "S10" / "exports"), _limit("6"))
