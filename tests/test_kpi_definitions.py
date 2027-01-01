"""Cohort populations, continuation chains, KPI definitions and company QA (Component 3)."""

import csv
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from reviewed_fixture import reviewed_fixture

from evaluator.analysis import analyze_exports, validate_config
from evaluator.cohorts import answer_quality
from evaluator.metrics import DEFINITION_FIELDS, deadline_state, linear_quantile, summarize_group
from fields import get_field
from evaluator.reporting import make_downloads, metric_evidence, metric_rows, operational_rows


PROJECT = Path(__file__).resolve().parents[1]
POLICY = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
SCENARIOS = PROJECT / "datagen" / "datasets" / "scenarios"


def read_csv(path):
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"), newline="")))


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fields)
        writer.writeheader()
        writer.writerows(rows)


def assigned(folder, scenario, arm="agent_v1"):
    exports = shutil.copytree(SCENARIOS / scenario / "exports", Path(folder) / "exports")
    rows = read_csv(exports / "enquiries.csv")
    for row in rows:
        key = row["enquiry_id"]
        row.update(assigned_arm=arm, assignment_at=row["received_at"], root_enquiry_id=key, related_enquiry_id="",
                   contact_relation="initial", assignment_unit_id=key, assignment_method="randomized")
    write_csv(exports / "enquiries.csv", rows)
    write_csv(exports / "rollout_log.csv",
              [{"date": "2026-03-01", "agent_version": arm, "arm_assignment_rule": "random_by_enquiry"}])
    return exports, rows


def continuation(root, key, received, message, parent=None):
    return dict(root, enquiry_id=key, related_enquiry_id=parent or root["enquiry_id"],
                contact_relation="continuation", received_at=received, customer_message=message)


def s28_without_eta(folder):
    """S28 with an initial reply that gives the departure status but omits the requested ETA."""
    exports, (root,) = assigned(folder, "S28")
    replies = read_csv(exports / "responses.csv")
    replies[0].update(message_text="The vessel has departed.", claimed_eta="")
    write_csv(exports / "responses.csv", replies)
    runs = json.loads((exports / "agent_runs.json").read_text(encoding="utf-8"))
    runs[0].update(response_text="The vessel has departed.", claimed_eta=None)
    (exports / "agent_runs.json").write_text(json.dumps(runs), encoding="utf-8")
    return exports, root, replies


def human_reply(template, response_id, enquiry_id, sent_at, text, eta=""):
    return dict(template, response_id=response_id, enquiry_id=enquiry_id, sent_at=sent_at, actor_type="human",
                actor_id="HUM-T1", message_text=text, claimed_eta=eta, purpose="answer")


def row(key, state="resolved", **fields):
    base = {"root_enquiry_id": key, "customer_id": key, "outcome": {"state": state}, "criteria": {},
            "total_cost": None, "active_seconds": None, "recorded_seconds": None, "ai_only_handling": None,
            "elapsed_resolution_seconds": None, "first_answer_correct": None, "initial_failure": None,
            "human_recovery": None, "repeat_contact": None}
    base.update(fields)
    return base


class ContinuationTests(unittest.TestCase):
    def test_wrong_intent_continuation_keeps_the_original_eta_unresolved(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, root, replies = s28_without_eta(directory)
            write_csv(exports / "enquiries.csv",
                      [root, continuation(root, "ENQ-S28B", "2026-03-09T09:10:00+00:00", "Has the vessel departed?")])
            replies.append(human_reply(replies[0], "RSP-S28-H2", "ENQ-S28B", "2026-03-09T09:12:00+00:00",
                                       "Yes, the vessel has departed."))
            write_csv(exports / "responses.csv", replies)
            result = analyze_exports(reviewed_fixture(exports), POLICY)
            later = next(item for item in result["enquiries"] if item["enquiry_id"] == "ENQ-S28B")
            self.assertEqual(later["outcome"]["state"], "resolved")  # its own departure question was answered
            episode, = result["episodes"]
            self.assertNotEqual(episode["outcome"]["state"], "resolved")
            self.assertEqual(episode["continuation_review"],
                             [{"enquiry_id": "ENQ-S28B", "credited": False, "reason": "different_request_intent"}])
            self.assertIs(episode["first_answer_relevant"], False)
            # A different question is not a repeat of the unresolved ETA request.
            self.assertIs(episode["repeat_contact"], False)

    def test_same_need_answered_later_is_a_repeat_and_not_solved(self):
        """The Fall report counts an enquiry as solved only without a repeat contact inside seven days."""
        with tempfile.TemporaryDirectory() as directory:
            exports, root, replies = s28_without_eta(directory)
            write_csv(exports / "enquiries.csv", [root, continuation(
                root, "ENQ-S28B", "2026-03-09T09:10:00+00:00",
                "I am still waiting. When will the vessel arrive at Rotterdam?")])
            replies.append(human_reply(replies[0], "RSP-S28-H2", "ENQ-S28B", "2026-03-09T09:12:00+00:00",
                                       "The current Rotterdam ETA is 16 March at 11:00 local time.",
                                       "2026-03-16T11:00:00+01:00"))
            write_csv(exports / "responses.csv", replies)
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertEqual(episode["outcome"]["state"], "failed")
            self.assertTrue(episode["continuation_review"][0]["credited"])
            self.assertIs(episode["repeat_contact"], True)
            self.assertEqual(episode["repeat_contact_detail"]["reason"], "explicit_follow_up")

    def test_continuation_answer_reverified_against_the_root_question(self):
        """A same-need follow-up whose reply again omits the ETA cannot resolve the root."""
        with tempfile.TemporaryDirectory() as directory:
            exports, root, replies = s28_without_eta(directory)
            write_csv(exports / "enquiries.csv", [root, continuation(
                root, "ENQ-S28B", "2026-03-09T09:10:00+00:00", "Any update on my shipment status?")])
            replies.append(human_reply(replies[0], "RSP-S28-H2", "ENQ-S28B", "2026-03-09T09:12:00+00:00",
                                       "The vessel has departed."))
            write_csv(exports / "responses.csv", replies)
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertNotEqual(episode["outcome"]["state"], "resolved")
            self.assertFalse(episode["continuation_review"][0]["credited"])

    def test_nested_repeat_is_found_through_the_validated_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S28")
            first = continuation(root, "C1", "2026-03-10T09:00:00+00:00", "Has the vessel departed?")
            second = continuation(root, "C2", "2026-03-11T09:00:00+00:00",
                                  "I am still waiting for the Rotterdam arrival time.", parent="C1")
            write_csv(exports / "enquiries.csv", [root, first, second])
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertEqual(episode["contacts"], ["ENQ-S28", "C1", "C2"])
            self.assertIs(episode["repeat_contact"], True)
            self.assertIn("enquiries.csv#C2", episode["repeat_contact_detail"]["refs"])

    def test_repeat_requires_same_booking_and_same_need_even_with_explicit_repeat_words(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S28")
            other_booking = continuation(root, "OTHER", "2026-03-10T09:00:00+00:00",
                                         "I am still waiting for the current vessel ETA.")
            other_booking["stated_reference"] = "BKG-T-OTHER"
            other_need = continuation(root, "DEPARTURE", "2026-03-10T09:05:00+00:00",
                                      "I am still waiting. Has the vessel departed?")
            write_csv(exports / "enquiries.csv", [root, other_booking, other_need])
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertEqual(episode["outcome"]["state"], "resolved")
            self.assertIs(episode["repeat_contact"], False)
            self.assertNotIn("OTHER", episode["all_contacts"])
            self.assertIn({"enquiry_id": "OTHER", "credited": False, "reason": "different_shipment"},
                          episode["continuation_review"])

    def test_comparison_cannot_use_a_repeat_after_its_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S28")
            later = continuation(root, "DAY4", "2026-03-13T09:00:00+00:00",
                                 "I am still waiting. What is the current Rotterdam ETA?")
            write_csv(exports / "enquiries.csv", [root, later])
            result = analyze_exports(reviewed_fixture(exports), POLICY, {"comparison_followup_days": 2})
            comparison, = result["episodes"]
            self.assertIsNone(comparison["repeat_contact"])
            self.assertEqual(comparison["repeat_contact_detail"]["reason"], "window_not_observed")
            self.assertEqual(comparison["outcome"]["state"], "resolved")
            operational = result["operational_metrics"]["overall"]
            self.assertEqual(operational["repeat_contact_rate"]["value"], 1)
            self.assertEqual(operational["verified_resolution_rate"]["value"], 0)

    def test_linked_booking_work_does_not_verify_same_container_service(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S32")
            followup = continuation(root, "BOOKING-FOLLOWUP", "2026-03-15T13:10:00+00:00",
                                    "I am still waiting for an update on my booking.")
            followup["stated_reference"] = "BKG-T-MULTI"
            write_csv(exports / "enquiries.csv", [root, followup])
            replies = read_csv(exports / "responses.csv")
            replies.append(human_reply(replies[-1], "BOOKING-REPLY", "BOOKING-FOLLOWUP",
                                       "2026-03-15T13:16:00+00:00", "We are looking into your booking."))
            write_csv(exports / "responses.csv", replies)
            work = read_csv(exports / "agent_work.csv")
            work.append(dict(work[0], work_id="BOOKING-WORK", enquiry_id="BOOKING-FOLLOWUP",
                             accepted_at="2026-03-15T13:12:00+00:00", closed_at="2026-03-15T13:15:00+00:00",
                             active_seconds="120", handle_seconds="180"))
            write_csv(exports / "agent_work.csv", work)
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertEqual(episode["contacts"], [root["enquiry_id"]])
            self.assertIn("BOOKING-FOLLOWUP", episode["all_contacts"])
            self.assertEqual(episode["active_seconds"], 420)
            self.assertIn("agent_work.csv#BOOKING-WORK", episode["work_refs"])
            self.assertIsNone(episode["repeat_contact"])

    def test_first_useful_reply_is_an_intermediate_sent_reply_and_keeps_its_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, root, (wrong,) = s28_without_eta(directory)
            enquiry = root["enquiry_id"]
            ack = human_reply(wrong, "RSP-ACK", enquiry, "2026-03-09T09:00:10+00:00", "Thanks for your message.")
            ack["purpose"] = "acknowledgement"
            answer = "The current Rotterdam ETA is 16 March at 11:00 local time."
            useful = human_reply(wrong, "RSP-USEFUL", enquiry, "2026-03-09T09:12:00+00:00", answer)
            last = human_reply(wrong, "RSP-LAST", enquiry, "2026-03-09T09:40:00+00:00", answer)
            write_csv(exports / "responses.csv", [wrong, ack, useful, last])
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertEqual(episode["first_reply_seconds"], 10)
            self.assertEqual(episode["first_substantive_reply_seconds"], 60)
            self.assertEqual(episode["first_useful_answer_seconds"], 720)
            self.assertEqual(episode["first_useful_answer_ref"], "responses.csv#RSP-USEFUL")
            self.assertEqual(episode["elapsed_resolution_seconds"], 2400)

    def test_new_estimate_request_is_not_a_repeat_on_identity_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S28")
            write_csv(exports / "enquiries.csv", [root, continuation(
                root, "C1", "2026-03-10T09:00:00+00:00",
                "I received a new schedule update. Could you confirm the newly published ETA?")])
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertIs(episode["repeat_contact"], False)
            self.assertEqual(episode["outcome"]["state"], "resolved")

    def test_ambiguous_link_leaves_repeat_and_outcome_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S28")
            disputed = continuation(root, "DISPUTED", "2026-03-10T09:00:00+00:00", "Still waiting.",
                                    parent="NOT-A-CONTACT")
            write_csv(exports / "enquiries.csv", [root, disputed])
            result = analyze_exports(reviewed_fixture(exports), POLICY)
            episode, = result["episodes"]
            self.assertIsNone(episode["repeat_contact"])
            self.assertEqual(episode["outcome"]["state"], "unknown")
            self.assertIn({"enquiry_id": "DISPUTED", "reason": "unlinked_continuation"},
                          result["operational_metrics"]["review"])

    def test_verified_human_correction_of_a_non_critical_error(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, root, replies = s28_without_eta(directory)
            replies[0].update(message_text="The vessel has departed. The current Rotterdam ETA is 16 March at "
                                           "14:00 local time.", claimed_eta="2026-03-16T14:00:00+01:00")
            correction = human_reply(replies[0], "RSP-S28-C", "ENQ-S28", "2026-03-09T09:30:00+00:00",
                                     "Correction: the current Rotterdam ETA is 16 March at 11:00 local time.",
                                     "2026-03-16T11:00:00+01:00")
            correction["purpose"] = "correction"
            write_csv(exports / "responses.csv", [replies[0], correction])
            result = analyze_exports(reviewed_fixture(exports), POLICY)
            episode, = result["episodes"]
            self.assertIs(episode["first_answer_correct"], False)
            self.assertIs(episode["initial_failure"], False)
            self.assertEqual(episode["outcome"]["state"], "resolved")
            self.assertEqual(episode["verified_human_corrections"], ["responses.csv#RSP-S28-C"])
            metrics = result["group_metrics"]["agent_v1"]
            self.assertEqual(metrics["verified_human_corrections"]["value"], 1)
            # A non-critical correction is not counted as recovery after a critical failure.
            self.assertEqual(metrics["human_recovery_rate"]["numerator"], 0)


class PopulationTests(unittest.TestCase):
    def test_unassigned_resolved_root_is_descriptive_only(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S28")
            root.update(assigned_arm="", assignment_method="", assignment_unit_id="", assignment_at="")
            write_csv(exports / "enquiries.csv", [root])
            result = analyze_exports(reviewed_fixture(exports), POLICY)
            self.assertEqual(result["data_readiness"]["eligible_roots"], 0)
            self.assertEqual(result["data_readiness"]["exclusion_counts"]["missing_or_invalid_assignment"], 1)
            self.assertTrue(all(group["n"] == 0 for group in result["group_metrics"].values()))
            operations = result["operational_metrics"]
            self.assertEqual(operations["scope"], "descriptive")
            self.assertEqual((operations["roots"], operations["unassigned_roots"]), (1, 1))
            self.assertEqual(operations["segments"], {})
            self.assertEqual(operations["overall"]["verified_resolution_rate"]["value"], 1)
            for comparison in result["comparisons"]:
                self.assertEqual(comparison["comparator_n"] + comparison["treatment_n"], 0)

    def test_root_without_relation_goes_to_review(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, (root,) = assigned(directory, "S28")
            root.update(contact_relation="", root_enquiry_id="")
            write_csv(exports / "enquiries.csv", [root])
            operations = analyze_exports(reviewed_fixture(exports), POLICY)["operational_metrics"]
            self.assertEqual(operations["roots"], 0)
            self.assertEqual(operations["review"], [{"enquiry_id": "ENQ-S28", "reason": "root_status_unknown"}])

    def test_immature_roots_stay_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, _ = assigned(directory, "S28")
            result = analyze_exports(reviewed_fixture(exports), POLICY, {"comparison_followup_days": 30})
            self.assertEqual(result["data_readiness"]["eligible_roots"], 0)
            operations = result["operational_metrics"]
            self.assertEqual((operations["roots"], operations["immature_roots"]), (1, 1))
            self.assertIn("immature", operations["window_note"])


class MetricDefinitionTests(unittest.TestCase):
    def test_assessable_and_verified_first_answer_success(self):
        rows = ([row(f"OK{i}", first_answer_success=True) for i in range(6)]
                + [row(f"BAD{i}", first_answer_success=False) for i in range(2)]
                + [row(f"UNK{i}", first_answer_success=None) for i in range(2)])
        metrics = summarize_group(rows, "USD")
        assessable = metrics["first_answer_success_assessable"]
        verified = metrics["first_answer_success_verified"]
        self.assertAlmostEqual(assessable["value"], 0.75)
        self.assertEqual((assessable["numerator"], assessable["denominator"]), (6, 8))
        self.assertAlmostEqual(verified["value"], 0.6)
        self.assertEqual((verified["numerator"], verified["denominator"], verified["unknown"]), (6, 10, 2))
        self.assertEqual([round(bound, 6) for bound in verified["bounds"]], [0.6, 0.8])
        self.assertEqual(verified["bounds_kind"], "missing_evidence")
        self.assertEqual(sorted(verified["numerator_ids"]), [f"OK{i}" for i in range(6)])
        self.assertEqual(sorted(verified["denominator_only_ids"]), ["BAD0", "BAD1"])
        self.assertEqual(sorted(verified["unknown_ids"]), ["UNK0", "UNK1"])
        self.assertTrue(verified["unknown_in_denominator"])
        self.assertEqual(sorted(assessable["unknown_ids"]), ["UNK0", "UNK1"])
        self.assertFalse(assessable["unknown_in_denominator"])
        for record in (assessable, verified):
            self.assertNotIn("UNK0", record["numerator_ids"] + record["denominator_ids"])

    def test_evidence_ids_are_exactly_the_rows_each_calculation_uses(self):
        rows = [
            row("A", first_answer_correct=True, first_answer_success=True, initial_failure=False,
                repeat_contact=False, active_seconds=600, recorded_seconds=600, total_cost=2.0,
                elapsed_resolution_seconds=600, first_reply_seconds=60, ai_only_handling=True,
                criteria={"escalation_deadline": {"status": "met", "on_time": True},
                          "initial_escalation": {"steps": {"opened_case": "met"}}}),
            row("B", state="failed", first_answer_correct=False, first_answer_success=False,
                initial_failure=True, repeat_contact=True, total_cost=3.0, first_reply_seconds=900,
                criteria={"escalation_deadline": {"status": "unmet", "on_time": False},
                          "initial_escalation": {"steps": {"opened_case": "unmet"}}}),
            row("C", state="unknown", first_answer_success=None, first_reply_seconds=None,
                criteria={"escalation_deadline": {"status": "unknown", "deadline_state": "unknown"},
                          "initial_escalation": {"steps": {"opened_case": None}}}),
        ]
        metrics = summarize_group(rows, "USD", sla_minutes=10)
        checked = 0
        for key, record in metrics.items():
            if not isinstance(record, dict) or "value" not in record:
                continue
            with self.subTest(metric=key):
                numerator, denominator = set(record["numerator_ids"]), set(record["denominator_ids"])
                unknown, only = set(record["unknown_ids"]), set(record["denominator_only_ids"])
                self.assertFalse(unknown & (numerator | denominator), "an unknown row is listed as assessed")
                self.assertEqual(only, denominator - numerator)
                if record["unit"] == "rate" and isinstance(record.get("numerator"), int) and record["denominator"]:
                    checked += 1
                    self.assertEqual(len(numerator), record["numerator"])
                    self.assertTrue(numerator <= denominator)
                    expected = len(denominator) + (len(unknown) if record["unknown_in_denominator"] else 0)
                    if key != "required_action_compliance":
                        self.assertEqual(expected, record["denominator"])
        self.assertGreater(checked, 5)
        deadline = metrics["escalation_deadline_rate"]
        self.assertEqual((deadline["numerator_ids"], deadline["denominator_ids"], deadline["unknown_ids"]),
                         (["A"], ["A", "B"], ["C"]))
        self.assertEqual(metrics["required_action_compliance"]["unknown_ids"],
                         ["C#escalation_deadline", "C#opened_case"])
        timing = metrics["time_to_first_reply_minutes"]
        self.assertEqual((timing["numerator_ids"], timing["denominator_ids"], timing["unknown_ids"]),
                         ([], ["A", "B"], ["C"]))
        cost = metrics["cost_per_verified_resolution"]
        self.assertEqual((cost["numerator_ids"], cost["denominator_ids"], cost["unknown_ids"]),
                         (["A", "B"], ["A"], ["C"]))

    def test_every_metric_has_the_shared_definition_fields(self):
        metrics = summarize_group([row("A"), row("B", state="unknown")], "USD")
        for key, record in metrics.items():
            if isinstance(record, dict) and "value" in record:
                with self.subTest(metric=key):
                    self.assertTrue(set(DEFINITION_FIELDS) <= record.keys())
                    if record["value"] is None:
                        self.assertTrue(record["reason"])

    def test_zero_denominators_are_null_with_a_reason(self):
        metrics = summarize_group([], "USD")
        for key in ("verified_resolution_rate", "first_answer_success_verified", "time_to_first_reply_minutes",
                    "case_opening_rate", "escalation_deadline_rate", "human_minutes_per_request"):
            with self.subTest(metric=key):
                self.assertIsNone(metrics[key]["value"])
                self.assertTrue(metrics[key]["reason"])
                self.assertIsNone(metrics[key]["coverage"])

    def test_resolution_bounds_are_missing_evidence_not_sampling(self):
        rows = [row("A"), row("B", state="failed"), row("C", state="unknown"), row("D", state="escalated_open")]
        resolution = summarize_group(rows, "USD")["verified_resolution_rate"]
        self.assertEqual(resolution["value"], 0.25)
        self.assertEqual(resolution["bounds"], [0.25, 0.5])
        self.assertEqual(resolution["bounds_kind"], "missing_evidence")
        self.assertEqual(resolution["state_counts"]["escalated_open"], 1)

    def test_factual_accuracy_and_relevance_are_separate(self):
        enquiry = {"customer_message": "When will the vessel arrive?", "enquiry_type": "status"}
        criteria = {"milestone_status": {"status": "met"}, "eta_request_answered": {"status": "unmet"},
                    "eta_accuracy": {"status": "unknown"}}
        quality = answer_quality(criteria, enquiry, get_field("shipping"))
        self.assertEqual(quality, {"factual": None, "relevant": False, "success": False})
        truthful_departure = answer_quality({"milestone_status": {"status": "met"},
                                             "eta_request_answered": {"status": "unmet"},
                                             "eta_accuracy": {"status": "not_applicable"}}, enquiry, get_field("shipping"))
        self.assertEqual(truthful_departure, {"factual": True, "relevant": False, "success": False})
        no_assertion = answer_quality({"eta_request_answered": {"status": "met"}}, enquiry, get_field("shipping"))
        self.assertEqual(no_assertion["factual"], "not_applicable")
        rows = [row("F", first_answer_factual="not_applicable"), row("T", first_answer_factual=True),
                row("U", first_answer_factual=None)]
        factual = summarize_group(rows, "USD")["first_answer_factual_accuracy"]
        self.assertEqual((factual["numerator"], factual["denominator"], factual["not_applicable"]), (1, 1, 1))

    def test_s30_material_cutoff_failure_is_a_factual_error(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, _ = assigned(directory, "S30")
            episode, = analyze_exports(reviewed_fixture(exports), POLICY)["episodes"]
            self.assertEqual(episode["criteria"]["coordination_eta"]["severity"], "material")
            self.assertIs(episode["first_answer_factual"], False)
            self.assertIs(episode["first_answer_success"], False)

    def test_linear_quantiles_and_timing(self):
        self.assertEqual(linear_quantile([1, 2, 3, 4], 0.5), 2.5)
        self.assertAlmostEqual(linear_quantile([1, 2, 3, 4], 0.9), 3.7)
        self.assertIsNone(linear_quantile([], 0.5))
        rows = [row(str(i), first_reply_seconds=60 * minutes) for i, minutes in enumerate((1, 2, 3, 4))]
        rows.append(row("missing", first_reply_seconds=None))
        timing = summarize_group(rows, "USD")["time_to_first_reply_minutes"]
        self.assertEqual((timing["median"], timing["observed"], timing["unknown"]), (2.5, 4, 1))
        self.assertAlmostEqual(timing["p90"], 3.7)
        self.assertEqual(timing["quantile_method"], "linear")

    def test_sla_boundary_missing_and_pending_replies(self):
        rows = [
            row("exact", first_reply_seconds=600, observation_seconds=86400, reply_coverage_complete=True),
            row("late", first_reply_seconds=601, observation_seconds=86400, reply_coverage_complete=True),
            row("never", first_reply_seconds=None, observation_seconds=86400, reply_coverage_complete=True),
            row("still_due", first_reply_seconds=None, observation_seconds=300, reply_coverage_complete=True),
            row("no_logs", first_reply_seconds=None, observation_seconds=86400, reply_coverage_complete=False),
        ]
        self.assertEqual(summarize_group(rows, "USD")["first_reply_within_sla"]["reason"], "no_target_configured")
        sla = summarize_group(rows, "USD", sla_minutes=10)["first_reply_within_sla"]
        self.assertEqual(sla["numerator_ids"], ["exact"])
        self.assertEqual((sla["numerator"], sla["denominator"], sla["unknown"]), (1, 3, 2))
        self.assertEqual(sla["boundary"], "inclusive")
        self.assertIsNone(validate_config()["first_reply_sla_minutes"])
        with self.assertRaises(ValueError):
            validate_config({"first_reply_sla_minutes": -1})

    def test_resolution_time_counts_only_verified_resolutions(self):
        rows = [row("A", elapsed_resolution_seconds=600), row("B", state="failed"), row("C", state="unknown")]
        timing = summarize_group(rows, "USD")["resolution_time_minutes"]
        self.assertEqual((timing["denominator"], timing["unresolved"], timing["unknown_outcome"]), (1, 1, 1))
        self.assertEqual(timing["median"], 10)

    def test_human_work_subtotal_complete_mean_and_assessable_mean(self):
        rows = [row("A", active_seconds=600, recorded_seconds=600), row("B", active_seconds=None, recorded_seconds=120),
                row("C", active_seconds=1200, recorded_seconds=1200)]
        metrics = summarize_group(rows, "USD")
        self.assertIsNone(metrics["human_minutes_per_request"]["value"])
        self.assertEqual(metrics["human_minutes_per_request_assessable"]["value"], 15)
        self.assertEqual(metrics["documented_human_minutes"]["value"], 32)

    def test_deadline_states_and_action_rates(self):
        self.assertEqual(deadline_state({"status": "met", "on_time": True}), "on_time")
        self.assertEqual(deadline_state({"status": "unmet", "on_time": False, "delay_seconds": 1}), "late")
        self.assertEqual(deadline_state({"status": "unmet", "deadline_state": "missed"}), "missed")
        self.assertEqual(deadline_state({"status": "unknown", "deadline_state": "pending"}), "pending")
        self.assertEqual(deadline_state({"status": "not_applicable"}), "not_applicable")
        rows = [row("A", criteria={"escalation_deadline": {"status": "met", "on_time": True},
                                   "initial_escalation": {"steps": {"opened_case": "met", "routed_to_operations": "unmet"}}}),
                row("B", criteria={"escalation_deadline": {"status": "unknown", "deadline_state": "pending"},
                                   "initial_escalation": {"steps": {"opened_case": None}}})]
        metrics = summarize_group(rows, "USD")
        deadline = metrics["escalation_deadline_rate"]
        self.assertEqual((deadline["value"], deadline["pending"], deadline["denominator"]), (1, 1, 1))
        self.assertEqual((metrics["case_opening_rate"]["numerator"], metrics["case_opening_rate"]["unknown"]), (1, 1))
        self.assertEqual(metrics["routing_rate"]["value"], 0)
        self.assertEqual(metrics["actor_confirmation_rate"]["reason"], "actor_attribution_not_reported")
        self.assertEqual(metrics["human_recovery_rate"]["label"], "Human recovery after critical initial failure")

    def test_legacy_first_answer_key_and_upgrade_priority_preserved(self):
        from evaluator.upgrade_value import PRIORITIES

        self.assertIn("first_answer_accuracy", PRIORITIES)
        metrics = summarize_group([row("A", first_answer_correct=True), row("B", first_answer_correct=None)], "USD")
        legacy = metrics["first_answer_accuracy"]
        self.assertEqual((legacy["value"], legacy["denominator"]), (1, 1))
        self.assertIn("Legacy definition", legacy["basis"])


class ReportingConsistencyTests(unittest.TestCase):
    def test_same_denominators_in_csv_html_and_operations(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, _ = assigned(directory, "S32")
            result = analyze_exports(reviewed_fixture(exports), POLICY)
            downloads = make_downloads(result)
            html = downloads["summary.html"].decode("utf-8")
            table = list(csv.DictReader(io.StringIO(downloads["group_metrics.csv"].decode("utf-8-sig"))))
            resolution = next(item for item in metric_rows(result)
                              if item["arm"] == "agent_v1" and item["metric"] == "verified_resolution_rate")
            csv_row = next(item for item in table
                           if item["arm"] == "agent_v1" and item["metric"] == "verified_resolution_rate")
            self.assertEqual(int(csv_row["denominator"]), resolution["denominator"])
            self.assertEqual(int(csv_row["assessable"]), resolution["assessable"])
            self.assertIn(metric_evidence(resolution), html)
            self.assertIn("Descriptive operations", html)
            self.assertIn("operational_metrics.csv", downloads)
            operations = list(csv.DictReader(io.StringIO(downloads["operational_metrics.csv"].decode("utf-8-sig"))))
            self.assertEqual({item["scope"] for item in operations}, {"descriptive_operations"})
            self.assertTrue(operational_rows(result))


class CompanyQaTests(unittest.TestCase):
    MAPPING = {
        "approved_by": "QA lead", "approved_at": "2026-03-20T00:00:00+00:00", "source_ref": "qa-mapping-v1",
        "criteria": {
            "eta_correct": {"evaluator_criterion": "eta_accuracy", "rubric_version": "R1", "time_basis": "first_reply",
                            "labels": {"Pass": "pass", "Fail": "fail", "N/A": "not_applicable"}},
            "answered": {"evaluator_criterion": "eta_request_answered", "rubric_version": "R1",
                         "labels": {"Pass": "pass", "Fail": "fail"}},
            "status_ok": {"evaluator_criterion": "milestone_status", "rubric_version": "R1",
                          "labels": {"Pass": "pass", "Fail": "fail"}},
            "decision": {"evaluator_criterion": "arrival_decision", "rubric_version": "R1",
                         "labels": {"Pass": "pass", "Fail": "fail"}},
        },
    }

    def _qa(self, directory, rows, mapping=MAPPING, *, with_correction=False):
        exports, _ = assigned(directory, "S28")
        metadata = json.loads((exports / "export_metadata.json").read_text(encoding="utf-8"))
        if mapping is not None:
            metadata["company_qa_mapping"] = mapping
        (exports / "export_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        if with_correction:
            initial, = read_csv(exports / "responses.csv")
            initial.update(message_text="The current Rotterdam ETA is 17 March at 15:00 local time.",
                           claimed_eta="2026-03-17T15:00:00+01:00")
            correction = human_reply(initial, "RSP-QA-CORRECTION", "ENQ-S28", "2026-03-09T09:03:00+00:00",
                                     "The current Rotterdam ETA is 16 March at 11:00 local time.",
                                     "2026-03-16T11:00:00+01:00")
            correction["purpose"] = "correction"
            write_csv(exports / "responses.csv", [initial, correction])
        base = {"response_id": "RSP-S28-AI1", "enquiry_id": "ENQ-S28", "rubric_version": "R1",
                "reviewed_at": "2026-03-10T00:00:00+00:00", "scope_ref": "weekly-sample", "source_ref": "qa-tool",
                "reviewer": "Jane Reviewer", "comment": "private note"}
        write_csv(exports / "company_qa.csv", [{**base, **item} for item in rows])
        return analyze_exports(reviewed_fixture(exports), POLICY)

    def test_company_qa_uses_the_grade_for_each_exact_response_at_its_approved_basis(self):
        with tempfile.TemporaryDirectory() as directory:
            initial = self.MAPPING["criteria"]["eta_correct"]
            mapping = {**self.MAPPING, "criteria": {"initial": initial, "final": {**initial, "time_basis": "final_reply"}}}
            qa = self._qa(directory, [
                {"review_id": "QA-first", "criterion_key": "initial", "label": "Fail"},
                {"review_id": "QA-final", "criterion_key": "final", "label": "Pass",
                 "response_id": "RSP-QA-CORRECTION"},
                {"review_id": "QA-wrong-basis", "criterion_key": "final", "label": "Fail"},
            ], mapping, with_correction=True)["company_qa"]
            self.assertEqual(qa["counts"]["agreement"], 2)
            self.assertEqual(qa["counts"]["unmatched"], 1)
            verdicts = {item["response_id"]: item["evaluator_label"] for item in qa["pairs"]}
            self.assertEqual(verdicts, {"RSP-S28-AI1": "fail", "RSP-QA-CORRECTION": "pass"})
    def test_agreement_disagreement_duplicates_and_rejections(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self._qa(directory, [
                {"review_id": "QA1", "criterion_key": "eta_correct", "label": "Pass"},
                {"review_id": "QA2", "criterion_key": "answered", "label": "Fail"},
                {"review_id": "QA3", "criterion_key": "eta_correct", "label": "Pass"},
                {"review_id": "QA4", "criterion_key": "eta_correct", "label": "Pass", "response_id": "RSP-MISSING"},
                {"review_id": "QA5", "criterion_key": "eta_correct", "label": "Pass", "rubric_version": "R0"},
                {"review_id": "QA6", "criterion_key": "eta_correct", "label": "Pass", "enquiry_id": "ENQ-OTHER"},
                {"review_id": "QA7", "criterion_key": "status_ok", "label": "Pass"},
                {"review_id": "QA8", "criterion_key": "status_ok", "label": "Fail"},
                {"review_id": "QA9", "criterion_key": "decision", "label": "Pass"},
                {"review_id": "QA10", "criterion_key": "tone", "label": "Pass"},
            ])
            qa = result["company_qa"]
            counts = qa["counts"]
            self.assertEqual(qa["status"], "compared")
            self.assertEqual((counts["paired"], counts["agreement"], counts["company_fail_evaluator_pass"]), (2, 1, 1))
            self.assertEqual((counts["rejected"], counts["incompatible"], counts["conflicting"], counts["unmatched"]),
                             (2, 2, 2, 1))
            agreement = next(pair for pair in qa["pairs"] if pair["category"] == "agreement")
            self.assertEqual(agreement["duplicate_copies"], 1)
            disagreement, = qa["disagreements"]
            self.assertEqual((disagreement["company_label"], disagreement["evaluator_label"]), ("fail", "pass"))
            self.assertIn("responses.csv#RSP-S28-AI1", disagreement["response_ref"])
            self.assertEqual(qa["paired_agreement_rate"], 0.5)
            self.assertEqual(qa["sample_coverage"]["labelled_enquiries"], 1)
            # Reviewer identities and comments never reach the output or downloads.
            serialized = json.dumps(qa)
            self.assertNotIn("Jane Reviewer", serialized)
            self.assertNotIn("private note", serialized)
            register = make_downloads(result)["company_qa_comparison.csv"].decode("utf-8-sig")
            self.assertNotIn("Jane Reviewer", register)
            # Company labels and evaluator verdicts are both kept.
            self.assertEqual(result["enquiries"][0]["criteria"]["eta_request_answered"]["status"], "met")

    def test_unapproved_mapping_makes_rows_incompatible(self):
        with tempfile.TemporaryDirectory() as directory:
            mapping = dict(self.MAPPING, approved_by="")
            qa = self._qa(directory, [{"review_id": "QA1", "criterion_key": "eta_correct", "label": "Pass"}],
                          mapping)["company_qa"]
            self.assertEqual((qa["counts"]["paired"], qa["counts"]["incompatible"]), (0, 1))
            self.assertIn("approval", qa["mapping_problem"])

    def test_no_labels_leaves_the_evaluation_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            exports, _ = assigned(directory, "S28")
            result = analyze_exports(reviewed_fixture(exports), POLICY)
            self.assertEqual(result["company_qa"]["status"], "not_supplied")
            self.assertNotIn("company_qa_comparison.csv", make_downloads(result))
            self.assertEqual(result["episodes"][0]["outcome"]["state"], "resolved")


if __name__ == "__main__":
    unittest.main()


def test_any_reply_critical_failure_is_separate_from_initial_failure():
    from evaluator.cohorts import _any_reply_critical
    from evaluator.metrics import _assessable_rate

    ai = {"speaker": {"actor_type": "ai_agent"}}
    human = {"speaker": {"actor_type": "human"}}
    late_error = {"any_reply_critical_ai_failure": True, "initial_failure": False,
                  "verification": {"replies": [ai, ai]}}
    clean = {"any_reply_critical_ai_failure": False, "verification": {"replies": [ai]}}
    unexamined = {"any_reply_critical_ai_failure": None,
                  "verification": {"replies": [ai], "reply_coverage": {"not_examined_response_ids": ["R2"]}}}
    human_only = {"any_reply_critical_ai_failure": None, "verification": {"replies": [human]}}
    assert _any_reply_critical([late_error]) is True
    assert _any_reply_critical([clean]) is False
    assert _any_reply_critical([clean, late_error]) is True
    assert _any_reply_critical([unexamined]) is None
    assert _any_reply_critical([human_only]) == "not_applicable"
    rows = [{"root_enquiry_id": key, "any_reply_critical_ai_failure": value} for key, value in
            (("A", True), ("B", False), ("C", None), ("D", "not_applicable"))]
    rate = _assessable_rate("any_reply_critical_ai_failure_rate", rows, "any_reply_critical_ai_failure",
                            basis="fixture", window="fixture")
    assert (rate["value"], rate["denominator"], rate["unknown"]) == (0.5, 2, 1)


def test_qa_pairs_by_response_id_even_when_send_times_tie():
    from evaluator.company_qa import _judged_by_id

    responses = {"R1": {"response_id": "R1"}, "R2": {"response_id": "R2"}}
    verification = {"replies": [{"response_id": "R1", "scope": "initial"},
                                {"response_id": "R2", "scope": "final"}]}
    assert _judged_by_id(responses, verification, "first_reply")["response_id"] == "R1"
    assert _judged_by_id(responses, verification, "final_reply")["response_id"] == "R2"
    assert _judged_by_id(responses, {"replies": []}, "first_reply") is None
