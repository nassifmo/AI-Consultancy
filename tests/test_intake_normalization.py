"""Acceptance checks for shared intake normalization: container lists, coverage declarations,
long CSV transcripts and company invoice identity, grain and reconciliation."""

import csv
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evaluator.economics import build_cost_ledger
from evaluator.exports import ExportData, load_exports
from evaluator.input_quality import assess_input_quality
from evaluator.sources import normalize_completeness, parse_container_refs, read_csv_records
from evaluator.tracking import Tracking
from pilot.importing import import_source
from pilot.review import preview_source_record


def write_csv(path, rows, fields=None):
    text = StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=fields or list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    path.write_bytes(text.getvalue().encode("utf-8"))


def metadata(**extra):
    return {"dataset_origin": "synthetic", "data_cutoff": "2026-03-20T00:00:00+00:00",
            "study_period": ["2026-03-01T00:00:00+00:00", "2026-03-15T00:00:00+00:00"], **extra}


def shipments_profile(fmt="json", path="shipments.json", container_type="list"):
    return {
        "schema_version": "1.0", "profile_id": "containers", "profile_version": "1",
        "metadata": {"data_cutoff": "2026-03-20T00:00:00+00:00",
                     "study_period": ["2026-03-01T00:00:00+00:00", "2026-03-15T00:00:00+00:00"]},
        "tables": {"shipments": {"file": path, "format": fmt, "columns": {
            "booking_ref": "booking", "customer_id": "account",
            "container_refs": {"path": "boxes", "type": container_type},
        }}},
    }


class ContainerListTests(unittest.TestCase):
    def test_all_encodings_parse_to_the_same_members(self):
        for value in (["SYNU1234567", "SYNU7654321"], '["SYNU1234567", "SYNU7654321"]',
                      "SYNU1234567;SYNU7654321", "SYNU1234567; SYNU7654321;"):
            with self.subTest(value=value):
                refs = parse_container_refs(value)
                self.assertEqual(refs.valid, ("SYNU1234567", "SYNU7654321"))
                self.assertTrue(refs.complete)
                self.assertEqual(refs.canonical(), "SYNU1234567;SYNU7654321")

    def test_invalid_members_are_identified_and_valid_ones_kept(self):
        refs = parse_container_refs(["SYNU1234567", "bad id", 7])
        self.assertEqual(refs.valid, ("SYNU1234567",))
        self.assertEqual(refs.invalid, ("bad id", "7"))
        self.assertFalse(refs.complete)
        self.assertFalse(parse_container_refs('["SYNU1234567"').complete)

    def test_mapped_json_array_becomes_canonical_csv_and_resolves_both_boxes(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "shipments.json").write_text(json.dumps([
                {"booking": "BKG-A", "account": "C1", "boxes": ["SYNU1234567", "SYNU7654321"]},
                {"booking": "BKG-B", "account": "C2", "boxes": ["SYNU5555555"]},
            ]), encoding="utf-8")
            prepared = import_source(root, shipments_profile())
            rows = prepared["exports"]["shipments.csv"]
            self.assertEqual(rows[0]["container_refs"], "SYNU1234567;SYNU7654321")
            self.assertFalse([i for i in prepared["issues"] if i["code"] == "invalid_container_member"])
            data = ExportData(tables={"shipments": rows, "tracking_events": []}, available={"shipments"})
            tracking = Tracking(data)
            for box in ("SYNU1234567", "SYNU7654321"):
                target = tracking.resolve(box, "C1")
                self.assertEqual((target.shipment["booking_ref"], target.container), ("BKG-A", box))
            # Ownership is checked on every lookup: another account's container is not resolved.
            self.assertIsNone(tracking.resolve("SYNU5555555", "C1"))
            self.assertIsNotNone(tracking.resolve("SYNU5555555", "C2"))

    def test_historical_json_array_strings_and_invalid_members_are_reported(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_csv(root / "shipments.csv", [
                {"booking": "BKG-A", "account": "C1", "boxes": '["SYNU1234567","SYNU7654321"]'},
                {"booking": "BKG-B", "account": "C1", "boxes": "SYNU1111111;not a box"},
            ])
            prepared = import_source(root, shipments_profile("csv", "shipments.csv", "string"))
            first, second = prepared["exports"]["shipments.csv"]
            self.assertEqual(first["container_refs"], "SYNU1234567;SYNU7654321")
            self.assertEqual(second["container_refs"], "SYNU1111111")
            problem, = [i for i in prepared["issues"] if i["code"] == "invalid_container_member"]
            self.assertEqual(problem["row"], 2)
            # An incomplete list never supports the single-container inference.
            row = {"booking_ref": "BKG-B", "customer_id": "C1", "container_refs": "SYNU1111111;not a box"}
            data = ExportData(tables={"shipments": [row]}, input_rows={"shipments": [row]}, available={"shipments"})
            quality = assess_input_quality(data, (), {})
            self.assertIn("invalid_container_member", {issue["kind"] for issue in quality["issues"]})


class CompletenessTests(unittest.TestCase):
    TABLES = {"enquiries": "enquiries.csv", "responses": "responses.csv", "cases": "cases.csv"}

    def test_table_and_filename_aliases_agree(self):
        result = normalize_completeness({"enquiries": "complete", "enquiries.csv": "complete",
                                         "responses.csv": "partial"}, self.TABLES)
        self.assertEqual(result.states, {"enquiries": "complete", "responses": "partial"})
        self.assertEqual(result.review(), [])

    def test_conflicts_invalid_values_and_unknown_keys_cannot_establish_completeness(self):
        result = normalize_completeness({"enquiries": "complete", "enquiries.csv": "partial",
                                         "cases": "yes", "tickets": "complete"}, self.TABLES)
        self.assertEqual(result.states, {"enquiries": "unknown", "cases": "unknown"})
        self.assertEqual({item["code"] for item in result.review()},
                         {"conflicting_completeness", "invalid_completeness_value", "unrecognized_completeness_key"})

    def test_loader_normalizes_once_for_every_consumer(self):
        with TemporaryDirectory() as temporary:
            exports = Path(temporary) / "exports"
            exports.mkdir()
            meta = metadata(dataset_origin="company",
                            source_completeness={"enquiries.csv": "complete", "responses": "complete",
                                                 "responses.csv": "partial"})
            (exports / "export_metadata.json").write_text(json.dumps(meta), encoding="utf-8")
            write_csv(exports / "enquiries.csv", [{"enquiry_id": "E1", "customer_id": "C1",
                                                   "received_at": "2026-03-05T09:00:00+00:00",
                                                   "enquiry_type": "status"}])
            write_csv(exports / "responses.csv", [{"response_id": "R1", "enquiry_id": "E1",
                                                   "sent_at": "2026-03-05T09:01:00+00:00",
                                                   "actor_type": "human", "purpose": "answer"}])
            data = load_exports(exports)
            self.assertTrue(data.is_complete("enquiries"))
            self.assertFalse(data.is_complete("responses"))
            self.assertEqual(data.metadata["source_completeness"]["responses"], "unknown")
            self.assertEqual(data.completeness_state("cases"), "unspecified")
            self.assertTrue(any(i.get("code") == "conflicting_completeness" for i in data.issues))
            quality = assess_input_quality(data, (), {})
            self.assertIn("conflicting_completeness", {issue["kind"] for issue in quality["issues"]})

    def test_synthetic_benchmark_without_declarations_keeps_fallback(self):
        data = ExportData(tables={"enquiries": []}, available={"enquiries"}, metadata={"dataset_origin": "synthetic"})
        self.assertTrue(data.is_complete("enquiries"))


class LongTranscriptTests(unittest.TestCase):
    LONG = ("Line one of a long transcript.\n" + "x" * 140_000 + "\n\"quoted\" end")

    def rows(self, message):
        return [{"ticket": "T1", "account": "C1", "opened": "2026-03-05T09:00:00+00:00", "category": "status",
                 "question": "short before"},
                {"ticket": "T2", "account": "C1", "opened": "2026-03-05T10:00:00+00:00", "category": "status",
                 "question": message},
                {"ticket": "T3", "account": "C1", "opened": "2026-03-05T11:00:00+00:00", "category": "status",
                 "question": "short after"}]

    def profile(self):
        return {"schema_version": "1.0", "profile_id": "long", "profile_version": "1",
                "metadata": {"dataset_origin": "synthetic", "data_cutoff": "2026-03-20T00:00:00+00:00",
                             "study_period": ["2026-03-01T00:00:00+00:00", "2026-03-15T00:00:00+00:00"]},
                "tables": {"enquiries": {"file": "tickets.csv", "format": "csv", "columns": {
                    "enquiry_id": "ticket", "customer_id": "account",
                    "received_at": {"path": "opened", "type": "datetime"},
                    "enquiry_type": "category", "customer_message": "question"}}}}

    def test_multiline_140k_field_survives_mapping_preview_and_loading(self):
        for ending in ("\n", "\r\n"):
            with self.subTest(ending=ending), TemporaryDirectory() as temporary:
                root = Path(temporary) / "source"
                root.mkdir()
                original = self.LONG.replace("\n", ending)
                write_csv(root / "tickets.csv", self.rows(original))
                prepared = import_source(root, self.profile(), Path(temporary) / "out")
                messages = [row["customer_message"] for row in prepared["exports"]["enquiries.csv"]]
                self.assertEqual(messages, ["short before", original, "short after"])
                self.assertEqual(preview_source_record(root, self.profile(), "enquiries", 2)["question"], original)
                data = load_exports(Path(prepared["exports_path"]))
                self.assertEqual([row["customer_message"] for row in data.tables["enquiries"]], messages)
                self.assertIn("enquiries", data.available)

    def test_bad_rows_stay_visible_and_broken_quoting_quarantines(self):
        text = "a,b\n1,2\n3,4,5\n6,7\n"
        read = read_csv_records(text)
        self.assertTrue(read.ok)
        self.assertEqual(len(read.rows), 3)
        self.assertIn(None, read.rows[1])  # the extra field stays visible for the issue register
        broken = read_csv_records('a,b\n1,"never closed\n2,3\n')
        self.assertFalse(broken.ok)
        self.assertIn("Row boundaries", broken.quarantined)
        too_many = read_csv_records("a\n1\n2\n3\n", max_rows=2)
        self.assertFalse(too_many.ok)


class InvoiceTests(unittest.TestCase):
    def line(self, line_id, amount="100", quantity="1", rate="100", **extra):
        return {"billing_account_id": "ACC-1", "invoice_id": "INV-1", "invoice_line_id": line_id,
                "period": "2026-01", "line_item": "platform_fee", "quantity": quantity,
                "unit_price": rate, "amount": amount, "currency": "USD", **extra}

    def ledger(self, lines, controls=(), origin="company", *, reviewed=False):
        with TemporaryDirectory() as temporary:
            exports = Path(temporary) / "exports"
            exports.mkdir()
            (exports / "export_metadata.json").write_text(json.dumps(
                metadata(dataset_origin=origin, source_completeness={})), encoding="utf-8")
            write_csv(exports / "ai_invoice.csv", lines)
            if controls:
                write_csv(exports / "ai_invoice_reconciliation.csv", list(controls))
            if reviewed:
                from reviewed_fixture import reviewed_fixture

                reviewed_fixture(exports)
            data = load_exports(exports, analysis=True)
        data.cost_parameters = {"currency": "USD", "valid_from": "2026-01-01"}
        episode = {"root_enquiry_id": "A1", "contacts": ["A1"], "assigned_arm": "agent_v1", "eligible": True,
                   "active_seconds": 0, "received_at": "2026-01-03T10:00:00Z", "checkpoint": "2026-01-10T10:00:00Z",
                   "work_refs": []}
        data.tables.setdefault("enquiries", [{"enquiry_id": "A1", "received_at": "2026-01-03T10:00:00Z"}])
        data.metadata["data_cutoff"] = "2026-01-20T00:00:00+00:00"
        data.cutoff = datetime.fromisoformat("2026-01-20T00:00:00+00:00")
        return data, build_cost_ledger(data, [episode])

    CONTROL = {"period": "2026-01", "line_item": "platform_fee", "currency": "USD",
               "approved_by": "Finance reviewer", "source_ref": "GL-2026-01"}

    def platform(self, ledger):
        return [row for row in ledger["reconciliation"] if row["category"] == "platform_fee"]

    def test_two_distinct_100_dollar_lines_total_200(self):
        data, ledger = self.ledger([self.line("L1"), self.line("L2")], [{**self.CONTROL, "expected_amount": "200"}])
        self.assertEqual(len(data.tables["ai_invoice"]), 2)
        group, = ledger["invoice_groups"]
        self.assertEqual((group["grain"], group["status"], group["subtotal"]), ("line_items", "reconciled", 200.0))
        self.assertEqual(self.platform(ledger)[0]["amount"], 200.0)

    def test_duplicate_copies_of_one_line_count_once(self):
        data, ledger = self.ledger([self.line("L1"), self.line("L1")], [{**self.CONTROL, "expected_amount": "100"}])
        self.assertEqual(len(data.tables["ai_invoice"]), 1)
        self.assertEqual(self.platform(ledger)[0]["amount"], 100.0)

    def test_conflicting_line_versions_leave_the_group_unverified(self):
        _, ledger = self.ledger([self.line("L1"), self.line("L1", amount="90", rate="90")],
                                [{**self.CONTROL, "expected_amount": "100"}])
        self.assertFalse(self.platform(ledger))
        self.assertIn("missing_platform_fee", ledger["per_episode"]["A1"]["unknown_reasons"])
        self.assertIsNone(ledger["per_episode"]["A1"]["total_cost"])

    def test_unreconciled_company_group_is_not_a_complete_cost(self):
        _, ledger = self.ledger([self.line("L1"), self.line("L2")])
        group, = ledger["invoice_groups"]
        self.assertEqual(group["status"], "documented_subtotal")
        self.assertEqual(group["subtotal"], 200.0)
        self.assertIn("finance_reconciliation_missing", group["reasons"])
        self.assertFalse(self.platform(ledger))
        self.assertIsNone(ledger["per_episode"]["A1"]["total_cost"])

    def test_control_total_mismatch_and_multiple_rates_keep_subtotals(self):
        _, ledger = self.ledger([self.line("L1"), self.line("L2")], [{**self.CONTROL, "expected_amount": "150"}])
        self.assertIn("reconciliation_mismatch", ledger["invoice_groups"][0]["reasons"])
        self.assertEqual(ledger["invoice_groups"][0]["status"], "unverified")
        _, ledger = self.ledger([self.line("L1"), self.line("L2", amount="50", rate="50")],
                                [{**self.CONTROL, "expected_amount": "150"}])
        group, = ledger["invoice_groups"]
        self.assertEqual((group["status"], group["subtotal"]), ("documented_subtotal", 150.0))
        self.assertEqual(group["line_ids"], ["ACC-1|INV-1|L1", "ACC-1|INV-1|L2"])

    def test_synthetic_monthly_aggregate_needs_no_reconciliation(self):
        row = {"period": "2026-01", "line_item": "platform_fee", "quantity": "1", "unit_price": "12",
               "amount": "12", "currency": "USD"}
        _, ledger = self.ledger([row], origin="synthetic", reviewed=True)
        self.assertEqual(ledger["invoice_groups"][0]["status"], "single_rate")
        self.assertEqual(self.platform(ledger)[0]["amount"], 12.0)
        _, unreviewed_ledger = self.ledger([{**row, "amount": "13", "unit_price": "13"}], origin="synthetic")
        self.assertEqual(unreviewed_ledger["invoice_groups"][0]["status"], "documented_subtotal")


if __name__ == "__main__":
    unittest.main()
