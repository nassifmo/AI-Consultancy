"""A date without an hour stands for the whole day. Every expected number here was worked out by hand."""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
import json

import pytest

from evaluator.analysis import analyze_loaded
from evaluator.causes import Diagnosis
from evaluator.exports import load_exports
from evaluator.findings import open_questions
from evaluator.quantities import count_quantities
from evaluator.sentence_reader import EXPECTED, NONE
from evaluator.stated_times import ANYWHERE, WholeDay
from evaluator.verification import Verifier, verify_exports
from pilot.approval import approve_exports
from reviewed_fixture import reviewed_fixture
from test_causes import _replies
from test_claim_verification import POLICY, _declare_company_scenario, _exports, _read, _write
from test_findings import Case, _checks
from test_quantities import _scenario
from test_sentence_reading import GONE, Listed, _checked

HOUR = 3600
ROTTERDAM, SHANGHAI, NEW_YORK = "Europe/Amsterdam", "Asia/Shanghai", "America/New_York"


def _at(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _hours(day, moment):
    return tuple(round(seconds / HOUR, 2) for seconds in day.error(_at(moment)))


@pytest.mark.parametrize(("recorded", "error", "right"), [
    ("2026-02-15 00:00", (0, 0), True),     # the first moment of the day
    ("2026-02-15 23:59", (0, 0), True),
    ("2026-02-16 10:00", (-10, -34), False),  # stated too early: 10 hours to the end of the day, 34 to its start
    ("2026-02-14 20:00", (4, 28), False),   # stated too late
    ("2026-02-16 00:00", (0, -24), False),  # midnight starts the next day
])
def test_a_date_is_right_for_every_moment_of_that_day(recorded, error, right):
    day = WholeDay.of(date(2026, 2, 15), ["UTC"])
    assert _hours(day, recorded) == error and day.fits(_at(recorded)) is right


def test_a_date_that_fits_in_one_time_zone_only_is_open():
    """20:00 UTC on 15 February is 04:00 on 16 February in Shanghai."""
    recorded = "2026-02-15 20:00"
    local, utc = WholeDay.of(date(2026, 2, 16), [SHANGHAI]), WholeDay.of(date(2026, 2, 16), ["UTC"])
    assert (_hours(local, recorded), _hours(utc, recorded)) == ((0, 0), (4, 28))
    both = WholeDay.of(date(2026, 2, 16), ["UTC", SHANGHAI])
    assert _hours(both, recorded) == (0, 28) and both.fits(_at(recorded)) is None
    assert both.fits(_at("2026-02-16 05:00")) is True      # inside the day in both
    assert both.fits(_at("2026-02-14 05:00")) is False     # outside in both: 35 hours to the nearer start, in Shanghai
    assert _hours(both, "2026-02-14 05:00") == (35, 67)


def test_west_of_utc_the_day_starts_later():
    day = WholeDay.of(date(2026, 2, 15), [NEW_YORK])  # 05:00 UTC to 05:00 UTC
    assert _hours(day, "2026-02-16 04:00") == (0, 0) and _hours(day, "2026-02-15 04:00") == (1, 25)


def test_without_any_time_zone_a_date_is_never_proven_but_can_be_wrong():
    day = WholeDay.of(date(2026, 2, 15), ANYWHERE)
    for hour in range(24):
        assert day.fits(datetime(2026, 2, 15, hour, tzinfo=UTC)) is None
    assert day.fits(_at("2026-02-17 00:00")) is False and _hours(day, "2026-02-17 00:00") == (-12, -62)


@pytest.mark.parametrize(("day", "length"), [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25), (date(2026, 3, 30), 24)])
def test_a_day_on_which_the_clocks_change_keeps_its_real_length(day, length):
    (start, end), = WholeDay.of(day, [ROTTERDAM]).spans
    assert end - start == timedelta(hours=length)


def test_a_tolerance_counts_against_the_far_end_of_the_day():
    day, recorded = WholeDay.of(date(2026, 2, 15), ["UTC"]), _at("2026-02-16 02:00")  # 2 to 26 hours
    assert [day.within(recorded, hours * HOUR) for hours in (1, 2, 6, 26)] == [False, None, None, True]


def test_a_limit_inside_the_day_settles_nothing():
    day = WholeDay.of(date(2026, 2, 15), ["UTC"])
    assert [day.before(_at(f"2026-02-{limit}")) for limit in ("15 12:00", "16 00:00", "14 12:00")] == [None, True, False]


# ---------------------------------------------------------------- the same rule in a whole check
# The ship is expected in Rotterdam on 16 March, 10:00 UTC, which is 11:00 there. The reply is of 9 March.

OUT = "Look out for her on"


def _reader(*more):
    return Listed({GONE: ("departed", None), OUT: (NONE, EXPECTED), **dict(more)})


def _with(**settings):
    policy = deepcopy(POLICY)
    policy["verification"].update(settings)
    return policy


def _due(moment):
    def change(events):
        return [{**event, "event_datetime": moment} if event["event_datetime"] == "2026-03-16T10:00:00+00:00" else event for event in events]
    return change


@pytest.mark.parametrize(("stated", "status", "error", "outcome"), [
    ("16 March", "met", None, "resolved"),
    ("Monday, 16/03/2026", "met", None, "resolved"),
    ("17 March", "measured", (13, 38), "unknown"),    # the 17th starts at 23:00 UTC there, and ends at 24:00 in UTC
    ("15 March", "measured", (-10, -35), "unknown"),
])
def test_a_reply_with_a_date_is_checked(tmp_path, stated, status, error, outcome):
    result = _checked(tmp_path, f"{GONE} {OUT} {stated}.", _reader())
    check = result["criteria"]["eta_accuracy"]
    assert (check["status"], result["outcome"]["state"]) == (status, outcome) and "observed_at" not in check
    assert check.get("eta_error_range_seconds") == (error and [hours * HOUR for hours in error])
    assert check.get("eta_error_seconds") == (None if error else 0)


@pytest.mark.parametrize(("settings", "sixteenth", "seventeenth"), [
    ({}, "unknown", "unknown"),              # 23:30 UTC on the 16th is 00:30 on the 17th in Rotterdam
    ({"dates_in": "local"}, "measured", "met"),
    ({"dates_in": "UTC"}, "met", "measured"),
    ({"dates_in": "local", "port_timezones": {}}, "unknown", "unknown"),  # local, but nobody said where that is
])
def test_the_company_says_which_time_zone_its_dates_use(tmp_path, settings, sixteenth, seventeenth):
    for day, expected in ((16, sixteenth), (17, seventeenth)):
        result = _checked(tmp_path / str(day), f"{GONE} {OUT} {day} March.", _reader(), events=_due("2026-03-16T23:30:00+00:00"), policy=_with(**settings))
        check = result["criteria"]["eta_accuracy"]
        assert check["status"] == expected and ("dates_in" in check.get("reason", "")) is (expected == "unknown")


def test_a_date_and_a_time_on_that_day_are_one_statement(tmp_path):
    sure = f"{GONE} {OUT} 16 March. The ETA is 16 March 2026 10:00 UTC."
    result = _checked(tmp_path / "a", sure, _reader(("ETA", (NONE, EXPECTED))))
    assert result["criteria"]["eta_accuracy"]["observed_at"] == "2026-03-16T10:00:00+00:00" and result["outcome"]["state"] == "resolved"
    result = _checked(tmp_path / "b", sure.replace("on 16 March.", "on 18 March."), _reader(("ETA", (NONE, EXPECTED))))
    assert "several arrival times" in result["criteria"]["eta_accuracy"]["reason"]


@pytest.mark.parametrize(("reply", "time", "decision", "crosses"), [
    ("16 March. Notify the morning monitoring team.", "met", "met", None),       # the limit is inside the day: the date cannot decide
    ("16 March. Notify the afternoon monitoring team.", "met", "unmet", None),
    ("16 March.", "met", "unknown", None),
    ("17 March.", "unmet", "unknown", True),                                     # every hour of the 17th is after the limit
])
def test_a_time_limit_inside_the_stated_day(tmp_path, reply, time, decision, crosses):
    exports = _exports(tmp_path, f"{GONE} {OUT} {reply}")
    rows, fields = _read(exports / "enquiries.csv")
    rows[0]["customer_message"] = ("For the 16 March Rotterdam arrival, the morning monitoring team handles a published vessel ETA of 11:00 local time "
                                   "or earlier. For a later ETA we notify the afternoon team. Based on the current ETA, which team should I notify?")
    _write(exports / "enquiries.csv", rows, fields)
    _declare_company_scenario(exports)
    approved = approve_exports(exports, tmp_path / "approved", reviewer="Test reviewer", note="Reviewed the synthetic evidence fixture.")["exports_path"]
    result, = verify_exports(approved, POLICY, claim_reader=_reader())["enquiries"]
    checks = result["criteria"]
    assert (checks["coordination_eta"]["status"], checks["arrival_decision"]["status"]) == (time, decision)
    assert checks["coordination_eta"]["crosses_decision_cutoff"] is crosses


# ---------------------------------------------------------------- what people and later steps do with it


@pytest.mark.parametrize(("answer", "status", "ends"), [
    ("2026-03-17", "met", ("0", "0")),         # recorded: 17 March 12:00 UTC
    ("2026-03-18", "measured", ("5", "30")),   # 11 to 36 hours too late, and 6 hours do not count
])
def test_a_person_may_answer_with_the_date_alone(tmp_path, answer, status, ends):
    found = Case(tmp_path, "S31")
    result = found.run(stated_arrival=answer)
    assert _checks(result, 1)["eta_accuracy"] == status  # the reply that the question is about
    line = next(iter(count_quantities(result, eta_tolerance_hours=6)["groups"].values()))["lines"]["eta_hours"]
    assert (line["low"], line["high"]) == ends


def test_a_date_that_depends_on_the_time_zone_is_a_question_for_the_company(tmp_path):
    _scenario(tmp_path, "S28")
    exports = tmp_path / "exports"
    _replies(exports, message_text=f"{GONE} {OUT} 16 March.")
    path = exports / "tracking_events.json"
    path.write_text(json.dumps(_due("2026-03-15T23:30:00+00:00")(json.loads(path.read_text(encoding="utf-8")))), encoding="utf-8")
    data = load_exports(reviewed_fixture(exports), analysis=True)
    asked = open_questions(analyze_loaded(data, POLICY, claim_reader=_reader()), Verifier(data, POLICY))
    assert [(row["check"], "dates_in" in row["why_open"]) for row in asked] == [("solved", True)]


@pytest.mark.parametrize(("day", "cause", "words"), [
    ("2026-03-15", "old_data", "Our records had replaced it"),               # the day of the old time that the tool returned
    ("2026-03-20", "reply_changed_data", "and the reply says 20 Mar 2026."),
])
def test_the_cause_of_a_wrong_date(tmp_path, day, cause, words):
    """Scenario S4: the tool returned 15 March 10:00 UTC, the records show 17 March 12:00."""
    _scenario(tmp_path, "S4")
    _replies(tmp_path / "exports", claimed_eta="")
    diagnosis = Diagnosis(load_exports(reviewed_fixture(tmp_path / "exports"), analysis=True), POLICY, eta_tolerance_hours=6)
    reply = next(iter(diagnosis.replies.values()))
    check = {"status": "measured", "stated_day": day, "eta_error_range_seconds": [-36 * HOUR, -61 * HOUR]}
    assert diagnosis._eta_failed(check) and not diagnosis._eta_failed({**check, "eta_error_range_seconds": [5 * HOUR, 30 * HOUR]})
    found = diagnosis.explain("arrival_time", reply["enquiry_id"], ("eta_accuracy", {"response_id": reply["response_id"], "criteria": {"eta_accuracy": check}}))
    assert found.cause == cause and words in found.why
