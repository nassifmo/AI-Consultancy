"""Component 4: warnings when a difference may come from missing records instead of better work."""

import csv
import json
from pathlib import Path

import pytest

from evaluator.analysis import analyze_exports, validate_config
from evaluator.attribution import get_comparison
from evaluator.coverage import CONCLUSIONS, conclusion, gap, tipping_point, tipping_text, unknown_outcomes, warnings
from evaluator.decisions import assess_decision
from evaluator.reporting import _summary_html, make_downloads
from evaluator.review_exports import metric_rows, summary
from tests.test_attribution import DEMO, PROJECT, Fixture

ARMS = ("human_baseline", "agent_v1")
FAST = {"bootstrap_resamples": 200}


def group(n, true, unknown):
    return {"n": n, "true": true, "unknown": unknown, "assessable_rate": true / (n - unknown) if n > unknown else None}


def fixture(*groups):
    """One comparison from (resolved, failed, unknown) counts per group."""
    built = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for index in range(max(sum(counts) for counts in groups)):
        for arm, (resolved, failed, unknown) in zip(ARMS, groups):
            if index < resolved + failed + unknown:
                built.add(arm, outcome="resolved" if index < resolved else "failed" if index < resolved + failed else "unknown")
    return built


def resolution(record):
    return record["metrics"]["verified_resolution_rate"]


# ---------------------------------------------------------------- the numbers of the Fall report


def test_the_fall_demonstration_is_reproduced():
    """Report Section 5.4.4: 280 of 385 and 286 of 348 known, +0.6 points among them, tipping point 85.9%."""
    record = fixture((248, 32, 105), (255, 31, 62)).record(*ARMS)
    metric = resolution(record)
    assert metric["difference"]["point"] == pytest.approx(0.0886, abs=5e-4)
    assert metric["difference"]["unknown_range"] == pytest.approx([-0.184, 0.267], abs=1e-3)
    assert metric["coverage_gap"]["difference"] == pytest.approx(0.0946, abs=5e-4) and metric["coverage_gap"]["flagged"]
    known = metric["known_difference"]
    assert known["point"] == pytest.approx(0.006, abs=5e-4) == metric["assessable_difference"]
    assert known["interval"]["lower"] < 0 < known["interval"]["upper"]
    assert known["tipping_point"] == {"arm": "agent_v1", "known_rate": pytest.approx(0.8916, abs=1e-4), "unknown": 62,
                                      "status": "can_disappear", "rate_needed": pytest.approx(0.859, abs=5e-4)}
    # The interval of the verified difference excludes zero, and still nothing may be concluded.
    assert metric["difference"]["interval"]["lower"] > 0 and metric["conclusion"] == "not_settled"
    assert [warning["code"] for warning in record["coverage_warnings"]] == [
        "unknown_outcomes_above_limit", "unknown_outcomes_above_limit", "coverage_gap"]
    assert "72.7% of human_baseline and 82.2% of agent_v1, 9.5 points apart (limit 5)" in record["coverage_warnings"][2]["detail"]


# ---------------------------------------------------------------- the limits


@pytest.mark.parametrize(("first", "second", "flagged"), [
    (0.90, 0.95, False), (0.95, 0.90, False), (0.90, 0.9501, True), (0.9501, 0.90, True), (1, 1, False)])
def test_a_gap_above_five_points_is_flagged(first, second, flagged):
    found = gap(first, second, 0.05)
    assert found["flagged"] is flagged and found["difference"] == pytest.approx(second - first)


def test_a_group_without_enquiries_has_no_gap():
    assert gap(None, 0.9, 0.05) == {"difference": None, "limit": 0.05, "flagged": False}


@pytest.mark.parametrize(("unknown", "warned"), [(10, False), (11, True), (0, False)])
def test_more_than_ten_percent_unknown_outcomes_are_flagged(unknown, warned):
    found = unknown_outcomes("agent_v1", unknown, 100, 0.10)
    assert (found is not None) is warned
    if warned:
        assert found["unknown"] == 11 and "11 of 100 enquiries of agent_v1 is unknown (11.0%, limit 10%)" in found["detail"]
    assert unknown_outcomes("agent_v1", 0, 0, 0.10) is None


def test_the_limits_are_settings_that_a_company_can_change():
    built = fixture((80, 14, 6), (80, 20, 0))
    assert [w["code"] for w in built.record(*ARMS, FAST)["coverage_warnings"]] == ["coverage_gap"]
    assert not built.record(*ARMS, {**FAST, "coverage_gap_limit": 0.06})["coverage_warnings"]
    strict = built.record(*ARMS, {**FAST, "coverage_gap_limit": 0.06, "unknown_outcome_limit": 0.05})
    assert [(w["code"], w["arm"]) for w in strict["coverage_warnings"]] == [("unknown_outcomes_above_limit", "human_baseline")]
    for key in ("coverage_gap_limit", "unknown_outcome_limit"):
        for bad in (-0.1, 1.1, "0.1", True, float("nan"), None):
            with pytest.raises(ValueError, match=key):
                validate_config({key: bad})


# ---------------------------------------------------------------- the tipping point


def test_at_the_tipping_point_the_difference_is_gone():
    groups = group(385, 248, 105), group(348, 255, 62)
    tip = tipping_point("verified_resolution_rate", ARMS, groups)
    better = (groups[1]["true"] + tip["rate_needed"] * groups[1]["unknown"]) / groups[1]["n"]
    assert better == pytest.approx(groups[0]["assessable_rate"])
    assert "62 unknown enquiries of agent_v1 have a rate of 85.9% instead of 89.2%" in tipping_text(tip)


def test_the_better_group_can_be_today_s():
    tip = tipping_point("verified_resolution_rate", ARMS, (group(100, 70, 20), group(100, 70, 10)))
    assert tip["arm"] == "human_baseline" and tip["rate_needed"] < tip["known_rate"]


def test_for_failures_the_lower_rate_is_better():
    tip = tipping_point("critical_initial_failure_rate", ARMS, (group(100, 10, 0), group(100, 4, 10)))
    assert tip["arm"] == "agent_v1" and tip["rate_needed"] == pytest.approx(0.6)


@pytest.mark.parametrize(("first", "second", "status", "text"), [
    (group(100, 50, 10), group(100, 95, 2), "cannot_disappear", "alone cannot remove the difference"),
    (group(100, 50, 10), group(100, 90, 0), "nothing_unknown", "Every enquiry of agent_v1 has a known result"),
    (group(100, 90, 0), group(100, 90, 0), "no_difference", None),
])
def test_cases_without_a_tipping_rate(first, second, status, text):
    tip = tipping_point("verified_resolution_rate", ARMS, (first, second))
    assert tip["status"] == status and "rate_needed" not in tip
    assert (tipping_text(tip) is None) if text is None else (text in tipping_text(tip))


def test_a_group_without_known_results_has_no_tipping_point():
    assert tipping_point("verified_resolution_rate", ARMS, (group(10, 0, 10), group(10, 5, 0))) is None
    assert tipping_text(None) is None


def test_one_unknown_enquiry_reads_well():
    tip = tipping_point("verified_resolution_rate", ARMS, (group(100, 89, 0), group(100, 89, 1)))
    assert "the 1 unknown enquiry of agent_v1" in tipping_text(tip)


# ---------------------------------------------------------------- what a difference supports


def test_a_difference_that_survives_every_unknown_holds():
    metric = resolution(fixture((50, 50, 0), (90, 2, 8)).record(*ARMS, FAST))
    assert metric["coverage_gap"]["flagged"] and metric["conclusion"] == "holds_in_every_case"


def test_a_clear_difference_with_similar_coverage_is_estimated():
    metric = resolution(fixture((60, 34, 6), (80, 14, 6)).record(*ARMS, FAST))
    assert not metric["coverage_gap"]["flagged"] and metric["conclusion"] in {"estimated", "holds_in_every_case"}


def test_a_flagged_difference_needs_a_person_even_when_known_results_agree():
    metric = resolution(fixture((210, 150, 100), (260, 120, 20)).record(*ARMS, FAST))
    assert metric["coverage_gap"]["flagged"] and metric["difference"]["unknown_range"][0] < 0
    assert metric["conclusion"] == "needs_judgement"


def test_a_difference_that_only_the_known_results_show_goes_to_a_person():
    difference = {"precision_status": "estimated", "interval": {"lower": -0.05, "upper": 0.04}, "unknown_range": [-0.07, 0.03]}
    known = {"point": -0.036, "interval": {"lower": -0.07, "upper": -0.001}}
    assert conclusion(difference, known, flagged=False) == "needs_judgement"


def test_opposite_signs_are_never_an_estimate():
    difference = {"precision_status": "estimated", "interval": {"lower": 0.01, "upper": 0.08}, "unknown_range": [-0.05, 0.1]}
    known = {"point": -0.01, "interval": {"lower": -0.04, "upper": 0.02}}
    assert conclusion(difference, known, flagged=False) == "not_settled"


@pytest.mark.parametrize(("interval", "flagged", "expected"), [
    ((1, 2), False, "estimated"), ((-2, -1), False, "estimated"), ((1, 2), True, "needs_judgement"), ((-1, 1), True, "not_settled")])
def test_averages_such_as_cost(interval, flagged, expected):
    difference = {"precision_status": "estimated", "interval": dict(zip(("lower", "upper"), interval)), "unknown_range": None}
    assert conclusion(difference, None, flagged) == expected


def test_without_an_interval_nothing_is_concluded():
    record = fixture((8, 2, 0), (5, 1, 4)).record(*ARMS)
    assert resolution(record)["conclusion"] is None
    assert {w["code"] for w in record["coverage_warnings"]} == {"unknown_outcomes_above_limit", "coverage_gap"}
    assert set(CONCLUSIONS) == {"holds_in_every_case", "estimated", "needs_judgement", "not_settled"}


def test_missing_staff_times_are_flagged_too():
    built = Fixture({"human_baseline": "0.5", "agent_v1": "0.5"})
    for index in range(100):
        built.add("human_baseline", minutes=5.0 + index % 3 if index < 80 else None)
        built.add("agent_v1", minutes=1.0 + index % 3)
    record = built.record(*ARMS, FAST)
    metric = record["metrics"]["human_minutes_per_request"]
    assert metric["coverage_gap"]["flagged"] and "known_difference" not in metric and metric["conclusion"] == "needs_judgement"
    assert [(w["code"], w["metric"]) for w in record["coverage_warnings"]] == [("coverage_gap", "human_minutes_per_request")]


def test_two_warnings_never_share_a_line():
    metric = {"coverage": {"a": 0.8, "b": 0.9}, "coverage_gap": gap(0.8, 0.9, 0.05)}
    found = warnings({"cost_per_request": metric, "first_answer_accuracy": metric}, ("a", "b"), 0.1)
    assert [w["metric"] for w in found] == ["cost_per_request", "first_answer_accuracy"]


# ---------------------------------------------------------------- where a person sees it


UNKNOWN = {"human_baseline": 51, "agent_v1": 37, "agent_v2": 43}  # enquiries of the demo whose result nobody can prove


@pytest.fixture(scope="module")
def demo():
    policy = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
    # One analysis with limits that the demo stays below, and one with limits that make its warnings visible.
    return analyze_exports(DEMO, policy, {**FAST, "unknown_outcome_limit": 0.15}), analyze_exports(
        DEMO, policy, {**FAST, "coverage_gap_limit": 0.02, "unknown_outcome_limit": 0.09})


def test_below_the_limits_the_demo_has_no_warning_and_settles_nothing(demo):
    """The true difference is +0.7 points. Among the known results we see +1.0, among all enquiries +3.3."""
    wide, _ = demo
    assert not any(record["coverage_warnings"] for record in wide["comparison_records"])
    metric = resolution(get_comparison(wide, *ARMS))
    assert metric["difference"]["point"] == pytest.approx(0.0335, abs=1e-4) and metric["known_difference"]["point"] == pytest.approx(0.0095, abs=1e-4)
    assert metric["conclusion"] == "not_settled"


def test_with_our_usual_limits_the_demo_lacks_records():
    """The first messages of the demo have no text, so nobody can tell whether a later contact asks for the same thing."""
    policy = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
    usual = analyze_exports(DEMO, policy, FAST)
    found = {(w["code"], w["arm"], w["unknown"]) for record in usual["comparison_records"] for w in record["coverage_warnings"]}
    assert found == {("unknown_outcomes_above_limit", arm, count) for arm, count in UNKNOWN.items()}


def test_stricter_limits_change_no_estimate(demo):
    for usual, strict in zip(*(analysis["comparison_records"] for analysis in demo)):
        for name, metric in usual["metrics"].items():
            assert metric["difference"] == strict["metrics"][name]["difference"]
            assert metric.get("known_difference") == strict["metrics"][name].get("known_difference")


def test_the_readiness_check_asks_for_the_missing_records(demo):
    wide, strict = demo
    assert not [i for i in wide["readiness_assessment"]["issues"] if i["code"] == "unknown_outcomes_above_limit"]
    issues = [i for i in strict["readiness_assessment"]["issues"] if i["code"] == "unknown_outcomes_above_limit"]
    assert {i["source"]: i["count"] for i in issues} == UNKNOWN and len(issues) == 3
    assert all("delivery confirmations" in i["action"] for i in issues)


def test_the_downloads_show_coverage_beside_every_estimate(demo):
    wide, strict = demo
    rows = list(csv.DictReader(make_downloads(strict)["comparisons.csv"].decode("utf-8-sig").splitlines()))
    assert all(row["coverage_comparator"] and row["coverage_treatment"] and row["coverage_gap_flagged"] for row in rows)
    row, = [r for r in rows if (r["comparator"], r["treatment"], r["metric"]) == (*ARMS, "verified_resolution_rate")]
    assert row["coverage_gap_flagged"] == "True" and float(row["known_results_difference"]) == pytest.approx(0.0095, abs=1e-4)
    html = _summary_html(strict)
    assert "The difference can come from this gap alone." in html and "89.4% vs 86.8%" in html
    assert "37 unknown enquiries of Agent v1" in html
    assert "The difference can come from this gap alone." not in _summary_html(wide)


def test_the_order_of_names_in_a_saved_file_does_not_swap_the_groups(demo):
    again = json.loads(json.dumps(demo[1], sort_keys=True))
    assert "89.4% vs 86.8%" in _summary_html(again)


def test_the_review_page_shows_the_tipping_point(demo):
    record = get_comparison(demo[1], *ARMS)
    row = next(r for r in metric_rows(record) if r["metric"] == "verified_resolution_rate" and r["arm"] == "agent_v1")
    assert row["could_be_checked"] == "89.4%" and row["coverage_gap"] == "Too large" and row["known_results_difference"] == "1.0%"
    assert row["tipping_point"].startswith("The difference disappears if") and row["conclusion"] == "Not settled"
    assert len(summary(record)["coverage_warnings"]) == len(record["coverage_warnings"]) == 5
    old = {key: value for key, value in record.items() if key != "coverage_warnings"}
    old["metrics"] = {name: {k: v for k, v in metric.items() if k not in {"coverage_gap", "known_difference", "conclusion"}}
                      for name, metric in record["metrics"].items()}
    assert metric_rows(old)[0]["coverage_gap"] == "Not reported" and summary(old)["coverage_warnings"] == []


def test_a_decision_waits_for_the_missing_records(demo):
    def gate(analysis):
        decision = assess_decision(analysis, get_comparison(analysis, *ARMS), None)
        return next(g for g in decision["gates"] if g["gate"] == "evidence_coverage")

    wide, strict = demo
    assert gate(wide)["status"] == "passed"
    assert gate(strict)["status"] == "open" and gate(strict)["action"] == "collect_evidence"
    assert "can come from this gap alone" in gate(strict)["detail"]
