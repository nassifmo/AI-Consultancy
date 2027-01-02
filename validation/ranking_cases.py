"""Score the ranking on invented trials with a local model.

    python -m validation.ranking_cases develop --ollama-model qwen2.5:7b-instruct

``ranking_cases.json`` holds two parts. ``develop`` is for improving. ``test`` was written and committed before
the model saw it: score it once, and write the result down whatever it is.
"""

import argparse
from collections import Counter
from decimal import Decimal
from itertools import combinations
import json
from pathlib import Path

from evaluator import ranking
from evaluator.company_criteria import CompanyCriteria
from evaluator.ranking_reader import RankingReader
from fields import get_field

CASES = Path(__file__).with_suffix(".json")
SIZE = 400


def criteria(**entries):
    limits = dict(delay_hours=24, escalation_hours=2, follow_up_hours=48, repeat_window_days=7, eta_tolerance_seconds=60,
                  deadline_tolerance_seconds=1)
    return CompanyCriteria(schema_version=1, company="Invented carrier", field="shipping", version="1", limits=limits,
                           critical_failures=["shipment_identity"], **entries)


def trial(options, shown):
    """An analysis with the numbers of an invented trial, and the savings between its options."""
    shown = {tuple(item.replace(">", ":").split(":")) for item in shown}

    def state(measure, first, second):
        return {(measure, first, second): first, (measure, second, first): second}.keys() & shown

    records, values = [], {}
    for first, second in combinations(options, 2):
        metrics = {}
        for measure, column in ranking.MEASURE.items():
            if column.metric is None:
                continue
            numbers = {name: options[name][measure] for name in (first, second)}
            entry = {"coverage": dict.fromkeys(numbers, 1.0), "conclusion": "estimated" if state(measure, first, second) else "not_settled"}
            entry |= ({"assessable_rate": numbers, "unknown_range": {name: [rate, rate] for name, rate in numbers.items()}}
                      if measure in {"risk", "solved"} else {"mean_among_assessable": numbers})
            metrics[column.metric] = entry
        records.append({"comparator": first, "candidate": second, "comparison_id": f"{first}-{second}", "metrics": metrics,
                        "coverage_warnings": [], "validation": {"status": "decision_grade"}, "population_ids": {}})
        saving = Decimal(str(options[second]["value"])) - Decimal(str(options[first]["value"]))
        won = state("value", first, second)
        finding = "not_settled" if not won else "saves" if next(iter(won))[1] == second else "costs_more"
        ends = {"worst": str(saving - Decimal("0.3")), "best": str(saving + Decimal("0.3")), "proven_only": str(saving)}
        values[first, second] = {"currency": "USD", "workflows": {first: {"to_check": []}, second: {"to_check": []}}, "alternatives": {second: {
            "status": "valued", "comparison_id": f"{first}-{second}", "finding": finding, "saving_per_enquiry": {"total": ends}}}}
    episodes = [{"root_enquiry_id": f"{name}-{number:03d}", "customer_id": f"{name}-{number}", "assigned_arm": name, "eligible": True,
                 "initial_failure": number < round(SIZE * numbers["risk"]), "outcome": {"state": "resolved" if number < SIZE * numbers["solved"] else "failed"}}
                for name, numbers in options.items() for number in range(SIZE)]
    return {"comparison_records": records, "episodes": episodes, "cost_ledger": {"currency": "USD"}}, values


def run_case(case, reader):
    analysis, values = trial(case["options"], case["shown"])
    original, ranking.savings = ranking.savings, lambda *_, **__: values
    try:
        return ranking.rank(analysis, criteria(weights=case["weights"], priorities=case["priorities"]), today="today", prices={"example": None},
                            evidence="illustrative", reader=reader)
    finally:
        ranking.savings = original


def score(reader, part):
    """(one row per priority sentence, one row per invented trial), with what was decided and whether it is right."""
    cases, links, results = json.loads(CASES.read_text(encoding="utf-8")), [], []
    for item in cases["links"][part]:
        found = reader.link(item["sentence"])
        links.append({**item, "got": found, "verdict": "open" if found is None else "right" if found == item["measure"] else "wrong"})
    for case in cases["cases"][part]:
        result, expect = run_case(case, reader), case["expect"]
        same = (result["status"], result["first"]) == (expect["status"], expect["first"])
        kind = "right" if same else "wrong winner" if result["status"] == "ranked" else "left to a person"
        results.append({"name": case["name"], "kind": kind, "result": result, "expect": expect})
    return links, results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("part", choices=("develop", "test"))
    parser.add_argument("--ollama-model", default="qwen2.5:7b-instruct")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    reader = RankingReader(args.ollama_model, setup=get_field("shipping"), max_reads=500)
    if problem := reader.check_ready():
        parser.exit(2, problem + "\n")
    linked, results = score(reader, args.part)
    links, totals = Counter(item["verdict"] for item in linked), Counter()
    for item in linked:
        if item["verdict"] != "right":
            print(f"  link {item['verdict']}: {item['sentence']} -> {item['got']}, expected {item['measure']}")
    for one in results:
        result, kind, expect = one["result"], one["kind"], one.pop("expect")
        totals[kind] += 1
        for run in result["runs"]:
            totals["runs"] += 1
            totals["runs with the expected first option"] += bool(run["order"]) and run["order"][0] == expect["first"]
            totals["reasons"] += len(run["reasons"])
            totals["wrong priorities, dropped"] += len(run.get("rejected", ()))
        print(f"  {kind:<17}{one['name']}: {result['status']} {result['first'] or ''} {result.get('first_places') or ''} {' '.join(result['why'])}")
    print("links", dict(links), "| cases", dict(totals), "|", reader.run_record()["failures"], reader.reads, "reads")
    if args.output:
        args.output.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
