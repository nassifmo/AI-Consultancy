"""One main measure, named before the results, and a stricter interval for the others (report, Section 3.2.4)."""

import pytest

from evaluator.analysis import DEFAULT_CONFIG, _with_main_measure, validate_config
from evaluator.comparisons import METRICS, confidence_for, interval_rule, percent
from test_attribution import balanced
from test_decisions import analysis as decision_analysis
from test_decisions import decide, gate

OTHERS = [name for name in METRICS if name != "verified_resolution_rate"]


def test_the_others_share_the_risk_of_one_measure():
    assert confidence_for("verified_resolution_rate", DEFAULT_CONFIG) == 0.95
    assert [confidence_for(name, DEFAULT_CONFIG) for name in OTHERS] == [pytest.approx(0.9875)] * 4
    assert percent(0.95) == "95%" and percent(1 - 0.05 / 4) == "98.75%"


def test_the_company_s_outcome_is_the_main_measure():
    named = {"company_criteria": {"outcome": "first_answer_accuracy"}}
    config = _with_main_measure(validate_config(None), named, None)
    assert config["main_measure"] == "first_answer_accuracy"
    assert confidence_for("first_answer_accuracy", config) == 0.95
    assert confidence_for("verified_resolution_rate", config) == pytest.approx(0.9875)
    assert _with_main_measure(validate_config(None), {}, None)["main_measure"] == "verified_resolution_rate"


def test_two_different_main_measures_are_refused():
    given = {"main_measure": "first_answer_accuracy"}
    with pytest.raises(ValueError, match="names verified_resolution as the result that matters most"):
        _with_main_measure(validate_config(given), {"company_criteria": {"outcome": "verified_resolution"}}, given)
    with pytest.raises(ValueError, match="main_measure must be one of"):
        validate_config({"main_measure": "cost_per_request"})


def test_each_interval_states_its_own_confidence():
    fixture = balanced()
    for index, episode in enumerate(fixture.episodes):
        episode["first_answer_correct"] = index % 5 > 0
    metrics = fixture.record("human_baseline", "agent_v1")["metrics"]
    stated = {name: metric["difference"]["interval"]["confidence"] for name, metric in metrics.items() if metric["difference"]["interval"]}
    assert stated["verified_resolution_rate"] == 0.95
    assert all(level == pytest.approx(0.9875) for name, level in stated.items() if name != "verified_resolution_rate") and len(stated) > 1
    assert [name for name, metric in metrics.items() if metric["main_measure"]] == ["verified_resolution_rate"]


def test_the_same_measure_gets_a_wider_interval_when_it_is_not_the_main_one():
    main, other = (balanced().record("human_baseline", "agent_v1", {"main_measure": name})["metrics"]["verified_resolution_rate"]["difference"]
                   for name in ("verified_resolution_rate", "first_answer_accuracy"))
    assert main["point"] == other["point"]
    assert other["interval"]["lower"] < main["interval"]["lower"] and main["interval"]["upper"] < other["interval"]["upper"]


def test_the_rule_is_said_in_words_and_old_results_stay_readable():
    text = interval_rule(DEFAULT_CONFIG)
    assert "share of enquiries proven solved" in text and "95% interval" in text and "98.75% interval" in text and "4 other measures" in text
    assert interval_rule({"confidence_level": 0.95}) is None


def test_a_decision_on_another_measure_than_the_main_one_stays_open(tmp_path):
    payload = decision_analysis()
    payload["analysis_config"]["main_measure"] = "first_answer_accuracy"
    decision = decide(payload, tmp_path=tmp_path)
    precision = gate(decision, "precision")
    assert precision["status"] == "open" and "first_answer_accuracy was the main measure" in precision["detail"]
    assert decision["suggested_action"] == "collect_evidence"
    payload["analysis_config"]["main_measure"] = "verified_resolution_rate"
    assert gate(decide(payload, tmp_path=tmp_path), "precision")["status"] == "passed"
