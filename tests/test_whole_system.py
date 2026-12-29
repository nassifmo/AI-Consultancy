"""The measuring script itself: one small round, and its scoring on hand-made conclusions."""

import pytest

from validation import whole_system


def test_one_invented_company_from_its_records_to_the_conclusion(tmp_path):
    one = whole_system.one_company(tmp_path, "clearly_better", 300, with_people=False)
    options = one["people"]["nobody"]["options"]
    assert set(options) == {"agent_v1", "agent_v2"} and set(one["people"]) == {"nobody"}
    better = options["agent_v2"]
    assert better["status"] == "valued" and better["true_saving"] > 5 and better["finding"] == "saves"
    assert float(better["saving"]["worst"]) <= better["true_saving"] <= float(better["saving"]["best"])
    world, savings = whole_system.true_savings(tmp_path, "clearly_better", 300)
    assert world == "clearly_better" and savings["agent_v2"] == pytest.approx(better["true_saving"], abs=0.001)
    assert not (tmp_path / "truth" / "clearly_better_300").exists()


def _company(finding, worst, best, true, *, unless=None):
    option = {"status": "valued", "finding": finding, "holds_unless": unless, "range_with_unknowns_and_chance": [None if worst is None else worst - 1, best + 1],
              "saving": {"worst": None if worst is None else str(worst), "best": str(best), "proven_only": str(best)}, "over_a_limit": False,
              "true_saving": true}
    return {"world": "as_demo", "people": {"nobody": {"options": {"agent_v2": option}, "inside": {"inside": 9, "outside": 1}, "answers": 0,
                                                      "ranking": {"first": None}, "reference": None}}}


def test_the_score_counts_a_firm_conclusion_against_the_planted_answer():
    companies = [_company("saves", 1, 3, -1), _company("costs_more", -5, -1, -3), _company("not_settled", -4, 2, -2),
                 _company("not_settled", None, 2, -2, unless={"finding": "costs_more", "average_hours_each": "20"})]
    row, = whole_system.summary(companies, {"as_demo": [{"agent_v2": -2}, {"agent_v2": -4}]})
    assert row["planted_saving"] == -3 and row["companies"] == 4 and row["firm"] == 2 and row["firm_and_wrong_direction"] == 1
    assert row["without_limit"] == 1 and row["nearly"] == 1 and row["nearly_and_wrong_direction"] == 0
    assert row["this_trial_inside_the_range"] == 3 and row["average_width"] == pytest.approx((2 + 4 + 6) / 3, abs=0.01)
