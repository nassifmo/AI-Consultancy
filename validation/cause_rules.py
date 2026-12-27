"""Measure the cause rules on a synthetic export with many planted faults.

    python -m validation.cause_rules --out <new folder outside the repository>

The generator plants four faults in the agent: another shipment from the lookup, old data, a changed
arrival time and a missing escalation. It knows which one it planted. The evaluator and the rules only
see the export. ``wrong`` is a cause that was not planted. ``open`` is left to a person.
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import tempfile
import time

import yaml

import datagen.generate as generator
from datagen.generator.state import known_state_at
from evaluator.analysis import analyze_exports
from evaluator.causes import find_causes
from evaluator.exports import load_exports

sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))
from reviewed_fixture import reviewed_fixture  # noqa: E402

SEED = 2027
FAULTS = {"lookup_success": 0.95, "wrong_shipment_prob": 0.15, "stale_cache_prob": 0.35, "unsupported_claim_prob": 0.15,
          "escalation_compliance": 0.5, "handoff_prob": 0.1}


def build(folder, *, seed=SEED, customers=300, shipments=1500):
    """Write the export and return the generator's own objects."""
    config = Path(generator.__file__).with_name("config") / "default.yaml"
    entries = yaml.safe_load(config.read_text(encoding="utf-8"))
    entries.update(dataset_name="planted_faults", seed=seed)
    entries["period"]["months"], entries["defects"]["enabled"] = 1, False
    entries["world"].update(n_customers=customers, n_shipments=shipments)
    entries["design"].update(type="randomized_split", rollout_date=None, arms=[
        {"name": "agent_v1", "share": 0.5}, {"name": "agent_v2", "share": 0.5}])
    for agent in entries["agents"].values():
        agent.update(FAULTS)
    path = folder / "default.yaml"
    path.write_text(yaml.safe_dump(entries), encoding="utf-8")
    rules = config.with_name("service_rules.yaml")
    (folder / rules.name).write_bytes(rules.read_bytes())
    kept, original = [], generator.generate_all
    try:
        generator.generate_all = lambda *args: kept.append(original(*args)) or kept[-1]
        generator.run(path, folder / "data")
    finally:
        generator.generate_all = original
    # This process made the data itself. Any other export still needs an approved intake.
    reviewed_fixture(folder / "data" / "exports")
    return kept[0]


def planted(generated):
    """For each enquiry: the planted causes by kind of failure, from the generator's own state."""
    world, truths = generated.world, {truth.enquiry.enquiry_id: truth for truth in generated.handled.truths}
    delay = generated.rules.escalation.escalate_if_delay_hours
    result = {}
    for run in generated.handled.agent_runs:
        enquiry = run["_enq"]
        truth, answer = truths[enquiry.enquiry_id], truths[enquiry.enquiry_id].first_answer
        if run["handoff_flag"] or answer is None:
            result[enquiry.enquiry_id] = {"escalation": {"staff_escalated_late"}}
            continue
        # The item that the customer wrote. If they wrote the wrong one, the agent did not cause that.
        right = next(item for item in world.shipments if enquiry.stated_reference in {
            item.booking_ref, item.bl_ref, *item.container_refs})
        if answer.linked is not right:
            result[enquiry.enquiry_id] = dict.fromkeys(("wrong_reply", "arrival_time", "escalation"), {"other_item_found"})
            continue
        taken = next(step["snapshot_time"] for step in run["steps"] if step["tool_name"] == "get_tracking_status")
        events = world.events_for(right.booking_ref)
        received, current = known_state_at(events, taken), known_state_at(events, run["ended_at"])
        changed, old = answer.claimed_eta != received.eta, truth.stale_snapshot_used
        late = lambda eta: eta is not None and (eta - right.planned_arrival).total_seconds() > delay * 3600
        result[enquiry.enquiry_id] = {
            "wrong_reply": {"old_data"} if old and received.status != current.status else {"check_evaluator"},
            "arrival_time": ({"reply_changed_data"} if changed else {"old_data"} if old and received.eta != current.eta
                             else {"check_evaluator"}),
            "escalation": ({"reply_changed_data"} if late(received.eta) and not late(answer.claimed_eta)
                           else {"escalation_not_tried"} if late(received.eta)
                           else {"old_data"} if late(current.eta) else {"delay_after_reply"}),
        }
    return result


def measure(folder, **options):
    generated = build(folder, **options)
    exports = folder / "data" / "exports"
    policy = json.loads((Path(__file__).parents[1] / "evaluator" / "policy.json").read_text(encoding="utf-8"))
    analysis = analyze_exports(exports, policy, {"bootstrap_resamples": 100})
    report = find_causes(analysis, load_exports(exports, analysis=True), policy, eta_tolerance_hours=6)
    truth, table, wrong = planted(generated), defaultdict(Counter), []
    for failure in report["failures"]:
        contact = failure["finding"].split(":")[0]
        if contact.startswith("RSP"):
            contact = next(ref.split("#")[1] for ref in enquiry_refs(analysis, contact))
        want = truth.get(contact, {}).get(failure["kind"])
        if want is None or "A person wrote" in failure["why"]:
            table["not planted: staff replies, open cases, repeat contacts"][failure["cause"] or "open"] += 1
            continue
        (cause,) = want
        # No planted fault: a person must look. Both causes of that kind say so.
        found = "check_evaluator" if failure["cause"] == "data_conflict" else failure["cause"]
        verdict = "open" if found is None else "right" if found == cause else "wrong"
        table[cause][verdict] += 1
        if verdict != "right":
            wrong.append({**failure, "planted": cause})
    return {"seed": options.get("seed", SEED), "table": {key: dict(value) for key, value in table.items()}, "not_right": wrong}


def enquiry_refs(analysis, response_id):
    for row in analysis["enquiries"]:
        for reply in ((row.get("checkpoint_result") or {}).get("verification") or {}).get("replies", ()):
            if reply["response_id"] == response_id:
                return [ref for ref in reply["refs"] if ref.startswith("enquiries.csv#")]
    return []


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--out", type=Path, help="Keep the dataset and the result in this new folder.")
    args = parser.parse_args()
    start = time.time()
    with tempfile.TemporaryDirectory() as temporary:
        folder = args.out or Path(temporary)
        folder.mkdir(parents=True, exist_ok=args.out is None)
        result = measure(folder, seed=args.seed)
        if args.out:
            (folder / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    for cause, counts in sorted(result["table"].items()):
        print(f"{cause:<60}{counts}")
    print(f"{time.time() - start:.0f} s")


if __name__ == "__main__":
    main()
