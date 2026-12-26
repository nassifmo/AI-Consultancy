"""Comparison record, finance package, decision and review store in the Streamlit app."""

import json
import tempfile
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

import ui_review
from evaluator.review_exports import make_review_downloads
from qa.allocation_mismatch import build as build_mismatch

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "datagen" / "datasets" / "release_1" / "demo" / "exports"


def click(app, label):
    for button in app.button:
        if button.label == label:
            return button.click().run()
    raise AssertionError(f"No button {label!r}")


def files(root):
    return sorted(path.relative_to(root).as_posix() for path in Path(root).rglob("*") if path.is_file())


@unittest.skipUnless((DEMO / "experiment_manifest.json").exists(), "demo dataset with allocations not generated")
class AppCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved = ui_review.RUNS, ui_review.DECISIONS
        ui_review.RUNS, ui_review.DECISIONS = self.root / "runs", self.root / "decisions"
        self.app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=240).run()
        click(self.app, "Run evaluation")
        self.assertFalse(self.app.exception)

    def tearDown(self):
        ui_review.RUNS, ui_review.DECISIONS = self.saved
        self.tmp.cleanup()

    def show(self, view):
        self.app.radio(key="main_view").set_value(view).run()
        self.assertFalse(self.app.exception)



@unittest.skipUnless((DEMO / "experiment_manifest.json").exists(), "demo dataset with allocations not generated")
class ReviewFlowTests(AppCase):
    def test_comparison_view_shows_the_validated_record(self):
        self.show("Comparison")
        self.assertIn("Validated comparison", [item.value for item in self.app.subheader])
        self.assertTrue(any(item.value.startswith("Decision grade") for item in self.app.success))
        self.assertTrue(any("Safety bounds" in item.label for item in self.app.expander))

    def test_browsing_builds_and_saves_nothing(self):
        self.show("Upgrade value")
        self.show("Comparison")
        self.show("Upgrade value")
        self.assertEqual(files(self.root), [])
        self.assertTrue(any("No finance package yet" in item.value for item in self.app.caption))

    def test_explicit_steps_build_finance_assess_save_and_review(self):
        self.show("Upgrade value")
        click(self.app, "Recalculate scenario")
        self.assertFalse(self.app.error)
        self.assertTrue(any(path.startswith("finance_packages/") for path in files(self.root)))
        self.assertFalse((self.root / "decisions").exists())
        click(self.app, "Assess decision")
        self.assertFalse(self.app.error)
        self.assertTrue(any("`collect_evidence`" in item.value for item in self.app.markdown))
        before = files(self.root)
        self.app.multiselect(key=next(w.key for w in self.app.multiselect if w.key.startswith("gates:"))) \
            .select("open").run()
        self.assertEqual(files(self.root), before, "Filtering gates must not write anything")
        click(self.app, "Save for review")
        self.assertTrue(any("Review state: draft" in item.value for item in self.app.markdown))
        review_form = [w for w in self.app.text_input if w.label == "Reviewer"][0]
        review_form.input("A. Reviewer")
        [w for w in self.app.text_input if w.label == "Role"][0].input("Attribution lead")
        [w for w in self.app.text_input if w.label.startswith("Evidence references")][0].input("REVIEW-ATTR-1")
        click(self.app, "Record review")
        self.assertFalse(self.app.error, [item.value for item in self.app.error])
        self.assertTrue(any("Review state: approved" in item.value for item in self.app.markdown))

    def test_assistance_is_off_by_default(self):
        self.show("Upgrade value")
        click(self.app, "Recalculate scenario")
        click(self.app, "Assess decision")
        button = next(b for b in self.app.button if b.label == "Request AI assistance")
        self.assertTrue(button.disabled)


@unittest.skipUnless((DEMO / "experiment_manifest.json").exists(), "demo dataset with allocations not generated")
class EvidencePathTests(AppCase):
    """Downstream trail, sensitivity, new drafts after a changed assumption, history and company approval."""

    def finance(self, **form):
        self.show("Upgrade value")
        if form.get("downstream"):
            next(w for w in self.app.selectbox if w.label == "Downstream scope").select("included")
            next(w for w in self.app.checkbox if w.label.startswith("Use the synthetic demo records")).check()
        if form.get("values"):
            next(w for w in self.app.text_input if w.label.startswith("Values per extra success")).input(form["values"])
        click(self.app, "Recalculate scenario")
        self.assertFalse(self.app.error, [item.value for item in self.app.error])

    def test_downstream_trail_reaches_costs_and_enquiry_views(self):
        self.finance(downstream=True)
        self.assertTrue(any("Downstream (reconciled)" == item.label for item in self.app.metric))
        self.assertTrue(any("Sensitivity to the largest assumptions" in item.value for item in self.app.markdown))
        self.show("Costs and settings")
        self.assertTrue(any("Downstream incidents, expenses and credits" in item.value and "5 available" in item.value
                            for item in self.app.markdown))
        for name in ("Payer", "Provider", "Model"):
            self.assertTrue(any(w.key == f"cost_entries:filter:{name}" for w in self.app.multiselect))
        self.show("Enquiry evidence")
        self.app.text_input[0].input("ENQ-000005").run()
        self.assertTrue(any("Linked cost and expense evidence" == item.value for item in self.app.subheader))

    def test_changed_assumption_creates_new_draft_and_supersedes_the_old(self):
        self.finance()
        click(self.app, "Assess decision")
        click(self.app, "Save for review")
        first = next(item.value for item in self.app.caption if item.value.startswith("Decision "))
        self.finance(values="30")
        self.assertTrue(any("revision 2" in item.value for item in self.app.caption))
        click(self.app, "Assess decision")
        second = next(item.value for item in self.app.caption if item.value.startswith("Decision "))
        self.assertNotEqual(first.split()[1], second.split()[1])
        click(self.app, "Save for review")
        self.assertTrue(any("Decision versions" in item.value and "2 available" in item.value
                            for item in self.app.markdown))
        history = next(frame.value for frame in self.app.dataframe if "State" in frame.value.columns)
        self.assertEqual(sorted(history["State"]), ["draft", "superseded"])
        [w for w in self.app.text_input if w.label == "Company approval reference"][0].input("SYN-COMPANY-APPROVAL-7")
        [w for w in self.app.text_input if w.label == "Recorded by"][0].input("A. Recorder")
        click(self.app, "Record company approval")
        self.assertFalse(self.app.error, [item.value for item in self.app.error])
        events = next(frame.value for frame in self.app.dataframe if "kind" in frame.value.columns)
        self.assertIn("company_approval", list(events["kind"]))


class MismatchTests(unittest.TestCase):
    def test_failed_allocation_check_is_shown_and_blocks_the_pair(self):
        if not (DEMO / "experiment_manifest.json").exists():
            self.skipTest("demo dataset with allocations not generated")
        with tempfile.TemporaryDirectory() as folder:
            exports = build_mismatch(out=Path(folder) / "exports")
            policy = json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
            from evaluator.analysis import analyze_exports

            records = analyze_exports(exports, policy)["comparison_records"]
        self.assertTrue(records)
        for record in records:
            self.assertEqual(record["validation"]["status"], "blocked")
            self.assertTrue(record["allocation"]["blocks"][0]["flagged"])


class ReviewDownloadTests(unittest.TestCase):
    def test_downloads_share_the_same_facts(self):
        record = {"schema_version": "comparison-1.0", "comparison_id": "c1", "experiment_id": "EXP-1",
                  "comparator": "human_baseline", "candidate": "agent_v1", "scope": {"population": "p"},
                  "validation": {"status": "descriptive", "design_valid": False,
                                 "reasons": [{"code": "no_manifest", "detail": "x"}]},
                  "safety": {"status": "gap"},
                  "metrics": {"verified_resolution_rate": {
                      "unit": "proportion", "verified_rate": {"human_baseline": 0.5, "agent_v1": 0.6},
                      "assessable_rate": {"human_baseline": 0.6, "agent_v1": 0.7},
                      "unknown_range": {"human_baseline": [0.5, 0.7], "agent_v1": [0.6, 0.8]},
                      "counts": {"human_baseline": {"n": 10, "true": 5, "unknown": 2},
                                 "agent_v1": {"n": 10, "true": 6, "unknown": 2}},
                      "difference": {"point": 0.1, "unknown_range": [-0.1, 0.3], "interval": None,
                                     "precision_status": "too_few_units"}}}}
        decision = {"schema_version": "decision-1.0", "decision_id": "d1", "suggested_action": "collect_evidence",
                    "gates": [{"gate": "comparison", "status": "open", "detail": "Descriptive only."}]}
        out = make_review_downloads(record, None, decision, None)
        facts = json.loads(out["review_summary.json"])
        self.assertEqual(facts["review_state"], "unsaved")
        self.assertEqual(facts["blockers"], ["no_manifest"])
        self.assertFalse(facts["authorizes_deployment_change"])
        html = out["decision_review.html"].decode()
        for text in ("c1", "d1", "no_manifest", "collect_evidence", "Not estimated", "50.0% to 70.0%"):
            self.assertIn(text, html)
        self.assertIn(b"Not estimated", out["comparison_metrics.csv"])
        self.assertIn(b"comparison,open", out["decision_gates.csv"])


@unittest.skipUnless((DEMO / "experiment_manifest.json").exists(), "demo dataset with allocations not generated")
class RunBindingTests(AppCase):
    """Finance and decision state belong to one run; the form accepts every input the gates require."""

    def held(self, name):
        state = self.app.session_state.filtered_state
        return {key: value for key, value in state.items() if str(key).startswith(f"review:{name}:")}

    def test_state_keys_name_the_run(self):
        first = ui_review._state("finance", "cmp1", {"run_provenance": {"run_id": "runA"}})
        second = ui_review._state("finance", "cmp1", {"run_provenance": {"run_id": "runB"}})
        self.assertNotEqual(first, second)

    def test_form_records_safety_approval_downside_value_and_incidents(self):
        self.show("Upgrade value")
        click(self.app, "Recalculate scenario")
        entries = {"Critical failure definition": "Wrong shipment status or missed escalation",
                   "Limits approval reference": "SVC-LIMITS-7", "Maximum critical failure rate (0-1)": "0.05",
                   "Minimum service rate (0-1)": "0.5", "Maximum degradation (0-1)": "0.05",
                   "Safety approval reference": "SAFETY-APPROVAL-3",
                   "Downside assessment reference": "DOWNSIDE-REVIEW-2",
                   "Value per extra success": "25", "Value evidence reference": "FIN-VALUE-9"}
        for widget in self.app.text_input:
            if widget.label in entries:
                widget.input(entries[widget.label])
        next(w for w in self.app.selectbox if w.label.startswith("Material downside")).select("Yes")
        click(self.app, "Assess decision")
        self.assertFalse(self.app.error, [item.value for item in self.app.error])
        decision = next(iter(self.held("decision").values()))
        bindings = decision["bindings"]
        self.assertEqual(bindings["safety"]["approval_ref"], "SAFETY-APPROVAL-3")
        self.assertEqual(bindings["downside"], {"material": True, "assessed": True, "reference": "DOWNSIDE-REVIEW-2"})
        self.assertEqual(bindings["value"]["evidence_ref"], "FIN-VALUE-9")
        downside = next(gate for gate in decision["gates"] if gate["gate"] == "downside")
        self.assertEqual(downside["status"], "passed")
        self.assertIsNotNone(bindings["comparison"]["population"])

    def test_a_new_run_does_not_show_the_older_package_or_decision(self):
        self.show("Upgrade value")
        click(self.app, "Recalculate scenario")
        click(self.app, "Assess decision")
        self.assertTrue(self.held("finance") and self.held("decision"))
        for key, held in self.held("finance").items():
            stale = json.loads(json.dumps(held))
            stale["package"]["bindings"]["run_id"] = "run-older"
            self.app.session_state[key] = stale
        self.app.run()
        self.assertTrue(any("No finance package yet" in item.value for item in self.app.caption))
