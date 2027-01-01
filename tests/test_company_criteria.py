"""The company criteria document sets limits without changing how evidence is checked."""

import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from evaluator.company_criteria import load_criteria, policy_for, requirements_for
from evaluator.decisions import normalize_requirements
from evaluator.exports import load_exports
from evaluator.verification import verify_loaded


PROJECT = Path(__file__).resolve().parents[1]
EXAMPLE = PROJECT / "fields" / "shipping" / "criteria.example.yaml"
BASE = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
S32 = PROJECT / "datagen" / "datasets" / "scenarios" / "S32" / "exports"


def _edited(tmp_path, *pairs):
    text = EXAMPLE.read_text(encoding="utf-8")
    for old, new in pairs:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    path = tmp_path / "criteria.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _without(policy, *names):
    return {key: value for key, value in policy.items() if key not in names}


def test_shipping_example_gives_exactly_the_current_policy():
    policy = policy_for(load_criteria(EXAMPLE), BASE)
    assert _without(policy, "version", "company_criteria") == _without(BASE, "version")
    assert policy["version"].startswith(BASE["version"] + "+criteria.")


def test_shipping_example_gives_the_same_results():
    data = lambda: load_exports(S32)  # noqa: E731
    with_document = verify_loaded(data(), policy_for(load_criteria(EXAMPLE), BASE))
    expected = verify_loaded(data(), BASE)
    strip = lambda result: json.dumps(result, sort_keys=True).replace(result["policy_version"], "")  # noqa: E731
    assert strip(with_document) == strip(expected)


def test_a_company_says_what_its_dates_without_an_hour_mean(tmp_path):
    """Left empty, the entry changes neither the policy nor the fingerprint that older results name."""
    empty = load_criteria(EXAMPLE)
    assert "dates_in" not in empty.model_dump(mode="json") and "dates_in" not in policy_for(empty, BASE)["verification"]
    for said in ("local", "UTC"):
        stated = policy_for(load_criteria(_edited(tmp_path, ("dates_in: ", f"dates_in: {said} "))), BASE)
        assert stated["verification"]["dates_in"] == said and stated["version"] != policy_for(empty, BASE)["version"]
    with pytest.raises(ValidationError, match="dates_in"):
        load_criteria(_edited(tmp_path, ("dates_in: ", "dates_in: Beirut ")))


def test_a_company_decides_which_failures_are_critical(tmp_path):
    relaxed = _edited(tmp_path, ("  - shipment_identity\n", ""), ("  - initial_escalation\n", ""))
    policy = policy_for(load_criteria(relaxed), BASE)
    assert "critical" not in policy["criteria"]["shipment_identity"]
    assert policy["criteria"]["initial_escalation"]["critical_steps"] == []
    result, = verify_loaded(load_exports(S32), policy)["enquiries"]
    assert result["criteria"]["shipment_identity"]["status"] == "unmet"
    assert result["criteria"]["shipment_identity"]["severity"] != "critical"


def test_unset_service_limits_stay_unset_and_set_limits_reach_the_decision(tmp_path):
    empty = normalize_requirements(requirements_for(load_criteria(EXAMPLE)))
    assert empty["service"]["max_critical_rate"] is None
    filled = load_criteria(_edited(tmp_path, ("  max_critical_rate:\n", "  max_critical_rate: 0.01\n")))
    assert normalize_requirements(requirements_for(filled))["service"]["max_critical_rate"] == "0.01"


@pytest.mark.parametrize(("old", "new", "message"), [
    ("  delay_hours: 24  ", "  delay_hours: -1  ", "greater than or equal to 0"),
    ("  delay_hours: 24  ", "  delay_hours: .nan  ", "finite number"),
    ("  escalation_hours: 2  ", "  delay_hours: 2  ", "repeats: delay_hours"),
    ("field: shipping", "field: rail", "shipping"),
    ("Europe/Amsterdam", "Europe/Nowhere", "unknown time zone"),
    ("company: Example", "salary: 1\ncompany: Example", "Extra inputs are not permitted"),
    ("  risk: 30  ", "  safety: 30  ", "weights.safety"),
    ("  risk: 30  ", "  risk: -30  ", "greater than or equal to 0"),
])
def test_a_wrong_document_is_refused_with_a_reason(tmp_path, old, new, message):
    with pytest.raises((ValueError, ValidationError), match=message):
        load_criteria(_edited(tmp_path, (old, new)))


def test_an_empty_entry_means_none_stated(tmp_path):
    document = tmp_path / "criteria.yaml"
    lines = [line for line in EXAMPLE.read_text(encoding="utf-8").splitlines()
             if not line.startswith(('  - "', "  value:", "  risk:", "  solved:", "rates:"))]
    document.write_text("\n".join(lines) + "\nrates:\n", encoding="utf-8")
    criteria = load_criteria(document)
    assert (criteria.weights, criteria.priorities, criteria.prices, criteria.rates) == ({}, [], [], [])


def test_only_checkable_failures_can_be_critical(tmp_path):
    criteria = load_criteria(_edited(tmp_path, ("  - shipment_identity\n", "  - politeness\n")))
    with pytest.raises(ValueError, match="cannot be critical failures: politeness"):
        policy_for(criteria, BASE)
