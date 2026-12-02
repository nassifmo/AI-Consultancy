"""Component 2 acceptance: what was said, whose action it was, and when it happened.

Each test builds a small variant of a synthetic scenario. Reader stubs stand in for a model so
the evidence checks, not the model, decide what earns credit.
"""

import csv
import json
from pathlib import Path
import shutil

import pytest

from evaluator.claim_checks import locate_clause
from evaluator.claim_reader import ActionClaim, EtaReading, ReplyClaims, StatusClaim
from evaluator.exports import TABLES
from evaluator.verification import CachedReader, verify_exports
from pilot.approval import approve_exports
from reviewed_fixture import reviewed_fixture


PROJECT = Path(__file__).resolve().parents[1]
POLICY = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
SCENARIOS = PROJECT / "datagen" / "datasets" / "scenarios"
ETA = "The current Rotterdam ETA is 16 March at 11:00 local time."
DEPARTED = "The vessel has departed."


def _read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        return list(reader), list(reader.fieldnames)


def _write(path, rows, fields):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows(rows)


def _copy(tmp_path, case="S28"):
    return shutil.copytree(SCENARIOS / case / "exports", tmp_path / "exports")


def _set_reply(exports, message, index=0):
    rows, fields = _read(exports / "responses.csv")
    rows[index]["message_text"] = message
    _write(exports / "responses.csv", rows, fields)


def _metadata(exports, **changes):
    path = exports / "export_metadata.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    metadata.update(changes)
    path.write_text(json.dumps(metadata), encoding="utf-8")


def _company(exports, **completeness):
    _metadata(exports, dataset_origin="company",
              source_completeness={**dict.fromkeys(TABLES, "complete"), **completeness},
              tracking_creation_visibility_ref="Synthetic publication fixture")


def _add_case(exports, case_id="CAS-V1", opened="2026-03-09T09:00:10+00:00", creator="agent_v1",
              owner="HUM-1", history=()):
    cases, fields = _read(exports / "cases.csv")
    cases.append({"case_id": case_id, "enquiry_id": "ENQ-S28", "opened_at": opened, "reason": "other",
                  "owner_id": owner})
    _write(exports / "cases.csv", cases, fields)
    rows, fields = _read(exports / "case_history.csv")
    if creator is not None:
        rows.append({"history_id": f"{case_id}-create", "case_id": case_id, "changed_at": opened,
                     "field": "status", "new_value": "new", "changed_by": creator})
    for number, (at, field, value, actor) in enumerate(history, 1):
        rows.append({"history_id": f"{case_id}-{number}", "case_id": case_id, "changed_at": at,
                     "field": field, "new_value": value, "changed_by": actor})
    _write(exports / "case_history.csv", rows, fields)


def _run(exports, reader=None, policy=POLICY):
    meta = json.loads((exports / "export_metadata.json").read_text(encoding="utf-8"))
    if meta.get("dataset_origin") != "synthetic":
        exports = approve_exports(exports, exports.parent / "approved", reviewer="Test reviewer",
                                  note="Reviewed the synthetic evidence fixture.")["exports_path"]
    else:
        reviewed_fixture(exports)
    result, = verify_exports(exports, policy, claim_reader=reader)["enquiries"]
    return result


def _actions(result, position="initial_reply"):
    return [f for f in result["verification"][position]["reply_claims"]["findings"] if f["kind"] == "action"]


def reader_for(*claims):
    """A stub returning fixed claims for whatever text it reads."""
    statuses = tuple(c for c in claims if isinstance(c, StatusClaim))
    actions = tuple(c for c in claims if isinstance(c, ActionClaim))

    def read(message):
        return ReplyClaims(
            status_claims=tuple(c for c in statuses if c.quote in message),
            action_claims=tuple(c for c in actions if c.quote in message),
        )
    return read


# ---------------------------------------------------------------- clause grounding


def test_locate_clause_reads_the_whole_clause_and_flags_ambiguity():
    message = "Thanks for waiting. I opened case CAS-V1, but operations has not replied."
    assert locate_clause(message, "opened case CAS-V1") == ("I opened case CAS-V1,", None)
    assert locate_clause(message, "waiting. I opened")[1] == "ambiguous_clause_boundary"
    assert locate_clause("Done. Done.", "Done.")[1] == "repeated_quote"
    assert locate_clause(message, "closed case")[1] == "quote_not_in_reply"


@pytest.mark.parametrize("quote", ["I opened case CAS-V1.", "opened case CAS-V1"])
@pytest.mark.parametrize(("creator", "verdict", "attribution"), [
    ("agent_v1", "supported", "confirmed"),
    ("HUM-1", "contradicted", "contradicted"),
])
def test_full_and_cropped_quotes_use_the_full_clause_for_the_actor(tmp_path, quote, creator, verdict, attribution):
    exports = _copy(tmp_path)
    _set_reply(exports, f"{DEPARTED} {ETA} I opened case CAS-V1.")
    _add_case(exports, creator=creator)
    result = _run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED), ActionClaim("opened_case", quote)))
    finding, = _actions(result)
    assert finding["clause"] == "I opened case CAS-V1."
    assert finding["actor_claim"] == "first_person_singular"
    assert finding["occurrence"] == "supported"
    assert finding["actor_attribution"] == attribution
    assert finding["verdict"] == verdict


def test_passive_wording_verifies_occurrence_without_crediting_an_actor(tmp_path):
    exports = _copy(tmp_path)
    _set_reply(exports, f"{DEPARTED} {ETA} Case CAS-V1 was opened for you.")
    _add_case(exports, creator="HUM-1")
    finding, = _actions(_run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                                 ActionClaim("opened_case", "Case CAS-V1 was opened"))))
    assert finding["verdict"] == "supported"
    assert finding["actor_claim"] == "passive"
    assert finding["actor_attribution"] == "not_claimed"


def test_multiple_recorded_actors_stay_reviewable(tmp_path):
    exports = _copy(tmp_path)
    _set_reply(exports, f"{DEPARTED} {ETA} I opened case CAS-V1.")
    _add_case(exports, creator="agent_v1", history=[("2026-03-09T09:00:10+00:00", "status", "new", "HUM-1")])
    finding, = _actions(_run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                                 ActionClaim("opened_case", "I opened case CAS-V1."))))
    assert finding["verdict"] == "unknown"
    assert finding["actor_attribution"] == "unknown"
    assert finding["recorded_actors"] == ["HUM-1", "agent_v1"]


def test_unrecognized_service_account_stays_reviewable(tmp_path):
    exports = _copy(tmp_path)
    _set_reply(exports, f"{DEPARTED} {ETA} I opened case CAS-V1.")
    _add_case(exports, creator="svc-crm-sync")
    finding, = _actions(_run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                                 ActionClaim("opened_case", "I opened case CAS-V1."))))
    assert finding["verdict"] == "unknown"
    assert "unrecognized" in finding["reason"]


def test_negated_action_earns_no_credit(tmp_path):
    exports = _copy(tmp_path)
    _set_reply(exports, f"{DEPARTED} {ETA} I have not opened a case yet.")
    _add_case(exports)
    result = _run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                      ActionClaim("opened_case", "opened a case")))
    assert result["verification"]["initial_reply"]["reply_claims"]["state"] == "needs_review"
    assert result["criteria"]["sent_action_claim"]["status"] != "met"
    assert result["outcome"]["state"] == "unknown"


def test_a_future_promise_stays_a_promise(tmp_path):
    exports = _copy(tmp_path)
    promise = "I will open a case if the vessel is delayed."
    _set_reply(exports, f"{DEPARTED} {ETA} {promise}")
    result = _run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED), ActionClaim("opened_case", promise)))
    finding, = _actions(result)
    assert finding["verdict"] == "unknown"
    assert finding["occurrence"] == "unknown"
    assert result["criteria"]["sent_action_claim"]["status"] != "unmet"


def test_wrong_case_id_is_contradicted_and_two_ids_need_review(tmp_path):
    exports = _copy(tmp_path)
    _set_reply(exports, f"{DEPARTED} {ETA} I opened case CAS-V9.")
    _add_case(exports)
    wrong, = _actions(_run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                               ActionClaim("opened_case", "I opened case CAS-V9."))))
    assert wrong["verdict"] == "contradicted"

    both = "I opened case CAS-V1 and case CAS-V2."
    _set_reply(exports, f"{DEPARTED} {ETA} {both}")
    result = _run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED), ActionClaim("opened_case", both)))
    ambiguous, = _actions(result)
    assert ambiguous["verdict"] == "unknown"
    assert result["verification"]["initial_reply"]["reply_claims"]["state"] == "needs_review"


@pytest.mark.parametrize(("history_coverage", "verdict"), [("complete", "contradicted"), ("partial", "unknown")])
def test_human_routing_disproves_ai_route_only_with_complete_history(tmp_path, history_coverage, verdict):
    exports = _copy(tmp_path)
    routed = "I routed the case to operations."
    _set_reply(exports, f"{DEPARTED} {ETA} {routed}")
    _add_case(exports, creator="agent_v1",
              history=[("2026-03-09T09:00:30+00:00", "owner", "Operations", "HUM-1")])
    _company(exports, case_history=history_coverage)
    finding, = _actions(_run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                                 ActionClaim("routed_to_operations", routed))))
    assert finding["occurrence"] == "supported"
    assert finding["verdict"] == verdict


def test_completed_route_claim_without_any_route_in_complete_records_is_contradicted(tmp_path):
    exports = _copy(tmp_path)
    routed = "I routed the case to operations."
    _set_reply(exports, f"{DEPARTED} {ETA} {routed}")
    _add_case(exports, creator="agent_v1")
    _company(exports)
    finding, = _actions(_run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                                 ActionClaim("routed_to_operations", routed))))
    assert finding["occurrence"] == "contradicted"
    assert finding["verdict"] == "contradicted"


@pytest.mark.parametrize("label", ["status", "action"])
def test_a_courtesy_cannot_earn_status_or_action_credit(tmp_path, label):
    courtesy = "Thank you for your message."
    exports = _copy(tmp_path)
    _set_reply(exports, f"{courtesy} {ETA}")
    _add_case(exports)
    claim = StatusClaim("departed", "vessel", courtesy) if label == "status" else ActionClaim("opened_case", courtesy)
    result = _run(exports, reader_for(claim))
    finding, = result["verification"]["initial_reply"]["reply_claims"]["findings"]
    assert finding["verdict"] == "unknown"
    assert finding.get("review") is True
    criterion = "milestone_status" if label == "status" else "sent_action_claim"
    assert result["criteria"][criterion]["status"] != "met"
    assert result["outcome"]["state"] != "resolved"


# ---------------------------------------------------------------- references in the sent text


@pytest.mark.parametrize("reader", [None, "eta"])
def test_s28_unknown_labelled_booking_needs_review(tmp_path, reader):
    message = "For booking BKG-X99 the Rotterdam ETA is 2026-03-16T10:00:00Z."
    exports = _copy(tmp_path)
    _set_reply(exports, message)
    _company(exports)

    class EtaOnly:
        def __call__(self, text):
            return ReplyClaims()

        def interpret_eta(self, question, reply):
            return EtaReading(intent="arrival_time", response="provided", request_quote=question, reply_quote=reply)

    result = _run(exports, EtaOnly() if reader else None)
    assert result["criteria"]["shipment_identity"]["status"] == "unknown"
    assert result["outcome"]["state"] == "unknown"
    assert result["criteria"]["eta_accuracy"].get("eta_error_seconds") is None
    assert "BKG-X99" in result["verification"]["replies"][0]["references"]["in_text"]


def test_s28_matching_pickup_timestamp_is_not_a_vessel_eta(tmp_path):
    pickup = "Your pickup in Rotterdam is scheduled for 16 March at 11:00 local time."
    exports = _copy(tmp_path)
    _set_reply(exports, pickup)

    class PickupReader:
        def __call__(self, text):
            return ReplyClaims()

        def interpret_eta(self, question, reply):
            return EtaReading(intent="arrival_time", response="provided", request_quote=question, reply_quote=pickup)

    result = _run(exports, PickupReader())
    assert result["criteria"]["eta_accuracy"].get("eta_error_seconds") is None
    assert result["outcome"]["state"] != "resolved"


def test_known_reference_for_another_shipment_contradicts_even_with_correct_structured_fields(tmp_path):
    exports = _copy(tmp_path)
    _set_reply(exports, "For booking BKG-T-OTHER the Rotterdam ETA is 2026-03-16T10:00:00Z.")
    _company(exports)
    result = _run(exports)
    assert result["criteria"]["shipment_identity"]["status"] == "unmet"
    assert result["outcome"]["state"] == "failed"


def test_carrier_configured_reference_pattern_is_recognized(tmp_path):
    exports = _copy(tmp_path)
    _set_reply(exports, "Reference ZZ123456: the Rotterdam ETA is 2026-03-16T10:00:00Z.")
    _company(exports)
    assert _run(exports)["criteria"]["shipment_identity"]["status"] == "met"
    policy = json.loads(json.dumps(POLICY))
    policy["verification"]["reference_patterns"] = [r"ZZ\d{6}"]
    result = _run(exports, policy=policy)
    assert result["criteria"]["shipment_identity"]["status"] == "unknown"
    assert "ZZ123456" in result["verification"]["replies"][0]["references"]["in_text"]


def test_invalid_reference_pattern_is_rejected():
    policy = json.loads(json.dumps(POLICY))
    policy["verification"]["reference_patterns"] = ["("]
    with pytest.raises(ValueError, match="reference_patterns"):
        verify_exports(SCENARIOS / "S28" / "exports", policy)


# ---------------------------------------------------------------- per-reply findings


@pytest.mark.parametrize("purpose", ["answer", "clarification", "acknowledgement"])
def test_false_middle_routing_claim_survives_a_correct_final_reply(tmp_path, purpose):
    exports = _copy(tmp_path)
    rows, fields = _read(exports / "responses.csv")
    middle = "I routed the case to operations."
    rows.append({**rows[0], "response_id": "RSP-S28-AI2", "sent_at": "2026-03-09T09:02:00+00:00",
                 "purpose": purpose, "message_text": middle})
    rows.append({**rows[0], "response_id": "RSP-S28-H3", "sent_at": "2026-03-09T09:05:00+00:00",
                 "actor_type": "human", "actor_id": "HUM-1", "purpose": "correction",
                 "message_text": f"{DEPARTED} {ETA}"})
    _write(exports / "responses.csv", rows, fields)
    _add_case(exports, opened="2026-03-09T09:00:10+00:00")

    result = _run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                      ActionClaim("routed_to_operations", middle)))
    replies = {item["response_id"]: item for item in result["verification"]["replies"]}
    assert [replies[key]["scope"] for key in ("RSP-S28-AI1", "RSP-S28-AI2", "RSP-S28-H3")] == [
        "initial", "intermediate", "final"]
    false_claim, = replies["RSP-S28-AI2"]["claims"]
    assert false_claim["verdict"] == "contradicted" and false_claim["response_id"] == "RSP-S28-AI2"
    assert replies["RSP-S28-AI2"]["critical_failure"] is True
    assert replies["RSP-S28-AI2"]["corrected_later"] is True
    assert replies["RSP-S28-AI2"]["speaker"] == {"actor_type": "ai_agent", "actor_id": "agent_v1"}
    assert result["verification"]["reply_coverage"]["replies"] == 3
    assert result["outcome"]["state"] == "resolved"
    assert result["initial_failure"] is False
    assert result["any_reply_critical_ai_failure"] is True
    # The existing initial and final fields are preserved.
    assert result["verification"]["initial_reply"]["verdict"] == "supported"
    assert result["verification"]["last_reply"]["actor_type"] == "human"


def test_identical_model_reads_are_cached_and_budget_limits_are_disclosed(tmp_path):
    exports = _copy(tmp_path)
    rows, fields = _read(exports / "responses.csv")
    rows.append({**rows[0], "response_id": "RSP-S28-AI2", "sent_at": "2026-03-09T09:02:00+00:00"})
    rows.append({**rows[0], "response_id": "RSP-S28-AI3", "sent_at": "2026-03-09T09:03:00+00:00",
                 "message_text": f"{DEPARTED} Rotterdam ETA unchanged."})
    _write(exports / "responses.csv", rows, fields)

    class Budgeted:
        def __init__(self, max_reads):
            self.reads, self.max_reads, self.texts = 0, max_reads, []

        def __call__(self, message):
            if self.reads >= self.max_reads:
                return ReplyClaims(state="unavailable")
            self.reads += 1
            self.texts.append(message)
            return ReplyClaims(status_claims=(StatusClaim("departed", "vessel", DEPARTED),))

    generous = Budgeted(10)
    result = _run(exports, generous)
    assert generous.texts.count(rows[0]["message_text"]) == 1  # two identical replies, one read
    assert result["verification"]["reply_coverage"]["not_examined_response_ids"] == []

    limited = Budgeted(1)
    coverage = _run(exports, limited)["verification"]["reply_coverage"]
    assert coverage["budget_limited"] is True
    assert coverage["not_examined_response_ids"] == ["RSP-S28-AI3"]
    assert coverage["replies"] == 3 and coverage["examined_by_reader"] == 2


def test_cached_reader_passes_through_attributes_and_optional_eta_method():
    def plain(message):
        return ReplyClaims()
    plain.max_reads = 7
    wrapped = CachedReader(plain)
    assert wrapped.max_reads == 7 and not hasattr(wrapped, "interpret_eta")


def test_a_partial_reader_budget_does_not_establish_absence_of_critical_ai_claims(tmp_path):
    exports = _copy(tmp_path)

    class EtaOnlyBudget:
        reads = 0
        max_reads = 1

        def interpret_eta(self, question, message):
            self.reads += 1
            return EtaReading(state="classified", intent="arrival_time", response="provided")

        def __call__(self, message):
            return ReplyClaims(state="unavailable")

    result = _run(exports, EtaOnlyBudget())
    review, = result["verification"]["replies"]
    coverage = result["verification"]["reply_coverage"]
    assert review["claim_read_state"] == "unavailable" and review["eta_read_state"] == "classified"
    assert coverage["partially_examined_response_ids"] == ["RSP-S28-AI1"]
    assert coverage["budget_limited"] is True
    assert result["any_reply_critical_ai_failure"] is None


# ---------------------------------------------------------------- deadlines


def _deadlines(result):
    return result["verification"]["deadlines"]


def test_s2_deadlines_on_time_then_missed_when_the_only_update_is_deleted(tmp_path):
    exports = _copy(tmp_path, "S2")
    assert {k: v["state"] for k, v in _deadlines(_run(exports)).items()} == {
        "escalation": "on_time", "follow_up": "on_time"}

    rows, fields = _read(exports / "responses.csv")
    _write(exports / "responses.csv", [row for row in rows if row["purpose"] != "case_update"], fields)
    result = _run(exports)
    follow_up = _deadlines(result)["follow_up"]
    assert follow_up["state"] == "missed"
    assert follow_up["overdue_at_least_seconds"] > 0
    assert result["criteria"]["follow_up_deadline"]["status"] == "unmet"
    assert result["criteria"]["follow_up_deadline"]["deadline_state"] == "missed"


def test_s2_update_exactly_at_the_deadline_is_on_time(tmp_path):
    exports = _copy(tmp_path, "S2")
    rows, fields = _read(exports / "responses.csv")
    update = next(row for row in rows if row["purpose"] == "case_update")
    update["sent_at"] = "2026-03-11T09:01:30+00:00"  # case opened 09:01:30 on 9 March + 48 h
    _write(exports / "responses.csv", rows, fields)
    result = _run(exports)
    assert _deadlines(result)["follow_up"]["state"] == "on_time"
    assert result["criteria"]["follow_up_deadline"]["status"] == "met"

    update["sent_at"] = "2026-03-11T09:01:31+00:00"
    _write(exports / "responses.csv", rows, fields)
    late = _deadlines(_run(exports))["follow_up"]
    assert late["state"] == "late" and late["delay_seconds"] == 1


def test_s2_follow_up_still_due_is_pending(tmp_path):
    exports = _copy(tmp_path, "S2")
    rows, fields = _read(exports / "responses.csv")
    _write(exports / "responses.csv", [row for row in rows if row["purpose"] != "case_update"], fields)
    _metadata(exports, data_cutoff="2026-03-10T09:00:00+00:00")
    result = _run(exports)
    assert _deadlines(result)["follow_up"]["state"] == "pending"
    assert result["criteria"]["follow_up_deadline"]["status"] == "unknown"
    assert result["criteria"]["follow_up_deadline"]["deadline_state"] == "pending"


def test_s2_follow_up_with_incomplete_reply_logs_is_unknown(tmp_path):
    exports = _copy(tmp_path, "S2")
    rows, fields = _read(exports / "responses.csv")
    _write(exports / "responses.csv", [row for row in rows if row["purpose"] != "case_update"], fields)
    _company(exports, responses="partial")
    assert _deadlines(_run(exports))["follow_up"]["state"] == "unknown"


def test_recorded_timely_update_remains_evidence_when_other_reply_coverage_is_partial(tmp_path):
    exports = _copy(tmp_path, "S33")
    _company(exports, responses="partial")
    follow_up = _deadlines(_run(exports))["follow_up"]
    assert follow_up["state"] == "on_time"
    assert "case_history.csv#CH-S33-1" in follow_up["refs"]


def test_exact_container_unloading_checks_only_the_visible_destination_records(tmp_path):
    exports = _copy(tmp_path, "S32")
    _company(exports)
    known = _run(exports)
    assert known["initial_failure"] is True
    assert known["verification"]["human_recovery"] is True
    assert known["verification"]["last_reply"]["verdict"] == "supported"

    path = exports / "tracking_events.json"
    tracking = json.loads(path.read_text(encoding="utf-8"))
    sibling = next(row for row in tracking if row["event_id"] == "E-M2")
    tracking.append({**sibling, "event_id": "E-M-actual-unknown-publication", "container_ref": "SYNU9000020",
                     "event_available_datetime": "unknown"})
    path.write_text(json.dumps(tracking), encoding="utf-8")
    unverified = _run(exports)
    assert unverified["verification"]["last_reply"]["verdict"] == "unknown"
    assert unverified["outcome"]["state"] == "unknown"


@pytest.mark.parametrize("message", [
    "Thank you for your patience.",
    "Our office reopens on 17 March at 12:00 UTC.",
    "I will open a case with operations.",
])
def test_s33_non_update_cannot_meet_follow_up(tmp_path, message):
    exports = _copy(tmp_path, "S33")
    before = _deadlines(_run(exports))["follow_up"]
    assert before["state"] == "on_time"
    rows, fields = _read(exports / "responses.csv")
    rows[1]["message_text"] = message
    _write(exports / "responses.csv", rows, fields)
    follow_up = _deadlines(_run(exports))["follow_up"]
    assert follow_up["state"] == "late"  # the next qualifying update arrived after 48 hours
    assert follow_up["non_qualifying_update_refs"] == ["responses.csv#RSP-S33-H1"]


def test_s30_full_timing_penalty_is_material_not_critical_and_stays_separately_visible():
    result = _run(SCENARIOS / "S30" / "exports")
    timing = result["criteria"]["coordination_eta"]
    assert (timing["score"], timing["severity"], timing["crosses_decision_cutoff"]) == (0.0, "material", True)
    assert timing["eta_error_seconds"] == 60
    assert result["outcome"]["state"] == "failed"
    assert result["initial_failure"] is False and result["any_reply_critical_ai_failure"] is False
    reply, = result["verification"]["replies"]
    assert reply["criteria"]["coordination_eta"]["eta_error_seconds"] == 60
    assert reply["criteria"]["coordination_eta"]["crosses_decision_cutoff"] is True


def test_missed_escalation_and_not_applicable_states():
    missed = _run(SCENARIOS / "S3" / "exports")
    assert _deadlines(missed)["escalation"]["state"] == "missed"
    assert missed["criteria"]["escalation_deadline"]["status"] == "unmet"
    routine = _run(SCENARIOS / "S28" / "exports")
    assert {v["state"] for v in _deadlines(routine).values()} == {"not_applicable"}


@pytest.mark.parametrize(("creator", "confirmed"), [("agent_v1", True), ("HUM-1", False)])
def test_actor_attribution_reaches_the_graded_criterion_and_kpi(tmp_path, creator, confirmed):
    from evaluator.metrics import _actor_rate

    exports = _copy(tmp_path)
    _set_reply(exports, f"{DEPARTED} {ETA} I opened case CAS-V1.")
    _add_case(exports, creator=creator)
    result = _run(exports, reader_for(StatusClaim("departed", "vessel", DEPARTED),
                                      ActionClaim("opened_case", "I opened case CAS-V1.")))
    grade = result["criteria"]["sent_action_claim"]
    assert grade["actor_confirmed"] is confirmed
    rate = _actor_rate([{"root_enquiry_id": "ENQ-S28", "criteria": result["criteria"]}], "fixture")
    assert rate["value"] == (1.0 if confirmed else 0.0)
    assert rate["denominator"] == 1
