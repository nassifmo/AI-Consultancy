"""The costs of the demo, calculated a second time by code that shares nothing with the evaluator."""

import pytest

from evaluator.analysis import analyze_exports
from evaluator.value import value
from test_quantities import DEMO, POLICY
from test_value import _prices
from validation import recalculate

EXAMPLE = _prices(24, staff_minutes=20, wrong_replies=50, eta_hours=5, ai_costs=None)


@pytest.fixture(scope="module")
def compared():
    result = value(analyze_exports(DEMO, POLICY, {"bootstrap_resamples": 100}), EXAMPLE, today="human_baseline", evidence="illustrative")
    return recalculate.compare(recalculate.costs(recalculate.read(DEMO)), result)


def test_both_calculations_agree_within_one_cent_per_enquiry(compared):
    assert {group: found["enquiries"] for group, found in compared.items()} == {
        "human_baseline": (385, 385), "agent_v1": (348, 348), "agent_v2": (375, 375)}
    for group, found in compared.items():
        assert not found["only_in_one"], group
        for line, (own, theirs) in {**found["lines"], "total": found["total"]}.items():
            assert own == pytest.approx(theirs, abs=0.01), (group, line)


def test_every_enquiry_that_differs_is_known(compared):
    """Two repeat contacts name another booking than the first contact. The evaluator lists them and does not add their costs."""
    differ = {root: set(lines) for found in compared.values() for root, lines in found["differ"].items()
              if any(abs(own - theirs) * recalculate.PRICE[line] >= 0.1 for line, (own, theirs) in lines.items())}
    assert differ == {"ENQ-000784": {"staff_minutes"}, "ENQ-000335": {"staff_minutes", "ai_costs"}}


def test_the_second_calculation_uses_nothing_of_the_evaluator():
    with open(recalculate.__file__, encoding="utf-8") as source:
        imports = [line for line in source if line.startswith(("import ", "from "))]
    assert imports and not any("evaluator" in line or "fields" in line or "datagen" in line for line in imports)
