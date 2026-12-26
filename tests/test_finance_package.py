"""Finance package acceptance examples (section 3, Component 5)."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from evaluator.finance_package import build_finance_package, main, money
from decimal import Decimal


COMPARATOR, CANDIDATE = "human_baseline", "agent_v2"
COMPARISON_ID = "cmp-0123456789abcdef01234567"


def comparison_record(status="decision_grade", interval=True):
    return {
        "schema_version": "comparison-1.0", "comparison_id": COMPARISON_ID, "experiment_id": "EXP-1",
        "comparator": COMPARATOR, "candidate": CANDIDATE,
        "validation": {"status": status, "design_valid": status == "decision_grade", "reasons": []},
        "counts": {"eligible": {COMPARATOR: 10, CANDIDATE: 10}},
        "population_ids": {arm: [f"{arm}-{index}" for index in range(10)] for arm in (COMPARATOR, CANDIDATE)},
        "metrics": {"verified_resolution": {
            "verified_rate": {COMPARATOR: 0.6, CANDIDATE: 0.7},
            "difference": {"point": 0.1, "unknown_range": [0.05, 0.15],
                           "interval": ({"statistic": "difference", "lower": 0.02, "upper": 0.18, "confidence": 0.95,
                                         "method": "customer_cluster_bootstrap", "seed": 1, "valid_resamples": 2000}
                                        if interval else None),
                           "precision_status": "estimated" if interval else "too_few_units"}}},
    }


def analysis(record=None):
    episodes, per_episode = [], {}
    for arm, cost, active in ((COMPARATOR, "3.20", 600), (CANDIDATE, "4.00", 420)):
        for index in range(10):
            root = f"{arm}-{index}"
            episodes.append({"root_enquiry_id": root, "assigned_arm": arm, "eligible": True, "active_seconds": active,
                             "received_at": f"2026-01-{index + 5:02d}T09:00:00+00:00"})
            per_episode[root] = {"total_cost_exact": cost, "estimated": False}
    return {
        "schema_version": "1.0",
        "run_provenance": {"run_id": "run123", "intake_approval": {"approval_id": "approved-abc"}},
        "data_readiness": {"dataset_origin": "synthetic"},
        "episodes": episodes,
        "cost_ledger": {"currency": "USD", "per_episode": per_episode, "scope": {"payer": "carrier"},
                        "reconciliation": [], "shared_costs": []},
        "comparison_records": [record or comparison_record()],
    }


def claim(item, root, amount, *, kind="charge", settlement="settled", posted="2026-01-20T00:00:00Z",
          incurred="2026-01-10T00:00:00Z", payer="carrier", line=None, **extra):
    return {"item_id": item, "bucket_id": "claims", "source_document": "claims-ledger-2026-01",
            "source_line": line or item, "kind": kind, "amount": amount, "currency": "USD", "payer": payer,
            "incurred_at": incurred, "posted_at": posted, "settlement": settlement, "root_enquiry_id": root, **extra}


def records():
    rows = [claim(f"c{index}", f"{COMPARATOR}-{index}", "2.00") for index in range(10)]
    rows += [claim(f"a{index}", f"{CANDIDATE}-{index}", "1.00") for index in range(7)]
    return rows


def inputs(rows=None, **changes):
    base = {
        "outcome": "verified_resolution", "payer": "carrier", "currency": "USD",
        "horizon": ["2026-01", "2026-01"], "ledger_freeze": "2026-02-15T00:00:00Z",
        "downstream": {"scope": "included", "buckets": [{"bucket_id": "claims", "linkage_ref": "claims-to-enquiry-v1"}],
                       "records": records() if rows is None else rows},
        "uncertainty": {"source": "comparison_record", "review_ref": "stats-review-2026-02-01"},
        "scenario": {"values_per_success": ["10", "40"]},
    }
    base.update(changes)
    return base


class Bundle:
    def __init__(self, payload):
        self.temporary = TemporaryDirectory()
        root = Path(self.temporary.name)
        self.path = root / "runs" / "run-test"
        self.path.mkdir(parents=True)
        content = json.dumps(payload).encode()
        (self.path / "analysis.json").write_bytes(content)
        manifest = {"artifacts": {"analysis.json": sha256(content).hexdigest()}}
        (self.path / "manifest.json").write_bytes(json.dumps(manifest).encode())
        self.store = root / "finance_packages"

    def build(self, values, **options):
        return build_finance_package(self.path, COMPARISON_ID, values, **options)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.temporary.cleanup()


class SyntheticExampleTests(TestCase):
    def test_handling_downstream_net_and_capacity(self):
        with Bundle(analysis()) as bundle:
            package = bundle.build(inputs())
        views = package["views"]
        self.assertEqual(views["handling"]["per_enquiry"], {COMPARATOR: "3.20", CANDIDATE: "4.00"})
        self.assertEqual(views["handling"]["delta_per_enquiry"], "0.80")
        self.assertEqual(views["handling"]["status"], "complete")
        self.assertEqual(views["downstream"]["net_per_enquiry"], {COMPARATOR: "2.00", CANDIDATE: "0.70"})
        self.assertEqual(views["downstream"]["delta_per_enquiry"], "-1.30")
        self.assertEqual(package["net"]["reduction_per_enquiry"], "0.50")
        self.assertEqual(package["capacity"]["active_hours_released_per_1000"], "50")
        self.assertNotIn("capacity", views)
        self.assertEqual(package["financial_effect"]["status"], "supported")
        self.assertEqual(package["financial_effect"]["uncertainty"]["interval"]["lower"], 0.02)
        self.assertEqual(package["evidence_status"], "illustrative")
        self.assertEqual(package["realized_savings"]["status"], "unknown")
        self.assertEqual(package["bindings"]["intake_approval_id"], "approved-abc")
        self.assertEqual(package["revision"], 1)
        self.assertEqual(views["scenario"]["threshold_status"], "no_positive_handling_premium")

    def test_denominators_are_explained(self):
        payload = analysis()
        for root, cost in payload["cost_ledger"]["per_episode"].items():
            cost["total_cost_exact"] = "4" if root.startswith(CANDIDATE) else "0"
        with Bundle(payload) as bundle:
            package = bundle.build(inputs(downstream={"scope": "out_of_scope"}))
        scenario = package["views"]["scenario"]
        # $4,000 over 1,000 enquiries is $4 per enquiry; 100 extra successes per 1,000 → $40 per success.
        self.assertEqual(package["views"]["handling"]["delta_per_enquiry"], "4.00")
        self.assertEqual(scenario["break_even_per_extra_success"], "40.00")
        self.assertIn("4.00 / 0.1 = 40.00 per extra success.", scenario["explanation"])
        self.assertEqual(scenario["worst_case"], "80.00")
        self.assertEqual(scenario["sensitivity"][1]["net_value_per_enquiry"], "0.00")

    def test_unbounded_worst_case(self):
        record = comparison_record()
        record["metrics"]["verified_resolution"]["difference"]["unknown_range"] = [-0.05, 0.15]
        payload = analysis(record)
        for root, cost in payload["cost_ledger"]["per_episode"].items():
            cost["total_cost_exact"] = "4" if root.startswith(CANDIDATE) else "0"
        with Bundle(payload) as bundle:
            scenario = bundle.build(inputs(downstream={"scope": "out_of_scope"}))["views"]["scenario"]
        self.assertEqual((scenario["break_even_per_extra_success"], scenario["worst_case"]), ("40.00", "unbounded"))


class DownstreamEligibilityTests(TestCase):
    def downstream(self, rows, **changes):
        with Bundle(analysis()) as bundle:
            return bundle.build(inputs(rows, **changes))

    def test_late_but_eligible_posting_counts_and_later_posting_waits(self):
        rows = records()
        rows[-1]["posted_at"] = "2026-02-10T00:00:00Z"  # after the horizon, before the freeze
        rows.append(claim("a-late", f"{CANDIDATE}-8", "1.00", posted="2026-03-01T00:00:00Z"))
        package = self.downstream(rows)
        view = package["views"]["downstream"]
        self.assertEqual(view["net_per_enquiry"][CANDIDATE], "0.70")
        self.assertEqual([(row["item_id"], row["reason"]) for row in view["excluded_items"]],
                         [("a-late", "posted_after_ledger_freeze")])

    def test_credit_and_new_revision(self):
        with Bundle(analysis()) as bundle:
            first = bundle.build(inputs())
            rows = records() + [claim("a0-credit", f"{CANDIDATE}-0", "-1.00", kind="credit",
                                      posted="2026-03-02T00:00:00Z", reverses="a0")]
            second = bundle.build(inputs(rows, ledger_freeze="2026-03-15T00:00:00Z"))
            again = bundle.build(inputs(rows, ledger_freeze="2026-03-15T00:00:00Z"))
            stored = sorted(path.name for path in bundle.store.glob("*/*"))
        self.assertEqual(second["views"]["downstream"]["net_per_enquiry"][CANDIDATE], "0.60")
        self.assertEqual((second["revision"], second["supersedes"]), (2, first["package_id"]))
        self.assertEqual(again["package_id"], second["package_id"])
        self.assertEqual(len(stored), 2)
        self.assertEqual(first["views"]["downstream"]["net_per_enquiry"][CANDIDATE], "0.70")

    def test_duplicate_source_charge_counts_once(self):
        rows = records()
        rows.append({**rows[0], "item_id": "c0-copy"})
        view = self.downstream(rows)["views"]["downstream"]
        self.assertEqual(view["net_per_enquiry"][COMPARATOR], "2.00")
        self.assertEqual(view["excluded_items"][0]["reason"], "duplicate_source_line")

    def test_conflicting_source_line_blocks(self):
        rows = records()
        rows.append({**rows[0], "item_id": "c0-copy", "amount": "9.00"})
        view = self.downstream(rows)["views"]["downstream"]
        self.assertNotEqual(view["status"], "reconciled")
        self.assertIsNone(view["delta_per_enquiry"])

    def test_unsettled_incident_is_unknown(self):
        rows = records()
        rows[-1]["settlement"] = "pending"
        package = self.downstream(rows)
        view = package["views"]["downstream"]
        self.assertEqual(view["status"], "partial")
        self.assertIsNone(view["net_per_enquiry"][CANDIDATE])
        self.assertEqual(view["net_per_enquiry"][COMPARATOR], "2.00")
        self.assertIsNone(package["net"]["reduction_per_enquiry"])
        self.assertEqual(package["financial_effect"]["status"], "unsupported")

    def test_wrong_payer_is_excluded_and_package_payer_must_match_ledger(self):
        rows = records() + [claim("other", f"{CANDIDATE}-9", "5.00", payer="shipper")]
        view = self.downstream(rows)["views"]["downstream"]
        self.assertEqual(view["net_per_enquiry"][CANDIDATE], "0.70")
        self.assertEqual(view["excluded_items"][0]["reason"], "other_payer")
        with self.assertRaisesRegex(ValueError, "one payer"):
            self.downstream(records(), payer="shipper")
        with self.assertRaisesRegex(ValueError, "one currency"):
            self.downstream([], currency="EUR")

    def test_verified_empty_bucket_is_zero_but_missing_bucket_is_not(self):
        empty = {"scope": "included", "buckets": [{"bucket_id": "refunds", "linkage_ref": "link",
                                                    "verified_empty_ref": "finance-check-7"}], "records": []}
        view = self.downstream(None, downstream=empty)["views"]["downstream"]
        self.assertEqual((view["status"], view["delta_per_enquiry"]), ("reconciled", "0.00"))
        missing = {**empty, "buckets": [{"bucket_id": "refunds", "linkage_ref": "link"}]}
        view = self.downstream(None, downstream=missing)["views"]["downstream"]
        self.assertEqual(view["status"], "unknown")
        required = {**empty, "required_buckets": ["claims"]}
        view = self.downstream(None, downstream=required)["views"]["downstream"]
        self.assertIn("missing_bucket", {reason["code"] for reason in view["reasons"]})

    def test_explicit_allocations_must_sum(self):
        shared = claim("shared", None, "2.00")
        del shared["root_enquiry_id"]
        shared["allocations"] = [{"root_enquiry_id": f"{CANDIDATE}-7", "amount": "1.00"},
                                 {"root_enquiry_id": f"{CANDIDATE}-8", "amount": "1.00"}]
        view = self.downstream(records() + [shared])["views"]["downstream"]
        self.assertEqual(view["net_per_enquiry"][CANDIDATE], "0.90")
        shared["allocations"][1]["amount"] = "0.50"
        with self.assertRaisesRegex(ValueError, "sum exactly"):
            self.downstream(records() + [shared])


class FinancialEffectGateTests(TestCase):
    def test_requires_decision_grade_and_record_interval(self):
        for record in (comparison_record(status="descriptive"), comparison_record(interval=False)):
            with Bundle(analysis(record)) as bundle:
                effect = bundle.build(inputs())["financial_effect"]
            self.assertEqual(effect["status"], "unsupported")
        with Bundle(analysis()) as bundle:
            self.assertEqual(bundle.build(inputs(uncertainty=None))["financial_effect"]["status"], "unsupported")

    def test_pasted_intervals_and_placeholders_are_rejected(self):
        with Bundle(analysis()) as bundle:
            with self.assertRaisesRegex(ValueError, "pasted intervals"):
                bundle.build(inputs(uncertainty={"lower": "0.1", "upper": "0.3"}))
            with self.assertRaisesRegex(ValueError, "placeholder"):
                bundle.build(inputs(uncertainty={"source": "comparison_record", "review_ref": "TBD"}))
            with self.assertRaisesRegex(ValueError, "floats are not exact"):
                bundle.build(inputs([claim("z1", f"{CANDIDATE}-1", 1.5)]))

    def test_bundle_tampering_is_detected_and_analysis_untouched(self):
        with Bundle(analysis()) as bundle:
            before = (bundle.path / "analysis.json").read_bytes()
            bundle.build(inputs())
            self.assertEqual((bundle.path / "analysis.json").read_bytes(), before)
            (bundle.path / "analysis.json").write_bytes(before + b" ")
            with self.assertRaisesRegex(ValueError, "manifest hash"):
                bundle.build(inputs())

    def test_cli_dry_run(self):
        with Bundle(analysis()) as bundle:
            path = Path(bundle.temporary.name) / "inputs.json"
            path.write_text(json.dumps(inputs()))
            from contextlib import redirect_stdout
            from io import StringIO
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main([str(bundle.path), "--comparison-id", COMPARISON_ID,
                                       "--inputs", str(path), "--dry-run"]), 0)
            self.assertEqual(json.loads(out.getvalue())["net"]["reduction_per_enquiry"], "0.50")
            self.assertFalse(bundle.store.exists())

    def test_money_formatting(self):
        self.assertEqual([money(Decimal(v)) for v in ("0.4", "-1.3", "0", "1.508333")],
                         ["0.40", "-1.30", "0.00", "1.508333"])


class SamePopulationTests(TestCase):
    """Bahaa review F1-F4: named differences, the record's own enquiries, the horizon and reversals."""

    def test_signed_difference_by_name_survives_sorted_json_round_trip(self):
        with Bundle(analysis()) as bundle:
            package = bundle.build(inputs())
        reopened = json.loads(json.dumps(package, sort_keys=True))
        # Sorted keys put agent_v2 before human_baseline: a positional read would flip the sign.
        self.assertEqual(list(reopened["views"]["downstream"]["net_per_enquiry"]), sorted((COMPARATOR, CANDIDATE)))
        for view in ("handling", "downstream"):
            before, after = package["views"][view], reopened["views"][view]
            values = after["per_enquiry" if view == "handling" else "net_per_enquiry"]
            difference = after["difference"]
            recomputed = Decimal(values[difference["candidate"]]) - Decimal(values[difference["comparator"]])
            self.assertEqual(money(recomputed), before["delta_per_enquiry"])
            self.assertEqual(difference["candidate_minus_comparator"], before["delta_per_enquiry"])
            self.assertEqual((difference["comparator"], difference["candidate"]), (COMPARATOR, CANDIDATE))
        self.assertEqual(reopened["views"]["handling"]["difference"]["candidate_minus_comparator"], "0.80")
        self.assertEqual(reopened["views"]["downstream"]["difference"]["candidate_minus_comparator"], "-1.30")
        self.assertEqual((reopened["net"]["comparator"], reopened["net"]["candidate"]), (COMPARATOR, CANDIDATE))

    def test_finance_uses_only_the_comparison_records_enquiries(self):
        payload = analysis()
        # 600 clean, cheap enquiries in the candidate arm that the comparison record does not include.
        for index in range(600):
            root = f"outside-{index}"
            payload["episodes"].append({"root_enquiry_id": root, "assigned_arm": CANDIDATE, "eligible": True,
                                        "active_seconds": 1, "received_at": "2026-01-05T09:00:00+00:00"})
            payload["cost_ledger"]["per_episode"][root] = {"total_cost_exact": "0.10", "estimated": False}
        rows = records() + [claim("outside", "outside-1", "50.00")]
        with Bundle(payload) as bundle:
            package = bundle.build(inputs(rows))
        views = package["views"]
        self.assertEqual(views["handling"]["per_enquiry"], {COMPARATOR: "3.20", CANDIDATE: "4.00"})
        self.assertEqual(views["handling"]["eligible_enquiries"], {COMPARATOR: 10, CANDIDATE: 10})
        self.assertEqual(views["downstream"]["net_per_enquiry"], {COMPARATOR: "2.00", CANDIDATE: "0.70"})
        self.assertIn(("outside", "root_not_in_comparison_population"),
                      [(row["item_id"], row["reason"]) for row in views["downstream"]["excluded_items"]])
        self.assertEqual(package["capacity"]["active_hours_released_per_1000"], "50")
        self.assertEqual(package["comparison"]["population_size"], {COMPARATOR: 10, CANDIDATE: 10})

    def test_record_without_population_ids_is_not_supported(self):
        record = comparison_record()
        del record["population_ids"]
        with Bundle(analysis(record)) as bundle:
            package = bundle.build(inputs())
        self.assertEqual(package["views"]["handling"]["status"], "partial")
        self.assertIn("comparison_population_unavailable",
                      {reason["code"] for reason in package["views"]["handling"]["reasons"]})
        self.assertNotEqual(package["views"]["downstream"]["status"], "reconciled")
        self.assertEqual(package["financial_effect"]["status"], "unsupported")

    def test_handling_entries_outside_the_horizon_are_excluded_like_downstream(self):
        payload = analysis()
        ledger = payload["cost_ledger"]
        ledger["per_episode"][f"{CANDIDATE}-0"]["total_cost_exact"] = "14.00"  # 4.00 in January + 10.00 in March
        ledger["entries"] = [
            {"category": "platform_fee", "period": "2026-01", "amount_exact": "4.00", "currency": "USD",
             "root_enquiry_id": f"{CANDIDATE}-0", "refs": ["invoice#jan"]},
            {"category": "platform_fee", "period": "2026-03", "amount_exact": "10.00", "currency": "USD",
             "root_enquiry_id": f"{CANDIDATE}-0", "refs": ["invoice#mar"]},
        ]
        rows = records() + [claim("late", f"{CANDIDATE}-0", "3.00", incurred="2026-03-02T00:00:00Z")]
        with Bundle(payload) as bundle:
            package = bundle.build(inputs(rows))
        handling, downstream = package["views"]["handling"], package["views"]["downstream"]
        self.assertEqual(handling["per_enquiry"][CANDIDATE], "4.00")
        self.assertEqual([(e["root_enquiry_id"], e["period"], e["reason"]) for e in handling["excluded_entries"]],
                         [(f"{CANDIDATE}-0", "2026-03", "incurred_outside_horizon")])
        self.assertIn(("late", "incurred_outside_horizon"),
                      [(row["item_id"], row["reason"]) for row in downstream["excluded_items"]])
        self.assertEqual(handling["population_ids"][CANDIDATE][0], f"{CANDIDATE}-0")
        # An enquiry received outside the horizon cannot be costed within it.
        payload["episodes"][0]["received_at"] = "2025-12-30T09:00:00+00:00"
        with Bundle(payload) as bundle:
            handling = bundle.build(inputs(rows))["views"]["handling"]
        self.assertEqual(handling["status"], "partial")
        self.assertIn("compared_enquiries_received_outside_horizon", {r["code"] for r in handling["reasons"]})

    def _reversal(self, **changes):
        base = dict(kind="reversal", reverses="a0", posted="2026-01-25T00:00:00Z")
        base.update(changes)
        amount = base.pop("amount", "-1.00")
        root = base.pop("root", f"{CANDIDATE}-0")
        with Bundle(analysis()) as bundle:
            return bundle.build(inputs(records() + [claim("a0-rev", root, amount, **base)]))["views"]["downstream"]

    def test_valid_reversal_is_applied(self):
        view = self._reversal()
        self.assertEqual(view["status"], "reconciled")
        self.assertEqual(view["net_per_enquiry"][CANDIDATE], "0.60")

    def test_reversal_larger_than_original_is_excluded_and_unreconciled(self):
        view = self._reversal(amount="-1.50")
        self.assertIn(("a0-rev", "reversal_exceeds_original"),
                      [(row["item_id"], row["reason"]) for row in view["excluded_items"]])
        self.assertIn("reversal_exceeds_original", {reason["code"] for reason in view["reasons"]})
        self.assertNotEqual(view["status"], "reconciled")
        self.assertIsNone(view["delta_per_enquiry"])
        # Two partial reversals may not together exceed the original.
        with Bundle(analysis()) as bundle:
            rows = records() + [claim("r1", f"{CANDIDATE}-0", "-0.60", kind="reversal", reverses="a0"),
                                claim("r2", f"{CANDIDATE}-0", "-0.60", kind="reversal", reverses="a0",
                                      posted="2026-01-21T00:00:00Z")]
            view = bundle.build(inputs(rows))["views"]["downstream"]
        self.assertEqual([(row["item_id"], row["reason"]) for row in view["excluded_items"]],
                         [("r2", "reversal_exceeds_original")])
        self.assertNotEqual(view["status"], "reconciled")

    def test_reversal_against_a_different_payer_is_excluded_and_unreconciled(self):
        view = self._reversal(payer="shipper")
        self.assertIn(("a0-rev", "reversal_payer_differs"),
                      [(row["item_id"], row["reason"]) for row in view["excluded_items"]])
        self.assertNotEqual(view["status"], "reconciled")
        self.assertIsNone(view["delta_per_enquiry"])

    def test_reversal_against_other_currency_or_enquiry_is_excluded(self):
        self.assertIn("reversal_currency_differs", {r["code"] for r in self._reversal(currency="EUR")["reasons"]})
        view = self._reversal(root=f"{CANDIDATE}-1")
        self.assertIn("reversal_allocation_differs", {r["code"] for r in view["reasons"]})
        self.assertNotEqual(view["status"], "reconciled")
        self.assertIn("reversal_without_original", {r["code"] for r in self._reversal(reverses="nope")["reasons"]})


class DemoIntegrationTests(TestCase):
    def test_real_analysis_bundle_from_scenario(self):
        from evaluator.analysis import analyze_exports
        from evaluator.reporting import write_run_bundle
        from tests.reviewed_fixture import reviewed_fixture
        from tests.test_analysis import POLICY, install_assignment

        with TemporaryDirectory() as directory:
            exports, _ = install_assignment(directory, "S24")
            result = analyze_exports(reviewed_fixture(exports), POLICY)
            arms = sorted({row["assigned_arm"] for row in result["episodes"] if row.get("eligible")})
            record = comparison_record()
            record.update(comparator=arms[0], candidate=arms[-1] if len(arms) > 1 else CANDIDATE)
            record["counts"] = {}
            result["comparison_records"] = [record]
            bundle = write_run_bundle(Path(directory) / "runs", result, POLICY)
            payer = (result["cost_ledger"].get("scope") or {}).get("payer") or "carrier"
            values = inputs([], payer=payer, currency=result["cost_ledger"].get("currency") or "USD",
                            downstream={"scope": "not_assessed"})
            package = build_finance_package(bundle, COMPARISON_ID, values)
            self.assertTrue((Path(directory) / "finance_packages").is_dir())
            self.assertEqual(package["bindings"]["run_id"], result["run_provenance"]["run_id"])
            self.assertIn(package["views"]["handling"]["status"], {"complete", "partial", "modeled"})
            self.assertEqual(package["financial_effect"]["status"], "unsupported")
            json.dumps(package, allow_nan=False)
