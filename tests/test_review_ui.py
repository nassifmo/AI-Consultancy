"""Comparison record, finance package, decision and review store in the Streamlit app."""

import json
import tempfile
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

import ui_review
from evaluator.review_exports import make_review_downloads

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "datagen" / "datasets" / "release_1" / "demo" / "exports"


def click(app, label):
    for button in app.button:
        if button.label == label:
            return button.click().run()
    raise AssertionError(f"No button {label!r}")


def files(root):
    return sorted(str(path.relative_to(root)) for path in Path(root).rglob("*") if path.is_file())


@unittest.skipUnless((DEMO / "experiment_manifest.json").exists(), "demo dataset with allocations not generated")
class ReviewFlowTests(unittest.TestCase):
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
