"""End to end: analysis -> run bundle -> comparison record -> finance package -> decision -> review store."""

import json
import tempfile
import unittest
from pathlib import Path

from evaluator.analysis import analyze_exports
from evaluator.attribution import get_comparison
from evaluator.decision_store import DecisionStore
from evaluator.decisions import assess_decision
from evaluator.finance_package import build_finance_package
from evaluator.recommendation import assess_recommendation
from evaluator.reporting import write_run_bundle

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "datagen" / "datasets" / "release_1" / "demo" / "exports"
INPUTS = {"outcome": "verified_resolution_rate", "payer": "carrier", "currency": "USD",
          "horizon": ["2026-01", "2026-03"], "ledger_freeze": "2026-04-30T00:00:00+00:00",
          "uncertainty": {"source": "comparison_record", "review_ref": "REVIEW-ATTR-1"}}
REQUIREMENTS = {"outcome": "verified_resolution", "service": {
    "critical_failure_definition": "policy critical criteria", "max_critical_rate": "0.05",
    "min_service_rate": "0.5", "max_degradation": "0.02", "approval_ref": "SYN-LIMITS-1"}}


@unittest.skipUnless((DEMO / "experiment_manifest.json").exists(), "demo dataset with allocations not generated")
class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
        cls.analysis = analyze_exports(DEMO, cls.policy)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.bundle = Path(write_run_bundle(cls.root / "runs", cls.analysis, cls.policy))
        cls.record = get_comparison(cls.analysis, "human_baseline", "agent_v1")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def build(self):
        package = build_finance_package(self.bundle, self.record["comparison_id"], INPUTS,
                                        store=self.root / "finance_packages")
        decision = assess_decision(self.analysis, self.record, package, REQUIREMENTS,
                                   comparator="human_baseline", candidate="agent_v1", bundle=self.bundle)
        return package, decision

    def test_package_binds_to_the_comparison_and_decision_is_stable(self):
        package, decision = self.build()
        self.assertEqual(package["bindings"]["comparison_id"], self.record["comparison_id"])
        again = assess_decision(self.analysis, self.record, package, REQUIREMENTS,
                                comparator="human_baseline", candidate="agent_v1", bundle=self.bundle)
        self.assertEqual(decision["decision_id"], again["decision_id"])
        self.assertFalse(decision["authorizes_deployment_change"])

    def test_metric_key_outcome_in_finance_matches_decision_priority(self):
        _, decision = self.build()
        finance = next(gate for gate in decision["gates"] if gate["gate"] == "finance")
        self.assertNotIn("different outcome", json.dumps(finance))

    def test_decision_round_trips_through_the_review_store(self):
        _, decision = self.build()
        store = DecisionStore(self.root / "decisions")
        store.save(decision)
        reopened = store.open(decision["decision_id"])
        self.assertIn(decision["decision_id"], json.dumps(reopened, default=str))

    def test_recommendation_accepts_an_integer_time_target(self):
        by_seconds = assess_recommendation(self.analysis, "human_baseline", "agent_v1",
                                           "verified_resolution_within_target", target_seconds=3900)
        by_hours = assess_recommendation(self.analysis, "human_baseline", "agent_v1",
                                         "verified_resolution_within_target", target_hours=3900 / 3600)
        self.assertEqual(by_seconds["value_assessment"]["target_seconds"], 3900)
        self.assertEqual(json.dumps(by_seconds, sort_keys=True, default=str),
                         json.dumps(by_hours, sort_keys=True, default=str))


@unittest.skipUnless((DEMO / "experiment_manifest.json").exists(), "demo dataset with allocations not generated")
class SensitivityTests(unittest.TestCase):
    def test_break_even_is_shown_under_the_largest_assumptions(self):
        from evaluator.finance_package import _assumption_sensitivity
        from decimal import Decimal

        rows = _assumption_sensitivity(Decimal("4"), Decimal("0.1"), (Decimal("-0.3"), Decimal("0.2")),
                                       {"confidence": 0.95, "lower": 0.05, "upper": 0.15})
        by_name = {row["assumption"]: row["threshold"] for row in rows}
        self.assertEqual(by_name["Observed difference (point estimate)"], "40.00")
        self.assertEqual(by_name["Lower limit of the 95% sampling interval"], "80.00")
        self.assertEqual(by_name["Unknown outcomes least favourable"], "unbounded")
        self.assertEqual(by_name["Unknown outcomes most favourable"], "20.00")
