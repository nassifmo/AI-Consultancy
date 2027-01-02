"""Count what a company can put a price on. No price is applied here.

The counts come from a finished analysis: the same enquiries, the same follow-up time and the same
checks for every group. Each line has a low and a high end. They are the smallest and the largest
count over every way the unknown checks can still turn out. ``found`` is what the records prove
before the overlap rules.

One consequence sits on one line:

* Each check feeds one line only, so an error cannot be counted as two errors.
* A late escalation, a repeat contact or an unsolved enquiry counts only when no earlier line
  already holds a failure of the same enquiry. It is then listed under ``covered``.

The two ends hold for each line alone. Adding the high ends of several lines can count one unknown
twice, so a total over lines must go through ``outcomes``, enquiry by enquiry.

Lines that a company does not price must be left out through ``lines``. They then cover nothing.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import product
import json
from pathlib import Path

from .finance_package import load_run_bundle, reconcile_records, validate_inputs


SCHEMA_VERSION = "quantities-1.0"
ZERO, ONE, NO_LIMIT = Decimal(0), Decimal(1), Decimal("Infinity")
WRONG_REPLY_CHECKS = ("shipment_identity", "milestone_status")
ETA_CHECKS = ("eta_accuracy", "coordination_eta")
UNSOLVED = {"failed", "closed_unresolved", "escalated_open"}
# An enquiry without a recorded group can still describe today's workflow.
GROUP_REASONS = {"missing_or_invalid_assignment", "assignment_after_handling"}
STAFF_REASONS = {"incomplete_human_effort", "unverified_human_cost_link", "human_effort_without_matching_records",
                 "missing_labor_rate", "ambiguous_human_cost_link", "incomplete_source_agent_work"}
# Doubts about which enquiry used how much AI. The whole bill for AI use is then still a limit.
USAGE_REASONS = {"ai_usage_invoice_mismatch", "zero_ai_usage_unverified", "missing_ai_meter_or_rate", "incomplete_ai_metering",
                 "ai_assignment_without_verified_run", "in_scope_orphan_usage", "blended_tariff_split_unverified",
                 "invalid_run_episode_link", "cross_period_run_unconfirmed", "usage_without_matching_tariff"}
FEES = {"platform_fee", "maintenance", "oversight", "amortized_setup"}


@dataclass(frozen=True)
class Line:
    key: str
    name: str
    unit: str
    kind: str  # cash, capacity or estimate
    covers: str
    covered_by: tuple[str, ...] = ()  # earlier lines that already hold the same consequence


_ERRORS = ("wrong_replies", "eta_hours", "unkept_actions")
CATALOGUE = {line.key: line for line in (
    Line("ai_costs", "AI invoices and fees", "currency", "cash",
         "Invoiced AI use and fees, and the AI running costs the company states. No staff time."),
    Line("credits", "Credits, refunds and claims paid", "currency", "cash",
         "Amounts posted by finance and linked to an enquiry."),
    Line("staff_minutes", "Active staff time", "minute", "capacity",
         "All recorded active work on the enquiry, including corrections and later contacts about it."),
    Line("wrong_replies", "Wrong replies", "reply", "estimate",
         "Sent replies with the wrong shipment, the wrong status or a wrong answer about an arrival decision. "
         "A wrong arrival time and a false action claim have their own lines."),
    Line("eta_hours", "Arrival-time error beyond the tolerance", "hour", "estimate",
         "For each sent arrival time, the hours of error above the company's tolerance. A date without an hour has a low and a high end."),
    Line("unkept_actions", "Actions claimed but not done", "reply", "estimate",
         "Sent replies that claim an action the case records contradict. Without the reply text this is unknown."),
    Line("late_escalations", "Late or missed escalations", "enquiry", "estimate",
         "Enquiries escalated after the deadline or never. Only possible when the delay became known after the first "
         "reply: the company decides whether that still needs an escalation.", ("credits", "unkept_actions")),
    Line("repeat_contacts", "Repeat contacts", "enquiry", "estimate",
         "Enquiries where the customer had to ask again about the same open request. Its staff time is in the staff line.",
         (*_ERRORS, "credits", "late_escalations")),
    Line("unsolved_enquiries", "Enquiries not solved in the follow-up time", "enquiry", "estimate",
         "Enquiries that failed, closed unsolved or stayed open. Not counted: the company still waits for the customer.",
         (*_ERRORS, "credits", "late_escalations", "repeat_contacts")),
)}


@dataclass
class Fact:
    """What the records say about one line of one enquiry, before the overlap rules."""

    proven: Decimal = ZERO
    possible: Decimal = ZERO  # extra amount if every unknown check turns out badly
    findings: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)

    def add(self, proven, finding, refs, *, possible=ZERO):
        self.proven += proven
        self.possible += possible
        if finding not in self.findings:
            self.findings.append(finding)
        self.refs.extend(ref for ref in refs or () if ref not in self.refs)


def _text(value: Decimal | None) -> str | None:
    """A plain decimal without trailing zeros. An end without a limit is None."""
    if value is None or value == NO_LIMIT:
        return None
    text = format(value.quantize(Decimal("0.000001")), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _hours(value, name) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError(f"{name} must be zero or more hours.")
    return number


# ---------------------------------------------------------------- facts of one enquiry


def _reply_facts(facts, reply, tolerance, eta_errors, readable):
    checks, reply_id = reply["criteria"], reply["response_id"]
    states = {name: (checks.get(name) or {}).get("status") for name in (*WRONG_REPLY_CHECKS, "arrival_decision")}

    def refs(names):  # a check without its own records points to the reply
        return [ref for name in names for ref in (checks.get(name) or {}).get("refs", ())] or reply["refs"]

    wrong_item = states["shipment_identity"] == "unmet"
    eta_name = next((name for name in ETA_CHECKS if name in checks), None)
    excess = None
    if tolerance is not None and eta_name and not wrong_item:  # a reply about another item is one error
        seconds = checks[eta_name].get("eta_error_seconds")
        ends = checks[eta_name].get("eta_error_range_seconds") or ([] if seconds is None else [seconds])
        finding = f"{reply_id}:{eta_name}"
        if ends:
            hours = [max(ZERO, abs(Decimal(str(end))) / 3600 - tolerance) for end in ends]
            excess = min(hours)
            if max(hours):
                eta_errors.append((reply["sent_at"], finding, excess, max(hours), refs([eta_name])))
        elif checks[eta_name]["status"] == "unknown":
            eta_errors.append((reply["sent_at"], finding, ZERO, None, refs([eta_name])))

    if excess:
        states["arrival_decision"] = None  # the wrong decision follows from the arrival time on its own line
    bad = [name for name, state in states.items() if state == "unmet"]
    unsure = [name for name, state in states.items() if state == "unknown"]
    if bad:
        facts["wrong_replies"].add(ONE, f"{reply_id}:{'+'.join(bad)}", refs(bad))
    elif unsure:
        facts["wrong_replies"].add(ZERO, f"{reply_id}:{'+'.join(unsure)}", refs(unsure), possible=ONE)

    # No check means that the text claims no action. Without a text, nobody can know that.
    claim = (checks.get("sent_action_claim") or {}).get("status") or (None if reply_id in readable else "unknown")
    if claim in {"unmet", "unknown"}:
        proven = ONE if claim == "unmet" else ZERO
        facts["unkept_actions"].add(proven, f"{reply_id}:sent_action_claim", refs(["sent_action_claim"]),
                                    possible=ONE - proven)


def _state_fact(fact, state, finding, refs):
    """``state`` is True, False or None for unknown."""
    if state is not False:
        fact.add(ONE if state else ZERO, finding, refs, possible=ZERO if state else ONE)


def _escalation(reviews):
    """The first late or missed escalation in the chain. One delay is counted once."""
    unknown = None
    for contact, review in reviews:
        details = review["verification"]
        deadline = (details.get("deadlines") or {}).get("escalation") or {"state": "unknown"}
        refs = deadline.get("refs") or [f"enquiries.csv#{contact}"]
        failed = deadline["state"] in {"late", "missed"}
        replied, known = (details.get("initial_reply") or {}).get("sent_at"), deadline.get("trigger_at")
        already_answered = bool(replied and known and datetime.fromisoformat(replied) < datetime.fromisoformat(known))
        if failed and (deadline.get("settled_by_person") or not already_answered):
            return True, f"{contact}:escalation", refs
        if (failed or deadline["state"] == "unknown") and unknown is None:
            finding = f"{contact}:escalation" + (":delay_known_after_first_reply" if failed else "")
            unknown = (None, finding, refs)
    return unknown or (False, None, None)


def _add_possible_contact(facts, contact, review, usage, tolerance, eta_errors, readable):
    """What this contact adds if it belongs to the enquiry. Its staff time is already in ``possible_seconds``."""
    own, errors, finding = {key: Fact() for key in CATALOGUE}, [], f"{contact}:possible_follow_up"
    for reply in review["verification"]["replies"]:
        _reply_facts(own, reply, tolerance, errors, readable)
    for entry in usage.get(contact, ()):
        own["ai_costs"].add(Decimal(entry["amount_exact"]), finding, entry["refs"])
    for key, fact in own.items():
        if most := fact.proven + fact.possible:
            facts[key].add(ZERO, finding, fact.refs, possible=most)
    eta_errors.extend((sent_at, finding, ZERO, high, refs) for sent_at, _, _, high, refs in errors)
    late, _, refs = _escalation([(contact, review)])
    if late is not False and not (facts["late_escalations"].proven or facts["late_escalations"].possible):
        facts["late_escalations"].add(ZERO, finding, refs, possible=ONE)


def _facts(episode, reviews, usage, tolerance, eta_errors, readable, possible=()):
    root = episode["root_enquiry_id"]
    facts = {key: Fact() for key in CATALOGUE}
    for _, review in reviews:
        for reply in review["verification"]["replies"]:
            _reply_facts(facts, reply, tolerance, eta_errors, readable)
    _state_fact(facts["late_escalations"], *_escalation(reviews))
    _state_fact(facts["repeat_contacts"], episode["repeat_contact"], f"{root}:repeat_contact",
                [f"enquiries.csv#{root}", *(episode["repeat_contact_detail"].get("refs") or ())])
    state = episode["outcome"]["state"]
    _state_fact(facts["unsolved_enquiries"], None if state == "unknown" else state in UNSOLVED,
                f"{root}:outcome:{state}", episode["outcome"]["refs"] or [f"enquiries.csv#{root}"])
    recorded = Decimal(str(episode["recorded_seconds"] or 0))
    if recorded:
        facts["staff_minutes"].add(recorded / 60, f"{root}:staff_time", episode["work_refs"])
    if (most := episode.get("possible_seconds")) is not None and Decimal(str(most)) > recorded:
        facts["staff_minutes"].add(ZERO, f"{root}:staff_time_incomplete", episode["work_refs"] or [f"enquiries.csv#{root}"],
                                   possible=(Decimal(str(most)) - recorded) / 60)
    for entry in usage.get(root, ()):
        facts["ai_costs"].add(Decimal(entry["amount_exact"]), f"{root}:{entry['category']}:{entry['period']}",
                              entry["refs"])
    for contact, review in possible:
        _add_possible_contact(facts, contact, review, usage, tolerance, eta_errors, readable)
    return facts


def _place_eta_errors(facts, shipment_of, eta_errors, cap):
    """Add the arrival-time errors in the order they were sent, up to the cap for one shipment.

    Each error has a low and a high end. The high end is None if nothing is known about the error.
    """
    by_shipment = defaultdict(list)
    for root, errors in eta_errors.items():
        by_shipment[shipment_of.get(root) or root].extend((*error, root) for error in errors)
    for errors in by_shipment.values():
        errors.sort(key=lambda item: (item[0], item[1]))
        left = NO_LIMIT if cap is None else cap
        for _, finding, low, _, refs, root in errors:
            if low and left > 0:
                facts[root]["eta_hours"].add(min(low, left), finding, refs)
                left -= min(low, left)
        for _, finding, low, high, refs, root in errors:
            if (high is None or high > low) and left > 0:
                more = left if high is None else min(high - low, left)
                facts[root]["eta_hours"].add(ZERO, finding, refs, possible=more)
                left = left if cap is None else left - more


# ---------------------------------------------------------------- overlap rules


def place(amounts: dict[str, Decimal]) -> dict[str, Decimal]:
    """Put each consequence of one enquiry on one line. ``amounts`` holds the counted lines only."""
    return {key: ZERO if any(amounts.get(other, ZERO) > 0 for other in CATALOGUE[key].covered_by) else amount
            for key, amount in amounts.items()}


def outcomes(facts: dict[str, Fact], counted):
    """Every way the unknown checks of one enquiry can still turn out, at both ends."""
    ends = [(facts[key].proven,) if not facts[key].possible
            else (facts[key].proven, facts[key].proven + facts[key].possible) for key in counted]
    for amounts in product(*ends):
        yield place(dict(zip(counted, amounts)))


# ---------------------------------------------------------------- groups


def _shipment(reviews):
    return next((ref for _, review in reviews for reply in review["verification"]["replies"]
                 for ref in reply["refs"] if ref.startswith("shipments.csv#")), None)


def _groups(analysis):
    """Enquiries with full follow-up by recorded group, and how many were left out and why."""
    groups, left_out = defaultdict(list), Counter()
    for episode in analysis["episodes"]:
        blockers = set(episode["exclusion_reasons"]) - GROUP_REASONS
        if blockers:
            left_out[min(blockers)] += 1
        else:
            groups[episode["assigned_arm"] if episode["eligible"] else "no_recorded_group"].append(episode)
    return dict(sorted(groups.items())), dict(sorted(left_out.items()))


def _usage_bill(ledger):
    """The whole bill for AI use in the months of the analysis, or None if it cannot serve as a limit."""
    lines = [group for group in ledger.get("invoice_groups") or () if group["line_item"] not in FEES]
    months = (ledger.get("scope") or {}).get("periods") or ()
    if (not months or set(months) - {group["period"] for group in lines} or ledger.get("usage_without_bill")
            or any(group["status"] not in {"single_rate", "reconciled"} or group["currency"] != ledger["currency"] for group in lines)
            or any("invoice" in issue["code"] or issue["code"] in {"mixed_currencies", "unrecognized_cost_purpose"} for issue in ledger["issues"])):
        return None
    return sum((Decimal(group["subtotal_exact"]) for group in lines), ZERO)


def _doubts_about_ai(rows, ledger):
    """The enquiries whose AI cost is incomplete, each with the reasons."""
    reasons = {root: set(entry["unknown_reasons"]) for root, entry in ledger["per_episode"].items()}
    found = {row["root_enquiry_id"]: reasons.get(row["root_enquiry_id"], {"no_ledger_entry"}) - STAFF_REASONS - {"assignment_unverified"} for row in rows}
    return {root: why for root, why in found.items() if why}


def _bill_as_limit(rows, ledger):
    """How far the AI cost of a whole group can be lower or higher, when only the split of the bill is in doubt."""
    doubts, bill = _doubts_about_ai(rows, ledger), _usage_bill(ledger)
    if not doubts or bill is None or set().union(*doubts.values()) - USAGE_REASONS:
        return None
    roots = {row["root_enquiry_id"] for row in rows}
    used = sum((Decimal(entry["amount_exact"]) for entry in ledger["entries"] if entry["root_enquiry_id"] in roots
                and entry["category"] not in {*FEES, "human_work"}), ZERO)
    return used, max(bill - used, ZERO), (f"The AI use of {len(doubts):,} enquiries does not match the bill. The group used at most the whole "
                                          f"bill for AI use, {bill:,.2f} {ledger['currency']}.")


def _open_ends(rows, reviews, ledger, credit_reasons):
    """Lines whose high end has no limit for the whole group, with the reason."""
    ends = {}
    missing = sum(1 for row in rows if any(
        not review["verification"]["reply_coverage"]["response_order_known"] for _, review in reviews[row["root_enquiry_id"]]))
    if missing:
        ends.update(dict.fromkeys(_ERRORS, f"The export may miss replies of {missing} enquiries."))
    staff = len(_without_staff_limit(rows))
    if staff:
        ends["staff_minutes"] = f"The staff time of {staff} enquiries is incomplete."
    costs = len(_doubts_about_ai(rows, ledger))
    if costs and _bill_as_limit(rows, ledger) is None:
        ends["ai_costs"] = f"The AI costs of {costs} enquiries are incomplete."
    if credit_reasons:
        ends["credits"] = "The finance records are incomplete: " + ", ".join(sorted(credit_reasons)) + "."
    return ends


def _without_staff_limit(rows):
    """Enquiries with staff time that is incomplete, and no work record that limits it."""
    return [row["root_enquiry_id"] for row in rows if row["active_seconds"] is None and row.get("possible_seconds") is None]


def _add_credits(facts, inputs, group_of):
    """Add the settled finance records. Pending amounts are only possible."""
    freeze = datetime.fromisoformat(inputs["ledger_freeze"].replace("Z", "+00:00"))
    items, excluded, _, reasons = reconcile_records(inputs, group_of, freeze, tuple(inputs["horizon"]))
    for item in items:
        amount = Decimal(item["net"])
        settled = item["settlement"] == "settled"
        facts[item["root_enquiry_id"]]["credits"].add(
            amount if settled else ZERO, f"{item['source']}:{item['item_id']}", [item["source"]],
            possible=ZERO if settled else max(amount, ZERO))
    return {reason["code"] for reason in reasons}, excluded


def _line_result(line, rows, facts, bounds, counted, open_end, margin):
    items, covered, low, high, found = [], [], ZERO, ZERO, ZERO
    for row in rows:
        root = row["root_enquiry_id"]
        fact = facts[root][line.key]
        if not fact.findings:
            continue
        least, most = bounds[root][line.key]
        low, high, found = low + least, high + most, found + fact.proven
        holders = [other for other in line.covered_by if other in counted and facts[root][other].proven > 0]
        if fact.proven and holders:
            covered.append({"enquiry_id": root, "amount": _text(fact.proven), "by": holders[0]})
        if most:
            items.append({"enquiry_id": root, "low": _text(least), "high": _text(most),
                          "findings": fact.findings, "refs": fact.refs})
    if margin:
        low, high = low - margin[0], high + margin[1]
    reason = open_end or ("An unknown arrival time has no limit unless the company sets a cap."
                          if high == NO_LIMIT else None)
    return {"name": line.name, "unit": line.unit, "kind": line.kind, "covers": line.covers, "state": "counted",
            "found": _text(found), "low": _text(low), "high": None if reason else _text(high),
            **({"no_high_end": reason} if reason else {}), **({"group_limit": margin[2]} if margin else {}),
            "items": items, "covered": covered}


def _not_counted(line, reason):
    return {"name": line.name, "unit": line.unit, "kind": line.kind, "covers": line.covers, "state": "not_counted",
            "found": None, "low": None, "high": None, "reason": reason, "items": [], "covered": []}


@dataclass
class Tally:
    """The facts of every enquiry, before they are added up per group."""

    groups: dict[str, list]           # group -> its enquiries with full follow-up
    facts: dict[str, dict[str, Fact]]  # enquiry -> line -> what the records say
    counted: tuple[str, ...]
    skipped: dict[str, str]           # line -> why it is not counted
    left_out: dict[str, int]
    excluded: list                    # finance records that belong to no enquiry
    tolerance: Decimal | None
    cap: Decimal | None
    open_ends: dict[str, dict[str, str]]  # group -> line -> why its high end has no limit
    margins: dict[str, dict[str, tuple]]  # group -> line -> (how much lower, how much higher, why) for the group as a whole
    incomplete: dict[str, tuple[str, ...]]  # enquiry -> the lines whose own records are missing or do not match, so its high end says nothing


def tally(analysis: dict, *, eta_tolerance_hours=None, eta_cap_hours=None, finance_inputs=None, lines=None) -> Tally:
    """Read the facts of every enquiry from a finished analysis. Nothing is assumed for a missing input."""
    tolerance, cap = _hours(eta_tolerance_hours, "eta_tolerance_hours"), _hours(eta_cap_hours, "eta_cap_hours")
    chosen = tuple(CATALOGUE) if lines is None else tuple(lines)
    if unknown := set(chosen) - set(CATALOGUE):
        raise ValueError(f"Unknown quantities: {', '.join(sorted(unknown))}.")
    skipped = {key: "The company does not price this." for key in CATALOGUE if key not in chosen}
    if "eta_hours" in skipped:
        tolerance = None  # nothing may move to a line that is not counted
    elif tolerance is None:
        skipped["eta_hours"] = "The company has not stated its arrival-time tolerance."
    credits_supplied = False
    if finance_inputs is not None:
        validate_inputs(finance_inputs)
        credits_supplied = (finance_inputs.get("downstream") or {}).get("scope") == "included"
        currency = analysis["cost_ledger"].get("currency")
        if currency and finance_inputs["currency"] != currency:
            raise ValueError(f"The finance records are in {finance_inputs['currency']}, the cost ledger is in {currency}.")
    if "credits" not in skipped and not credits_supplied:
        skipped["credits"] = "Finance supplied no credits, refunds or claims. This is unknown, not zero."
    counted = tuple(key for key in CATALOGUE if key not in skipped)

    results = {row["enquiry_id"]: row.get("checkpoint_result") for row in analysis["enquiries"]}  # same follow-up for all
    readable = {event["ref"].removeprefix("responses.csv#") for row in analysis["enquiries"]
                for event in row["timeline"] if event["event"].startswith("Sent ") and (event["detail"] or "").strip()}
    usage = defaultdict(list)
    for entry in analysis["cost_ledger"]["entries"]:
        if entry["category"] != "human_work" and entry["root_enquiry_id"] is not None:
            usage[entry["root_enquiry_id"]].append(entry)
    groups, left_out = _groups(analysis)
    group_of = {row["root_enquiry_id"]: name for name, rows in groups.items() for row in rows}
    reviews = {row["root_enquiry_id"]: [(contact, results[contact]) for contact in row["all_contacts"] if results.get(contact)]
               for rows in groups.values() for row in rows}
    facts = {}
    for rows in groups.values():
        errors = {row["root_enquiry_id"]: [] for row in rows}
        for row in rows:
            root = row["root_enquiry_id"]
            possible = [(contact, results[contact]) for contact in row.get("possible_contacts", ())]
            facts[root] = _facts(row, reviews[root], usage, tolerance, errors[root], readable, possible)
        _place_eta_errors(facts, {root: _shipment(reviews[root]) for root in errors}, errors, cap)
    credit_reasons, excluded = _add_credits(facts, finance_inputs, group_of) if "credits" in counted else (set(), [])
    ends = {name: _open_ends(rows, reviews, analysis["cost_ledger"], credit_reasons) for name, rows in groups.items()}
    margins = {name: {"ai_costs": margin} if "ai_costs" in counted and (margin := _bill_as_limit(rows, analysis["cost_ledger"])) else {}
               for name, rows in groups.items()}
    missing = defaultdict(list)
    for rows in groups.values():
        for key, roots in (("staff_minutes", _without_staff_limit(rows)), ("ai_costs", _doubts_about_ai(rows, analysis["cost_ledger"]))):
            for root in roots if key in counted else ():
                missing[root].append(key)
    return Tally(groups, facts, counted, skipped, left_out, excluded, tolerance, cap, ends, margins,
                 {root: tuple(keys) for root, keys in missing.items()})


def count_quantities(analysis: dict, **options) -> dict:
    """Count every priceable consequence per group. The options are those of ``tally``."""
    found, output = tally(analysis, **options), {}
    for name, rows in found.groups.items():
        bounds = {}
        for row in rows:
            root = row["root_enquiry_id"]
            every = list(outcomes(found.facts[root], found.counted))
            bounds[root] = {key: (min(way[key] for way in every), max(way[key] for way in every)) for key in found.counted}
        # A later contact about another shipment belongs to no enquiry here. It is listed, never dropped silently.
        elsewhere = sorted(note["enquiry_id"] for row in rows for note in row["continuation_review"]
                           if note["enquiry_id"] not in row["all_contacts"])
        output[name] = {"enquiries": len(rows), "contacts_not_placed": elsewhere, "lines": {
            key: _not_counted(line, found.skipped[key]) if key in found.skipped
            else _line_result(line, rows, found.facts, bounds, found.counted, found.open_ends[name].get(key), found.margins[name].get(key))
            for key, line in CATALOGUE.items()}}
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": (analysis.get("run_provenance") or {}).get("run_id"),
        "currency": analysis["cost_ledger"].get("currency"),
        "followup_days": analysis["analysis_config"]["comparison_followup_days"],
        "eta_tolerance_hours": _text(found.tolerance), "eta_cap_hours": _text(found.cap),
        "groups": output, "left_out": found.left_out, "excluded_finance_records": found.excluded,
    }


def as_table(result: dict) -> str:
    """The counts as short plain text, one table per group."""
    parts = []
    for name, group in result["groups"].items():
        rows = [f"{name}: {group['enquiries']:,} enquiries"]
        for line in group["lines"].values():
            if line["state"] == "counted":
                unit = result["currency"] or "currency" if line["unit"] == "currency" else line["unit"]
                values = [f"{Decimal(value):,.2f}".removesuffix(".00") if value is not None else "no limit"
                          for value in (line["low"], line["high"])]
                note = f"{len(line['covered'])} more on an earlier line" if line["covered"] else ""
                rows.append(f"  {line['name']:<44}{values[0]:>12} to {values[1]:<12} {unit:<8} {note}".rstrip())
            else:
                rows.append(f"  {line['name']:<44}{'not counted':>12}    {line['reason']}")
        if group["contacts_not_placed"]:
            rows.append("  Not counted, with their staff time: later contacts about another shipment "
                        f"({len(group['contacts_not_placed'])})")
        parts.append("\n".join(rows))
    left_out = ", ".join(f"{count:,} {reason.replace('_', ' ')}" for reason, count in result["left_out"].items())
    return "\n\n".join(parts + ([f"Left out: {left_out}."] if left_out else []))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluator.quantities", description=__doc__.split("\n")[0])
    parser.add_argument("bundle", type=Path, help="Published run bundle directory (run-<id>).")
    parser.add_argument("--eta-tolerance-hours", help="Arrival-time error the company accepts, in hours.")
    parser.add_argument("--eta-cap-hours", help="Most excess hours to count for one shipment.")
    parser.add_argument("--finance-inputs", type=Path, help="Finance inputs JSON with posted credits, refunds and claims.")
    parser.add_argument("--output", type=Path, help="Write every count with its enquiry IDs to this JSON file.")
    args = parser.parse_args(argv)
    try:
        analysis, bundle_sha256 = load_run_bundle(args.bundle)
        inputs = json.loads(args.finance_inputs.read_bytes()) if args.finance_inputs else None
        result = {**count_quantities(analysis, eta_tolerance_hours=args.eta_tolerance_hours,
                                     eta_cap_hours=args.eta_cap_hours, finance_inputs=inputs),
                  "bundle_sha256": bundle_sha256}
        if args.output:
            with args.output.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    except (OSError, ValueError, ArithmeticError) as error:
        parser.exit(2, f"No counts: {error}\n")
    print(as_table(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
