"""Per-measurement evidence checks shown before an intake is approved."""

import csv
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evaluator.exports import load_exports
from pilot.evidence import measurement_readiness
from pilot.inspection import inspect_exports, review_limitations


def write_csv(path, rows):
    text = StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    path.write_bytes(text.getvalue().encode("utf-8"))


def build(root, *, blank_replies=0, total=100, assign=False):
    exports = Path(root) / "exports"
    exports.mkdir()
    meta = {"dataset_origin": "company", "data_cutoff": "2026-03-30T00:00:00+00:00",
            "study_period": ["2026-03-01T00:00:00+00:00", "2026-03-15T00:00:00+00:00"],
            "source_completeness": {"responses": "complete", "tracking_events": "complete"}}
    (exports / "export_metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    enquiries, responses = [], []
    for n in range(total):
        row = {"enquiry_id": f"E{n:03d}", "customer_id": "C1", "received_at": "2026-03-05T09:00:00+00:00",
               "enquiry_type": "status", "stated_reference": "BKG-1", "customer_message": "Where is it?"}
        if assign:
            row.update(assigned_arm="agent_v1" if n % 2 else "human_baseline",
                       assignment_at="2026-03-05T08:59:00+00:00", assignment_method="randomized",
                       root_enquiry_id=row["enquiry_id"], contact_relation="initial")
        enquiries.append(row)
        responses.append({"response_id": f"R{n:03d}", "enquiry_id": f"E{n:03d}",
                          "sent_at": "2026-03-05T09:05:00+00:00", "actor_type": "human", "purpose": "answer",
                          "message_text": "" if n < blank_replies else "It departed."})
    write_csv(exports / "enquiries.csv", enquiries)
    write_csv(exports / "responses.csv", responses)
    write_csv(exports / "shipments.csv", [{"booking_ref": "BKG-1", "customer_id": "C1",
                                           "container_refs": "SYNU1234567"}])
    (exports / "tracking_events.json").write_text(json.dumps([{
        "event_id": "T1", "booking_ref": "BKG-1", "event_type": "TRANSPORT", "event_type_code": "DEPA",
        "classifier": "ACT", "event_datetime": "2026-03-04T09:00:00+00:00",
        "event_created_datetime": "2026-03-04T09:10:00+00:00",
        "event_available_datetime": "2026-03-04T09:15:00+00:00"}]), encoding="utf-8")
    return exports


def by_key(results):
    return {item["measurement"]: item for item in results}


class MeasurementReadinessTests(unittest.TestCase):
    def test_blank_replies_are_identified_while_timing_coverage_is_preserved(self):
        with TemporaryDirectory() as temporary:
            results = by_key(measurement_readiness(load_exports(build(temporary, blank_replies=20), analysis=True)))
        speed, accuracy = results["speed"], results["accuracy_relevance"]
        self.assertEqual((speed["population"], speed["usable"], speed["coverage"]), (100, 100, 1.0))
        self.assertEqual((accuracy["usable"], accuracy["unknown"]), (80, 20))
        self.assertEqual(accuracy["affected_ids"], [f"E{n:03d}" for n in range(20)])
        self.assertEqual(accuracy["reasons"], [{"reason": "missing_reply_text", "count": 20,
                                                "detail": accuracy["reasons"][0]["detail"]}])

    def test_each_record_counts_once_and_breakdown_follows_assignment(self):
        with TemporaryDirectory() as temporary:
            exports = build(temporary, blank_replies=2, total=10, assign=True)
            rows = list(csv.DictReader((exports / "enquiries.csv").open(encoding="utf-8")))
            rows[0]["customer_message"] = ""  # a second reason on an already-unknown record
            write_csv(exports / "enquiries.csv", rows)
            accuracy = by_key(measurement_readiness(load_exports(exports, analysis=True)))["accuracy_relevance"]
        self.assertEqual(accuracy["unknown"], 2)
        self.assertEqual({r["reason"]: r["count"] for r in accuracy["reasons"]},
                         {"missing_reply_text": 2, "missing_question_text": 1})
        self.assertEqual(set(accuracy["by_assignment"]), {"agent_v1", "human_baseline"})
        self.assertEqual(sum(g["population"] for g in accuracy["by_assignment"].values()), 10)
        baseline = accuracy["by_assignment"]["human_baseline"]
        self.assertEqual(baseline["affected_ids"], ["E000"])
        self.assertEqual({r["reason"]: r["count"] for r in baseline["reasons"]},
                         {"missing_reply_text": 1, "missing_question_text": 1})

    def test_empty_population_has_null_coverage(self):
        with TemporaryDirectory() as temporary:
            results = by_key(measurement_readiness(load_exports(build(temporary, total=3), analysis=True)))
        self.assertEqual(results["case_handling"]["population"], 0)
        self.assertIsNone(results["case_handling"]["coverage"])
        self.assertTrue(results["case_handling"]["coverage_reason"])
        self.assertIsNone(results["company_qa"]["coverage"])
        self.assertTrue(results["company_qa"]["coverage_reason"])

    def test_required_case_that_never_opened_stays_in_case_population(self):
        with TemporaryDirectory() as temporary:
            exports = build(temporary, total=3)
            rows = list(csv.DictReader((exports / "enquiries.csv").open(encoding="utf-8")))
            rows[0]["enquiry_type"] = "delay"
            write_csv(exports / "enquiries.csv", rows)
            write_csv(exports / "shipments.csv", [{"booking_ref": "BKG-1", "customer_id": "C1",
                                                   "container_refs": "SYNU1234567", "destination": "NLRTM",
                                                   "planned_arrival": "2026-03-10T00:00:00+00:00"}])
            events = json.loads((exports / "tracking_events.json").read_text())
            # The revised ETA is three days past plan and becomes available at 09:30. E000 is a
            # delay enquiry, so its window runs to the cutoff and a case was required. The status
            # enquiries were answered at 09:05, before the revision, so whether a case was
            # required depends on whether that first reply is supported.
            events.append({"event_id": "T2", "booking_ref": "BKG-1", "event_type": "TRANSPORT",
                           "event_type_code": "ARRI", "classifier": "EST", "location": "NLRTM",
                           "event_datetime": "2026-03-13T00:00:00+00:00",
                           "event_created_datetime": "2026-03-05T09:30:00+00:00",
                           "event_available_datetime": "2026-03-05T09:30:00+00:00"})
            (exports / "tracking_events.json").write_text(json.dumps(events))
            cases = by_key(measurement_readiness(load_exports(exports, analysis=True)))["case_handling"]
        self.assertEqual((cases["population"], cases["usable"], cases["unknown"]), (3, 0, 3))
        self.assertEqual(cases["affected_ids"], ["E000", "E001", "E002"])
        counts = {r["reason"]: r["count"] for r in cases["reasons"]}
        self.assertEqual(counts["required_case_not_opened"], 1)
        self.assertEqual(counts["case_requirement_depends_on_reply"], 2)

    def test_company_coverage_and_tracking_availability_are_required(self):
        with TemporaryDirectory() as temporary:
            exports = build(temporary, total=2)
            history = exports / "tracking_events.json"
            events = json.loads(history.read_text())
            del events[0]["event_available_datetime"]
            history.write_text(json.dumps(events))
            results = by_key(measurement_readiness(load_exports(exports, analysis=True)))
            metadata = exports / "export_metadata.json"
            meta = json.loads(metadata.read_text())
            meta["tracking_creation_visibility_ref"] = "Reviewed publication log PL-1."
            metadata.write_text(json.dumps(meta))
            confirmed = by_key(measurement_readiness(load_exports(exports, analysis=True)))
        self.assertEqual(results["speed"]["unknown"], 0)
        reasons = {r["reason"] for r in results["accuracy_relevance"]["reasons"]}
        self.assertIn("tracking_availability_unknown", reasons)
        self.assertEqual(confirmed["accuracy_relevance"]["usable"], 2)
        self.assertIn("work_coverage_unconfirmed", {r["reason"] for r in results["human_work"]["reasons"]})

    def test_tracking_published_after_the_reply_cannot_support_it(self):
        with TemporaryDirectory() as temporary:
            exports = build(temporary, total=2, assign=True)
            history = exports / "tracking_events.json"
            events = json.loads(history.read_text())
            events[0]["event_available_datetime"] = "2026-03-05T09:06:00+00:00"
            history.write_text(json.dumps(events))
            replies_file = exports / "responses.csv"
            with replies_file.open(encoding="utf-8", newline="") as stream:
                replies = list(csv.DictReader(stream))
            replies[1]["sent_at"] = "2026-03-05T09:06:00+00:00"
            write_csv(replies_file, replies)
            results = by_key(inspect_exports(exports)["measurements"])
        accuracy = results["accuracy_relevance"]
        self.assertEqual(results["speed"]["usable"], 2)
        self.assertEqual((accuracy["usable"], accuracy["unknown"], accuracy["affected_ids"]), (1, 1, ["E000"]))
        self.assertEqual(accuracy["by_assignment"]["human_baseline"]["unknown"], 1)
        self.assertEqual(accuracy["by_assignment"]["agent_v1"]["usable"], 1)
        self.assertEqual(accuracy["reasons"][0]["reason"], "tracking_unavailable_at_reply")

    def test_status_history_cannot_support_eta_or_equipment_discharge(self):
        with TemporaryDirectory() as temporary:
            exports = build(temporary, total=3)
            enquiry_file = exports / "enquiries.csv"
            with enquiry_file.open(encoding="utf-8", newline="") as stream:
                enquiries = list(csv.DictReader(stream))
            enquiries[0]["customer_message"] = "Could you confirm the ETA?"
            enquiries[1]["customer_message"] = "Has my container been unloaded?"
            enquiries[1]["stated_reference"] = "SYNU1234567"
            enquiries[2]["stated_reference"] = "BKG-WRONG"
            write_csv(enquiry_file, enquiries)
            result = by_key(inspect_exports(exports)["measurements"])["accuracy_relevance"]
        self.assertEqual((result["usable"], result["unknown"]), (0, 3))
        self.assertEqual({reason["reason"]: reason["count"] for reason in result["reasons"]},
                         {"tracking_unavailable_at_reply": 2, "shipment_unresolved": 1})

    def test_company_qa_records_check_responses_and_approved_mapping(self):
        with TemporaryDirectory() as temporary:
            exports = build(temporary, total=3)
            meta = json.loads((exports / "export_metadata.json").read_text())
            meta["company_qa_mapping"] = {"approved_by": "QA lead", "criteria": {"accuracy": {
                "evaluator_criterion": "eta_accuracy", "rubric_version": "QA-1",
                "labels": {"Pass": "pass", "Fail": "fail"}}}}
            (exports / "export_metadata.json").write_text(json.dumps(meta))
            base = {"enquiry_id": "E000", "criterion_key": "accuracy", "rubric_version": "QA-1", "label": "Pass",
                    "reviewed_at": "2026-03-06T09:00:00+00:00", "scope_ref": "sample-1", "source_ref": "qa.xlsx"}
            write_csv(exports / "company_qa.csv", [
                {**base, "review_id": "Q1", "response_id": "R000"},
                {**base, "review_id": "Q2", "response_id": "R999"},
                {**base, "review_id": "Q3", "response_id": "R001", "enquiry_id": "E001", "rubric_version": "QA-2"},
                {**base, "review_id": "Q4", "response_id": "R002", "enquiry_id": "E002", "criterion_key": "tone"},
            ])
            qa = by_key(measurement_readiness(load_exports(exports, analysis=True)))["company_qa"]
        self.assertEqual((qa["population"], qa["usable"]), (4, 1))
        self.assertEqual({r["reason"] for r in qa["reasons"]},
                         {"qa_response_unmatched", "qa_rubric_mismatch", "qa_criterion_unmapped"})

    def test_inspection_reports_measurements_and_limitations(self):
        with TemporaryDirectory() as temporary:
            inspection = inspect_exports(build(temporary, blank_replies=5, total=10))
        self.assertIn("measurements", inspection)
        self.assertTrue(any(note.startswith("Answer accuracy and relevance: 5 of 10")
                            for note in review_limitations(inspection)))
        json.dumps(inspection, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
