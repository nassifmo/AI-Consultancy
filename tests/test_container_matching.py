"""Bookings with several containers: which records may judge a reply, and when the answer is unknown.

Every case is a small variant of synthetic scenario S32. BKG-T-MULTI holds SYNU9000015 and
SYNU9000020, and the vessel arrived on 15 March at 09:20 UTC. The reply is sent at 13:01 UTC.
"""

from datetime import UTC, datetime
import json

import pytest

from evaluator.claim_reader import StatusClaim
from evaluator.exports import load_exports
from evaluator.tracking import Tracking
from test_reply_grounding import _company, _copy, _read, _run, _write, reader_for


BOOKING, ASKED, SIBLING = "BKG-T-MULTI", "SYNU9000020", "SYNU9000015"
BEFORE = "2026-03-15T11:30:00+00:00"
AFTER = "2026-03-15T16:30:00+00:00"  # later than the reply, so not visible to it


def _exports(tmp_path, *, stated, reply, discharged, reply_container="", containers=None, reply_booking=BOOKING,
             status="discharged", company=True):
    """One question and one reply. ``discharged`` maps each container to its unloading time."""
    exports = _copy(tmp_path, "S32")
    if company:
        _company(exports)
    rows, fields = _read(exports / "enquiries.csv")
    rows[0].update(stated_reference=stated, customer_message=f"What is the current status of {stated}?")
    _write(exports / "enquiries.csv", rows, fields)
    rows, fields = _read(exports / "responses.csv")
    rows[0].update(message_text=reply, shipment_reference=reply_booking, container_reference=reply_container,
                   claimed_status=status)
    _write(exports / "responses.csv", rows[:1], fields)
    if containers is not None:
        rows, fields = _read(exports / "shipments.csv")
        next(row for row in rows if row["booking_ref"] == BOOKING)["container_refs"] = containers
        _write(exports / "shipments.csv", rows, fields)
    path = exports / "tracking_events.json"
    events = json.loads(path.read_text(encoding="utf-8"))
    template = next(row for row in events if row["event_type_code"] == "DISC" and row["booking_ref"] == BOOKING)
    events = [row for row in events if row["event_type_code"] != "DISC" or row["booking_ref"] != BOOKING]
    for number, (box, at) in enumerate(discharged.items()):
        events.append({**template, "event_id": f"E-CM-{number}", "container_ref": box, "event_datetime": at,
                       "event_created_datetime": at})
    path.write_text(json.dumps(events), encoding="utf-8")
    return exports


def _case(tmp_path, *, subject="shipment", **options):
    exports = _exports(tmp_path, **options)
    return _run(exports, reader_for(StatusClaim(options.get("status", "discharged"), subject, options["reply"])))


def _first(result):
    return result["verification"]["initial_reply"]


def _identity(result):
    return result["criteria"]["shipment_identity"]


# ---------------------------------------------------------------- rule B: the customer names the booking


def test_booking_status_is_used_when_every_container_agrees(tmp_path):
    result = _case(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} has been discharged.",
                   discharged={ASKED: BEFORE, SIBLING: BEFORE})
    assert _first(result)["verdict"] == "supported"
    # The evidence names the unloading of both containers.
    assert {"tracking_events.json#E-CM-0", "tracking_events.json#E-CM-1"} <= set(_first(result)["refs"])


def test_agreeing_containers_still_contradict_a_wrong_status(tmp_path):
    result = _case(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} has arrived.", status="arrived",
                   discharged={ASKED: BEFORE, SIBLING: BEFORE})
    assert _first(result)["verdict"] == "failed"


@pytest.mark.parametrize(("status", "words"), [("discharged", "has been discharged"), ("arrived", "has arrived")])
def test_mixed_containers_are_unknown_and_never_contradicted(tmp_path, status, words):
    result = _case(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} {words}.", status=status,
                   discharged={ASKED: AFTER, SIBLING: BEFORE})
    assert _first(result)["verdict"] == "unknown"
    assert result["outcome"]["state"] == "unknown"


@pytest.mark.parametrize("containers", [
    f"{SIBLING};{ASKED};not-a-container",  # a member that cannot be read
    SIBLING,                               # a member missing from the list but present in the tracking
])
def test_incomplete_container_list_is_unknown(tmp_path, containers):
    result = _case(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} has been discharged.",
                   discharged={ASKED: BEFORE, SIBLING: BEFORE}, containers=containers)
    assert _first(result)["verdict"] == "unknown"


def test_vessel_statements_do_not_depend_on_the_containers(tmp_path):
    result = _case(tmp_path, stated=BOOKING, reply="The vessel has arrived.", status="arrived", subject="vessel",
                   discharged={ASKED: AFTER, SIBLING: BEFORE})
    assert _first(result)["verdict"] == "supported"


def test_booking_without_container_events_keeps_its_own_status(tmp_path):
    result = _case(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} has arrived.", status="arrived",
                   discharged={})
    assert _first(result)["verdict"] == "supported"


@pytest.mark.parametrize(("discharged", "verdict"), [({}, "supported"), ({ASKED: BEFORE}, "unknown")])
def test_a_missing_container_list_matters_only_with_container_events(tmp_path, discharged, verdict):
    result = _case(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} has arrived.", status="arrived",
                   discharged=discharged, containers="")
    assert _first(result)["verdict"] == verdict


# ---------------------------------------------------------------- rule A: the customer names a container


@pytest.mark.parametrize(("discharged", "verdict"), [
    ({ASKED: BEFORE, SIBLING: AFTER}, "supported"),
    # Only the sibling was unloaded, so the statement is wrong for the container in question.
    ({ASKED: AFTER, SIBLING: BEFORE}, "failed"),
])
def test_booking_reply_is_judged_on_the_requested_container(tmp_path, discharged, verdict):
    result = _case(tmp_path, stated=ASKED, reply=f"Shipment {BOOKING} has been discharged.", discharged=discharged)
    assert _first(result)["verdict"] == verdict
    assert _identity(result)["status"] == "met"
    assert _identity(result)["match_level"] == "booking"


def test_reply_naming_the_container_is_matched_at_container_level(tmp_path):
    result = _case(tmp_path, stated=ASKED, reply=f"Container {ASKED} has been discharged.", reply_container=ASKED,
                   subject="container",
                   discharged={ASKED: BEFORE, SIBLING: AFTER})
    assert _first(result)["verdict"] == "supported"
    assert "match_level" not in _identity(result)


@pytest.mark.parametrize("structured", [SIBLING, ""])
def test_reply_naming_the_sibling_stays_a_critical_failure(tmp_path, structured):
    result = _case(tmp_path, stated=ASKED, reply=f"Container {SIBLING} has been discharged.",
                   reply_container=structured, discharged={ASKED: AFTER, SIBLING: BEFORE})
    assert _first(result)["verdict"] == "failed"
    assert _identity(result)["severity"] == "critical"
    assert result["outcome"]["state"] == "failed"


def test_reply_naming_another_booking_stays_a_failure(tmp_path):
    result = _case(tmp_path, stated=ASKED, reply="Shipment BKG-T-ONTIME has arrived.", status="arrived",
                   reply_booking="BKG-T-ONTIME", discharged={ASKED: BEFORE, SIBLING: BEFORE})
    assert _identity(result)["status"] == "unmet"


def test_reply_naming_an_unknown_container_is_not_accepted_at_booking_level(tmp_path):
    result = _case(tmp_path, stated=ASKED, reply=f"Shipment {BOOKING}, container SYNU9999999, has been discharged.",
                   discharged={ASKED: BEFORE, SIBLING: BEFORE})
    assert _first(result)["verdict"] == "unknown"


def test_reply_naming_no_reference_is_not_accepted_at_booking_level(tmp_path):
    result = _case(tmp_path, stated=ASKED, reply="Your shipment has been discharged.", reply_booking="",
                   discharged={ASKED: BEFORE, SIBLING: BEFORE})
    assert _first(result)["verdict"] == "unknown"


def test_original_s32_sibling_lookup_is_still_critical(tmp_path):
    result = _run(_copy(tmp_path, "S32"))
    assert result["initial_failure"] is True
    assert _identity(result)["severity"] == "critical"
    assert result["outcome"]["state"] == "resolved"


# ---------------------------------------------------------------- without the AI reader, as in the benchmark


@pytest.mark.parametrize(("discharged", "stated", "status", "verdict"), [
    ({ASKED: BEFORE, SIBLING: BEFORE}, BOOKING, "discharged", "supported"),
    ({ASKED: BEFORE, SIBLING: BEFORE}, BOOKING, "arrived", "failed"),
    ({ASKED: AFTER, SIBLING: BEFORE}, BOOKING, "discharged", "unknown"),
    ({ASKED: BEFORE, SIBLING: AFTER}, ASKED, "discharged", "supported"),
    ({ASKED: AFTER, SIBLING: BEFORE}, ASKED, "discharged", "failed"),
])
def test_the_fixed_rules_alone_follow_the_same_two_rules(tmp_path, discharged, stated, status, verdict):
    exports = _exports(tmp_path, stated=stated, reply=f"Shipment {BOOKING} is currently {status}.", discharged=discharged,
                       status=status, company=False)
    assert _first(_run(exports))["verdict"] == verdict


def test_a_mixed_booking_keeps_its_arrival_estimate(tmp_path):
    exports = _exports(tmp_path, stated=BOOKING, reply=f"Shipment {BOOKING} has been discharged.",
                       discharged={ASKED: AFTER, SIBLING: BEFORE})
    tracking = Tracking(load_exports(exports))
    target = tracking.resolve(BOOKING)
    seen = tracking.snapshot(target, datetime(2026, 3, 15, 13, 1, tzinfo=UTC))
    assert seen.status is None and seen.eta is not None
    assert "tracking_events.json#E-CM-1" in seen.status_refs  # a reviewer can see what differs
