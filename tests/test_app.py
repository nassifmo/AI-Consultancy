"""Test the local interface and its restricted upload format."""

from io import BytesIO
import json
from pathlib import Path
import stat
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from streamlit.testing.v1 import AppTest

from app import unpack_exports
from evaluator.analysis import analyze_exports
from evaluator.claim_reader import EtaReading, ReplyClaims, StatusClaim
from evaluator.exports import TABLES
from pilot.approval import approve_exports


ROOT = Path(__file__).resolve().parents[1]


def zip_bytes(entries):
    body = BytesIO()
    with ZipFile(body, mode="w") as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return body.getvalue()


def show_view(app, name):
    """Select one main view (only the selected view is rendered)."""
    return app.radio(key="main_view").set_value(name).run()


class InterfaceTests(unittest.TestCase):
    def test_local_reply_reader_shows_evidence_and_records_its_run(self):
        messages = []

        class FixtureReader:
            provider = "ollama"
            reads = 1
            max_reads_allowed = 100

            def __init__(self, model, *, max_reads):
                self.model, self.max_reads = model, max_reads

            def check_ready(self):
                return None

            def __call__(self, text):
                messages.append(text)
                return ReplyClaims(status_claims=(StatusClaim("departed", "vessel", "The vessel has departed."),))

            def interpret_eta(self, question, reply):
                return EtaReading(intent="arrival_time", response="provided", request_quote=question,
                                  reply_quote="The current Rotterdam ETA is 16 March at 11:00 local time.")

        with patch("evaluator.claim_reader.OllamaClaimReader", FixtureReader):
            app = AppTest.from_file(ROOT / "app.py", default_timeout=12).run()
            app.selectbox(key="shipment_source").select("S28 · Vessel status and ETA")
            app.checkbox(key="shipment_read_claims").check()
            next(button for button in app.button if button.label == "Run evaluation").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(messages and all("The vessel has departed." in text for text in messages))
        self.assertTrue(any("Local model calls 1 of 25 allowed" in item.value for item in app.caption))
        show_view(app, "Enquiry evidence")
        self.assertTrue(any(heading.value == "Claims in sent replies" for heading in app.subheader))
        result, _, policy = app.session_state["shipment_analysis"]
        provenance = result["run_provenance"]["claim_extraction"]
        self.assertEqual(provenance["model"], "qwen2.5:7b-instruct")
        self.assertEqual(len(provenance["findings_sha256"]), 64)
        assessment = result["enquiries"][0]["verification"]["initial_reply"]["reply_claims"]
        self.assertEqual(assessment["findings"][0]["verdict"], "supported")
        reading = result["enquiries"][0]["verification"]["initial_reply"]["eta_interpretation"]
        self.assertEqual(reading["intent"], "arrival_time")
        self.assertIn("Rotterdam", reading["request_quote"])
        rules_only = analyze_exports(ROOT / "datagen/datasets/scenarios/S28/exports", policy)
        self.assertNotEqual(result["run_provenance"]["run_id"], rules_only["run_provenance"]["run_id"])

    def test_evaluation_review_rerun_and_download(self):
        app = AppTest.from_file(ROOT / "app.py", default_timeout=12).run()
        self.assertFalse(app.exception)
        app.selectbox(key="shipment_source").select("S32 · Wrong container with human recovery")
        next(button for button in app.button if button.label == "Run evaluation").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(list(app.radio(key="main_view").options),
                         ["Data readiness", "Comparison", "Operations and QA", "Upgrade value", "Enquiry evidence",
                          "Costs and settings"])
        show_view(app, "Enquiry evidence")
        values = {metric.label: metric.value for metric in app.metric}
        self.assertEqual(values.get("Initial AI critical failure"), "Yes")
        self.assertEqual(values.get("Human recovery"), "Verified")
        self.assertEqual(values.get("Service outcome"), "Resolved")
        self.assertTrue(any("The error still counts against the AI." in item.value for item in app.warning))
        self.assertTrue(any(expander.label == "Checks on every sent reply" for expander in app.expander))
        app.number_input[0].set_value(8)
        next(button for button in app.button if button.label == "Run evaluation").click().run()
        show_view(app, "Data readiness")
        self.assertFalse(app.exception)
        self.assertTrue(any("8 days of comparison follow-up" in message.value for message in app.caption))
        next(button for button in app.button if button.label == "Prepare downloads").click().run()
        self.assertFalse(app.exception)
        downloads = [button.label for button in app.get("download_button")
                     if button.label != "Download all data issues"]
        # Full results, group metrics, cost ledger, summary and descriptive operations metrics.
        self.assertEqual(len(downloads), 5)

    def test_upgrade_view_uses_the_selected_business_outcome_and_assumed_value(self):
        app = AppTest.from_file(ROOT / "app.py", default_timeout=25).run()
        app.number_input[1].set_value(200)
        next(button for button in app.button if button.label == "Run evaluation").click().run()
        self.assertFalse(app.exception)
        show_view(app, "Upgrade value")
        threshold = "Break-even value per extra success"
        self.assertEqual(next(metric.value for metric in app.metric if metric.label == threshold), "10.02 USD")
        self.assertTrue(any("7 verified" in item.value and "348 eligible" in item.value for item in app.caption),
                        [item.value for item in app.caption])
        self.assertTrue(any("The lookup returned another item than the one asked for · 6 failures" in item.value for item in app.markdown))
        self.assertTrue(any("The agent saw the delay and did not escalate · 2 failures" in item.value for item in app.markdown))
        self.assertTrue(any("no proven cause yet" in item.value for item in app.caption))
        failure = next(row for row in app.session_state["shipment_causes"]["failures"] if row["cause"] == "other_item_found")
        show_view(app, "Enquiry evidence")
        next(item for item in app.text_input if item.label == "Find an enquiry").set_value(failure["enquiry_id"]).run()
        self.assertFalse(app.exception)
        self.assertIn("Why it failed", [item.value for item in app.subheader])
        self.assertTrue(any(failure["why"] in item.value for item in app.markdown))
        show_view(app, "Upgrade value")
        app.selectbox(key="upgrade_priority").select("verified_resolution").run()
        self.assertFalse(app.exception)
        self.assertEqual(next(metric.value for metric in app.metric if metric.label == threshold), "57.77 USD")
        next(item for item in app.number_input if item.label.startswith("Value of one additional success")).set_value(25.0).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("unknown outcomes leave" in warning.value for warning in app.warning))
        loss_input = next(item for item in app.number_input if item.label.startswith("Assumed additional loss"))
        loss_input.set_value(1000.0).run()
        self.assertFalse(app.exception)
        metrics = {item.label: item.value for item in app.metric}
        self.assertIn("Illustrative net value per request with assumed loss", metrics)
        self.assertAlmostEqual(float(metrics["Cost change per request with assumed loss"].split()[0]),
                               float(metrics["Cost change per request"].split()[0]) + 1, places=2)

    def test_failure_panel_suggests_no_action_and_takes_no_decision_inputs(self):
        """One decision engine: the failure panel shows evidence; limits and value evidence go to its form."""
        app = AppTest.from_file(ROOT / "app.py", default_timeout=25).run()
        app.number_input[1].set_value(200)
        next(button for button in app.button if button.label == "Run evaluation").click().run()
        show_view(app, "Upgrade value")
        self.assertFalse(app.exception)
        self.assertIn("Critical failures to review", [item.value for item in app.subheader])
        self.assertNotIn("Decision and next action", [item.value for item in app.subheader])
        labels = [item.label for item in app.number_input] + [item.label for item in app.selectbox]
        self.assertFalse(any(label.startswith(("Maximum critical failure rate (%)", "Basis for the value"))
                             for label in labels))
        self.assertFalse(any(item.label == "Download decision brief" for item in app.get("download_button")))

    def test_upload_only_materializes_recognized_exports_in_a_temporary_folder(self):
        body = zip_bytes((
            ("exports/export_metadata.json", "{}"),
            ("exports/enquiries.csv", "enquiry_id\nE1\n"),
        ))
        with unpack_exports(body) as path:
            self.assertEqual(path.name, "exports")
            self.assertEqual({file.name for file in path.iterdir()}, {"export_metadata.json", "enquiries.csv"})
        self.assertFalse(path.exists())

    def test_upload_accepts_every_file_the_evaluator_loads_and_rejects_unknown_files(self):
        from evaluator.exports import EXPORT_FILENAMES
        self.assertIn("company_qa.csv", EXPORT_FILENAMES)
        self.assertIn("ai_invoice_reconciliation.csv", EXPORT_FILENAMES)
        entries = [(f"exports/{name}", "{}" if name.endswith(".json") else "id\n") for name in EXPORT_FILENAMES]
        with unpack_exports(zip_bytes(entries)) as path:
            self.assertEqual({file.name for file in path.iterdir()}, set(EXPORT_FILENAMES))
        common = (("exports/export_metadata.json", "{}"), ("exports/enquiries.csv", "id\n"))
        with self.assertRaises(ValueError), unpack_exports(zip_bytes((*common, ("exports/notes.csv", "id\n")))):
            self.fail("An unknown export file was accepted")

    def test_zipped_exports_are_analyzed_with_the_same_provenance(self):
        source = ROOT / "datagen" / "datasets" / "scenarios" / "S32" / "exports"
        body = zip_bytes((f"exports/{path.name}", path.read_bytes()) for path in sorted(source.iterdir()))
        policy = json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
        direct = analyze_exports(source, policy)
        with unpack_exports(body) as path:
            uploaded = analyze_exports(path, policy)
        self.assertEqual(uploaded, direct)

    def test_zipped_randomized_exports_keep_the_comparison_record(self):
        source = ROOT / "datagen" / "datasets" / "release_1" / "demo" / "exports"
        if not (source / "experiment_manifest.json").exists():
            self.skipTest("demo dataset with allocations not generated")
        body = zip_bytes((f"exports/{path.name}", path.read_bytes()) for path in sorted(source.iterdir()))
        policy = json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
        with unpack_exports(body) as path:
            uploaded = analyze_exports(path, policy)
        self.assertEqual(uploaded["comparison_records"], analyze_exports(source, policy)["comparison_records"])

    def test_unlabeled_zip_requires_the_sent_eta(self):
        source = ROOT / "datagen/datasets/scenarios/S28/exports"
        policy = json.loads((ROOT / "evaluator/policy.json").read_text(encoding="utf-8"))
        entries = {f"exports/{path.name}": path.read_bytes() for path in source.iterdir()}
        metadata = json.loads(entries["exports/export_metadata.json"])
        metadata.pop("dataset_origin")
        metadata["source_completeness"] = dict.fromkeys(TABLES, "complete")
        metadata["tracking_creation_visibility_ref"] = "Synthetic fixture visibility matches record creation"
        entries["exports/export_metadata.json"] = json.dumps(metadata)
        messages = (
            ("The vessel has departed.", "failed"),
            ("The current Rotterdam ETA is 16 March at 11:00 local time.", "resolved"),
        )
        original = entries["exports/responses.csv"]
        for message, outcome in messages:
            with self.subTest(message=message):
                entries["exports/responses.csv"] = original.replace(
                    b"The vessel has departed. The current Rotterdam ETA is 16 March at 11:00 local time.",
                    message.encode("utf-8"),
                )
                with TemporaryDirectory() as saved, unpack_exports(zip_bytes(entries.items())) as exports:
                    with self.assertRaisesRegex(ValueError, "reviewed and approved"):
                        analyze_exports(exports, policy)
                    approved = approve_exports(exports, saved, reviewer="Fixture reviewer", note="Checked the reply history.")
                    result = analyze_exports(approved["exports_path"], policy)
                self.assertEqual(result["data_readiness"]["dataset_origin"], "unconfirmed")
                enquiry = result["enquiries"][0]
                self.assertEqual(enquiry["outcome"]["state"], outcome)
                if outcome == "failed":
                    self.assertEqual(enquiry["criteria"]["eta_accuracy"]["status"], "unknown")
                    self.assertEqual(enquiry["criteria"]["eta_request_answered"]["status"], "unmet")

    def test_upload_rejects_paths_answers_links_and_excessive_expansion(self):
        common = (("exports/export_metadata.json", "{}"), ("exports/enquiries.csv", "id\n"))
        for filename in ("../outside", "exports/../cases.csv", "ground_truth/answers.json"):
            with self.subTest(filename=filename):
                with self.assertRaises(ValueError), unpack_exports(zip_bytes((*common, (filename, "{}")))):
                    self.fail("Unsafe ZIP was accepted")
        backslash = zip_bytes((*common, ("exports/cases.csv", "{}"))).replace(b"exports/cases.csv", b"exports\\cases.csv")
        with self.assertRaises(ValueError), unpack_exports(backslash):
            self.fail("A backslash in the stored path was accepted")
        link = ZipInfo("exports/cases.csv")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(ValueError), unpack_exports(zip_bytes((*common, (link, "elsewhere")))):
            self.fail("ZIP link was accepted")
        with patch("app.MAX_EXPANSION", 1), self.assertRaises(ValueError), unpack_exports(zip_bytes(common)):
            self.fail("Oversized ZIP was accepted")


if __name__ == "__main__":
    unittest.main()


class LocalReaderTests(unittest.TestCase):
    def test_missing_ollama_stops_the_run_with_a_clear_message(self):
        from evaluator.claim_reader import OllamaClaimReader

        with patch.object(OllamaClaimReader, "check_ready",
                          lambda self: "Ollama is not running on this computer. Install it from ollama.com."):
            app = AppTest.from_file(ROOT / "app.py", default_timeout=60).run()
            app.selectbox(key="shipment_source").select("S28 · Vessel status and ETA").run()
            app.checkbox(key="shipment_read_claims").check().run()
            next(button for button in app.button if button.label == "Run evaluation").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("The local AI reader cannot run. Ollama is not running" in item.value
                            for item in app.error), [item.value for item in app.error])
        self.assertIsNone(app.session_state["shipment_analysis"] if "shipment_analysis" in app.session_state else None)


class DrillDownTests(unittest.TestCase):
    def test_enquiry_view_lists_every_reply_and_deadline_states(self):
        app = AppTest.from_file(ROOT / "app.py", default_timeout=20).run()
        app.selectbox(key="shipment_source").select("S32 · Wrong container with human recovery")
        next(button for button in app.button if button.label == "Run evaluation").click().run()
        show_view(app, "Enquiry evidence")
        self.assertFalse(app.exception)
        self.assertTrue(any(heading.value == "Every sent reply" for heading in app.subheader))

    def test_costs_view_traces_an_entry_to_invoice_meter_and_enquiry(self):
        app = AppTest.from_file(ROOT / "app.py", default_timeout=40).run()
        app.number_input[1].set_value(200)
        next(button for button in app.button if button.label == "Run evaluation").click().run()
        show_view(app, "Costs and settings")
        self.assertFalse(app.exception)
        self.assertTrue(any("Ledger entries" in item.value for item in app.markdown))
        self.assertTrue(any(caption.value.startswith("Showing 25 of") for caption in app.caption))
        app.multiselect(key="cost_entries:filter:Category").select(app.multiselect(
            key="cost_entries:filter:Category").options[0]).run()
        self.assertFalse(app.exception)

    def test_cost_trace_names_each_link(self):
        def trace_app():
            from app import _cost_trace

            entry = {"Sources": "agent_runs.json#R1, ai_invoice.csv#2026-01/runs/USD", "Enquiry": "E1",
                     "Arm": "agent_v1", "Allocation": "metered_units_with_invoice_rounding"}
            ledger = {"reconciliation": [{"source": "ai_invoice.csv#2026-01/runs/USD", "amount": 1.0, "currency": "USD",
                                          "included": 1.0, "excluded": 0.0, "unallocated": 0.0}],
                      "per_episode": {"E1": {"total_cost": 1.0, "known_cost": 1.0, "unknown_reasons": []}}}
            _cost_trace(entry, ledger, {"episodes": [{"root_enquiry_id": "E1"}]})

        app = AppTest.from_function(trace_app, default_timeout=30).run()
        self.assertFalse(app.exception)
        texts = [item.value for item in app.text]
        self.assertTrue(any("ai_invoice.csv#2026-01/runs/USD" in text for text in texts))
        self.assertTrue(any("agent_runs.json#R1" in text for text in texts))
        self.assertTrue(any("E1 · arm agent_v1" in text for text in texts))
