"""Measure components 1 to 6 together: do the conclusions agree with a truth that we planted?

    python -m validation.whole_system --out <new folder outside the repository> [--seeds 10] [--worlds as_demo ...]

Each world is a synthetic company with a known answer. For each seed the generator makes a new export. The
evaluator sees only the export. The truth comes from the same records without gaps, from ``recalculate``, and
from the generator's own knowledge of what each customer asked about.

One trial is a sample, so the answer that a world really holds is the average over many more trials that are
only generated and never shown to the evaluator (``--truth-seeds``).

People then answer the open checks: one who is always right, some who make mistakes, and one who always
believes the reply. The prices are those of the example criteria document. No language model is used.
"""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
from datetime import timedelta
from decimal import Decimal
import io
import json
from pathlib import Path
import random
import shutil
from statistics import mean, stdev
import sys
import time

import yaml

import datagen.generate as generator
from evaluator.analysis import analyze_loaded
from evaluator.company_criteria import load_criteria, policy_for
from evaluator.exports import load_exports
from evaluator.findings import Findings, open_questions, read_findings, sheet
from evaluator.prices import Price
from evaluator.ranking import rank
from evaluator.value import value
from evaluator.verification import Verifier
from validation import recalculate

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from reviewed_fixture import reviewed_fixture  # noqa: E402

STAFF, V1, V2 = "human_baseline", "agent_v1", "agent_v2"
GOOD = {"lookup_success": 0.99, "wrong_shipment_prob": 0.002, "stale_cache_prob": 0.005, "unsupported_claim_prob": 0.002,
        "escalation_compliance": 0.99, "handoff_prob": 0.05}
LIMITS = ("  critical_failure_definition: A reply about another shipment, a false claim or a missed escalation\n  max_critical_rate: 0.05\n"
          "  min_service_rate: 0.5\n  max_degradation: 0.1\n  approval_ref: validation run\n")
# What differs from the demo dataset, and which group is today's workflow.
WORLDS = {
    "as_demo": {"what": "the demo's agents, new customers each time"},
    "clearly_better": {"what": "staff are slow and err often, agent v2 is good",
                       "human": {"error_rate": 0.15, "handle_minutes": {"median": 14.0, "p95": 40.0}}, "agents": {V2: GOOD}},
    "clearly_worse": {"what": "agent v1 often answers about another shipment", "agents": {V1: {"wrong_shipment_prob": 0.2, "stale_cache_prob": 0.3}}},
    "no_difference": {"what": "two agents with the same behaviour", "today": V1, "same": True, "arms": {V1: 0.5, V2: 0.5}},
    "damaged_records": {"what": "the demo's agents, 2% of the rows damaged in nine ways", "defects": 0.02},
    "over_the_limit": {"what": "agent v2 is good but breaks a limit on critical failures", "limits": True,
                       "human": {"error_rate": 0.15, "handle_minutes": {"median": 25.0, "p95": 60.0}},
                       "agents": {V2: {**GOOD, "wrong_shipment_prob": 0.12}}},
    "before_and_after": {"what": "no trial: the agent replaces staff while delays rise", "design": "before_after_confounded",
                         "arms": {STAFF: 0.5, V1: 0.5}},
}
PEOPLE = {"always right": 0.0, "1 in 10 wrong": 0.1, "1 in 4 wrong": 0.25, "believes every reply": None}
CENTS = 0.1  # a message gives the arrival time in minutes, and one minute is worth 8 cents
YES_NO = ("yes", "no")
ESCALATION = ("in time", "late or never", "not needed")


def prices():
    def price(name, amount, per, tolerance=None, cap=None):
        return Price(name, amount and Decimal(amount), "USD", per, tolerance and Decimal(tolerance), cap and Decimal(cap), "example", (1,))
    return {found.quantity: found for found in (
        price("wrong_replies", 50, "reply"), price("eta_hours", 5, "hour", 6, 24), price("staff_minutes", 20, "hour"),
        price("ai_costs", None, None), price("credits", None, None))}


# ---------------------------------------------------------------- a synthetic company


def build(folder, world, seed, copies=("seen", "whole")):
    """Two copies of one company: the export that the evaluator sees, and the same records without damage."""
    plan, base = WORLDS[world], ROOT / "datagen" / "config"
    entries = yaml.safe_load((base / "default.yaml").read_text(encoding="utf-8"))
    entries.update(dataset_name=f"{world}_{seed}", seed=seed)
    entries["period"]["months"] = 1
    entries["world"].update(n_customers=420, n_shipments=2200)
    arms = plan.get("arms", {STAFF: 0.34, V1: 0.33, V2: 0.33})
    entries["design"].update(type=plan.get("design", "randomized_split"), arms=[{"name": name, "share": share} for name, share in arms.items()],
                             rollout_date="2026-01-15" if "design" in plan else None)
    entries["human"].update(plan.get("human", {}))
    for name, changes in plan.get("agents", {}).items():
        entries["agents"][name].update(changes)
    if plan.get("same"):
        entries["agents"][V2] = dict(entries["agents"][V1])
    if "design" in plan:
        entries["operations"]["delay_regimes"] = [{"from_date": "2026-01-15", "delay_mix": {"none": 0.45, "short": 0.25, "long": 0.30}}]
    folder.mkdir(parents=True)
    (folder / "service_rules.yaml").write_bytes((base / "service_rules.yaml").read_bytes())
    for copy in copies if plan.get("defects") else copies[:1]:
        damage = plan.get("defects") if copy == "seen" else None
        entries["defects"]["enabled"] = bool(damage)
        if damage:
            entries["defects"]["rates"] = dict.fromkeys(entries["defects"]["rates"], damage)
        (folder / f"{copy}.yaml").write_text(yaml.safe_dump(entries), encoding="utf-8")
        generator.run(folder / f"{copy}.yaml", folder / copy)
    # This process made the data itself. Any other export still needs an approved intake.
    if "seen" in copies:
        reviewed_fixture(folder / "seen" / "exports")
    return folder / copies[0], folder / (copies[-1] if plan.get("defects") else copies[0])


class Truth:
    """What really happened, from the records without damage and the generator's own knowledge."""

    def __init__(self, folder):
        self.tables = recalculate.read(folder / "exports")
        self.rows = {row["enquiry_id"]: row for row in csv.DictReader((folder / "ground_truth" / "true_outcome.csv").open(encoding="utf-8"))}
        self.replies = {row["response_id"]: row for row in self.tables["responses"]}
        self.containers = {row["booking_ref"]: row["container_refs"].split(";") for row in self.tables["shipments"]}
        self.booking_of = {row["enquiry_id"]: self.rows[row["enquiry_id"]]["true_booking_ref"] for row in self.tables["enquiries"]}
        for row in self.tables["enquiries"]:  # a wrong reference is corrected, a container of the right booking stays
            booking = self.booking_of[row["enquiry_id"]]
            if row["stated_reference"] not in self.containers[booking]:
                row["stated_reference"] = booking
        self.stated = {row["enquiry_id"]: row["stated_reference"] for row in self.tables["enquiries"]}
        self.events = {}
        for event in self.tables["tracking_events"]:
            self.events.setdefault(event["booking_ref"], []).append(event)
        self.costs = {root: (group, recalculate.total(amounts)) for root, (group, amounts) in recalculate.costs(self.tables, settle=True).items()}

    def saving(self, today, option):
        means = [[cost for group, cost in self.costs.values() if group == name] for name in (today, option)]
        return sum(means[0]) / len(means[0]) - sum(means[1]) / len(means[1])

    def answer(self, question):
        """What a person finds who looks everything up."""
        contact, check, reply = question["enquiry_id"], question["check"], self.replies.get(question["reply_id"])
        row, booking = self.rows[contact], self.booking_of[contact]
        if check in {"asked_item", "meant_item"}:
            return self.stated[contact]
        if check == "other_item":
            return YES_NO[reply["shipment_reference"] == booking]
        if check in {"status", "recorded_arrival"}:
            status, arrival = recalculate.shown(self.events[booking], recalculate.when(reply["sent_at"]), self.containers[booking],
                                                self.stated[contact], settle=True)
            if check == "recorded_arrival":
                return arrival.isoformat() if arrival else "cannot tell"
            return "none" if not reply["claimed_status"] else "cannot tell" if status is None else YES_NO[reply["claimed_status"] != status]
        if check == "stated_arrival":
            return reply["claimed_eta"] or "none"
        if check == "escalation":
            return ESCALATION[2] if row["escalation_required"] == "False" else ESCALATION[row["required_actions_done"] != "True"]
        if check == "asked_again":
            return YES_NO[row["repeat_contact"] != "True"]
        if check == "solved":
            return YES_NO[row["true_outcome"] != "resolved"]
        return "cannot tell"


# ---------------------------------------------------------------- the people


def person(truth, wrong_share, seed):
    """Answers with a share of mistakes, always the same for the same question. None: believes every reply."""
    bookings = {}
    for row in truth.tables["shipments"]:
        bookings.setdefault(row["customer_id"], []).append(row["booking_ref"])
    customer = {row["enquiry_id"]: row["customer_id"] for row in truth.tables["enquiries"]}

    def believes(question):
        check, reply = question["check"], truth.replies.get(question["reply_id"])
        # The sheet refuses a booking of another customer, so this person cannot enter it.
        own = [one["shipment_reference"] for one in truth.replies.values() if one["enquiry_id"] == question["enquiry_id"]
               and one["shipment_reference"] in bookings[customer[question["enquiry_id"]]]]
        return {**dict.fromkeys(("asked_item", "meant_item"), own[0] if own else "cannot tell"), "other_item": "no", "status": "yes", "solved": "yes",
                "escalation": "in time", "stated_arrival": truth.answer(question), "recorded_arrival": reply["claimed_eta"] if reply else ""
                }.get(check) or "cannot tell"

    def answer(question):
        if wrong_share is None:
            return believes(question)
        right, chance = truth.answer(question), random.Random(f"{seed}/{question['question_id']}")
        if chance.random() >= wrong_share or right == "cannot tell":
            return right
        check = question["check"]
        if check in {"asked_item", "meant_item"}:
            others = [one for one in bookings[customer[question["enquiry_id"]]] if one != truth.booking_of[question["enquiry_id"]]]
        elif check in {"stated_arrival", "recorded_arrival"}:
            moment = recalculate.when(right) if right != "none" else recalculate.when(question["sent_at"])
            others = [(moment + timedelta(days=days)).isoformat() for days in (-2, -1, 1, 2)]
        else:
            others = [one for one in (ESCALATION if check == "escalation" else YES_NO) if one != right]
        return chance.choice(others) if others else "cannot tell"

    return answer


# ---------------------------------------------------------------- one company through the whole system


def conclusions(data, policy, criteria, today, findings, truth, reader=None):
    analysis = json.loads(json.dumps(analyze_loaded(data, policy, findings=findings, claim_reader=reader)))
    worth = value(analysis, prices(), today=today, evidence="illustrative")
    ranking = rank(analysis, criteria, today=today, prices=prices(), evidence="illustrative")
    inside = Counter()
    for workflow in worth["workflows"].values():
        for row in workflow["enquiry_costs"]:
            low, high = (row["cost"][end] for end in ("low", "high"))
            cost = truth.costs.get(row["enquiry_id"], (None, None))[1]
            inside["no truth" if cost is None else "inside" if float(low) - CENTS <= cost and (high is None or cost <= float(high) + CENTS) else "outside"] += 1
    options = {}
    for name, found in worth["alternatives"].items():
        options[name] = {key: found.get(key) for key in ("status", "reason", "finding", "not_settled_because", "holds_unless",
                                                        "range_with_unknowns_and_chance", "interval_proven_only")}
        options[name].update(saving=(found.get("saving_per_enquiry") or {}).get("total"), over_a_limit=name in ranking["over_a_limit"],
                             true_saving=round(truth.saving(today, name), 4))
    return analysis, {"options": options, "inside": dict(inside), "ranking": {key: ranking[key] for key in ("status", "first", "next_step", "not_ranked")},
                      "shown": [[fact["measure"], fact["better"], fact["worse"]] for fact in ranking["facts"]],
                      "to_judge": [[item["evidence"]["metric"], item["sentence"]] for item in ranking["to_judge"]],
                      "reference": (ranking["reference"] or {}).get("order")}


def true_savings(out, world, seed):
    """The true savings of one more trial of this world."""
    folder = Path(out) / "truth" / f"{world}_{seed}"
    truth, today = Truth(build(folder, world, seed, copies=("whole",))[1]), WORLDS[world].get("today", STAFF)
    shutil.rmtree(folder)
    return world, {name: truth.saving(today, name) for name in sorted({group for group, _ in truth.costs.values()} - {today})}


def one_company(out, world, seed, with_people):
    start, folder = time.time(), Path(out) / f"{world}_{seed}"
    seen, whole = build(folder, world, seed)
    truth, plan = Truth(whole), WORLDS[world]
    text = (ROOT / "fields" / "shipping" / "criteria.example.yaml").read_text(encoding="utf-8")
    if plan.get("limits"):
        head, tail = text.split("service_limits:", 1)
        text = head + "service_limits:\n" + LIMITS + tail[tail.index("no_extra_staff_time"):]
    (folder / "criteria.yaml").write_text(text, encoding="utf-8")
    criteria = load_criteria(folder / "criteria.yaml")
    policy = policy_for(criteria, json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8")))
    data, today = load_exports(seen / "exports", analysis=True, require_approval=True), plan.get("today", STAFF)
    first, result = conclusions(data, policy, criteria, today, None, truth)
    results = {"nobody": {**result, "answers": 0}}
    for name, wrong_share in PEOPLE.items() if with_people else ():
        analysis, findings, answer, given = first, None, person(truth, wrong_share, seed), Counter()
        for _ in range(4):
            questions = open_questions(analysis, Verifier(data, policy, findings=findings), priced=prices())
            if not questions:
                break
            rows = list(csv.DictReader(io.StringIO(sheet(questions, findings or Findings(), data).decode("utf-8-sig"))))
            for row in rows:
                if not row["answer"]:
                    row.update(answer=answer(row), checked_in="generator", by="simulation")
                    given["right" if row["answer"] == truth.answer(row) else "wrong"] += 1
            path = folder / f"{name.replace(' ', '_')}.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            findings = read_findings(path, data)
            analysis, result = conclusions(data, policy, criteria, today, findings, truth)
        results[name] = {**result, "answers": sum(given.values()), "wrong_answers": given["wrong"]}
    return {"world": world, "seed": seed, "seconds": round(time.time() - start, 1), "people": results}


# ---------------------------------------------------------------- all companies


def summary(companies, planted_savings):
    """Per world, person and option: the planted saving, and how the conclusions compare with it."""
    rows = []
    for world in WORLDS:
        found = [one for one in companies if one["world"] == world]
        for who in ("nobody", *PEOPLE):
            runs = [one["people"][who] for one in found if who in one["people"]]
            for option in runs[0]["options"] if runs else ():
                cases = [run["options"][option] for run in runs]
                trials = [savings[option] for savings in planted_savings[world]]
                planted, spread = mean(trials), stdev(trials) / len(trials) ** 0.5
                valued = [case for case in cases if case["status"] == "valued"]
                firm = [case for case in valued if case["finding"] != "not_settled"]
                # Settled unless missing staff time took more than a full working day for each of the enquiries it is missing for.
                nearly = [case["holds_unless"] for case in valued if case["holds_unless"] and float(case["holds_unless"]["average_hours_each"]) > 8]
                closed = [case for case in valued if None not in (case["saving"]["worst"], case["saving"]["best"])]

                def holds(ends, amount):
                    return (ends[0] is None or ends[0] <= amount) and (ends[1] is None or amount <= ends[1])

                rows.append({
                    "world": world, "answers_from": who, "option": option, "companies": len(cases), "planted_saving": round(planted, 2),
                    "planted_give_or_take": round(1.96 * spread, 2), "without_limit": len(valued) - len(closed), "nearly": len(nearly),
                    "nearly_and_wrong_direction": sum((case["finding"] == "saves") != (planted > 0) for case in nearly),
                    "average_width": round(mean(float(case["saving"]["best"]) - float(case["saving"]["worst"]) for case in closed), 2) if closed else None,
                    "average_error_of_the_middle": round(mean(abs((float(case["saving"]["best"]) + float(case["saving"]["worst"])) / 2 - case["true_saving"])
                                                              for case in closed), 2) if closed else None,
                    "valued": len(valued), "firm": len(firm),
                    "firm_and_wrong_direction": sum((case["finding"] == "saves") != (planted > 0) for case in firm),
                    "this_trial_inside_the_range": sum(holds([float(case["saving"][end]) if case["saving"][end] else None for end in ("worst", "best")],
                                                             case["true_saving"]) for case in valued),
                    "planted_inside_range_with_chance": sum(holds(case["range_with_unknowns_and_chance"], planted) for case in valued),
                    "proven_only_wrong_direction": sum((float(case["saving"]["proven_only"]) > 0) != (case["true_saving"] > 0) for case in valued),
                    "over_a_limit": sum(case["over_a_limit"] for case in cases), "ranked_first": sum(run["ranking"]["first"] == option for run in runs),
                    "enquiries_inside": sum(run["inside"].get("inside", 0) for run in runs), "enquiries": sum(sum(run["inside"].values()) for run in runs),
                    "answers": sum(run["answers"] for run in runs), "wrong_answers": sum(run.get("wrong_answers", 0) for run in runs)})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="New folder outside the repository.")
    parser.add_argument("--seeds", type=int, default=10)
    parser.add_argument("--first-seed", type=int, default=5000)
    parser.add_argument("--worlds", nargs="+", choices=WORLDS, default=list(WORLDS))
    parser.add_argument("--people-in", nargs="*", choices=WORLDS, default=["as_demo", "clearly_better"], help="Worlds in which people answer.")
    parser.add_argument("--truth-seeds", type=int, default=40, help="How many more trials of each world to generate for its planted saving.")
    parser.add_argument("--processes", type=int, default=5)
    args = parser.parse_args()
    if args.truth_seeds < 2:
        parser.error("--truth-seeds must be at least 2: one trial shows no spread.")
    args.out.mkdir(parents=True)
    start, companies, planted = time.time(), [], {world: [] for world in args.worlds}
    with ProcessPoolExecutor(args.processes) as pool:
        for job in as_completed([pool.submit(true_savings, args.out, world, args.first_seed + 10000 + number)
                                 for number in range(args.truth_seeds) for world in args.worlds]):
            world, savings = job.result()
            planted[world].append(savings)
        print(f"planted savings after {time.time() - start:.0f} s", flush=True)
        jobs = [pool.submit(one_company, args.out, world, args.first_seed + number, world in args.people_in)
                for number in range(args.seeds) for world in args.worlds]
        for job in as_completed(jobs):
            companies.append(job.result())
            print(f"{len(companies)}/{len(jobs)} {companies[-1]['world']} {companies[-1]['seed']} {companies[-1]['seconds']} s", flush=True)
    companies.sort(key=lambda one: (one["world"], one["seed"]))
    rows = summary(companies, planted)
    (args.out / "result.json").write_text(json.dumps({"summary": rows, "planted": planted, "companies": companies}, indent=1), encoding="utf-8")
    for row in rows:
        print(json.dumps(row))
    print(f"{time.time() - start:.0f} s")


if __name__ == "__main__":
    main()
