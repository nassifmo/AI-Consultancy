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
    path.write_text(text.getvalue(), encoding="utf-8")


def build(root, *, blank_replies=0, total=100, assign=False):
    exports = Path(root) / "exports"
    exports.mkdir()
    meta = {"dataset_origin": "synthetic", "data_cutoff": "2026-03-30T00:00:00+00:00",
            "study_period": ["2026-03-01T00:00:00+00:00", "2026-03-15T00:00:00+00:00"]}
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
        "event_created_datetime": "2026-03-04T09:10:00+00:00"}]), encoding="utf-8")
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

    def test_empty_population_has_null_coverage(self):
        with TemporaryDirectory() as temporary:
            results = by_key(measurement_readiness(load_exports(build(temporary, total=3), analysis=True)))
        self.assertEqual(results["case_handling"]["population"], 0)
        self.assertIsNone(results["case_handling"]["coverage"])
        self.assertIsNone(results["company_qa"]["coverage"])

    def test_company_coverage_and_tracking_availability_are_required(self):
        with TemporaryDirectory() as temporary:
            exports = build(temporary, total=2)
            meta = json.loads((exports / "export_metadata.json").read_text())
            meta["dataset_origin"] = "company"
            meta["source_completeness"] = {"responses": "complete", "tracking_events": "complete"}
            (exports / "export_metadata.json").write_text(json.dumps(meta))
            results = by_key(measurement_readiness(load_exports(exports, analysis=True)))
        self.assertEqual(results["speed"]["unknown"], 0)
        reasons = {r["reason"] for r in results["accuracy_relevance"]["reasons"]}
        self.assertIn("tracking_availability_unknown", reasons)
        self.assertIn("work_coverage_unconfirmed", {r["reason"] for r in results["human_work"]["reasons"]})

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
