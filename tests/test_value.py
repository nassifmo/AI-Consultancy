"""The value of a workflow: the report's worked example, exact ends, kinds of money and honest limits."""

from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path

import pytest

from evaluator import prices as price_sheets
from evaluator import value as module
from evaluator.analysis import analyze_exports
from evaluator.company_criteria import load_criteria, policy_for
from evaluator.prices import Price
from evaluator.quantities import CATALOGUE
from evaluator.reporting import write_run_bundle
from evaluator.value import as_text, value
from test_prices import SENTENCES, ScriptedReader, _document
from test_quantities import DEMO, POLICY, PROJECT, _analysis, _enquiry, _scenario, with_bill, worked_example


CONFIG = {"comparison_followup_days": 7, "minimum_customers_per_arm_for_interval": 50, "bootstrap_resamples": 400,
          "bootstrap_seed": 7, "confidence_level": 0.95}


def _price(key, amount, *, per=None, tolerance=None, cap=None, currency="USD"):
    amount = None if amount is None else Decimal(amount)
    unit = CATALOGUE[key].unit
    return Price(key, amount, currency, per or unit, None if tolerance is None else Decimal(tolerance),
                 None if cap is None else Decimal(cap), f"{key} × {amount}", (1,))


def _prices(cap=None, **amounts):
    """Prices by quantity. Staff time is priced per hour."""
    return {key: _price(key, amount, per="hour" if key == "staff_minutes" else None,
                        **({"tolerance": 6, "cap": cap} if key == "eta_hours" else {})) for key, amount in amounts.items()}


REPORT = _prices(staff_minutes=30, wrong_replies=50, eta_hours=5)


def _compared(analysis, status="decision_grade", today="today", option="option", **record):
    """The analysis with a finished comparison of its two groups."""
    population = {name: [row["root_enquiry_id"] for row in analysis["episodes"] if row["assigned_arm"] == name]
                  for name in (today, option)}
    analysis["analysis_config"] = CONFIG
    analysis["comparison_records"] = [{"comparison_id": "C-1", "comparator": today, "candidate": option, "population_ids": population,
                                       "validation": {"status": status, "reasons": [{"code": "x", "detail": "Not randomized."}]}, **record}]
    return analysis


def _value(*rows, prices=REPORT, compared=True, **options):
    analysis = _analysis(*rows)
    analysis = _compared(analysis) if compared else {**analysis, "analysis_config": CONFIG}
    return value(analysis, prices, **{"today": "today", "evidence": "illustrative", **options})


def _cost(result, measure="total", group="today"):
    ends = result["workflows"][group]["cost_per_enquiry"][measure]
    return ends["proven"], ends["low"], ends["high"]


def _saving(result, measure="total"):
    ends = result["alternatives"]["option"]["saving_per_enquiry"][measure]
    return ends["proven_only"], ends["worst"], ends["best"]


# ---------------------------------------------------------------- the worked example of the report


def test_the_worked_example_of_the_report_to_the_cent():
    analysis, finance = worked_example()
    result = value(_compared(analysis), REPORT, today="today", evidence="illustrative", finance_inputs=finance)
    table = {"ai_costs": ("0.1", "0.3"), "credits": ("0.8", "0.4"), "staff_minutes": ("2", "1.5"),
             "wrong_replies": ("2.5", "1"), "eta_hours": ("0.6", "0.2")}
    for key, amounts in table.items():
        for group, amount in zip(("today", "option"), amounts):
            assert result["workflows"][group]["lines"][key]["cost_per_enquiry"] == {"proven": amount, "low": amount, "high": amount}, key
    assert _cost(result) == ("6",) * 3 and _cost(result, group="option") == ("3.4",) * 3
    savings = {"cash": "0.2", "capacity": "0.5", "estimate": "1.9", "total": "2.6", "half_estimate": "1.65"}
    assert {measure: _saving(result, measure) for measure in savings} == {measure: (amount,) * 3 for measure, amount in savings.items()}
    option = result["alternatives"]["option"]
    # The report calls this robust. Without customers chance cannot be measured, so we do not call it settled.
    assert option["holds_at_half_the_estimate"] == {"proven_only": True, "in_every_case": False}
    assert option["finding"] == "not_settled" and option["not_settled_because"] == ["chance_not_measured"]
    assert option["interval_proven_only"] is None and option["no_interval"] == "The analysis names no customers."


# ---------------------------------------------------------------- low and high ends


def test_a_total_is_built_enquiry_by_enquiry_because_line_ends_cannot_be_added():
    """An unknown reply ($50) that would also explain the repeat contact ($11): 11 or 50, never 61."""
    result = _value(_enquiry("A", replies=[{"status": "unknown"}], repeat=True), compared=False,
                    prices=_prices(wrong_replies=50, repeat_contacts=11))
    assert _cost(result) == ("11", "11", "50")
    lines = result["workflows"]["today"]["lines"]
    assert [lines[key]["cost_per_enquiry"]["high"] for key in ("wrong_replies", "repeat_contacts")] == ["50", "11"]


def test_an_unknown_can_also_make_an_enquiry_cheaper():
    """A possible late escalation at $5 would hold the consequence of a proven repeat contact at $11."""
    result = _value(_enquiry("A", escalation="unknown", repeat=True), compared=False,
                    prices=_prices(late_escalations=5, repeat_contacts=11))
    assert _cost(result) == ("11", "5", "11")


def test_the_kinds_of_money_stay_apart():
    result = _value(_enquiry("A", minutes=30, usage=2, replies=[{"status": "unmet"}]), _enquiry("B"), compared=False)
    assert [_cost(result, kind)[0] for kind in ("cash", "capacity", "estimate", "total", "half_estimate")] == \
        ["1", "7.5", "25", "33.5", "21"]


@pytest.mark.parametrize(("cap", "high"), [(None, None), (24, "120")])
def test_an_unknown_arrival_time_has_no_highest_cost_without_a_cap(cap, high):
    prices = _prices(cap, eta_hours=5)
    result = _value(_enquiry("A", replies=[{"eta": "unknown"}]), _enquiry("B", group="option"), prices=prices)
    assert _cost(result) == ("0", "0", high)
    assert _saving(result) == ("0", "0", high)
    assert result["alternatives"]["option"]["finding"] == "not_settled"
    assert ("no limit" in as_text(result)) is (high is None)


def test_an_incomplete_input_opens_the_high_end_of_the_whole_group():
    result = _value(_enquiry("A", staff_complete=False, minutes=60), _enquiry("B"), compared=False)
    assert _cost(result, "capacity") == ("15", "15", None) and _cost(result, "estimate") == ("0", "0", "0")
    assert "staff time of 1 enquiries is incomplete" in result["workflows"]["today"]["lines"]["staff_minutes"]["no_high_end"]


def test_the_enquiries_that_hold_the_range_are_listed_for_a_person():
    rows = [_enquiry("A", replies=[{"status": "unknown"}]), _enquiry("B"), _enquiry("C", replies=[{"status": "unknown"}] * 2)]
    workflow = _value(*rows, compared=False)["workflows"]["today"]
    assert workflow["to_check"] == [{"enquiry_id": "C", "could_add": "100"}, {"enquiry_id": "A", "could_add": "50"}]
    line = workflow["enquiry_costs"][0]["lines"]["wrong_replies"]
    assert line["findings"] == ["A-R0:milestone_status"] and line["refs"] == ["tracking_events.json#E-1"]


def test_a_price_of_zero_is_a_price():
    result = _value(_enquiry("A", replies=[{"eta": "unknown"}, {"status": "unmet"}]), compared=False,
                    prices=_prices(wrong_replies=0, eta_hours=0))
    assert _cost(result) == ("0", "0", "0")


# ---------------------------------------------------------------- when an alternative has a value


@pytest.mark.parametrize("status", ["descriptive", "blocked"])
def test_without_a_valid_comparison_the_costs_are_shown_and_no_value(status):
    analysis = _compared(_analysis(_enquiry("A", usage=3), _enquiry("B", group="option")), status)
    result = value(analysis, REPORT, today="today", evidence="illustrative")
    option = result["alternatives"]["option"]
    assert option == {"status": "not_valued", "reason": f"The comparison is {status}, so the difference is not attributed. Not randomized."}
    assert _cost(result)[0] == "3" and "No value: The comparison is" in as_text(result)


def test_the_comparison_must_exist_and_cover_the_same_enquiries():
    rows = _enquiry("A"), _enquiry("B", group="option")
    missing = value({**_analysis(*rows), "analysis_config": CONFIG}, REPORT, today="today", evidence="illustrative")
    assert "no comparison" in missing["alternatives"]["option"]["reason"]
    other = _compared(_analysis(*rows), population_ids={"today": ["A"], "option": ["Z"]})
    assert "other enquiries" in value(other, REPORT, today="today", evidence="illustrative")["alternatives"]["option"]["reason"]


def _customers(rows, number):
    for index, row in enumerate(rows):
        row[1]["customer_id"] = f"CUS-{index % number}"
    return rows


def _groups(today_wrong, option_wrong, count=120, **unknown):
    """Two groups of ``count`` enquiries. The first ones have a wrong reply, the next ones an open check."""
    def group(name, wrong, open_checks):
        states = ["unmet"] * wrong + ["unknown"] * open_checks + ["met"] * (count - wrong - open_checks)
        return [_enquiry(f"{name}-{n}", group=name, replies=[{"status": state}]) for n, state in enumerate(states)]
    return [*_customers(group("today", today_wrong, unknown.get("today", 0)), 60),
            *_customers(group("option", option_wrong, unknown.get("option", 0)), 60)]


@pytest.mark.parametrize(("today", "option", "unknown", "finding", "why"), [
    (60, 6, {}, "saves", []),
    (6, 60, {}, "costs_more", []),
    (30, 27, {}, "not_settled", ["chance"]),
    (60, 6, {"option": 60}, "not_settled", ["unknown_checks"]),
    (20, 17, {"option": 20}, "not_settled", ["unknown_checks", "chance"]),
])
def test_a_result_is_settled_only_when_unknowns_and_chance_cannot_turn_it(today, option, unknown, finding, why):
    result = _value(*_groups(today, option, **unknown))["alternatives"]["option"]
    assert (result["finding"], result["not_settled_because"]) == (finding, why)
    low, high = result["interval_proven_only"]
    assert low < float(result["saving_per_enquiry"]["total"]["proven_only"]) < high
    outer = result["range_with_unknowns_and_chance"]
    assert outer[0] <= low and high <= outer[1]


def test_fewer_proven_failures_are_not_a_saving_when_less_could_be_checked():
    """The option has fewer proven errors only because 40 of its replies could not be checked."""
    result = _value(*_groups(40, 5, option=40))
    option = result["alternatives"]["option"]
    assert float(option["saving_per_enquiry"]["total"]["proven_only"]) > 14 and option["interval_proven_only"][0] > 0
    assert option["finding"] == "not_settled" and option["not_settled_because"] == ["unknown_checks"]
    assert "Result: not settled, because the unknown checks can turn it around" in as_text(result)


@pytest.mark.parametrize(("group", "worst_is_open", "today", "option"), [("option", True, 60, 6), ("today", False, 6, 60)])
def test_incomplete_records_of_a_group_keep_the_result_open(group, worst_is_open, today, option):
    """One enquiry with incomplete staff records has no highest cost, so nothing is settled in that direction."""
    rows = _groups(today, option)
    rows[-1 if group == "option" else 119][1]["active_seconds"] = None
    result = _value(*rows)["alternatives"]["option"]
    ends = result["saving_per_enquiry"]["total"]
    assert (ends["worst"] is None, ends["best"] is None) == (worst_is_open, not worst_is_open)
    assert [end is None for end in result["range_with_unknowns_and_chance"]] == [worst_is_open, not worst_is_open]
    assert result["finding"] == "not_settled" and result["not_settled_because"] == ["missing_records"]
    assert result["holds_at_half_the_estimate"]["in_every_case"] is False
    # What the missing time would have to be, worked out by hand: the spare saving of 120 enquiries, at $30 per hour.
    unless, spare = result["holds_unless"], -100 / 6 if group == "today" else 100 / 6
    end = _value(*_groups(today, option))["alternatives"]["option"]["range_with_unknowns_and_chance"][0 if group == "option" else 1]
    assert (end > 0) is (spare > 0) and unless["finding"] == ("saves" if group == "option" else "costs_more") and unless["group"] == group
    assert float(unless["average_hours_each"]) == pytest.approx(abs(end) * 120 / 30, abs=0.01) and len(unless["enquiry_ids"]) == 1


def test_missing_staff_time_does_not_rescue_a_result_that_is_open_anyway():
    rows = _groups(20, 17)
    rows[-1][1]["active_seconds"] = None
    result = _value(*rows)
    assert "holds_unless" not in result["alternatives"]["option"] and "unless the" not in as_text(result)
    rows = _groups(60, 6)  # two costs without a limit: the staff time alone does not decide
    rows[-1][1]["active_seconds"] = None
    analysis = _compared(_analysis(*rows))
    analysis["cost_ledger"]["per_episode"][rows[-1][0]["enquiry_id"]]["unknown_reasons"] = ["missing_platform_fee"]
    assert "holds_unless" not in value(analysis, REPORT, today="today", evidence="illustrative")["alternatives"]["option"]


def test_a_work_record_limits_its_own_missing_time():
    """At most 40 minutes are possible and 10 are recorded, at $30 per hour: $5 to $20."""
    row = _enquiry("A", minutes=10, staff_complete=False)
    row[1]["possible_seconds"] = 40 * 60
    result = _value(row, _enquiry("B"), compared=False)
    assert _cost(result, "capacity") == ("2.5", "2.5", "10")  # the mean of two enquiries
    line = result["workflows"]["today"]["lines"]["staff_minutes"]
    assert "no_high_end" not in line and result["workflows"]["today"]["to_check"] == [{"enquiry_id": "A", "could_add": "15"}]


def test_the_bill_limits_the_ai_cost_of_a_group_and_moves_every_end():
    """Each group of 120 used $12 by its own log. The bill says $60, so a group used $0 to $60."""
    rows = [*_groups(60, 6)]
    for row in rows:
        row[2].append({"category": "runs", "root_enquiry_id": row[0]["enquiry_id"], "amount_exact": "0.1", "period": "2026-03", "refs": []})
    exact = _value(*rows)["alternatives"]["option"]
    analysis = with_bill(_compared(_analysis(*rows)), 60, "ai_usage_invoice_mismatch")
    result = value(analysis, REPORT, today="today", evidence="illustrative")
    assert _cost(result, "cash") == ("0.1", "0", "0.5") and _cost(result, "cash", "option") == ("0.1", "0", "0.5")
    option = result["alternatives"]["option"]
    ends, before = (found["saving_per_enquiry"]["total"] for found in (option, exact))
    assert float(ends["worst"]) == pytest.approx(float(before["worst"]) - 0.5) and float(ends["best"]) == pytest.approx(float(before["best"]) + 0.5)
    assert ends["proven_only"] == before["proven_only"] and option["interval_proven_only"] == exact["interval_proven_only"]
    for place, move in ((0, -0.5), (1, 0.5)):
        assert option["range_with_unknowns_and_chance"][place] == pytest.approx(exact["range_with_unknowns_and_chance"][place] + move)
    assert option["finding"] == "saves" and "at most the whole bill for AI use, 60.00 USD" in as_text(result)


def test_too_few_customers_give_no_interval():
    rows = [*_customers([_enquiry(f"A{n}") for n in range(60)], 49), *_customers([_enquiry(f"B{n}", group="option") for n in range(60)], 60)]
    assert _value(*rows)["alternatives"]["option"]["no_interval"] == "Too few customers to measure chance."


def test_half_of_the_estimate_can_change_the_answer():
    """$2 more cash for $3 of estimated value: worth it in full, not at half."""
    rows = [_enquiry(f"A{n}", replies=[{"status": "unmet" if n < 6 else "met"}]) for n in range(100)]
    rows += [_enquiry(f"B{n}", group="option", usage=2) for n in range(100)]
    result = _value(*rows)
    assert (_saving(result)[0], _saving(result, "half_estimate")[0]) == ("1", "-0.5")
    assert result["alternatives"]["option"]["holds_at_half_the_estimate"] == {"proven_only": False, "in_every_case": False}
    assert "With half of the estimated value it does not save in every case" in as_text(result)


# ---------------------------------------------------------------- quantities without a price


def _unsolved(today, option, usage):
    rows = [_enquiry(f"A{n}", outcome="failed" if n < today else "resolved") for n in range(100)]
    return rows + [_enquiry(f"B{n}", group="option", usage=usage, outcome="failed" if n < option else "resolved") for n in range(100)]


def test_the_break_even_of_the_report():
    """$2 more per enquiry for 10 points more solved: one solved enquiry must be worth $20."""
    result = _value(*_unsolved(30, 20, 2))
    line = result["alternatives"]["option"]["break_even"]["unsolved_enquiries"]
    assert (line["fewer_per_enquiry"], line["break_even"], line["reading"], line["holds_with_unknowns"]) == ("0.1", "20", "pays_off_above", True)
    assert result["not_included"]["unsolved_enquiries"] == "The company gives no price for this."
    assert _saving(result)[0] == "-2"


@pytest.mark.parametrize(("today", "option", "usage", "reading"), [
    (20, 30, 2, "never_pays_off"), (30, 20, 0, "pays_off_anyway"), (30, 30, 2, "no_difference")])
def test_other_readings_of_a_missing_price(today, option, usage, reading):
    line = _value(*_unsolved(today, option, usage or 0))["alternatives"]["option"]["break_even"]["unsolved_enquiries"]
    assert line["reading"] == reading and line["break_even"] is None


def test_a_saving_that_costs_quality_has_a_highest_price():
    rows = [_enquiry(f"A{n}", minutes=6) for n in range(100)]  # $3 of staff time each
    rows += [_enquiry(f"B{n}", group="option", outcome="failed" if n < 10 else "resolved") for n in range(100)]
    line = _value(*rows)["alternatives"]["option"]["break_even"]["unsolved_enquiries"]
    assert (line["reading"], line["break_even"]) == ("pays_off_below", "30")


def test_a_break_even_for_staff_time_is_per_hour():
    rows = [_enquiry(f"A{n}", minutes=30) for n in range(4)] + [_enquiry(f"B{n}", group="option", usage=10) for n in range(4)]
    line = _value(*rows, prices=_prices(wrong_replies=50))["alternatives"]["option"]["break_even"]["staff_minutes"]
    assert (line["per"], line["break_even"]) == ("hour", "20")


def test_an_open_check_makes_a_break_even_uncertain():
    rows = _unsolved(30, 20, 2)
    rows[-1] = _enquiry("B99", group="option", usage=2, outcome="unknown")
    line = _value(*rows)["alternatives"]["option"]["break_even"]["unsolved_enquiries"]
    assert line["holds_with_unknowns"] is True  # one open check cannot turn ten points around
    rows[-20:] = [_enquiry(f"B{n}", group="option", usage=2, outcome="unknown") for n in range(80, 100)]
    assert _value(*rows)["alternatives"]["option"]["break_even"]["unsolved_enquiries"]["holds_with_unknowns"] is False


def test_a_quantity_without_a_price_hides_nothing():
    """Without a price for late escalations, the repeat contact behind one must still be paid for."""
    row = _enquiry("A", escalation="late", repeat=True)
    assert _cost(_value(row, compared=False, prices=_prices(repeat_contacts=11)))[0] == "11"
    assert _cost(_value(row, compared=False, prices=_prices(repeat_contacts=11, late_escalations=5)))[0] == "5"


def test_missing_finance_records_and_arrival_prices_are_named():
    result = _value(_enquiry("A"), compared=False, prices=_prices(wrong_replies=50))
    assert "unknown, not zero" in result["not_included"]["credits"]
    assert result["not_included"]["eta_hours"] == "The company gives no price for this."


# ---------------------------------------------------------------- questions to Finance


def _with_rate(rate, **options):
    analysis = {**_analysis(_enquiry("A", minutes=60)), "analysis_config": CONFIG}
    analysis["cost_ledger"]["labor_rate_per_hour"] = rate
    return value(analysis, options.pop("prices", REPORT), today="today", evidence="company_approved", **options)


def test_two_staff_rates_are_a_question_and_never_a_silent_choice():
    with pytest.raises(ValueError, match="export says 20 USD per staff hour, and the approved price is 30. Ask Finance"):
        _with_rate(20.0)
    result = _with_rate(20.0, staff_price_confirmed="Finance lead, mail 12")
    assert _cost(result)[0] == "30" and "Finance lead, mail 12" in result["notes"][0]
    assert _with_rate(30.0)["notes"] == [] and _with_rate(None)["notes"] == []
    per_minute = {"staff_minutes": _price("staff_minutes", "0.5", per="minute")}
    assert _cost(_with_rate(30.0, prices=per_minute))[0] == "30"


def test_one_currency_and_known_groups_only():
    with pytest.raises(ValueError, match="one currency"):
        _value(_enquiry("A"), prices={"wrong_replies": _price("wrong_replies", 50, currency="EUR")})
    mixed = {**_analysis(_enquiry("A", usage=1)), "analysis_config": CONFIG}
    mixed["cost_ledger"]["currency"] = None
    with pytest.raises(ValueError, match="more than one currency"):
        value(mixed, REPORT, today="today", evidence="illustrative")
    with pytest.raises(ValueError, match="no group 'before'"):
        _value(_enquiry("A"), compared=False, today="before")
    with pytest.raises(ValueError, match="Not an alternative"):
        _value(_enquiry("A"), compared=False, options=["agent"])


# ---------------------------------------------------------------- the demo and the command line


@pytest.fixture(scope="module")
def demo():
    prices = {**_prices(24, staff_minutes=20, wrong_replies=50, eta_hours=5)}
    analysis = analyze_exports(DEMO, POLICY, {"bootstrap_resamples": 200})
    return analysis, value(analysis, prices, today="human_baseline", evidence="illustrative")


def test_demo_cash_and_staff_costs_equal_the_ledger(demo):
    analysis, result = demo
    ledger = defaultdict(Decimal)
    group_of = {row["root_enquiry_id"]: row["assigned_arm"] for row in analysis["episodes"] if row["eligible"]}
    for entry in analysis["cost_ledger"]["entries"]:
        if entry["root_enquiry_id"] in group_of:
            ledger[group_of[entry["root_enquiry_id"]], entry["category"] == "human_work"] += Decimal(entry["amount_exact"])
    for name, workflow in result["workflows"].items():
        for kind, staff in (("cash", False), ("capacity", True)):
            assert abs(Decimal(workflow["cost_per_enquiry"][kind]["proven"]) - ledger[name, staff] / workflow["enquiries"]) < Decimal("0.00001")


def test_demo_totals_add_up_and_name_every_enquiry(demo):
    _, result = demo
    for workflow in result["workflows"].values():
        listed = workflow["enquiry_costs"]
        assert len(listed) == workflow["enquiries"]
        for end in ("proven", "low", "high"):
            mean = sum(Decimal(row["cost"][end]) for row in listed) / len(listed)
            assert abs(mean - Decimal(workflow["cost_per_enquiry"]["total"][end])) < Decimal("0.00001")
        assert all(Decimal(row["cost"]["low"]) <= Decimal(row["cost"]["proven"]) <= Decimal(row["cost"]["high"]) for row in listed)
        kinds = [Decimal(workflow["cost_per_enquiry"][kind]["proven"]) for kind in module.KINDS]
        assert abs(sum(kinds) - Decimal(workflow["cost_per_enquiry"]["total"]["proven"])) < Decimal("0.00001")
    assert "Example prices, not a company's." in as_text(result)


@pytest.fixture
def files(tmp_path):
    """A run of one scenario with a company's own document, and its approved prices."""
    document = _document(tmp_path)
    sheet = price_sheets.draft(document, ScriptedReader("wrong_replies", "eta_hours", "staff_minutes", "credits", "none"))
    price_sheets.write_sheet(tmp_path / "draft.json", sheet)
    price_sheets.write_sheet(tmp_path / "prices.json", price_sheets.approve(sheet, document, "Finance", "mail 3"))
    policy = policy_for(load_criteria(document), POLICY)
    bundle = write_run_bundle(tmp_path / "runs", _scenario(tmp_path, "S10", policy=policy), policy)
    return tmp_path, document, bundle


def _run(files, *extra, prices="prices.json", document=None):
    folder, own, bundle = files
    return module.main([str(bundle), "--criteria", str(document or own), "--prices", str(folder / prices),
                        "--today", "no_recorded_group", *extra])


def test_the_command_writes_the_value_with_its_fingerprints(files, capsys):
    output = files[0] / "value.json"
    assert _run(files, "--output", str(output)) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["evidence"] == "company_approved" and result["price_approval"]["reference"] == "mail 3"
    assert all(len(result[name]) == 64 for name in ("bundle_sha256", "criteria_sha256", "price_sheet_sha256"))
    # 47 hours off, 6 accepted, at most 24 counted, $5 each. The scenario has no AI invoice, so there is no highest cost.
    assert result["workflows"]["no_recorded_group"]["cost_per_enquiry"]["estimate"] == {"proven": "120", "low": "120", "high": "120"}
    assert result["workflows"]["no_recorded_group"]["cost_per_enquiry"]["total"]["high"] is None
    assert result["notes"] == [] and "Prices approved by the company's Finance" in capsys.readouterr().out


def test_the_command_refuses_what_finance_did_not_approve(files, capsys):
    with pytest.raises(SystemExit):
        _run(files, prices="draft.json")
    assert "has not approved" in capsys.readouterr().err
    files[1].write_text(files[1].read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        _run(files)
    assert "criteria document changed" in capsys.readouterr().err


def test_the_run_and_the_prices_need_the_same_document(files, tmp_path, capsys):
    other = tmp_path / "other"
    other.mkdir()
    document = _document(other, [*SENTENCES, "We prefer lower risk."])
    sheet = price_sheets.draft(document, ScriptedReader("wrong_replies", "eta_hours", "staff_minutes", "credits", "none", "none"))
    price_sheets.write_sheet(files[0] / "other.json", price_sheets.approve(sheet, document, "Finance", "mail 4"))
    with pytest.raises(SystemExit):
        _run(files, prices="other.json", document=document)
    assert "another criteria document" in capsys.readouterr().err


def test_a_value_is_not_written_into_the_code_folder(files, capsys):
    with pytest.raises(SystemExit):
        _run(files, "--output", str(PROJECT / "docs" / "value.json"))
    assert "holds company data" in capsys.readouterr().err
