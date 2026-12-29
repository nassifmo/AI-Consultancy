"""Incomplete staff time: what the work records can still hold, worked out by hand."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import shutil

import pytest

from evaluator.analysis import analyze_exports
from evaluator.verification import _work_time
from reviewed_fixture import reviewed_fixture
from test_quantities import DEMO, POLICY
from test_reply_grounding import _read, _write

RECEIVED = datetime(2026, 3, 2, 8, tzinfo=timezone.utc)
CUTOFF = RECEIVED + timedelta(days=7)


class Data:
    cutoff = CUTOFF

    def __init__(self, complete=True):
        self.complete = complete

    def is_complete(self, table):
        return self.complete

    def time(self, table, value):
        return value


def _row(start, end, active, *, person="H1", method="logged", number=1):
    """Start and end in minutes after the enquiry. ``active`` in seconds, as the export writes it."""
    return {"work_id": f"W{number}", "agent_id": person, "active_seconds": active, "measurement_method": method,
            "accepted_at": None if start is None else RECEIVED + timedelta(minutes=start),
            "closed_at": None if end is None else RECEIVED + timedelta(minutes=end)}


def _found(*rows, people=("H1",), complete=True, overlaps=None):
    found = _work_time(Data(complete), rows, set(people), [{"actor_type": "human"}], [], RECEIVED, overlaps or {})
    return found["active_seconds"], found["recorded_seconds"], found.get("possible_seconds")


WEEK = 7 * 24 * 60


@pytest.mark.parametrize(("row", "most"), [
    (_row(WEEK - 5, WEEK + 30, "600"), 300),   # runs past the end: 5 of its minutes can count
    (_row(WEEK - 20, WEEK + 30, "600"), 600),  # 20 minutes fit, but only 10 were active
    (_row(10, 25, ""), 900),                   # no active time: at most from start to end
    (_row(10, 25, "5000"), 900),               # more active time than the row lasts: only its times count
    (_row(None, 25, "240"), 240),              # no readable start: the reported time is the most
    (_row(10, 25, "240", method="estimated"), 900),  # an estimate is no measurement
    (_row(-5, 25, "2000"), None),              # contradicts itself and starts too early, see below
    (_row(None, 25, ""), None),                # nothing sets a limit
])
def test_one_incomplete_record_limits_its_own_time(row, most):
    if row["active_seconds"] == "2000":
        most = 25 * 60  # 30 minutes in all, 25 of them after the enquiry arrived
    assert _found(row) == (None, None, most)


def test_complete_records_need_no_limit():
    assert _found(_row(10, 25, "240")) == (240, 240, None)


def test_the_limit_adds_the_proven_time():
    assert _found(_row(10, 25, "240"), _row(30, 40, "", number=2)) == (None, 240, 240 + 600)


def test_overlapping_work_is_limited_by_each_record():
    first, second = _row(10, 25, "240"), _row(20, 40, "300", number=2)
    assert _found(first, second) == (None, 240, 540)
    overlaps = {"W1": RECEIVED, "W2": RECEIVED}
    assert _found(first, second, overlaps=overlaps) == (None, None, 540)


def test_a_person_without_any_work_record_leaves_no_limit():
    assert _found(_row(10, 25, ""), people=("H1", "H2")) == (None, None, None)
    assert _found(people=("H1",)) == (None, None, None)


def test_work_that_began_after_the_period_adds_no_time():
    later = _row(WEEK + 10, WEEK + 20, "300")
    assert _found(later, people=()) == (None, None, 0)
    assert _found(later, people=("H1",)) == (None, None, None)  # they replied earlier, without a record of that work
    assert _found(later, _row(10, 25, "", person="H2", number=2), people=("H2",)) == (None, None, 900)


def test_a_contact_that_may_be_about_another_item_can_add_its_time(tmp_path):
    """The first contact names an item that does not exist, the second a real one. Only the first time is proven."""
    exports = shutil.copytree(DEMO, tmp_path / "exports")
    (contacts, fields), work = _read(exports / "enquiries.csv"), defaultdict(list)
    for row in _read(exports / "agent_work.csv")[0]:
        work[row["enquiry_id"]].append(row)

    def seconds(contact, until):
        return sum(float(row["active_seconds"]) for row in work[contact["enquiry_id"]] if datetime.fromisoformat(row["closed_at"]) <= until)

    chosen = None
    for later in contacts:
        first = next(row for row in contacts if row["enquiry_id"] == later["root_enquiry_id"])
        until = datetime.fromisoformat(first["received_at"]) + timedelta(days=7)
        started = [datetime.fromisoformat(row["accepted_at"]) for row in work[later["enquiry_id"]]]
        if later is not first and first["enquiry_type"] == "status" and seconds(first, until) and started and max(started) < until - timedelta(days=2):
            chosen = first, later, until
            break
    first, later, until = chosen
    first["stated_reference"] = "BKG999999999"
    _write(exports / "enquiries.csv", contacts, fields)
    found = {row["root_enquiry_id"]: row for row in analyze_exports(reviewed_fixture(exports), POLICY, {"bootstrap_resamples": 100})["episodes"]}
    row = found[first["enquiry_id"]]
    assert row["active_seconds"] is None and row["all_contacts"] == [first["enquiry_id"]]
    assert row["recorded_seconds"] == seconds(first, until) and row["possible_seconds"] == seconds(first, until) + seconds(later, until)
    # In these two the second contact was handled only after the period. By hand: 646 and 930 seconds, and no more.
    assert [(found[one]["recorded_seconds"], found[one]["possible_seconds"]) for one in ("ENQ-001418", "ENQ-001668")] == [(646, 646), (930, 930)]


def test_an_incomplete_export_sets_no_limit():
    assert _found(_row(10, 25, ""), complete=False) == (None, None, None)
