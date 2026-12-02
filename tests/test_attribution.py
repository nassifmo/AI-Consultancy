"""Component 4 acceptance: pair-scoped attribution, allocation reconciliation, intervals and safety."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from evaluator.analysis import DEFAULT_CONFIG, analyze_exports, validate_config
from evaluator.attribution import (
    allocation_test,
    build_comparison_record,
    get_comparison,
    lower_binomial_bound,
    upper_binomial_bound,
)
from evaluator.comparisons import batch_rows, cluster_weight_batches, cluster_weights, resample_totals
from evaluator.exports import ExportData

PROJECT = Path(__file__).resolve().parents[1]
DEMO = PROJECT / "datagen" / "datasets" / "release_1" / "demo" / "exports"
START = datetime(2026, 3, 1, tzinfo=timezone.utc)
WINDOW = ["2026-03-01T00:00:00+00:00", "2026-03-31T00:00:00+00:00"]


def iso(dt):
    return dt.isoformat()


def manifest(probabilities, *, blocks=None, extra=None, experiments=None):
    experiment = {
        "experiment_id": "EXP-1", "status": "active",
        "eligible_population": {"enquiry_types": ["status", "delay"], "description": "fixture population"},
        "enrolment_window": WINDOW, "follow_up_days": 7,
        "assignment": {"mechanism": "fixed_probability_randomization", "unit": "enquiry", "concurrent": True},
        "blocks": blocks or [{"block_id": "B1", "region": None, "probabilities": probabilities}],
        "policies": {arm: {"configuration_id": f"{arm}-cfg"} for arm in probabilities},
        **(extra or {}),
    }
    return {"schema_version": "experiment-1.0", "experiments": [experiment, *(experiments or [])]}


class Fixture:
    """Builds a minimal verifier, episodes and allocations for one experiment."""

    def __init__(self, probabilities):
        self.probabilities = probabilities
        self.enquiries, self.allocations, self.episodes, self.rollout = [], [], [], []
        self.runs = defaultdict(list)
        self.work, self.responses, self.cases = defaultdict(list), defaultdict(list), defaultdict(list)
        self.manifest = manifest(probabilities)
        self.count = 0

    def add(self, arm, *, outcome="resolved", correct=True, critical=False, customer=None, assigned_delay=0,
            run_delay=60, run_version=None, block="B1", allocate=True, duplicate=None, minutes=5.0):
        self.count += 1
        eid = f"E{self.count:04d}"
        # Spread arrivals over the whole 30-day enrolment window so the roster covers every period.
        received = START + timedelta(minutes=(self.count * 1297) % 43200)
        self.enquiries.append({"enquiry_id": eid, "customer_id": customer or f"C{self.count:04d}",
                               "received_at": iso(received), "enquiry_type": "status",
                               "contact_relation": "initial", "root_enquiry_id": eid})
        if allocate:
            row = {"allocation_id": f"A{self.count:04d}", "experiment_id": "EXP-1", "block_id": block,
                   "enquiry_id": eid, "assigned_policy": arm,
                   "assigned_at": iso(received + timedelta(seconds=assigned_delay)), "source_ref": f"log#{eid}"}
            self.allocations.append(row)
            if duplicate:
                self.allocations.append({**row, "allocation_id": f"A{self.count:04d}-dup",
                                         "assigned_policy": duplicate})
        version = run_version if run_version is not None else (None if arm == "human_baseline" else arm)
        if version:
            self.runs[eid].append({"run_id": f"R{eid}", "enquiry_id": eid, "agent_version": version,
                                   "started_at": iso(received + timedelta(seconds=run_delay)), "steps": []})
        self.episodes.append({
            "root_enquiry_id": eid, "customer_id": customer or f"C{self.count:04d}", "assigned_arm": arm,
            "eligible": True, "exclusion_reasons": [], "outcome": {"state": outcome},
            "first_answer_correct": correct, "initial_failure": critical,
            "active_seconds": minutes * 60 if minutes is not None else None, "total_cost": 1.0,
        })
        return eid

    def record(self, comparator, candidate, config=None):
        data = ExportData(
            tables={"enquiries": self.enquiries, "allocations": self.allocations, "rollout_log": self.rollout},
            available={"enquiries", "allocations"}, metadata={"dataset_origin": "synthetic", "study_period": WINDOW},
            conflicts={}, experiment_manifest=self.manifest)
        verifier = SimpleNamespace(data=data, runs=self.runs, work=self.work, responses=self.responses,
                                   cases=self.cases)
        cfg = validate_config({**(config or {})})
        return build_comparison_record(verifier, self.episodes, cfg, comparator, candidate)


def balanced(n=60, probabilities=None, **kwargs):
    fixture = Fixture(probabilities or {"human_baseline": "0.5", "agent_v1": "0.5"})
    for i in range(n):
        fixture.add("human_baseline", outcome="resolved" if i % 3 else "failed", **kwargs)
        fixture.add("agent_v1", outcome="resolved" if i % 4 else "failed", **kwargs)
    return fixture


def codes(record):
    return {reason["code"] for reason in record["validation"]["reasons"]}


# ---------------------------------------------------------------- statistics


def test_sample_ratio_diagnostics():
    test, p = allocation_test({"human_baseline": 950, "agent_v1": 50}, {"human_baseline": 0.5, "agent_v1": 0.5})
    assert test == "exact_binomial" and p < 1e-100
    assert allocation_test({"a": 500, "b": 500}, {"a": 0.5, "b": 0.5})[1] == pytest.approx(1.0)
    assert allocation_test({"a": 34, "b": 33, "c": 33}, {"a": 1 / 3, "b": 1 / 3, "c": 1 / 3})[0] == "pearson"
    assert allocation_test({"a": 3, "b": 2}, {"a": 0.5, "b": 0.5}) == ("insufficient", None)


def test_one_critical_in_72_cannot_clear_five_percent():
    bound = upper_binomial_bound(1, 72, 0.95)
    assert bound == pytest.approx(0.0642, abs=5e-4)
    assert bound > 0.05
    assert upper_binomial_bound(0, 0, 0.95) is None and upper_binomial_bound(5, 5, 0.95) == 1.0
    assert lower_binomial_bound(72, 72, 0.95) == pytest.approx(0.05 ** (1 / 72))


def test_batched_bootstrap_matches_the_single_matrix_and_is_reproducible():
    totals = np.random.default_rng(1).integers(0, 5, size=(37, 4)).astype(float)
    legacy = cluster_weights(37, 900, 11) @ totals
    assert np.array_equal(resample_totals(totals, 900, 11), legacy)
    assert np.array_equal(resample_totals(totals, 900, 11), resample_totals(totals, 900, 11))
    rows = batch_rows(200_000)
    assert rows * 200_000 * 8 <= 64 * 1024**2
    assert sum(len(batch) for batch in cluster_weight_batches(200_000, rows * 2 + 3, 5)) == rows * 2 + 3


# ---------------------------------------------------------------- allocation and design


def test_balanced_randomization_is_decision_grade_with_labelled_interval():
    record = balanced().record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "decision_grade", record["validation"]["reasons"]
    assert record["schema_version"] == "comparison-1.0" and record["experiment_id"] == "EXP-1"
    interval = record["metrics"]["verified_resolution_rate"]["difference"]["interval"]
    assert interval["method"] == "customer_cluster_bootstrap" and interval["valid_resamples"] > 0
    assert "verified rate over all eligible" in interval["statistic"]
    assert record["allocation"]["blocks"][0]["test"] == "exact_binomial"
    assert record["allocation"]["roster_complete"] is True


def test_950_versus_50_under_planned_50_50_is_blocked():
    fixture = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for i in range(1000):
        fixture.add("human_baseline" if i < 950 else "agent_v1")
    record = fixture.record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "blocked"
    assert "allocation_mismatch" in codes(record)
    block, = record["allocation"]["blocks"]
    assert block["flagged"] and block["observed"] == {"human_baseline": 950, "agent_v1": 50}
    assert block["expected"]["human_baseline"] == 500.0


def test_explained_mismatch_stays_descriptive_not_blocked():
    fixture = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for i in range(1000):
        fixture.add("human_baseline" if i < 950 else "agent_v1")
    fixture.manifest = manifest(fixture.probabilities, extra={"explained_discrepancies": [
        {"block_id": "B1", "reason": "allocator outage", "review_ref": "INC-7"}]})
    record = fixture.record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "descriptive"
    assert "allocation_mismatch_explained" in codes(record)


def test_regional_override_inside_window_is_never_ignored():
    fixture = balanced()
    fixture.rollout.append({"date": "2026-03-10", "agent_version": "agent_v1", "arm_assignment_rule": "by_region",
                            "region": "LB"})
    record = fixture.record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "descriptive"
    assert "regional_override" in codes(record)
    fixture = balanced()
    fixture.manifest = manifest(fixture.probabilities, blocks=[
        {"block_id": "B1", "region": "LB", "probabilities": fixture.probabilities}])
    assert "regional_override" in codes(fixture.record("human_baseline", "agent_v1"))


def test_superseded_old_rollout_leaves_the_current_pair_valid():
    fixture = balanced()
    fixture.rollout.append({"date": "2025-06-01", "agent_version": "agent_v1", "arm_assignment_rule": "by_region",
                            "region": "LB"})
    old = manifest(fixture.probabilities)["experiments"][0]
    fixture.manifest = manifest(fixture.probabilities, experiments=[{**old, "experiment_id": "EXP-0",
                                                                       "status": "superseded"}])
    record = fixture.record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "decision_grade", record["validation"]["reasons"]


def test_documented_third_arm_is_in_the_roster_but_not_the_pair():
    probabilities = {"human_baseline": "0.34", "agent_v1": "0.33", "agent_v2": "0.33"}
    fixture = Fixture(probabilities)
    for i in range(60):
        fixture.add("human_baseline")
        fixture.add("agent_v1")
        fixture.add("agent_v2")
    record = fixture.record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "decision_grade"
    block, = record["allocation"]["blocks"]
    assert block["test"] == "pearson" and set(block["observed"]) == set(probabilities)
    assert record["counts"]["eligible"] == {"human_baseline": 60, "agent_v1": 60}
    assert record["counts"]["assigned"]["agent_v2"] == 60
    # Probabilities that omit the third arm are incomplete.
    fixture.manifest = manifest({"human_baseline": "0.5", "agent_v1": "0.5"})
    assert fixture.record("human_baseline", "agent_v1")["validation"]["status"] != "decision_grade"


def test_legitimate_dispatch_delay_versus_assignment_after_handling():
    delayed = balanced(assigned_delay=30, run_delay=60)
    assert delayed.record("human_baseline", "agent_v1")["validation"]["status"] == "decision_grade"
    late = balanced()
    late.add("agent_v1", assigned_delay=120, run_delay=60)
    record = late.record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "descriptive"
    assert "post_handling" in codes(record)
    assert record["counts"]["excluded"]["post_handling"] == 1
    tie = balanced()
    tie.add("agent_v1", assigned_delay=60, run_delay=60)
    assert "unverified_chronology" in codes(tie.record("human_baseline", "agent_v1"))


def test_duplicate_and_conflicting_allocator_events():
    fixture = balanced()
    fixture.add("agent_v1", duplicate="agent_v1")
    record = fixture.record("human_baseline", "agent_v1")
    assert record["allocation"]["problems"]["duplicate_allocator_event"] == 1
    assert record["validation"]["status"] == "decision_grade"
    fixture = balanced()
    fixture.add("agent_v1", duplicate="human_baseline")
    record = fixture.record("human_baseline", "agent_v1")
    assert "conflicting_assignment" in codes(record)
    assert record["allocation"]["roster_complete"] is False
    assert record["validation"]["status"] == "descriptive"


def test_missing_allocation_keeps_the_roster_incomplete():
    fixture = balanced()
    fixture.add("agent_v1", allocate=False)
    record = fixture.record("human_baseline", "agent_v1")
    assert "missing_allocation" in codes(record)
    assert record["allocation"]["missing_allocation_ids"] == [f"E{fixture.count:04d}"]
    assert record["allocation"]["roster_complete"] is False
    assert record["validation"]["status"] == "blocked"
    fixture.manifest = manifest(fixture.probabilities, extra={"explained_discrepancies": [
        {"code": "missing_allocation", "review_ref": "REVIEW-ALLOC-9"}]})
    record = fixture.record("human_baseline", "agent_v1")
    assert "missing_allocation_explained" in codes(record)
    assert record["validation"]["status"] == "descriptive"
    assert record["allocation"]["roster_complete"] is False


def test_roster_missing_a_whole_period_is_not_decision_grade():
    """Removing a week of enquiries and allocations together leaves every allocation matched, but the roster
    no longer covers the declared enrolment window."""
    fixture = balanced(n=150)
    assert fixture.record("human_baseline", "agent_v1")["validation"]["status"] == "decision_grade"
    late = {row["enquiry_id"] for row in fixture.enquiries
            if row["received_at"] >= "2026-03-20T00:00:00+00:00"}
    assert late
    fixture.enquiries = [row for row in fixture.enquiries if row["enquiry_id"] not in late]
    fixture.allocations = [row for row in fixture.allocations if row["enquiry_id"] not in late]
    fixture.episodes = [row for row in fixture.episodes if row["root_enquiry_id"] not in late]
    record = fixture.record("human_baseline", "agent_v1")
    assert "roster_period_gap" in codes(record)
    assert record["allocation"]["period_gaps"][0]["first_day"] == "2026-03-20"
    assert record["allocation"]["roster_complete"] is False
    assert record["validation"]["status"] == "blocked"


def test_allocations_dated_outside_the_window_are_not_decision_grade():
    fixture = balanced()
    for row in fixture.allocations[:10]:
        row["assigned_at"] = "2026-02-15T00:00:00+00:00"
    record = fixture.record("human_baseline", "agent_v1")
    assert record["allocation"]["problems"]["allocation_outside_window"] == 10
    assert "allocation_outside_window" in codes(record)
    assert record["allocation"]["roster_complete"] is False
    assert record["validation"]["status"] == "blocked"


def test_crossovers_stay_in_their_assigned_group():
    fixture = balanced()
    rescued = fixture.add("human_baseline", run_version="agent_v1")
    fallback = fixture.add("agent_v1", run_version="")
    record = fixture.record("human_baseline", "agent_v1")
    assert rescued in record["population_ids"]["human_baseline"]
    assert fallback in record["population_ids"]["agent_v1"]
    assert record["counts"]["crossovers"] == 2
    assert record["handling_breakdown"]["agent_v1"]["actual_config"]["human_only"] == 1


def test_assessable_plus_10_versus_verified_minus_30():
    fixture = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for i in range(100):
        fixture.add("human_baseline", correct=i < 70)
    for i in range(100):
        fixture.add("agent_v1", correct=True if i < 40 else False if i < 50 else None)
    metric = fixture.record("human_baseline", "agent_v1")["metrics"]["first_answer_accuracy"]
    assert metric["assessable_difference"] == pytest.approx(0.10)
    assert metric["difference"]["point"] == pytest.approx(-0.30)
    assert metric["difference"]["unknown_range"] == pytest.approx([-0.30, 0.20])
    assert metric["verified_rate"]["agent_v1"] == pytest.approx(0.40)


def test_strata_too_small_for_the_diagnostic_stay_visible():
    fixture = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for _ in range(3):
        fixture.add("human_baseline")
        fixture.add("agent_v1")
    record = fixture.record("human_baseline", "agent_v1")
    assert record["allocation"]["blocks"][0]["test"] == "insufficient"
    assert "allocation_diagnostic_insufficient" in codes(record)
    assert "insufficient_independent_units" in codes(record)
    assert record["validation"]["status"] == "descriptive"
    difference = record["metrics"]["verified_resolution_rate"]["difference"]
    assert difference["point"] is not None and difference["interval"] is None


def test_repeated_customers_leave_a_safety_gap_but_keep_cluster_intervals():
    fixture = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for i in range(240):
        fixture.add("human_baseline" if i % 2 else "agent_v1", customer=f"C{i // 2 % 120:03d}",
                    outcome="resolved" if i % 3 else "failed")
    record = fixture.record("human_baseline", "agent_v1")
    assert record["safety"]["status"] == "gap"
    assert record["safety"]["arms"]["agent_v1"]["upper_bound"] is None
    assert record["counts"]["independent_customers"] == {"human_baseline": 120, "agent_v1": 120}


def test_exploratory_confidence_never_changes_the_safety_result():
    fixture = balanced(critical=False)
    fixture.add("agent_v1", critical=True)
    wide = fixture.record("human_baseline", "agent_v1", {"confidence_level": 0.8})
    narrow = fixture.record("human_baseline", "agent_v1", {"confidence_level": 0.99})
    assert wide["safety"] == narrow["safety"]
    assert wide["safety"]["confidence"] == DEFAULT_CONFIG["safety_confidence"] == 0.95
    assert "reviewer must confirm" in wide["safety"]["template_note"]
    assert (wide["metrics"]["verified_resolution_rate"]["difference"]["interval"]
            != narrow["metrics"]["verified_resolution_rate"]["difference"]["interval"])


def test_unknown_critical_status_counts_toward_risk():
    fixture = balanced()
    fixture.add("agent_v1", critical=None)
    arm = fixture.record("human_baseline", "agent_v1")["safety"]["arms"]["agent_v1"]
    assert arm["unknown"] == 1
    assert arm["upper_bound"] == pytest.approx(upper_binomial_bound(1, arm["n"], 0.95))


def test_no_manifest_keeps_a_descriptive_legacy_record():
    fixture = balanced()
    fixture.manifest = None
    record = fixture.record("human_baseline", "agent_v1")
    assert record["validation"]["status"] == "descriptive"
    assert codes(record) == {"no_experiment_manifest"}
    assert record["experiment_id"] is None


# ---------------------------------------------------------------- estimator validation


def _simulate(p_left, p_right, n, seed, *, missing=0.0, repeat=1):
    rng = np.random.default_rng(seed)
    fixture = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for i in range(n):
        for arm, p in (("human_baseline", p_left), ("agent_v1", p_right)):
            outcome = "unknown" if rng.random() < missing else ("resolved" if rng.random() < p else "failed")
            fixture.add(arm, outcome=outcome, customer=f"{arm}-{i // repeat}")
    return fixture.record("human_baseline", "agent_v1")["metrics"]["verified_resolution_rate"]["difference"]


def test_known_null_interval_covers_zero():
    difference = _simulate(0.6, 0.6, 300, seed=3)
    assert difference["interval"]["lower"] <= 0 <= difference["interval"]["upper"]


def test_known_positive_interval_excludes_zero():
    difference = _simulate(0.5, 0.8, 300, seed=4)
    assert difference["interval"]["lower"] > 0
    # Sampling noise: SE of the difference is about 0.037 at n=300 per arm.
    assert difference["point"] == pytest.approx(0.3, abs=0.12)


def test_missing_data_counts_as_unverified_and_widens_the_range():
    difference = _simulate(0.6, 0.6, 300, seed=5, missing=0.2)
    low, high = difference["unknown_range"]
    assert low < difference["point"] < high and high - low > 0.3


def test_repeated_customers_widen_the_cluster_interval():
    independent = _simulate(0.5, 0.7, 300, seed=6)["interval"]
    clustered = _simulate(0.5, 0.7, 300, seed=6, repeat=5)["interval"]
    assert clustered["upper"] - clustered["lower"] >= independent["upper"] - independent["lower"]


# ---------------------------------------------------------------- integration


def test_demo_records_are_decision_grade_and_serializable():
    policy = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
    analysis = analyze_exports(DEMO, policy)
    json.dumps(analysis["comparison_records"], allow_nan=False)
    record = get_comparison(analysis, "human_baseline", "agent_v2")
    assert record["validation"]["status"] == "decision_grade"
    assert record["legacy_comparison_status"] == analysis["data_readiness"]["comparison_status"]
    assert len({r["comparison_id"] for r in analysis["comparison_records"]}) == 3
    assert get_comparison(analysis, "human_baseline", "agent_v2", experiment_id="nope") is None
    assert record["allocation"]["blocks"][0]["test"] == "pearson"


def test_generator_emits_experiment_files_only_for_randomized_designs():
    from datagen.generate import experiment_files

    stub = SimpleNamespace(cfg=SimpleNamespace(design=SimpleNamespace(type="staged_rollout")))
    assert experiment_files(stub) is None
    allocations = (DEMO / "allocations.csv").read_text(encoding="utf-8").splitlines()
    assert allocations[0].startswith("allocation_id,experiment_id,block_id,enquiry_id")
    manifest_doc = json.loads((DEMO / "experiment_manifest.json").read_text(encoding="utf-8"))
    assert manifest_doc["schema_version"] == "experiment-1.0"


def test_legacy_comparisons_follow_the_validated_record(tmp_path):
    """The dataset-wide comparison may not read causally when the pair's validated record is not
    decision-grade, and the HTML summary and CSV carry the validated status."""
    import csv
    import shutil

    from evaluator.reporting import make_downloads
    from tests.reviewed_fixture import reviewed_fixture

    policy = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
    clean = analyze_exports(DEMO, policy)
    legacy = {(c["comparator"], c["treatment"]): c for c in clean["comparisons"]}
    for record in clean["comparison_records"]:
        pair = legacy[(record["comparator"], record["candidate"])]
        assert pair["validated_status"] == record["validation"]["status"]
        assert pair["comparison_id"] == record["comparison_id"]

    exports = tmp_path / "exports"
    shutil.copytree(DEMO, exports)
    with (exports / "allocations.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows[:40]:
        row["assigned_at"] = "2025-12-15T00:00:00+00:00"
    with (exports / "allocations.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    analysis = analyze_exports(reviewed_fixture(exports), policy)
    assert {r["validation"]["status"] for r in analysis["comparison_records"]} == {"blocked"}
    for comparison in analysis["comparisons"]:
        assert comparison["validated_status"] == "blocked"
        assert "allocation_outside_window" in {r["code"] for r in comparison["validated_reasons"]}
        assert not any(m["causal_interpretation"] for m in comparison["metrics"].values())
        assert comparison["capacity_status"] != "randomized_estimate"
        assert "status" in comparison and "metrics" in comparison  # legacy keys kept
    files = make_downloads(analysis)
    html = files["summary.html"].decode("utf-8")
    assert "Validated record" in html and "Randomized estimate" not in html and "Blocked" in html
    table = list(csv.DictReader(files["comparisons.csv"].decode("utf-8-sig").splitlines()))
    assert table and {row["validated_status"] for row in table} == {"blocked"}
    assert {row["causal_interpretation"] for row in table} == {"False"}
