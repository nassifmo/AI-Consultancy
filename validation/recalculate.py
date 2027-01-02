"""Calculate the cost of every enquiry a second time, straight from the export files.

    python -m validation.recalculate <export folder> <value.json of the same export>

This file uses nothing of the evaluator. It holds its own, much simpler reading of the rules: only what
the records prove, first come first served, and no answer where a record is missing. The prices are those
of the example criteria document. ``value.json`` comes from ``python -m evaluator ... --recommend``.
"""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta
import json
from pathlib import Path

WRONG_REPLY, PER_HOUR, FREE_HOURS, MOST_HOURS, STAFF_HOUR = 50, 5, 6, 24, 20
FOLLOW_UP = timedelta(days=7)
STATUS = {"CONF": "booked", "GTIN": "gated_in", "LOAD": "loaded", "DEPA": "departed", "ARRI": "arrived", "DISC": "discharged",
          "RELS": "released", "GTOT": "gated_out"}
ORDER = list(STATUS.values())
LINES = ("ai_costs", "staff_minutes", "wrong_replies", "eta_hours")
PRICE = {"ai_costs": 1, "staff_minutes": STAFF_HOUR / 60, "wrong_replies": WRONG_REPLY, "eta_hours": PER_HOUR}


def read(folder):
    tables = {path.stem: list(csv.DictReader(path.open(encoding="utf-8"))) for path in Path(folder).glob("*.csv")}
    return {**tables, **{path.stem: json.loads(path.read_text(encoding="utf-8")) for path in Path(folder).glob("*.json")}}


def when(value):
    return value if isinstance(value, datetime) or not value else datetime.fromisoformat(value)


def compared(tables):
    """The enquiries of the study with full follow-up: enquiry -> (group, contacts, end of the follow-up)."""
    start, end = (when(text) for text in tables["export_metadata"]["study_period"])
    cutoff, contacts = when(tables["export_metadata"]["data_cutoff"]), defaultdict(list)
    for row in tables["enquiries"]:
        contacts[row["root_enquiry_id"]].append(row)
    result = {}
    for row in tables["enquiries"]:
        until = when(row["received_at"]) + FOLLOW_UP
        if (row["enquiry_id"] == row["root_enquiry_id"] and row["enquiry_type"] in {"status", "delay"}
                and start <= when(row["received_at"]) < end and until <= cutoff):
            result[row["enquiry_id"]] = (row["assigned_arm"], [one for one in contacts[row["enquiry_id"]]
                                                              if when(one["received_at"]) <= until], until)
    return result


def paid(tables, enquiries):
    """AI costs and staff minutes of each enquiry."""
    owner = {one["enquiry_id"]: root for root, (_, rows, _) in enquiries.items() for one in rows}
    result = {root: Counter() for root in enquiries}
    for row in tables["agent_work"]:
        root = owner.get(row["enquiry_id"])
        if root and when(row["closed_at"]) <= enquiries[root][2]:
            result[root]["staff_minutes"] += float(row["active_seconds"]) / 60
    rate = {(row["period"], row["line_item"]): float(row["amount"]) / float(row["quantity"])
            for row in tables["ai_invoice"] if float(row["quantity"])}
    for run in tables["agent_runs"]:
        root, month = owner.get(run["enquiry_id"]), when(run["started_at"]).strftime("%Y-%m")
        if root and when(run["ended_at"]) <= enquiries[root][2]:
            used = {"voice_minutes": (run["voice_seconds"] or 0) / 60, "llm_tokens_in": run["tokens_in"], "llm_tokens_out": run["tokens_out"], "runs": 1}
            result[root]["ai_costs"] += sum(amount * rate.get((month, item), 0) for item, amount in used.items())
    # Fees and the running costs that the company states: equal shares for the new AI requests of the month.
    stated, share = tables["cost_parameters"], Counter()
    for row in tables["enquiries"]:
        if row["enquiry_id"] == row["root_enquiry_id"] and row["assigned_arm"] != "human_baseline":
            share[when(row["received_at"]).strftime("%Y-%m")] += 1
    for root, (group, rows, _) in enquiries.items():
        month = when(rows[0]["received_at"]).strftime("%Y-%m")
        if group != "human_baseline":
            whole = rate[month, "platform_fee"] + stated["maintenance_month"] + stated["setup_cost"] / stated["amortization_months"]
            result[root]["ai_costs"] += whole / share[month]
    return result


def latest(done):
    last = max(done, key=lambda event: (when(event["event_datetime"]), ORDER.index(STATUS[event["event_type_code"]])), default=None)
    return last and STATUS[last["event_type_code"]]


def shown(events, moment, containers, asked, settle=False):
    """The status and the arrival time that the tracking records held at a moment.

    A customer who names a container asks about that container. A booking has a status when all its containers
    agree. With ``settle`` the newest event decides where they do not, as the generator of the data does.
    """
    seen = [event for event in events if when(event["event_created_datetime"]) <= moment]
    done = [event for event in seen if event["classifier"] == "ACT" and event["event_type_code"] in STATUS]
    states = {latest([event for event in done if event["container_ref"] in {None, "", one}])
              for one in ([asked] if asked in containers else containers)}
    status = states.pop() if len(states) == 1 else latest(done) if settle else None
    arrivals = [event for event in seen if (event["event_type"], event["event_type_code"]) == ("TRANSPORT", "ARRI")]
    for kind in ("ACT", "EST", "PLN"):
        if found := [event for event in arrivals if event["classifier"] == kind]:
            newest = max(found, key=lambda event: when(event["event_created_datetime"]))
            return status, when(newest["event_datetime"]).replace(second=0, microsecond=0)
    return status, None


def errors(tables, enquiries, settle=False):
    """Wrong replies and hours of arrival-time error that the records prove."""
    names, events, replies, containers = defaultdict(set), defaultdict(list), defaultdict(list), {}
    for row in tables["shipments"]:
        containers[row["booking_ref"]] = row["container_refs"].split(";")
        for name in (row["booking_ref"], row["bl_ref"], *containers[row["booking_ref"]]):
            names[row["customer_id"], name].add(row["booking_ref"])
    for event in tables["tracking_events"]:
        events[event["booking_ref"]].append(event)
    for row in tables["responses"]:
        replies[row["enquiry_id"]].append(row)
    result, late = {root: Counter() for root in enquiries}, defaultdict(list)
    for root, (group, rows, until) in enquiries.items():
        for contact in rows:
            asked, answered = names[contact["customer_id"], contact["stated_reference"]], False
            for reply in sorted(replies[contact["enquiry_id"]], key=lambda row: when(row["sent_at"])):
                sent = when(reply["sent_at"])
                if len(asked) != 1 or sent > until:
                    continue
                (booking,) = asked
                if reply["shipment_reference"] and reply["shipment_reference"] != booking:
                    # Staff who name another shipment of the customer after an answer about this one: no record says which was meant.
                    open_which = answered and reply["actor_type"] == "human" and names[contact["customer_id"], reply["shipment_reference"]]
                    result[root]["wrong_replies"] += not open_which
                    continue
                answered |= reply["purpose"] in {"answer", "correction"} and reply["shipment_reference"] == booking
                status, arrival = shown(events[booking], sent, containers[booking], contact["stated_reference"], settle)
                result[root]["wrong_replies"] += bool(status and reply["claimed_status"] and reply["claimed_status"] != status)
                if arrival and reply["claimed_eta"]:
                    stated = when(reply["claimed_eta"]).replace(second=0, microsecond=0)  # the message says hours and minutes
                    hours = abs((stated - arrival).total_seconds()) / 3600 - FREE_HOURS
                    if hours > 0:
                        late[group, booking].append((sent, hours, root))
    for found in late.values():  # at most so many hours for one shipment, in the order of sending
        left = MOST_HOURS
        for _, hours, root in sorted(found):
            result[root]["eta_hours"] += min(hours, left)
            left -= min(hours, left)
    return result


def costs(tables, settle=False):
    enquiries = compared(tables)
    money, wrong = paid(tables, enquiries), errors(tables, enquiries, settle)
    return {root: (enquiries[root][0], {line: (money[root] + wrong[root])[line] for line in LINES}) for root in enquiries}


def total(amounts):
    return sum(amounts[line] * PRICE[line] for line in LINES)


def compare(own, value):
    """Per group: number of enquiries, both means per line, and every enquiry that differs by a cent or more."""
    result = {}
    for group, workflow in value["workflows"].items():
        theirs = {row["enquiry_id"]: {line: float((row["lines"].get(line) or {"proven": 0})["proven"]) for line in LINES}
                  for row in workflow["enquiry_costs"]}
        mine = {root: amounts for root, (name, amounts) in own.items() if name == group}
        differ = {root: {line: (round(mine[root][line], 4), theirs[root][line]) for line in LINES
                         if abs(mine[root][line] - theirs[root][line]) * PRICE[line] >= 0.01}
                  for root in sorted(set(mine) & set(theirs))}
        result[group] = {
            "enquiries": (len(mine), len(theirs)), "only_in_one": sorted(set(mine) ^ set(theirs)),
            "lines": {line: tuple(sum(rows[root][line] for root in rows) * PRICE[line] / len(rows) for rows in (mine, theirs)) for line in LINES},
            "total": tuple(sum(map(total, rows.values())) / len(rows) for rows in (mine, theirs)),
            "differ": {root: lines for root, lines in differ.items() if lines}}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("exports", type=Path)
    parser.add_argument("value", type=Path)
    args = parser.parse_args()
    for group, found in compare(costs(read(args.exports)), json.loads(args.value.read_text(encoding="utf-8"))).items():
        print(f"{group}: {found['enquiries'][0]} enquiries here, {found['enquiries'][1]} in the evaluator, {len(found['only_in_one'])} only in one")
        for line, (mine, theirs) in {**found["lines"], "total": found["total"]}.items():
            print(f"  {line:<15}{mine:>10.4f}{theirs:>10.4f}  difference {mine - theirs:+.4f}")
        for root, lines in found["differ"].items():
            print(f"  {root}: {lines}")


if __name__ == "__main__":
    main()
