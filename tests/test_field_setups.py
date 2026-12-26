"""One core, several fields: a second field runs through the same checks without new core code."""

import csv
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from evaluator.claim_reader import EtaReading, OllamaClaimReader, ReplyClaims, StatusClaim, claims_schema
from evaluator.company_criteria import load_criteria, policy_for
from evaluator.exports import TABLES, load_exports
from evaluator.verification import Verifier, verify_loaded
from fields import AVAILABLE, get_field, setup_for


PROJECT = Path(__file__).resolve().parents[1]
BASE_POLICY = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
AIRLINE_POLICY = policy_for(load_criteria(PROJECT / "fields" / "airline" / "criteria.example.yaml"), BASE_POLICY)
FLIGHT = "AA1587-20171003"
CHECKING_CORE = ("tracking", "claim_checks", "claim_reader", "eta_claims", "replies", "casework", "verification")


def _flight_export(tmp_path, *, reply, question="Has flight AA1587 landed yet?", actor="human", field="airline"):
    """One question about one flight that left at 20:20 and landed at 23:10 UTC."""
    exports = tmp_path / "exports"
    exports.mkdir()
    rows = {
        "customers": [{"customer_id": "C1"}],
        "shipments": [{"booking_ref": FLIGHT, "bl_ref": "AA1587", "container_refs": "", "customer_id": "C1",
                       "origin": "JFK", "destination": "LAX", "planned_arrival": "2017-10-03T22:30:00+00:00"},
                      {"booking_ref": "DL86-20171003", "bl_ref": "DL86", "container_refs": "", "customer_id": "C1",
                       "origin": "DTW", "destination": "LAX", "planned_arrival": "2017-10-03T22:30:00+00:00"}],
        "enquiries": [{"enquiry_id": "Q1", "customer_id": "C1", "received_at": "2017-10-03T21:00:00+00:00",
                       "enquiry_type": "status", "stated_reference": "AA1587", "customer_message": question}],
        "responses": [{"response_id": "R1", "enquiry_id": "Q1", "sent_at": "2017-10-03T21:05:00+00:00",
                       "actor_type": actor, "actor_id": "P1", "purpose": "answer", "message_text": reply}],
        "cases": [], "case_history": [], "agent_work": [],
    }
    for table, records in rows.items():
        filename, columns = TABLES[table]
        names = list(dict.fromkeys([*columns, *(key for record in records for key in record)]))
        with (exports / filename).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, names)
            writer.writeheader()
            writer.writerows(records)
    events = [("E0", "ARRI", "PLN", "2017-10-03T22:30:00+00:00", "2017-09-01T00:00:00+00:00", "LAX"),  # the schedule
              ("E1", "DEPA", "ACT", "2017-10-03T20:20:00+00:00", "2017-10-03T20:20:00+00:00", "JFK"),
              ("E2", "ARRI", "ACT", "2017-10-03T23:10:00+00:00", "2017-10-03T23:10:00+00:00", "LAX")]
    (exports / "tracking_events.json").write_text(json.dumps([
        {"event_id": key, "booking_ref": FLIGHT, "event_type": "FLIGHT", "event_type_code": code, "classifier": kind,
         "event_created_datetime": known, "event_datetime": at, "location": place}
        for key, code, kind, at, known, place in events
    ]), encoding="utf-8")
    (exports / "agent_runs.json").write_text("[]", encoding="utf-8")
    (exports / "export_metadata.json").write_text(json.dumps({
        **({"field": field} if field else {}), "data_cutoff": "2017-10-20T00:00:00+00:00", "dataset_origin": "company",
        "source_completeness": dict.fromkeys(TABLES, "complete"),
        "tracking_creation_visibility_ref": "Test: events are visible when they happen",
    }), encoding="utf-8")
    return load_exports(exports)


class Reader:
    """Returns fixed claims, so the test exercises the checks and not a model."""

    def __init__(self, *claims):
        self.claims = claims

    def __call__(self, message):
        return ReplyClaims(status_claims=tuple(claim for claim in self.claims if claim.quote in message))

    def interpret_eta(self, question, message):
        return EtaReading(intent="other", request_quote=question)


def _judge(tmp_path, status, reply):
    data = _flight_export(tmp_path, reply=reply)
    result, = verify_loaded(data, AIRLINE_POLICY, claim_reader=Reader(StatusClaim(status, "flight", reply)))["enquiries"]
    return result


# ---------------------------------------------------------------- airline through the same core


def test_correct_flight_status_is_supported_at_the_time_it_was_sent(tmp_path):
    result = _judge(tmp_path, "departed", "Flight AA1587 is in the air.")
    assert result["verification"]["initial_reply"]["verdict"] == "supported"
    assert result["outcome"]["state"] == "resolved"


def test_flight_status_that_was_not_true_yet_is_contradicted(tmp_path):
    # The flight did land at 23:10, but the reply said so at 21:05.
    result = _judge(tmp_path, "arrived", "Flight AA1587 has landed.")
    assert result["verification"]["initial_reply"]["verdict"] == "failed"
    finding, = result["verification"]["initial_reply"]["reply_claims"]["findings"]
    assert finding["verdict"] == "contradicted"


def test_reply_about_another_flight_fails_in_airline_words(tmp_path):
    result = _judge(tmp_path, "departed", "Flight DL86 has departed.")
    assert result["criteria"]["shipment_identity"]["status"] == "unmet"
    assert result["verification"]["initial_reply"]["reason"] == "The reply used the wrong flight."


def test_shipping_status_is_not_accepted_for_a_flight(tmp_path):
    result = _judge(tmp_path, "gated_in", "Flight AA1587 has gated in.")
    assert result["verification"]["initial_reply"]["verdict"] == "unknown"


# ---------------------------------------------------------------- the setups


@pytest.mark.parametrize("name", AVAILABLE)
def test_every_setup_loads_with_its_own_schema_and_example_criteria(name):
    setup = get_field(name)
    properties = claims_schema(setup)["$defs"]["StatusClaim"]["properties"]
    assert properties["status"]["enum"] == list(setup.statuses)
    assert properties["subject"]["enum"] == list(setup.subjects)
    assert all(status in setup.claims_prompt for status in setup.statuses)
    assert load_criteria(PROJECT / "fields" / name / "criteria.example.yaml").field == name


def test_an_export_without_a_field_is_shipping_and_an_unknown_field_is_refused():
    assert setup_for(SimpleNamespace(metadata={})) is get_field("shipping")
    with pytest.raises(ValueError, match="Unknown field 'rail'"):
        setup_for(SimpleNamespace(metadata={"field": "rail"}))


def test_a_reader_for_another_field_is_refused(tmp_path):
    data = _flight_export(tmp_path, reply="Flight AA1587 is in the air.")
    with pytest.raises(ValueError, match="set up for shipping, but the export is for airline"):
        Verifier(data, AIRLINE_POLICY, claim_reader=OllamaClaimReader("local:instruct"))
    Verifier(data, AIRLINE_POLICY, claim_reader=OllamaClaimReader("local:instruct", setup=get_field("airline")))


def test_the_checking_core_holds_no_shipping_words():
    for name in CHECKING_CORE:
        source = (PROJECT / "evaluator" / f"{name}.py").read_text(encoding="utf-8")
        found = re.findall(r"(?i)\w*(?:vessel|discharg|\bgated|unload|berth)\w*", source)
        assert not found, f"evaluator/{name}.py contains shipping words: {sorted(set(found))}"
