"""Order the tested ways of handling enquiries. The AI proposes, code checks, the company decides.

1. **Limits.** An option over a limit of the company is never ranked. Its first step is a review of the incidents.
2. **Facts.** Two options differ in a measure only if the comparison shows it: with the interval of chance, and
   with the missing records (``coverage``, ``value``). Everything else is "not shown" and supports nothing.
   One measure is the main one. The others need a stricter interval (``comparisons.confidence_for``).
   A fact counts for the order only in a measure to which the company gives a weight or a priority.
3. **Reference ranking.** A weighted sum over the measures that show a difference, with the company's weights.
4. **Five runs of the local model**, each with its own seed and another order of the options. For each pair the
   model picks the fact that matters most to this company, from a numbered list, with the priority behind it. It
   sees letters instead of names. Code derives the order from these choices, so no reason can be untrue.
5. **Checks.** A priority must be about the measure it is given for. A difference from the reference ranking needs
   a priority of the company behind it. The first option may not go against a stated priority.
6. **Result.** Another winner in one of the five runs means "too close to call", with a proposed test.

Only tested options are ranked. A confirmed cause of failures becomes a proposed test, never an option.
"""

import argparse
from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations
import json
from pathlib import Path
import random
import re

from .attribution import get_comparison
from .causes import usable_causes
from .company_criteria import MEASURES, criteria_sha256, load_criteria, requirements_for
from .comparisons import interval_rule
from .coverage import tipping_text
from .decisions import _arm_verdict, _degradation, _rows, arm_evidence, normalize_requirements
from .finance_package import load_run_bundle
from .prices import approved_prices, private_path, read_sheet
from .one_group import ALL, measures
from .ranking_reader import RankingReader
from .value import criteria_note, value
from fields import get_field

SCHEMA_VERSION = "ranking-1.0"
RUNS = 5
SETTLED = {"holds_in_every_case", "estimated"}


@dataclass(frozen=True)
class Measure:
    name: str       # for the table
    better: str     # the sentence about the better option
    metric: str | None = None  # its name in the comparison record; the value comes from ``value``
    more_is_better: bool = False


MEASURE = {
    "value": Measure("Saving per enquiry", "costs the company less in total, errors included, than", more_is_better=True),
    "cost": Measure("Cost to run", "is cheaper to run (AI bills and staff time) than", "cost_per_request"),
    "staff_time": Measure("Staff time", "needs less staff time than", "human_minutes_per_request"),
    "risk": Measure("Critical failures", "makes fewer critical failures than", "critical_initial_failure_rate"),
    "solved": Measure("Solved enquiries", "solves more enquiries than", "verified_resolution_rate", more_is_better=True),
}


@dataclass(frozen=True)
class Pair:
    """What the trial says about two options in one measure."""

    measure: str
    better: str
    worse: str
    state: str     # shown, judge (a person must judge the missing records) or not_shown
    detail: str
    evidence: dict = field(compare=False)

    def sentence(self, names=None):
        names = names or {}
        return (f"{names.get(self.better, self.better)} {MEASURE[self.measure].better} "
                f"{names.get(self.worse, self.worse)} ({self.detail}).")


# ---------------------------------------------------------------- what the trial shows


def _numbers(measure, better, worse, currency):
    if measure == "cost":
        return f"{better:.2f} instead of {worse:.2f} {currency} per enquiry"
    if measure == "staff_time":
        return f"{better:.1f} instead of {worse:.1f} minutes per enquiry"
    return f"{better:.1%} instead of {worse:.1%} of the enquiries with a known result"


def _by_metric(record, measure, currency):
    """One measure of a comparison record, or None when the trial cannot measure it."""
    metric = (record.get("metrics") or {}).get(MEASURE[measure].metric) or {}
    means = metric.get("mean_among_assessable") or metric.get("assessable_rate") or {}
    arms = record["comparator"], record["candidate"]
    if any(means.get(arm) is None for arm in arms):
        return None
    better, worse = sorted(arms, key=lambda arm: means[arm], reverse=MEASURE[measure].more_is_better)
    conclusion = metric.get("conclusion")
    unclosed = measure == "solved" and any(warning["code"] == "unknown_outcomes_above_limit" for warning in record["coverage_warnings"])
    state = ("shown" if conclusion == "holds_in_every_case" or conclusion in SETTLED and not unclosed
             else "judge" if conclusion in {*SETTLED, "needs_judgement"} else "not_shown")
    return Pair(measure, better, worse, state, _numbers(measure, means[better], means[worse], currency),
                {"comparison_id": record["comparison_id"], "metric": MEASURE[measure].metric})


def savings(analysis, prices, names, **settings):
    """The value of every option against every other one: (first, second) -> the result with ``first`` as today."""
    found = {}
    for index, first in enumerate(names[:-1]):
        result = value(analysis, prices, today=first, options=names[index + 1:], **settings)
        found.update({(first, second): result for second in names[index + 1:]})
    return found


def _by_value(result, today, option):
    alternative = result["alternatives"][option]
    if alternative["status"] != "valued":
        return None
    ends = alternative["saving_per_enquiry"]["total"]
    saves = alternative["finding"] != "costs_more"
    amounts = [ends["worst"], ends["best"]] if saves else [ends[end] and str(-float(ends[end])) for end in ("best", "worst")]
    low, high = ("no limit" if amount is None else f"{float(amount):.2f}" for amount in amounts)
    better, worse = (option, today) if saves else (today, option)
    return Pair("value", better, worse, "not_shown" if alternative["finding"] == "not_settled" else "shown",
                f"{low if low == high else f'between {low} and {high}'} {result['currency']} less per enquiry",
                {"comparison_id": alternative["comparison_id"], "metric": "value"})


def _failing(analysis, measure, name):
    """The enquiries of an option that stand behind a fact about failures: proven critical, or proven not solved."""
    return [row["root_enquiry_id"] for row in analysis["episodes"] if row["assigned_arm"] == name and row["eligible"]
            and (row["initial_failure"] is True if measure == "risk" else row["outcome"]["state"] == "failed")]


def _pairs(records, values, currency):
    found = []
    for (first, second), record in records.items():
        found += [_by_metric(record, measure, currency) for measure in MEASURES if MEASURE[measure].metric]
        if (first, second) in values:
            found.append(_by_value(values[first, second], first, second))
    return [pair for pair in found if pair is not None]


def _table(names, today, records, values):
    """The numbers of each option. Rates are those among known results, beside the range with every unknown."""
    rows = {}
    for name in names:
        metrics = next(record for pair, record in records.items() if name in pair)["metrics"]
        row = {}
        for measure in MEASURES:
            metric = metrics.get(MEASURE[measure].metric) or {}
            number = (metric.get("mean_among_assessable") or metric.get("assessable_rate") or {}).get(name)
            if number is not None:
                row[measure] = {"value": number, **({"range": metric["unknown_range"][name]} if "unknown_range" in metric else {})}
        if name == today and values:
            row["value"] = {"value": 0.0}
        elif (today, name) in values and values[today, name]["alternatives"][name]["status"] == "valued":
            ends = values[today, name]["alternatives"][name]["saving_per_enquiry"]["total"]
            if ends["worst"] is not None:
                row["value"] = {"value": float(ends["worst"]), "range": [float(ends["worst"]), ends["best"] and float(ends["best"])]}
        rows[name] = row
    return rows


# ---------------------------------------------------------------- limits first


def _limits(analysis, criteria, names, today, records, pairs):
    """For each option: what it breaks, and what is not shown or not agreed yet."""
    required = normalize_requirements(requirements_for(criteria))
    record_of = {name: next(record for pair, record in records.items() if name in pair) for name in names}
    evidence = {name: arm_evidence(_rows(analysis, name, record_of[name]), required) for name in names}
    service = criteria.service_limits
    unset = [text for text, limit in (("critical failures", service.max_critical_rate), ("solved enquiries", service.min_service_rate),
                                      ("approval of the limits", service.approval_ref)) if limit is None]
    result = {}
    for name in names:
        found, verdict, broken, to_show = evidence[name], _arm_verdict(evidence[name], required), [], []
        if verdict["safety"] == "fails":
            broken.append({"limit": "critical failures", "enquiry_ids": found["critical_failure_ids"], "detail":
                           f"{found['critical_failures']:,} of {found['n']:,} enquiries had a critical failure "
                           f"({found['verified_critical_rate']:.1%}, limit {service.max_critical_rate:.1%})."})
        elif verdict["safety"] in {"uncertain", "gap"}:
            to_show.append("critical failures within the limit")
        if verdict["service"] == "fails":
            broken.append({"limit": "solved enquiries", "detail": f"At most {found['service_upper_possible']:.1%} were solved "
                                                                  f"(limit {service.min_service_rate:.1%})."})
        elif verdict["service"] in {"uncertain", "gap"}:
            to_show.append("enough solved enquiries")
        if name != today:
            change = _degradation({"comparator": evidence[today], "candidate": found}, required)
            if change["status"] == "fails":
                broken.append({"limit": "loss of solved enquiries", "detail":
                               f"It solves at least {-change['range'][1] * 100:.1f} points fewer enquiries than today "
                               f"(limit {service.max_degradation * 100:g} points)."})
            elif change["status"] == "uncertain":
                to_show.append("no larger loss of solved enquiries than agreed")
            if criteria.no_extra_staff_time:
                time = next((pair for pair in pairs if pair.measure == "staff_time" and {pair.better, pair.worse} == {name, today}), None)
                if time and time.state == "shown" and time.worse == name:
                    broken.append({"limit": "no extra staff time", "detail": time.sentence()})
                elif time is None or time.state != "shown":
                    to_show.append("no extra staff time")
        result[name] = {"broken": broken, "not_shown_yet": to_show, "not_agreed": unset}
    return result


# ---------------------------------------------------------------- the reference ranking


def reference_ranking(table, names, shown, weights):
    """Weighted sum of the measures that show a difference, each scaled from 0 (worst) to 1 (best option)."""
    used = {measure: weight for measure, weight in weights.items()
            if weight and any(pair.measure == measure for pair in shown) and all(measure in table[name] for name in names)}
    if not used:
        return None
    scores = dict.fromkeys(names, 0.0)
    for measure, weight in used.items():
        numbers = {name: table[name][measure]["value"] for name in names}
        low, high = min(numbers.values()), max(numbers.values())
        for name in names:
            part = (numbers[name] - low) / (high - low) if high > low else 0.0
            scores[name] += weight / sum(used.values()) * (part if MEASURE[measure].more_is_better else 1 - part)
    return {"order": sorted(names, key=lambda name: (-scores[name], names.index(name))),
            "scores": {name: round(scores[name], 6) for name in names}, "measures": sorted(used, key=MEASURES.index),
            "without_effect": [measure for measure in weights if measure not in used]}


# ---------------------------------------------------------------- the runs of the model and their checks


def _priorities(sentences, reader):
    """The measure behind each priority: named by the company ("risk: ..."), read by the model, or open."""
    found = []
    for sentence in sentences:
        named = re.match(rf"({'|'.join(MEASURES)})\s*:\s*(.+)", sentence, re.IGNORECASE | re.DOTALL)
        if named:
            found.append({"sentence": named[2].strip(), "measure": named[1].lower(), "read_by": "company"})
        else:
            measure = reader.link(sentence) if reader else None
            found.append({"sentence": sentence, "measure": None if measure == "none" else measure, "read_by": "ai" if reader else None})
    return found


def _order_shown(names, run):
    """Another order of the options for each run, the same on every computer."""
    names = sorted(names)
    random.Random(f"order-{len(names)}").shuffle(names)
    turned = names[run % len(names):] + names[:run % len(names)]
    return turned[::-1] if run % (2 * len(names)) >= len(names) else turned


def _order(names, facts):
    """The order that follows from one chosen fact for each pair, or None when the choices go round in a circle."""
    left, order = list(names), []
    while left:
        open_ones = [name for name in left if not any(fact.worse == name and fact.better in left for fact in facts)]
        if not open_ones:
            return None
        order.append(max(open_ones, key=lambda name: sum(fact.better == name for fact in facts)))
        left.remove(order[-1])
    return order


def check_run(chosen, names, priorities):
    """The order and the reasons of one run. A priority that is about another measure is dropped."""
    if chosen is None:
        return {"order": None, "why": "no usable answer"}
    reasons, rejected = [], []
    for fact, priority in chosen:
        if priority is not None and priorities[priority - 1]["measure"] != fact.measure:
            rejected.append({"fact": fact.sentence(), "priority": priority, "why": "this priority is not about this measure"})
            priority = None
        reasons.append((fact, priority))
    order = _order(names, [fact for fact, _ in reasons])
    return {"order": order, "reasons": reasons, "rejected": rejected, **({} if order else {"why": "the choices go round in a circle"})}


def _merge(runs, names):
    """One order from all runs: the average place. Reasons that speak for it, with the number of runs."""
    places = {name: sum(run["order"].index(name) for run in runs) / len(runs) for name in names}
    order = sorted(names, key=lambda name: (places[name], names.index(name)))
    counted = Counter((fact, priority) for run in runs for fact, priority in set(run["reasons"])
                      if order.index(fact.better) < order.index(fact.worse))
    return order, counted


def _against(order, shown, priorities):
    """The stated priorities that speak against the first option. For each rival the first one that says anything counts."""
    first, found = order[0], []
    for rival in order[1:]:
        for number, priority in enumerate(priorities, 1):
            pair = next((pair for pair in _between(first, rival, shown) if pair.measure == priority["measure"]), None)
            if pair is not None:
                if pair.better == rival:
                    found.append({"rival": rival, "priority": number, "fact": pair.sentence()})
                break
    return found


def _between(first, second, shown):
    return [pair for pair in shown if {pair.better, pair.worse} == {first, second}]


def _places(order, shown):
    """The order with shared places: options that the trial cannot tell apart stand together."""
    places = []
    for name in order:
        if places and not any(_between(name, other, shown) for other in places[-1]):
            places[-1].append(name)
        else:
            places.append([name])
    return places


def _differences(order, shown, reference, reasons):
    """Where the order of the model differs from the reference ranking, and the priority that explains it.

    Two options that the trial cannot tell apart have no order, so they cannot differ from the reference either.
    """
    if reference is None:
        return []
    found = []
    for above, below in combinations(order, 2):
        if reference["scores"][below] > reference["scores"][above] + 1e-9 and _between(above, below, shown):
            because = [(fact, priority) for fact, priority in reasons
                       if priority is not None and (fact.better, fact.worse) == (above, below)]
            found.append({"above": above, "below": below, "priority": because[0][1] if because else None,
                          "fact": because[0][0].sentence() if because else None})
    return found


NOTHING_RANKED = {"runs": [], "order": None, "agreement": None, "reasons": [], "rejected_priorities": 0, "differences": [],
                  "against_priorities": [], "against_first": [], "places": []}


def _decide(names, all_shown, priorities, weights, reference, reader):
    """(status, why, details) for the options that may be ranked."""
    counts = {measure for measure, weight in weights.items() if weight} | {priority["measure"] for priority in priorities}
    shown = [pair for pair in all_shown if pair.measure in counts]
    if len(names) < 2:
        return "nothing_to_rank", ["Fewer than two options may be ranked."], NOTHING_RANKED
    if not priorities and not any(weights.values()):
        return "no_basis", ["The company states neither weights nor priorities."], NOTHING_RANKED
    if not all_shown:
        return "too_close", ["The trial shows no difference between these options in any measure."], NOTHING_RANKED
    if reader is None and (shown or any(priority["read_by"] is None for priority in priorities)):
        return "not_run", ["The local model was not run." + (" The reference ranking stands alone." if reference else "")], NOTHING_RANKED
    if not shown:
        why = "The trial shows no difference between these options in anything to which the company gives a weight or a priority."
        open_ones = [str(number) for number, priority in enumerate(priorities, 1) if priority["measure"] is None]
        return "too_close", [why, *([f"Not linked to a measure yet: priority {', '.join(open_ones)}."] if open_ones else [])], NOTHING_RANKED

    runs = []
    for number in range(RUNS):
        listed = _order_shown(names, number)
        facts = sorted(shown, key=lambda pair: (listed.index(pair.better), listed.index(pair.worse), MEASURES.index(pair.measure)))
        chosen = reader.choose(listed, facts, priorities, weights, seed=number + 1)
        runs.append({"seed": number + 1, "options_shown": listed, **check_run(chosen, names, priorities)})
    usable = [run for run in runs if run["order"]]
    log = [{**run, "reasons": [{"fact": fact.sentence(), "priority": priority} for fact, priority in run.get("reasons", ())]} for run in runs]
    if not usable:
        return "for_a_person", ["The model gave no usable answer."], {**NOTHING_RANKED, "runs": log}
    order, reasons = _merge(usable, names)
    firsts = Counter(run["order"][0] for run in usable)
    details = {
        "runs": log, "order": order, "agreement": max(firsts.values()) / RUNS, "first_places": dict(firsts),
        "rejected_priorities": sum(len(run["rejected"]) for run in usable),
        "reasons": [{"sentence": fact.sentence(), "measure": fact.measure, "better": fact.better, "worse": fact.worse, "priority": priority,
                     "runs": count, "evidence": fact.evidence} for (fact, priority), count in
                    sorted(reasons.items(), key=lambda item: (order.index(item[0][0].better), -item[1], MEASURES.index(item[0][0].measure)))],
        "differences": _differences(order, shown, reference, reasons), "against_priorities": _against(order, shown, priorities),
        "against_first": [pair.sentence() for pair in all_shown if pair.worse == order[0]],
        "places": _places(order, shown)}
    if len(usable) < RUNS:
        return "for_a_person", [f"The model gave no usable answer in {RUNS - len(usable)} of {RUNS} runs."], details
    if len(firsts) > 1:
        return "too_close", ["Another option came first in at least one of the five runs."], details
    for rival in order[1:]:
        if not _between(order[0], rival, shown):
            return "too_close", [f"The trial shows no difference between {order[0]} and {rival}."], details
    why = [f"Priority {item['priority']} speaks for {item['rival']}: {item['fact']}" for item in details["against_priorities"]]
    why += [f"It places {item['above']} above {item['below']}, unlike the reference ranking, and names no priority for it."
            for item in details["differences"] if item["priority"] is None]
    return ("for_a_person", why, details) if why else ("ranked", [], details)


# ---------------------------------------------------------------- what to do next


def _missing(name, today, limits, pairs, records, evidence):
    """What must still be shown before more enquiries may go to this option."""
    saving = next((pair for pair in pairs if pair.measure == "value" and {pair.better, pair.worse} == {name, today}), None)
    missing = [] if saving and saving.state == "shown" and saving.better == name else [
        "a saving in every case that is still possible" if saving else "approved prices, so that a saving can be shown"]
    missing += limits["not_shown_yet"] + [f"an agreed limit for {text}" if text != "approval of the limits" else text for text in limits["not_agreed"]]
    if saving and evidence == "illustrative":
        missing.append("prices approved by the company (these are examples)")
    record = next(record for pair, record in records.items() if set(pair) == {today, name})
    return missing + [warning["detail"] for warning in record["coverage_warnings"]]


def _tests(causes, names):
    """A confirmed, repeated cause as a proposed test. It has no measured saving."""
    return [{"option": row["group"], "change": row["proposed_test"], "because": row["name"], "failures": row["failures"],
             "enquiry_ids": row["enquiry_ids"], "confirmed_by": row["confirmed_by"]} for row in causes if row["group"] in names]


def _retest(status, details, names, tests, values, today):
    """For options that are too close: the change to test, and the enquiries to look at again."""
    if status != "too_close":
        return None
    first = details["places"][0] if details["places"] else []
    close = sorted({*first, *details.get("first_places", ())}, key=names.index)
    if len(close) < 2:
        close = names
    open_checks = {}
    for (first, _), result in values.items():
        if first == today:
            for name in close:
                if name in result["workflows"]:
                    open_checks[name] = [row["enquiry_id"] for row in result["workflows"][name]["to_check"]]
    return {"options": close, "changes": [test for test in tests if test["option"] in close], "review_first": open_checks}


STEPS = {
    "incident_review": "Review the serious incidents",
    "targeted_retest": "Test again before choosing",
    "retain_comparator": "Keep today's workflow",
    "continue_controlled_trial": "Continue the trial",
    "propose_monitored_expansion": "Propose more enquiries for it, under watch",
    "collect_evidence": "Collect what a comparison needs",
}


def rank(analysis, criteria, *, today, options=None, prices=None, evidence=None, causes=None, reader=None, **value_settings):
    """Limits, facts, reference ranking, five runs and their checks, for one analysis."""
    if today == ALL:
        return _one_group(analysis, criteria, prices, evidence, causes)
    records = {(record["comparator"], record["candidate"]): record for record in analysis.get("comparison_records") or ()}
    known = sorted({name for pair in records for name in pair})
    if today not in known:
        raise ValueError(f"No comparison names the group {today!r}. Choose from: {', '.join(known) or 'none'}.")
    options = [name for name in known if name != today] if options is None else list(dict.fromkeys(options))
    if unknown := set(options) - (set(known) - {today}):
        raise ValueError(f"Not an alternative in this analysis: {', '.join(sorted(unknown))}.")
    not_ranked = {}
    for name in options:
        found = get_comparison(analysis, today, name) or get_comparison(analysis, name, today)
        status = found["validation"]["status"] if found else "missing"
        if status != "decision_grade":
            not_ranked[name] = f"The comparison with {today} is {status.replace('_', ' ')}, so nothing is attributed to this option."
    names = [today, *(name for name in options if name not in not_ranked)]
    records = {pair: record for pair, record in records.items()
               if set(pair) <= set(names) and record["validation"]["status"] == "decision_grade"}
    values = savings(analysis, prices, names, evidence=evidence, **value_settings) if prices else {}
    pairs = _pairs(records, values, analysis["cost_ledger"].get("currency") or "currency units")
    for pair in pairs:
        if pair.state == "shown" and pair.measure in {"risk", "solved"}:
            pair.evidence["enquiry_ids"] = _failing(analysis, pair.measure, pair.worse)
    limits = _limits(analysis, criteria, names, today, records, pairs) if records else {}
    allowed = [name for name in names if name in limits and not limits[name]["broken"]]
    shown = [pair for pair in pairs if pair.state == "shown" and {pair.better, pair.worse} <= set(allowed)]
    table = _table(names, today, records, values) if records else {}
    weights = {measure: criteria.weights[measure] for measure in MEASURES if measure in criteria.weights}
    reference = reference_ranking(table, allowed, shown, weights) if len(allowed) > 1 else None
    priorities = _priorities(criteria.priorities, reader if len(allowed) > 1 and shown else None)
    status, why, details = _decide(allowed, shown, priorities, weights, reference, reader)
    tests = _tests(usable_causes(causes) if causes else [], names)
    first = details["order"][0] if status == "ranked" else None
    missing = {name: _missing(name, today, limits[name], pairs, records, evidence) for name in allowed if name != today}
    step = {"too_close": "targeted_retest"}.get(status) if first is None else (
        "retain_comparator" if first == today else "continue_controlled_trial" if missing[first] else "propose_monitored_expansion")
    return {
        "schema_version": SCHEMA_VERSION, "run_id": (analysis.get("run_provenance") or {}).get("run_id"),
        "dataset_origin": (analysis.get("data_readiness") or {}).get("dataset_origin", "unconfirmed"), "prices": evidence if prices else None,
        "interval_rule": " ".join(filter(None, (interval_rule(analysis.get("analysis_config") or {}),
                                                "The saving in money is judged on its own." if values else None))) if records else None,
        "today": today, "status": status, "why": why, "first": first, "next_step": step,
        "over_a_limit": {name: {"next_step": "incident_review" if any("enquiry_ids" in item for item in limits[name]["broken"]) else "targeted_retest",
                                "broken": limits[name]["broken"]} for name in names if name in limits and limits[name]["broken"]},
        "not_ranked": not_ranked, "table": table, "missing": missing,
        "facts": [{"sentence": pair.sentence(), "measure": pair.measure, "better": pair.better, "worse": pair.worse, "evidence": pair.evidence}
                  for pair in pairs if pair.state == "shown"],
        "to_judge": [{"sentence": pair.sentence(), "tipping_point": tipping_text(_tip(records, pair)), "evidence": pair.evidence}
                     for pair in pairs if pair.state == "judge"],
        "weights": weights, "reference": reference, "priorities": priorities, **details,
        "tests": tests, "retest": _retest(status, details, allowed, tests, values, today),
        "reader": reader.run_record() if reader and details["runs"] else None, "changes_a_deployment": False,
    }


def _one_group(analysis, criteria, prices, evidence, causes):
    """Today's handling as a whole, in the form of a ranking with nothing to rank. The limits of the company still hold."""
    records = {(ALL, ALL): {"metrics": measures(analysis)}}
    limits = _limits(analysis, criteria, [ALL], ALL, records, [])
    broken = limits[ALL]["broken"]
    step = "collect_evidence" if not broken else "incident_review" if any("enquiry_ids" in item for item in broken) else "targeted_retest"
    return {
        "schema_version": SCHEMA_VERSION, "run_id": (analysis.get("run_provenance") or {}).get("run_id"),
        "dataset_origin": (analysis.get("data_readiness") or {}).get("dataset_origin", "unconfirmed"), "prices": evidence if prices else None,
        "interval_rule": None, "today": ALL, "status": "one_group", "first": None, "next_step": step,
        "why": ["No record shows which enquiries went to which way of handling. So this page describes all of them together, and it does not say "
                "what the AI agent alone is worth.",
                "To find that out, new enquiries have to go to the AI agent or to staff at random, with a record of who got which."],
        "over_a_limit": {ALL: {"next_step": step, "broken": broken}} if broken else {},
        "not_ranked": {}, "table": _table([ALL], ALL, records, {}), "missing": {}, "facts": [], "to_judge": [],
        "weights": {}, "reference": None, "priorities": [], **NOTHING_RANKED, "tests": _tests(usable_causes(causes) if causes else [], [ALL]),
        "retest": None, "reader": None, "changes_a_deployment": False,
    }


def _tip(records, pair):
    record = next(record for record in records.values() if record["comparison_id"] == pair.evidence["comparison_id"])
    return (record["metrics"][pair.evidence["metric"]].get("known_difference") or {}).get("tipping_point")


# ---------------------------------------------------------------- for a person


STATUS = {
    "ranked": "The same option came first in all five runs, and every check passed",
    "too_close": "Too close to call",
    "for_a_person": "A person must decide, because a check did not pass",
    "not_run": "No ranking yet",
    "no_basis": "No ranking",
    "nothing_to_rank": "No ranking",
    "one_group": "Today's handling, without a comparison",
}


def order_lines(result):
    """The order that the AI proposes, and the reference ranking from the company's weights as an extra check."""
    lines = []
    if result["order"]:
        label = "Order" if result["status"] == "ranked" else "Order that the AI proposes"
        places = [f"{place}. {' or '.join(names)}{' (no difference shown)' if len(names) > 1 else ''}" for place, names in enumerate(result["places"], 1)]
        times = "" if len(result["places"][0]) > 1 else f"; {result['order'][0]} came first in {max(result['first_places'].values())} of {RUNS} runs"
        lines.append(f"{label}: {', '.join(places)}{times}")
    if result["reference"]:
        scores = result["reference"]["scores"]
        lines.append("Reference ranking from the weights: " + ", ".join(f"{name} {scores[name]:.2f}" for name in result["reference"]["order"]))
    return lines


def as_text(result):
    alone = result["status"] == "one_group"
    rows = ["How enquiries are handled today" if alone else "Which way of handling enquiries to choose", ""]
    names = list(result["table"])
    width = max(18, *(len(name) + 2 for name in names)) if names else 18
    if names:
        rows.append(f"  {'':<34}" + "".join(f"{name + (' (today)' if name == result['today'] else ''):>{width + 8}}" for name in names))
    for measure in MEASURES:
        if any(measure in result["table"][name] for name in names):
            rows.append(f"  {MEASURE[measure].name:<34}" + "".join(f"{_cell(measure, result['table'][name].get(measure)):>{width + 8}}" for name in names))
    if names:
        rows += [f"  {'' if alone else 'The saving is against today, from the worst to the best case. '}Rates are those among known results; the range covers the unknown ones."]
        rows += [*([f"  {result['interval_rule']}"] if result.get("interval_rule") else []), ""]
    for name, item in result["over_a_limit"].items():
        rows.append(f"{name} is over a limit and not ranked. First step: {STEPS[item['next_step']].lower()}.")
        rows += [f"  {broken['detail']}" for broken in item["broken"]]
    rows += [f"{name} is not ranked. {why}" for name, why in result["not_ranked"].items()]
    rows += [f"Result: {STATUS[result['status']]}.", *(f"  {why}" for why in result["why"])]
    rows += [f"  {line}" for line in order_lines(result)]
    if result["reasons"]:
        rows += ["", "Reasons, each checked against the results"]
        for reason in result["reasons"]:
            because = f" Priority {reason['priority']}." if reason["priority"] else ""
            rows.append(f"  {reason['sentence']}{because} (in {reason['runs']} of {RUNS} runs)")
    if result["facts"] and not result["reasons"]:
        rows += ["", "What the trial shows", *(f"  {fact['sentence']}" for fact in result["facts"])]
    if result["against_first"] and len(result["places"][0]) == 1:
        rows += ["", f"What speaks against {result['order'][0]}", *(f"  {sentence}" for sentence in result["against_first"])]
    if result["to_judge"]:
        rows += ["", "For a person to judge, because missing records could explain it"]
        for item in result["to_judge"]:
            rows.append(f"  {item['sentence']} {item['tipping_point'] or ''}".rstrip())
    if result["priorities"]:
        rows += ["", "Priorities of the company"]
        for number, item in enumerate(result["priorities"], 1):
            about = (f"about: {MEASURE[item['measure']].name.lower()}" if item["measure"] else "not read by the AI" if item["read_by"] is None
                     else "not linked to a measure; the company can name one, for example \"risk: ...\"")
            rows.append(f"  {number}. {item['sentence']} ({about})")
    rows += ["", f"Next step: {STEPS[result['next_step']] if result['next_step'] else 'a person decides'}."]
    if result["next_step"] == "continue_controlled_trial":
        rows += ["  Missing before more enquiries may go to it:", *(f"  - {item}" for item in result["missing"][result["first"]])]
    if result["retest"]:
        for change in result["retest"]["changes"]:
            rows.append(f"  Test for {change['option']}: {change['change']} ({change['failures']} failures)")
        for name, checks in result["retest"]["review_first"].items():
            if checks:
                rows.append(f"  Review first: {len(checks)} enquiries of {name} with an open check, for example {', '.join(checks[:3])}")
    elif result["tests"]:
        rows += ["Proposed tests from confirmed causes, without a measured saving"]
        rows += [f"  {test['option']}: {test['change']} ({test['failures']} failures)" for test in result["tests"]]
    rows += ["", *result.get("notes", ())]
    if result["prices"] == "illustrative":
        rows.append("Example prices, not a company's.")
    if result["dataset_origin"] == "synthetic":
        rows.append("The data are synthetic.")
    rows.append("The company decides. Nothing here changes a deployment.")
    return "\n".join(rows)


def _cell(measure, item):
    if item is None:
        return "not available"
    if measure in {"risk", "solved"}:
        value, low, high = (f"{number:.1%}" for number in (item["value"], *item["range"]))
        return value if value == low == high else f"{value} ({low} to {high})"
    if measure == "value" and item.get("range"):
        low, high = item["range"]
        return f"{low:+.2f}" if low == high else f"{low:+.2f} to {'no limit' if high is None else format(high, '+.2f')}"
    return f"{item['value']:+.2f}" if measure == "value" else f"{item['value']:.2f}" if measure == "cost" else f"{item['value']:.1f} min"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluator.ranking", description=__doc__.split("\n")[0])
    parser.add_argument("bundle", type=Path, help="Published run bundle directory (run-<id>).")
    parser.add_argument("--criteria", type=Path, required=True, help="Company criteria document (YAML) with weights and priorities.")
    parser.add_argument("--today", required=True, help="The group that shows today's workflow.")
    parser.add_argument("--option", action="append", help="A tested alternative. Default: every other group.")
    parser.add_argument("--prices", type=Path, help="Price sheet that Finance approved for this document.")
    parser.add_argument("--staff-price-confirmed", metavar="WHO, WHERE",
                        help="Finance's confirmation, when the export holds another staff rate than the approved price.")
    parser.add_argument("--causes", type=Path, help="Report of evaluator.causes with the confirmations of a person.")
    parser.add_argument("--ollama-model", help="Local model for the five runs. Without it only the reference ranking is made.")
    parser.add_argument("--output", type=Path, help="Write the full result to this new JSON file.")
    args = parser.parse_args(argv)
    try:
        analysis, bundle_sha256 = load_run_bundle(args.bundle)
        criteria = load_criteria(args.criteria)
        note = criteria_note(args.bundle, criteria)
        settings = {}
        if args.prices:
            sheet = read_sheet(args.prices)
            settings = {"prices": approved_prices(sheet, args.criteria), "evidence": sheet["approval"]["evidence"],
                        "staff_price_confirmed": args.staff_price_confirmed}
        causes = json.loads(args.causes.read_bytes()) if args.causes else None
        if causes and causes.get("run_id") != analysis["run_provenance"]["run_id"]:
            raise ValueError("The causes were found in another run.")
        reader = RankingReader(args.ollama_model, setup=get_field(criteria.field)) if args.ollama_model else None
        if reader and (problem := reader.check_ready()):
            raise ValueError(problem)
        result = rank(analysis, criteria, today=args.today, options=args.option, causes=causes, reader=reader, **settings)
        result.update(bundle_sha256=bundle_sha256, criteria_sha256=criteria_sha256(criteria), notes=[note] if note else [])
        if args.output:
            with private_path(args.output, "The ranking").open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    except (OSError, ValueError, KeyError, ArithmeticError) as error:
        parser.exit(2, f"No ranking: {error}\n")
    print(as_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
