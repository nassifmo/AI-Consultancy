"""Component 6: limits first, then the reference ranking, then five checked runs of the local model."""

from dataclasses import replace
import json
from pathlib import Path

import pytest

from evaluator import ranking
from evaluator.analysis import analyze_exports
from evaluator.company_criteria import MEASURES
from evaluator.ranking import RUNS, as_text, check_run, reference_ranking
from evaluator.ranking_reader import RankingReader
from evaluator.reporting import write_run_bundle
from fields import get_field
from test_quantities import DEMO, POLICY
from validation.ranking_cases import criteria, trial

ROOT = Path(__file__).resolve().parents[1]
#             value  cost  staff  risk  solved
TODAY = dict(value=0, cost=5.0, staff_time=12.0, risk=0.020, solved=0.90)
SAFE = dict(value=1.0, cost=4.0, staff_time=6.0, risk=0.0025, solved=0.90)
CHEAP = dict(value=3.1, cost=2.2, staff_time=5.0, risk=0.030, solved=0.91)
SHOWN = ("value:safe>today", "value:cheap>today", "value:cheap>safe", "risk:safe>today", "risk:safe>cheap", "cost:cheap>safe")
THREE = {"today": TODAY, "safe": SAFE, "cheap": CHEAP}
WEIGHTS = {"value": 60, "risk": 40}
RISK_FIRST = ["risk: Lower risk is worth more to us than a larger saving."]


class Model:
    """Answers each run with the next order. It gives every fact that speaks for its order, unless ``reasons`` is set."""

    def __init__(self, *orders, priority=1, reasons=None, link="risk"):
        self.orders, self.priority, self.reasons, self.answer, self.asked = list(orders), priority, reasons, link, []

    def link(self, sentence):
        return self.answer

    def propose(self, names, facts, not_shown, priorities, weights, seed):
        self.asked.append({"names": names, "facts": facts, "not_shown": not_shown({name: name for name in names}), "seed": seed})
        order = self.orders[(seed - 1) % len(self.orders)]
        if order is None:
            return None
        chosen = self.reasons(facts) if self.reasons else [fact for fact in facts if order.index(fact.better) < order.index(fact.worse)]
        return {"order": list(order), "reasons": [(fact, self.priority if fact.measure == "risk" else None) for fact in chosen]}

    def run_record(self):
        return {"model": "stand-in"}


def run(monkeypatch, table=THREE, shown=SHOWN, *, model=None, change=None, evidence="illustrative", **entries):
    analysis, values = trial(table, shown)
    if change:
        change(analysis, values)
    monkeypatch.setattr(ranking, "savings", lambda *_, **__: values)
    settings = {key: entries.pop(key) for key in ("causes", "options") if key in entries}
    entries.setdefault("weights", WEIGHTS)
    return ranking.rank(analysis, criteria(**entries), today="today", prices={"example": None}, evidence=evidence, reader=model, **settings)


ORDER = ("safe", "cheap", "today")
LIMITS = dict(max_critical_rate=0.02, min_service_rate=0.5, max_degradation=0.05, approval_ref="Board minute 12",
              critical_failure_definition="Wrong container")


# ---------------------------------------------------------------- the three cases of the plan (report, R6)


def test_a_clear_case_has_the_same_winner_five_times(monkeypatch):
    model = Model(ORDER)
    result = run(monkeypatch, model=model, priorities=RISK_FIRST)
    assert (result["status"], result["first"], result["agreement"]) == ("ranked", "safe", 1)
    assert [asked["seed"] for asked in model.asked] == [1, 2, 3, 4, 5]
    assert len({tuple(asked["names"]) for asked in model.asked}) == RUNS  # another order of the options each time


def test_an_option_over_the_limit_is_never_ranked(monkeypatch):
    model = Model(("safe", "today"))
    result = run(monkeypatch, model=model, priorities=RISK_FIRST, service_limits={**LIMITS, "max_critical_rate": 0.025})
    over = result["over_a_limit"]["cheap"]
    assert over["next_step"] == "incident_review" and len(over["broken"][0]["enquiry_ids"]) == 12
    assert "3.0%, limit 2.5%" in over["broken"][0]["detail"]
    assert "cheap" not in result["order"] and "cheap" not in result["reference"]["scores"]
    assert all("cheap" not in asked["names"] for asked in model.asked)
    assert not any("cheap" in reason["sentence"] for reason in result["reasons"])
    assert "cheap is over a limit and not ranked. First step: review the serious incidents." in as_text(result)


def test_another_winner_in_one_run_is_too_close_to_call(monkeypatch):
    result = run(monkeypatch, model=Model(ORDER, ORDER, ("cheap", "safe", "today"), ORDER, ORDER), priorities=RISK_FIRST)
    assert (result["status"], result["first"], result["agreement"]) == ("too_close", None, 0.8)
    assert result["next_step"] == "targeted_retest" and result["retest"]["options"] == ["cheap", "safe"]
    assert result["order"][0] == "safe" and "first in 4 of 5 runs" in as_text(result)


# ---------------------------------------------------------------- what counts as a fact


def test_only_differences_that_the_company_cares_about_count(monkeypatch):
    two, shown = {"today": TODAY, "cheap": CHEAP}, ("cost:cheap>today", "staff_time:cheap>today")
    model = Model(("cheap", "today"))
    result = run(monkeypatch, two, shown, model=model, priorities=RISK_FIRST)
    assert result["status"] == "too_close" and not model.asked and "gives a weight or a priority" in result["why"][0]
    assert len(result["facts"]) == 2 and "cheap needs less staff time than today" in as_text(result)
    ranked = run(monkeypatch, two, shown, model=model, priorities=["staff_time: Relieve our staff."])
    assert ranked["status"] == "ranked" and {fact.measure for fact in model.asked[0]["facts"]} == {"staff_time"}
    unread = run(monkeypatch, two, shown, model=Model(("cheap", "today"), link="none"), priorities=["Be modern."])
    assert unread["why"][1] == "Not linked to a measure yet: priority 1."
    assert run(monkeypatch, two, shown, priorities=["Relieve our staff."])["status"] == "not_run"


def test_only_shown_differences_reach_the_model(monkeypatch):
    model = Model(ORDER)
    run(monkeypatch, model=model, priorities=RISK_FIRST, weights=dict.fromkeys(MEASURES, 1))
    facts = model.asked[0]["facts"]
    assert {(fact.measure, fact.better, fact.worse) for fact in facts} == {
        (m, *pair.split(">")) for m, pair in (item.split(":") for item in SHOWN)}
    silent = {(line.split(": ")[0], frozenset(line.split(": ")[1].split(" and "))) for line in model.asked[0]["not_shown"]}
    assert ("Staff time", frozenset({"today", "safe"})) in silent and ("Critical failures", frozenset({"today", "cheap"})) in silent
    assert len(silent) + len(facts) == len(MEASURES) * 3  # every measure of every pair is either a fact or not shown


def test_without_any_shown_difference_the_model_is_not_asked(monkeypatch):
    model = Model(ORDER)
    result = run(monkeypatch, shown=(), model=model, priorities=["Lower risk first."])
    assert result["status"] == "too_close" and not model.asked and result["reference"] is None
    assert result["priorities"][0]["measure"] is None and "shows no difference" in result["why"][0]


def _warn(analysis, _):
    for record in analysis["comparison_records"]:
        record["coverage_warnings"] = [{"code": "unknown_outcomes_above_limit", "arm": "today", "detail": "Too many unknown."}]


def test_solved_enquiries_need_closed_outcomes(monkeypatch):
    shown = ("solved:cheap>today", "value:cheap>today")
    two = {"today": TODAY, "cheap": CHEAP}
    assert "solved" in {fact["measure"] for fact in run(monkeypatch, two, shown)["facts"]}
    result = run(monkeypatch, two, shown, change=_warn)
    assert {fact["measure"] for fact in result["facts"]} == {"value"} and len(result["to_judge"]) == 1
    assert "Too many unknown." in result["missing"]["cheap"]

    def certain(analysis, values):
        _warn(analysis, values)
        analysis["comparison_records"][0]["metrics"]["verified_resolution_rate"]["conclusion"] = "holds_in_every_case"
    assert "solved" in {fact["measure"] for fact in run(monkeypatch, two, shown, change=certain)["facts"]}


def test_a_difference_that_a_person_must_judge_is_shown_but_not_used(monkeypatch):
    def judge(analysis, _):
        metric = analysis["comparison_records"][0]["metrics"]["critical_initial_failure_rate"]
        metric.update(conclusion="needs_judgement", known_difference={"tipping_point": {
            "arm": "safe", "status": "can_disappear", "known_rate": 0.0025, "unknown": 9, "rate_needed": 0.4}})
    result = run(monkeypatch, {"today": TODAY, "safe": SAFE}, ("value:safe>today", "risk:safe>today"), change=judge)
    assert [fact["measure"] for fact in result["facts"]] == ["value"]
    assert "9 unknown enquiries of safe have a rate of 40.0%" in result["to_judge"][0]["tipping_point"]
    assert "For a person to judge" in as_text(result)


@pytest.mark.parametrize("status", ["descriptive", "blocked"])
def test_an_option_without_a_valid_comparison_is_not_ranked(monkeypatch, status):
    def spoil(analysis, _):
        for record in analysis["comparison_records"]:
            if "cheap" in {record["comparator"], record["candidate"]}:
                record["validation"]["status"] = status
    result = run(monkeypatch, change=spoil, model=Model(("safe", "today")), priorities=RISK_FIRST)
    assert status in result["not_ranked"]["cheap"] and "cheap" not in result["table"] and result["first"] == "safe"


def test_no_valid_comparison_at_all(monkeypatch):
    def spoil(analysis, _):
        for record in analysis["comparison_records"]:
            record["validation"]["status"] = "descriptive"
    result = run(monkeypatch, change=spoil)
    assert result["status"] == "nothing_to_rank" and set(result["not_ranked"]) == {"safe", "cheap"} and as_text(result)


# ---------------------------------------------------------------- limits


def test_a_limit_that_is_not_shown_to_be_kept_allows_a_trial_only(monkeypatch):
    result = run(monkeypatch, model=Model(ORDER), priorities=RISK_FIRST, service_limits={**LIMITS, "max_critical_rate": 0.0301}, evidence="company_approved")
    assert result["first"] == "safe" and result["next_step"] == "propose_monitored_expansion" and not result["missing"]["safe"]
    assert "critical failures within the limit" in result["missing"]["cheap"]


def test_no_agreed_limit_no_expansion(monkeypatch):
    result = run(monkeypatch, model=Model(ORDER), priorities=RISK_FIRST, evidence="company_approved")
    assert result["next_step"] == "continue_controlled_trial"
    assert "an agreed limit for critical failures" in result["missing"]["safe"] and "approval of the limits" in result["missing"]["safe"]


def test_example_prices_never_support_an_expansion(monkeypatch):
    result = run(monkeypatch, model=Model(ORDER), priorities=RISK_FIRST, service_limits=LIMITS)
    assert result["next_step"] == "continue_controlled_trial" and any("examples" in item for item in result["missing"]["safe"])


def test_no_extra_staff_time_is_a_limit(monkeypatch):
    slow = {**CHEAP, "staff_time": 20.0}
    shown = (*SHOWN, "staff_time:today>cheap", "staff_time:safe>cheap", "staff_time:safe>today")
    result = run(monkeypatch, {"today": TODAY, "safe": SAFE, "cheap": slow}, shown, no_extra_staff_time=True)
    assert result["over_a_limit"]["cheap"]["next_step"] == "targeted_retest"
    assert "12.0 instead of 20.0 minutes" in result["over_a_limit"]["cheap"]["broken"][0]["detail"]
    unclear = run(monkeypatch, no_extra_staff_time=True)
    assert "no extra staff time" in unclear["missing"]["safe"] and not unclear["over_a_limit"]
    assert not run(monkeypatch, {"today": TODAY, "safe": SAFE, "cheap": slow}, shown)["over_a_limit"]


def test_a_loss_of_solved_enquiries_beyond_the_limit(monkeypatch):
    result = run(monkeypatch, {"today": TODAY, "safe": SAFE, "cheap": {**CHEAP, "solved": 0.80}}, service_limits={**LIMITS, "max_critical_rate": 0.05})
    assert result["over_a_limit"]["cheap"]["broken"][0]["limit"] == "loss of solved enquiries"
    assert "at least 10.0 points fewer" in result["over_a_limit"]["cheap"]["broken"][0]["detail"]


def test_today_s_workflow_is_held_to_the_same_limits(monkeypatch):
    result = run(monkeypatch, {"today": {**TODAY, "risk": 0.2}, "safe": SAFE}, service_limits=LIMITS)
    assert set(result["over_a_limit"]) == {"today"} and result["status"] == "nothing_to_rank" and result["next_step"] is None


# ---------------------------------------------------------------- the reference ranking


def test_the_reference_ranking_by_hand():
    table = {"a": {"value": {"value": 4.0}, "risk": {"value": 0.03}}, "b": {"value": {"value": 0.0}, "risk": {"value": 0.01}},
             "c": {"value": {"value": 1.0}, "risk": {"value": 0.02}}}
    shown = [ranking.Pair("value", "a", "b", "shown", "", {}), ranking.Pair("risk", "b", "a", "shown", "", {})]
    found = reference_ranking(table, ["a", "b", "c"], shown, {"value": 75, "risk": 25, "solved": 50})
    assert found["scores"] == {"a": 0.75, "b": 0.25, "c": pytest.approx(0.3125)}
    assert found["order"] == ["a", "c", "b"] and found["without_effect"] == ["solved"]


def test_a_measure_without_a_shown_difference_moves_nothing(monkeypatch):
    result = run(monkeypatch, {"today": TODAY, "cheap": CHEAP}, ("value:cheap>today",), weights={"value": 1, "risk": 99})
    assert result["reference"]["scores"] == {"today": 0.0, "cheap": 1.0} and result["reference"]["without_effect"] == ["risk"]


def test_only_the_proportions_of_the_weights_count(monkeypatch):
    first = run(monkeypatch, weights={"value": 60, "risk": 40})["reference"]["scores"]
    assert first == run(monkeypatch, weights={"value": 0.6, "risk": 0.4})["reference"]["scores"]


def test_without_a_model_only_the_reference_ranking_stands(monkeypatch):
    result = run(monkeypatch, priorities=RISK_FIRST)
    assert result["status"] == "not_run" and result["first"] is None and result["next_step"] is None
    assert "The reference ranking stands alone" in result["why"][0]
    assert result["reference"]["order"] and "a person decides" in as_text(result)


def test_without_weights_and_priorities_there_is_no_ranking(monkeypatch):
    model = Model(ORDER)
    result = run(monkeypatch, model=model, weights={})
    assert result["status"] == "no_basis" and not model.asked


# ---------------------------------------------------------------- the checks of the model's answer


def _facts(monkeypatch):
    model = Model(ORDER)
    run(monkeypatch, model=model, priorities=RISK_FIRST)
    return model.asked[0]["facts"]


def test_a_reason_must_speak_for_its_order(monkeypatch):
    facts = _facts(monkeypatch)
    against = next(fact for fact in facts if (fact.measure, fact.better) == ("value", "cheap") and fact.worse == "safe")
    checked = check_run({"order": list(ORDER), "reasons": [(against, None)]}, [])
    assert not checked["reasons"] and checked["rejected"][0]["why"] == "it speaks against this order"


def test_a_priority_about_another_measure_is_dropped(monkeypatch):
    fact = next(fact for fact in _facts(monkeypatch) if fact.measure == "value")
    checked = check_run({"order": ["cheap", "safe", "today"], "reasons": [(fact, 1)]}, [{"sentence": "x", "measure": "risk"}])
    assert checked["reasons"] == [(fact, None)] and "not about this measure" in checked["rejected"][0]["why"]


def test_every_difference_from_the_reference_needs_a_priority(monkeypatch):
    weights = {"value": 90, "risk": 10}  # the reference puts "cheap" first
    explained = run(monkeypatch, model=Model(ORDER), priorities=RISK_FIRST, weights=weights)
    assert explained["reference"]["order"][0] == "cheap" and explained["status"] == "ranked"
    assert [(row["above"], row["below"], row["priority"]) for row in explained["differences"]] == [("safe", "cheap", 1)]
    silent = run(monkeypatch, model=Model(ORDER, priority=None), priorities=RISK_FIRST, weights=weights)
    assert silent["status"] == "for_a_person" and "names no priority for it" in silent["why"][0]


def test_the_first_option_may_not_go_against_a_priority(monkeypatch):
    result = run(monkeypatch, model=Model(("cheap", "safe", "today")), priorities=RISK_FIRST, weights={"value": 90, "risk": 10})
    assert result["status"] == "for_a_person" and result["first"] is None
    assert result["against_priorities"][0]["rival"] == "safe" and "Priority 1 speaks for safe" in result["why"][0]


def test_an_earlier_priority_settles_it(monkeypatch):
    priorities = [*RISK_FIRST, "value: Then save money."]
    assert run(monkeypatch, model=Model(ORDER), priorities=priorities)["status"] == "ranked"
    turned = run(monkeypatch, model=Model(ORDER), priorities=priorities[::-1])
    assert turned["status"] == "for_a_person" and any("Priority 1 speaks for cheap" in why for why in turned["why"])


def test_a_missing_answer_goes_to_a_person(monkeypatch):
    result = run(monkeypatch, model=Model(ORDER, None), priorities=RISK_FIRST)
    assert result["status"] == "for_a_person" and "no usable answer in 2 of 5 runs" in result["why"][0]
    assert run(monkeypatch, model=Model(None), priorities=RISK_FIRST)["status"] == "for_a_person"


def test_two_options_that_the_trial_cannot_tell_apart(monkeypatch):
    twin = {**SAFE, "value": 1.1}
    shown = ("value:safe>today", "value:twin>today", "risk:safe>today", "risk:twin>today")
    result = run(monkeypatch, {"today": TODAY, "safe": SAFE, "twin": twin}, shown, model=Model(("twin", "safe", "today")), priorities=RISK_FIRST)
    assert result["status"] == "too_close" and "no difference between twin and safe" in result["why"][0]


def test_second_and_third_place_may_stay_open(monkeypatch):
    options = {"today": TODAY, "safe": {**SAFE, "value": 4.0}, "cheap": {**CHEAP, "value": 0.1}}
    shown = ("value:safe>today", "value:safe>cheap", "risk:safe>today", "risk:safe>cheap")
    result = run(monkeypatch, options, shown, model=Model(("safe", "cheap", "today")), priorities=RISK_FIRST)
    assert result["reference"]["order"] == ["safe", "today", "cheap"]  # another order of two options that nobody can tell apart
    assert result["status"] == "ranked" and not result["differences"] and result["no_order_between"] == [["cheap", "today"]]
    assert "no difference between cheap and today, so their order means nothing" in as_text(result)


def test_what_speaks_against_the_first_option_is_shown(monkeypatch):
    page = as_text(run(monkeypatch, model=Model(ORDER), priorities=RISK_FIRST))
    assert "What speaks against safe" in page and "cheap is cheaper to run (AI bills and staff time) than safe (2.20 instead of 4.00 USD per enquiry)." in page


def test_a_winner_without_a_valid_reason(monkeypatch):
    wrong = lambda facts: [fact for fact in facts if fact.worse == "safe"][:1]  # noqa: E731
    result = run(monkeypatch, model=Model(ORDER, reasons=wrong), priorities=RISK_FIRST)
    assert result["status"] == "for_a_person" and result["rejected_reasons"] == RUNS
    assert "gives no valid reason for safe" in " ".join(result["why"])


def test_an_order_that_nothing_speaks_for(monkeypatch):
    result = run(monkeypatch, {"today": TODAY, "cheap": CHEAP}, ("value:cheap>today",), model=Model(("today", "cheap")), priorities=["value: Save money."])
    assert result["status"] == "for_a_person" and "Nothing that the trial shows speaks for today against cheap" in result["why"][0]


def test_keeping_today_is_a_result_too(monkeypatch):
    result = run(monkeypatch, {"today": TODAY, "cheap": CHEAP}, ("value:today>cheap", "risk:today>cheap"), model=Model(("today", "cheap")), priorities=RISK_FIRST)
    assert (result["status"], result["first"], result["next_step"]) == ("ranked", "today", "retain_comparator")


# ---------------------------------------------------------------- evidence, tests, and the page


def test_every_reason_carries_its_evidence_and_its_numbers(monkeypatch):
    result = run(monkeypatch, model=Model(ORDER), priorities=RISK_FIRST)
    assert result["reasons"] and all(reason["evidence"]["comparison_id"] and reason["evidence"]["metric"] for reason in result["reasons"])
    risk = next(reason for reason in result["reasons"] if reason["measure"] == "risk" and reason["worse"] == "cheap")
    assert risk["evidence"]["enquiry_ids"] == [f"cheap-{number:03d}" for number in range(12)]  # 3% of 400
    assert "safe makes fewer critical failures than cheap (0.2% instead of 3.0% of the enquiries with a known result). Priority 1. (in 5 of 5 runs)" in as_text(result)
    assert result["changes_a_deployment"] is False and json.dumps(result, allow_nan=False)


def _causes(confirmed=True):
    from evaluator.causes import _cases_sha256
    row = {"group": "cheap", "cause": "reply_changed_data", "name": "The reply differs", "fix_in": "agent", "proposal": "Send only values that the tool returned.",
           "failures": 3, "repeats": True, "read_by_ai": 0, "enquiry_ids": ["E1", "E2", "E3"]}
    report = {"causes": [row], "failures": [{"group": "cheap", "cause": "reply_changed_data", "also": [], "enquiry_id": f"E{n}", "check": "x", "response_id": None, "refs": []} for n in (1, 2, 3)],
              "confirmations": []}
    if confirmed:
        report["confirmations"].append({"group": "cheap", "cause": "reply_changed_data", "decision": "confirmed", "by": "A person",
                                        "cases_sha256": _cases_sha256(report, "cheap", "reply_changed_data")})
    return report


def test_a_confirmed_cause_becomes_a_proposed_test(monkeypatch):
    model = Model(ORDER, ("cheap", "safe", "today"))
    result = run(monkeypatch, model=model, priorities=RISK_FIRST, causes=_causes())
    assert result["retest"]["changes"] == [{"option": "cheap", "change": "Send only values that the tool returned.", "because": "The reply differs",
                                            "failures": 3, "enquiry_ids": ["E1", "E2", "E3"], "confirmed_by": "A person"}]
    assert "Test for cheap: Send only values that the tool returned. (3 failures)" in as_text(result)
    assert run(monkeypatch, model=model, priorities=RISK_FIRST, causes=_causes(confirmed=False))["tests"] == []


def test_the_open_checks_to_review_first(monkeypatch):
    def open_checks(_, values):
        values["today", "safe"]["workflows"]["safe"]["to_check"] = [{"enquiry_id": "safe-001", "could_add": "50"}]
    result = run(monkeypatch, change=open_checks, model=Model(ORDER, ("cheap", "safe", "today")), priorities=RISK_FIRST)
    assert result["retest"]["review_first"]["safe"] == ["safe-001"] and "Review first: 1 enquiries of safe" in as_text(result)


def test_unknown_groups_are_refused(monkeypatch):
    with pytest.raises(ValueError, match="No comparison names the group"):
        ranking.rank(trial(THREE, SHOWN)[0], criteria(), today="nobody")
    with pytest.raises(ValueError, match="Not an alternative"):
        run(monkeypatch, options=["nobody"])


# ---------------------------------------------------------------- the command on a real run


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    folder = tmp_path_factory.mktemp("ranking")
    example = (ROOT / "fields" / "shipping" / "criteria.example.yaml").read_text(encoding="utf-8")
    (folder / "criteria.yaml").write_text(example.replace('- "Fewer serious errors', '- "staff_time: Relieve our staff. Fewer serious errors'), encoding="utf-8")
    return folder, write_run_bundle(folder / "runs", analyze_exports(DEMO, POLICY, {"bootstrap_resamples": 200}), POLICY)


def _command(files, *extra):
    return ranking.main([str(files[1]), "--criteria", str(files[0] / "criteria.yaml"), "--today", "human_baseline", *extra])


def test_the_command_ranks_a_real_run(files, capsys, monkeypatch):
    monkeypatch.setattr(ranking, "RankingReader", lambda *_, **__: Careful())
    monkeypatch.setattr(Careful, "check_ready", lambda self: None, raising=False)
    assert _command(files, "--ollama-model", "stand-in", "--output", str(files[0] / "ranking.json")) == 0
    result, page = json.loads((files[0] / "ranking.json").read_text(encoding="utf-8")), capsys.readouterr().out
    assert {fact["measure"] for fact in result["facts"]} >= {"cost", "staff_time"} and result["prices"] is None
    assert "staff_time" in {reason["measure"] for reason in result["reasons"]}
    assert "cost" not in {reason["measure"] for reason in result["reasons"]}  # running costs have no weight here
    assert result["order"][-1] == "human_baseline" or result["status"] != "ranked"
    assert "human_baseline is cheaper to run" in " ".join(result["against_first"]) or result["order"][0] == "human_baseline"
    assert "used the standard limits" in page and "The data are synthetic." in page and len(result["bundle_sha256"]) == 64


def test_the_command_refuses_other_causes_and_the_code_folder(files, capsys):
    (files[0] / "causes.json").write_text('{"run_id": "another"}', encoding="utf-8")
    with pytest.raises(SystemExit):
        _command(files, "--causes", str(files[0] / "causes.json"))
    assert "another run" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        _command(files, "--output", str(ROOT / "docs" / "ranking.json"))
    assert "holds company data" in capsys.readouterr().err and not (ROOT / "docs" / "ranking.json").exists()


# ---------------------------------------------------------------- the local model


class Chat(RankingReader):
    """The real reader with canned answers instead of Ollama."""

    def __init__(self, *answers):
        super().__init__("qwen2.5:7b-instruct", setup=get_field("shipping"))
        self.answers, self.sent = list(answers), []

    def _ready(self):
        return True

    def _structured_chat(self, message, prompt, schema, *, num_predict, options=None):
        self.sent.append({"message": message, "prompt": prompt, "schema": schema, "options": options})
        return json.dumps(self.answers.pop(0))


def _answer(first=1, better="A", priority=0, order="ABC"):
    """An answer about the three options. Each pair has two facts; the numbers follow the order in which options are shown."""
    return {"pairs": {pair: {"fact": first, "priority": priority, "better": better} for pair in ("A and B", "A and C", "B and C")}, "order": list(order)}


class Careful(Chat):
    """Picks for each pair the first fact on the list and names the better option rightly, unless ``turn`` is set."""

    def __init__(self, turn=False):
        super().__init__()
        self.turn = turn

    def _structured_chat(self, message, prompt, schema, *, num_predict, options=None):
        sent = json.loads(message)
        pairs = {}
        for pair, facts in sent["facts"].items():
            number, fact = next(iter(facts.items()))
            better = fact["fact"][0]
            pairs[pair] = {"fact": int(number), "priority": fact["priority"], "better": better if not self.turn else pair.replace(" and ", "").replace(better, "")}
        self.answers = [{"pairs": pairs, "order": schema["properties"]["order"]["items"]["enum"]}]
        return super()._structured_chat(message, prompt, schema, num_predict=num_predict, options=options)


def test_the_model_gets_each_fact_with_its_weight_and_priority(monkeypatch):
    reader = Careful()
    result = run(monkeypatch, model=reader, priorities=RISK_FIRST)
    sent, schema = json.loads(reader.sent[0]["message"]), reader.sent[0]["schema"]["properties"]["pairs"]["properties"]
    facts = {number: fact for pair in sent["facts"].values() for number, fact in pair.items()}
    assert {(fact["measure"], fact["priority"], fact["weight"]) for fact in facts.values()} == {("Saving per enquiry", 0, "60%"), ("Critical failures", 1, "40%")}
    assert {pair: [int(number) for number in facts] for pair, facts in sent["facts"].items()} == {
        pair: entry["properties"]["fact"]["enum"] for pair, entry in schema.items()}  # a pair can only get a fact about itself
    assert sent["priorities"] == {"1": "Lower risk is worth more to us than a larger saving."} and len(result["runs"]) == RUNS
    assert reader.failures["malformed_schema"] == 0


def test_naming_the_wrong_option_makes_the_reason_invalid(monkeypatch):
    result = run(monkeypatch, model=Careful(turn=True), priorities=RISK_FIRST)
    assert not result["reasons"] and result["rejected_reasons"] == RUNS * 3 and result["status"] != "ranked"
    assert "took the other option" in result["runs"][0]["rejected"][0]["why"]


def test_the_model_sees_letters_and_no_names(monkeypatch):
    reader = Careful()
    run(monkeypatch, model=reader, priorities=RISK_FIRST)
    assert len(reader.sent) == RUNS
    for number, sent in enumerate(reader.sent, 1):
        assert not any(name in sent["message"] + sent["prompt"] for name in ("today", "safe ", "cheap ", "agent_v"))
        assert sent["options"] == {"temperature": 0.7, "seed": number}
    assert reader.run_record()["prompt_version"] == "ranking-1"


@pytest.mark.parametrize("answer", [
    _answer(order="AAB"), _answer(99), _answer(0), _answer(priority=7), {"order": ["A", "B", "C"]}, {**_answer(), "pairs": {}}])
def test_an_answer_outside_the_lists_is_refused(monkeypatch, answer):
    reader = Chat(*[answer] * RUNS)
    assert run(monkeypatch, model=reader, priorities=RISK_FIRST)["status"] == "for_a_person"
    assert reader.failures["malformed_schema"] == RUNS


def _number(measure, turned):
    keys = list(ranking_first())
    return (keys[::-1] if turned else keys).index(measure) + 1


def ranking_first():
    from evaluator.ranking_reader import FIRST
    return FIRST


@pytest.mark.parametrize(("answers", "expected"), [
    ((("risk", "Fewer mistakes"), ("risk", "Fewer mistakes")), "risk"), ((("risk", "Fewer mistakes"), ("value", "Fewer mistakes")), None),
    ((("risk", "Fewer errors"), ("risk", "Fewer errors")), None), ((("none", "Fewer mistakes"), ("none", "Fewer mistakes")), "none")])
def test_a_priority_is_linked_only_when_both_readings_agree(answers, expected):
    reader = Chat(*({"quote": quote, "number": _number(measure, turned)} for turned, (measure, quote) in enumerate(answers)))
    assert reader.link("Fewer mistakes first.") == expected
    assert set(ranking_first()) == {*MEASURES, "none"}


def test_a_company_can_name_the_measure_itself(monkeypatch):
    model = Model(ORDER, link="none")
    result = run(monkeypatch, model=model, priorities=["Risk: Lower risk first.", "Friendly replies."])
    assert [(row["sentence"], row["measure"], row["read_by"]) for row in result["priorities"]] == [
        ("Lower risk first.", "risk", "company"), ("Friendly replies.", None, "ai")]
    assert "not linked to a measure" in as_text(result)


def test_the_usual_reader_still_works_at_temperature_zero(monkeypatch):
    from evaluator.claim_reader import OllamaClaimReader
    sent = []
    reader = OllamaClaimReader("qwen2.5:7b-instruct", setup=get_field("shipping"))
    monkeypatch.setattr(reader, "_post", lambda endpoint, body: sent.append(body) or {"done": True, "message": {"role": "assistant", "content": "{}"}})
    for options in (None, {"temperature": 0.7, "seed": 3}):
        reader._structured_chat("text", "prompt", {"required": []}, num_predict=5, **({"options": options} if options else {}))
    assert [body["options"] for body in sent] == [{"temperature": 0, "num_predict": 5}, {"temperature": 0.7, "num_predict": 5, "seed": 3}]
