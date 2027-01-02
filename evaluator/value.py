"""What each way of handling enquiries costs, and what an alternative is worth against today's.

The counts come from ``quantities``, the prices from an approved price sheet (``prices``). Every total is
built enquiry by enquiry, because the ends of single lines cannot be added. Each amount has three values:

* ``proven``: only what the records prove.
* ``low`` and ``high``: the smallest and largest cost over every way the unknown checks can still turn out.

The difference of two ``proven`` costs is not itself proven: a group can look cheaper because less could be
proven about it. A saving therefore counts only when its worst case is still a saving.

Cash, freed staff time and estimated value stay apart. An alternative is valued only when the comparison
with today's workflow is decision grade. A quantity without a price is left out, and a break-even shows
what one unit would have to be worth. A missing input is never zero.
"""

import argparse
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from .company_criteria import criteria_sha256, load_criteria
from .comparisons import interval_from_samples, resample_totals
from .finance_package import load_run_bundle
from .prices import approved_prices, private_path, read_sheet
from .quantities import CATALOGUE, NO_LIMIT, ZERO, _text, _without_staff_limit, outcomes, place, tally

SCHEMA_VERSION = "value-1.0"
HALF = Decimal("0.5")
KINDS = {"cash": "Cash", "capacity": "Staff time", "estimate": "Estimated value"}
MEASURES = (*KINDS, "total", "half_estimate")  # half_estimate: the total with half of the estimated value
BECAUSE = {"unknown_checks": "the unknown checks can turn it around", "chance": "the difference can be chance",
           "unknown_checks_and_chance": "unknown checks and chance together can turn it around",
           "chance_not_measured": "chance could not be measured", "missing_records": "missing records leave a cost without a limit"}
READINGS = {
    "pays_off_above": "pays off if one is worth more than this",
    "pays_off_below": "pays off only if one is worth less than this",
    "pays_off_anyway": "pays off without a price for it",
    "never_pays_off": "does not pay off at any price for it",
    "no_difference": "the records prove no difference between the two groups",
}


# ---------------------------------------------------------------- the cost of one enquiry


def _rates(prices):
    """The price of one unit as it is counted. Bills are money already."""
    rates = {key: Decimal(1) for key, line in CATALOGUE.items() if line.unit == "currency"}
    for key, price in prices.items():
        if price.amount is not None:
            rates[key] = price.amount / 60 if CATALOGUE[key].unit == "minute" and price.per == "hour" else price.amount
    return rates


def _by_measure(amounts, rates):
    costs = dict.fromkeys(KINDS, ZERO)
    for key, amount in amounts.items():
        if amount and rates[key]:
            costs[CATALOGUE[key].kind] += amount * rates[key]
    paid = costs["cash"] + costs["capacity"]
    return {**costs, "total": paid + costs["estimate"], "half_estimate": paid + HALF * costs["estimate"]}


def _ends(proven, ways):
    return {name: (value, min(way[name] for way in ways), max(way[name] for way in ways)) for name, value in proven.items()}


@dataclass
class Costs:
    """Costs and amounts per enquiry of one group: enquiry -> name -> (proven, low, high)."""

    costs: dict
    amounts: dict
    no_limit: dict[str, str]  # line -> why the high end of this group has no limit
    margins: dict[str, tuple]  # line -> (how much lower, how much higher, why) for the group as a whole


def _costs(found, name, counted, rates):
    costs, amounts = {}, {}
    for row in found.groups[name]:
        root = row["root_enquiry_id"]
        ways, proven = list(outcomes(found.facts[root], counted)), place({key: found.facts[root][key].proven for key in counted})
        amounts[root] = _ends(proven, ways)
        costs[root] = _ends(_by_measure(proven, rates), [_by_measure(way, rates) for way in ways])
    return Costs(costs, amounts, {key: reason for key, reason in found.open_ends[name].items() if key in counted and rates[key]},
                 {key: margin for key, margin in found.margins[name].items() if key in counted and rates[key]})


def _means(per_enquiry, names, no_limit=(), margins=None):
    """Proven, low and high per enquiry. ``no_limit`` and ``margins`` hold what is known about the whole group only."""
    count, margins = len(per_enquiry), margins or {}
    means = {name: tuple(sum((row[name][end] for row in per_enquiry.values()), ZERO) / count for end in range(3)) for name in names}
    return {name: (proven, low - margins.get(name, (ZERO,))[0] / count,
                   NO_LIMIT if name in no_limit else high + margins.get(name, (ZERO, ZERO))[1] / count)
            for name, (proven, low, high) in means.items()}


def _measure_means(group, *, as_if_limited=False):
    """The means of every measure. ``as_if_limited``: as if nothing were missing where the records set no limit."""
    kinds = {CATALOGUE[key].kind for key in group.no_limit} if not as_if_limited else ()
    margin = group.margins.get("ai_costs")  # the only line with a margin: cash that is in every total
    return _means(group.costs, MEASURES, {*kinds, "total", "half_estimate"} if kinds else (),
                  dict.fromkeys(("cash", "total", "half_estimate"), margin) if margin else None)


def _shown(ends):
    return {name: _text(value) for name, value in zip(("proven", "low", "high"), ends)}


# ---------------------------------------------------------------- one workflow


def _workflow(found, name, group, counted, rates, prices, entries):
    rows = found.groups[name]
    roots = {row["root_enquiry_id"] for row in rows}
    amounts = _means(group.amounts, counted, group.no_limit, group.margins)
    lines = {}
    for key in counted:
        proven, low, high = amounts[key]
        line = CATALOGUE[key]
        lines[key] = {"name": line.name, "kind": line.kind, "unit": line.unit,
                      "price": prices[key].formula if key in prices else "the amounts in the bills and finance records",
                      "amount_per_enquiry": _shown(amounts[key]),
                      "cost_per_enquiry": _shown([value * rates[key] if rates[key] else ZERO for value in (proven, low, high)]),
                      **({"no_high_end": group.no_limit[key]} if key in group.no_limit else {}),
                      **({"group_limit": group.margins[key][2]} if key in group.margins else {})}
    if "ai_costs" in lines:
        modeled = sum((Decimal(entry["amount_exact"]) for entry in entries
                       if entry.get("estimated") and entry["category"] != "human_work" and entry["root_enquiry_id"] in roots), ZERO)
        lines["ai_costs"]["company_estimates_per_enquiry"] = _text(modeled / len(rows))
    listed = [{**_enquiry_result(root, found.facts[root], group, counted),
               **({"incomplete": lacking} if (lacking := [key for key in found.incomplete.get(root, ()) if key in counted]) else {})}
              for root in sorted(roots)]
    open_rows = sorted((row for row in listed if row["could_add"] != "0"),
                       key=lambda row: (-Decimal(row["could_add"] or "Infinity"), row["enquiry_id"]))
    return {"enquiries": len(rows), "cost_per_enquiry": {name: _shown(ends) for name, ends in _measure_means(group).items()},
            "lines": lines, "to_check": [{key: row[key] for key in ("enquiry_id", "could_add")} for row in open_rows],
            "enquiry_costs": listed}


def _enquiry_result(root, facts, group, counted):
    """The cost of one enquiry with the findings and records behind it."""
    proven, low, high = group.costs[root]["total"]
    return {"enquiry_id": root, "cost": _shown((proven, low, high)), "could_add": _text(high - low),
            "lines": {key: {**_shown(group.amounts[root][key]), "findings": facts[key].findings, "refs": facts[key].refs}
                      for key in counted if facts[key].findings}}


# ---------------------------------------------------------------- an alternative against today


def _difference(today, option):
    """What the alternative saves: counting proven failures only, in the worst case and in the best. None: no limit."""
    return (today[0] - option[0], None if option[2] == NO_LIMIT else today[1] - option[2],
            None if today[2] == NO_LIMIT else today[2] - option[1])


def _chance(found, names, groups, config):
    """Intervals by redrawing whole customers, for each of the three savings of ``_difference``."""
    rows = {name: found.groups[name] for name in names}
    customers = sorted({str(row.get("customer_id")) for listed in rows.values() for row in listed})
    if any(row.get("customer_id") is None for listed in rows.values() for row in listed):
        return None, "The analysis names no customers."
    if min(len({row["customer_id"] for row in listed}) for listed in rows.values()) < config["minimum_customers_per_arm_for_interval"]:
        return None, "Too few customers to measure chance."
    place_of = {customer: index for index, customer in enumerate(customers)}
    today, option = names
    ends = {"proven_only": (0, 0), "worst": (1, 2), "best": (2, 1)}  # which end of (today, option) each case uses
    cases = [(measure, case) for measure in ("total", "half_estimate") for case in ends]
    totals = np.zeros((len(customers), 4 * len(cases)))
    for column, (measure, case) in enumerate(cases):
        # interval_from_samples gives second minus first: today's cost minus the alternative's.
        for offset, name, end in ((0, option, ends[case][1]), (2, today, ends[case][0])):
            for row in rows[name]:
                at = place_of[str(row["customer_id"])]
                totals[at, 4 * column + offset] += float(groups[name].costs[row["root_enquiry_id"]][measure][end])
                totals[at, 4 * column + offset + 1] += 1
    shifts = _shifts(groups[today], groups[option])
    limitless = ~np.isfinite(totals).all(axis=0)
    samples = resample_totals(np.where(np.isfinite(totals), totals, 0), config["bootstrap_resamples"], config["bootstrap_seed"])
    result = {}
    for column, (measure, case) in enumerate(cases):
        if not limitless[4 * column:4 * column + 4].any():
            interval, _, reason = interval_from_samples(samples[:, 4 * column:4 * column + 4], config["confidence_level"])
            if reason == "unstable_resamples":
                return None, "Too few customers to measure chance."
            if reason is None:
                result[measure, case] = [end + shifts[case] for end in interval]
    return result, None


def _shifts(today, option):
    """What the margins of the two groups add to each saving."""
    (today_down, today_up), (option_down, option_up) = (
        [float(group.margins["ai_costs"][end]) / len(group.costs) if group.margins else 0.0 for end in (0, 1)] for group in (today, option))
    return {"proven_only": 0.0, "worst": -today_down - option_up, "best": today_up + option_down}


def _finding(difference, chance, measure):
    """Whether the sign of a saving holds in every case that is still possible."""
    _, worst, best = difference
    if chance is None:
        missing = worst is None or best is None
        open_checks = not missing and worst <= 0 <= best
        return "not_settled", ["missing_records"] * missing + ["unknown_checks"] * open_checks + ["chance_not_measured"]
    low = chance[measure, "worst"][0] if worst is not None and (measure, "worst") in chance else worst
    high = chance[measure, "best"][1] if best is not None and (measure, "best") in chance else best
    if low is not None and low > 0:
        return "saves", []
    if high is not None and high < 0:
        return "costs_more", []
    why = []
    if worst is None or best is None:
        why.append("missing_records")
    elif worst <= 0 <= best:
        why.append("unknown_checks")
    interval = chance.get((measure, "proven_only"))
    if interval is not None and interval[0] <= 0 <= interval[1]:
        why.append("chance")
    return "not_settled", why or ["unknown_checks_and_chance"]


def _holds_unless(found, names, groups, chance, rates):
    """The finding if staff time without any record is not extreme, and from which average it would no longer hold.

    Only for missing staff time. Another cost without a limit leaves the result open.
    """
    today, option = names
    if chance is None or any(set(group.no_limit) - {"staff_minutes"} for group in groups.values()):
        return None
    ends = _difference(*(_measure_means(groups[name], as_if_limited=True)["total"] for name in names))
    finding, _ = _finding(ends, chance, "total")
    if finding == "not_settled":
        return None
    # Time that is missing for the alternative lowers its saving. Time that is missing today raises it.
    group, spare = (option, chance["total", "worst"][0]) if finding == "saves" else (today, -chance["total", "best"][1])
    missing = _without_staff_limit(found.groups[group])
    if not missing:
        return None
    hours = Decimal(str(spare)) * len(found.groups[group]) / len(missing) / (rates["staff_minutes"] * 60)
    return {"finding": finding, "group": group, "enquiry_ids": missing, "average_hours_each": _text(hours)}


def _reading(saving, fewer):
    if fewer == 0:
        return "no_difference"
    if saving >= 0 and fewer >= 0:
        return "pays_off_anyway"
    if saving <= 0 and fewer <= 0:
        return "never_pays_off"
    return "pays_off_above" if fewer > 0 else "pays_off_below"


def _break_even(found, names, key, counted, rates):
    """What one unit of a quantity without a price would have to be worth."""
    counted = tuple(other for other in CATALOGUE if other in counted or other == key)
    groups = [_costs(found, name, counted, {**rates, key: ZERO}) for name in names]
    saving = _difference(*(_measure_means(group)["total"] for group in groups))
    no_limit = [{key} if key in found.open_ends[name] else set() for name in names]
    margins = [{key: found.margins[name][key]} if key in found.margins[name] else {} for name in names]
    fewer = _difference(*(_means(group.amounts, (key,), limit, margin)[key] for group, limit, margin in zip(groups, no_limit, margins)))
    unit, scale = ("hour", 60) if CATALOGUE[key].unit == "minute" else (CATALOGUE[key].unit, 1)
    reading = _reading(saving[0], fewer[0])
    ends = [(first, second) for first in saving[1:] for second in fewer[1:]]
    certain = all(None not in pair and _reading(*pair) == reading for pair in ends)
    value = -saving[0] / fewer[0] * scale if reading in {"pays_off_above", "pays_off_below"} else None
    return {"name": CATALOGUE[key].name, "per": unit, "fewer_per_enquiry": _text(fewer[0] / scale), "break_even": _text(value),
            "reading": reading, "holds_with_unknowns": certain}


def _record(analysis, today, option):
    pairs = [record for record in analysis.get("comparison_records") or ()
             if {record.get("comparator"), record.get("candidate")} == {today, option}]
    return pairs[0] if len(pairs) == 1 else None


def _not_valued(found, record, names):
    """Why this comparison supports no value, or None."""
    if record is None:
        return "The analysis holds no comparison of these two groups."
    validation = record.get("validation") or {}
    if validation.get("status") != "decision_grade":
        reasons = ", ".join(str(reason.get("detail") or reason.get("code")) for reason in validation.get("reasons") or ())
        return f"The comparison is {str(validation.get('status')).replace('_', ' ')}, so the difference is not attributed. {reasons}".strip()
    for name in names:
        if set((record.get("population_ids") or {}).get(name) or ()) != {row["root_enquiry_id"] for row in found.groups[name]}:
            return "The comparison covers other enquiries than the costs."
    return None


def _alternative(analysis, found, names, groups, counted, unpriced, rates):
    record = _record(analysis, *names)
    if reason := _not_valued(found, record, names):
        return {"status": "not_valued", "reason": reason}
    differences = {name: _difference(first, second) for (name, first), second in zip(
        _measure_means(groups[names[0]]).items(), _measure_means(groups[names[1]]).values())}
    chance, no_interval = _chance(found, names, groups, analysis["analysis_config"])
    finding, why = _finding(differences["total"], chance, "total")
    half, _ = _finding(differences["half_estimate"], chance, "half_estimate")
    unless = _holds_unless(found, names, groups, chance, rates) if finding == "not_settled" and why[0] == "missing_records" else None

    def with_chance(name, end):
        # Records that are missing for a whole group leave this end open, whatever the single enquiries say.
        open_end = differences["total"][("proven_only", "worst", "best").index(name)] is None
        interval = (chance or {}).get(("total", name))
        return None if interval is None or open_end else round(interval[end], 6)

    return {
        "status": "valued", "comparison_id": record.get("comparison_id"), "finding": finding, "not_settled_because": why,
        **({"holds_unless": unless} if unless else {}),
        "saving_per_enquiry": {name: {"worst": _text(ends[1]), "best": _text(ends[2]), "proven_only": _text(ends[0])}
                               for name, ends in differences.items()},
        "interval_proven_only": None if with_chance("proven_only", 0) is None else [with_chance("proven_only", end) for end in (0, 1)],
        "range_with_unknowns_and_chance": [with_chance("worst", 0), with_chance("best", 1)],
        **({"no_interval": no_interval} if no_interval else {}),
        "holds_at_half_the_estimate": {"proven_only": differences["half_estimate"][0] > 0, "in_every_case": half == "saves"},
        "break_even": {key: _break_even(found, names, key, counted, rates) for key in unpriced},
    }


# ---------------------------------------------------------------- everything together


def _check_staff_price(analysis, prices, confirmed):
    """Finance decides when the export holds another rate than the approved price. We never choose."""
    recorded, price = analysis["cost_ledger"].get("labor_rate_per_hour"), prices.get("staff_minutes")
    if recorded is None or price is None:
        return None
    recorded, approved = Decimal(str(recorded)), price.amount * (60 if price.per == "minute" else 1)
    if recorded == approved:
        return None
    question = (f"The export says {_text(recorded)} {price.currency} per staff hour, and the approved price is {_text(approved)}. ")
    if not confirmed:
        raise ValueError(question + "Ask Finance which one counts. Correct the document, or name Finance's confirmation of the approved price.")
    return question + f"Finance confirmed the approved price: {confirmed}."


def _currency(analysis, prices, finance_inputs):
    """The one currency of prices, cost records and finance records."""
    ledger = analysis["cost_ledger"]
    if ledger.get("currency") is None and ledger["entries"]:
        raise ValueError("The cost records use more than one currency. No exchange rate is assumed.")
    found = {price.currency for price in prices.values()} | {ledger.get("currency"), (finance_inputs or {}).get("currency")} - {None}
    if len(found) != 1:
        raise ValueError(f"The prices and the cost records must be in one currency. Found: {', '.join(sorted(found)) or 'none'}.")
    return found.pop()


def value(analysis, prices, *, today, options=None, evidence, finance_inputs=None, staff_price_confirmed=None) -> dict:
    """The cost of every workflow (pass A) and the value of each alternative against ``today`` (pass B)."""
    currency = _currency(analysis, prices, finance_inputs)
    notes = [note for note in (_check_staff_price(analysis, prices, staff_price_confirmed),) if note]
    eta = prices.get("eta_hours")
    lines = [key for key in CATALOGUE if key != "eta_hours" or eta]
    found = tally(analysis, lines=lines, finance_inputs=finance_inputs, eta_tolerance_hours=eta.tolerance_hours if eta else None,
                  eta_cap_hours=eta.cap_hours if eta else None)
    if today not in found.groups:
        raise ValueError(f"There is no group {today!r}. Choose from: {', '.join(found.groups) or 'none'}.")
    options = [name for name in found.groups if name not in {today, "no_recorded_group"}] if options is None else list(options)
    if unknown := set(options) - (set(found.groups) - {today}):
        raise ValueError(f"Not an alternative in this analysis: {', '.join(sorted(unknown))}.")
    rates = _rates(prices)
    counted = tuple(key for key in found.counted if key in rates)
    unpriced = [key for key in found.counted if key not in rates]
    groups = {name: _costs(found, name, counted, rates) for name in (today, *options)}
    left_out = {key: found.skipped[key] for key in found.skipped if key != "eta_hours" or eta}
    left_out.update({key: "The company gives no price for this." for key in CATALOGUE if key not in rates})
    entries = analysis["cost_ledger"]["entries"]
    return {
        "schema_version": SCHEMA_VERSION, "run_id": (analysis.get("run_provenance") or {}).get("run_id"),
        "currency": currency, "evidence": evidence, "today": today, "notes": notes,
        "workflows": {name: _workflow(found, name, groups[name], counted, rates, prices, entries) for name in groups},
        "not_included": left_out, "enquiries_left_out": found.left_out,
        "alternatives": {name: _alternative(analysis, found, (today, name), groups, counted, unpriced, rates) for name in options},
    }


# ---------------------------------------------------------------- for a person


def _money(value):
    return "no limit" if value is None else f"{Decimal(str(value)):,.2f}"


def _signed(value):
    return "no limit" if value is None else f"{Decimal(str(value)):+,.2f}"


def unless_text(found):
    result = "It saves" if found["finding"] == "saves" else "It costs more"
    return (f"{result}, unless the {len(found['enquiry_ids']):,} enquiries of {found['group']} without a record of their staff time "
            f"took more than {float(found['average_hours_each']):,.1f} hours each.")


def as_text(result):
    kind = "Example prices, not a company's" if result["evidence"] == "illustrative" else "Prices approved by the company's Finance"
    rows = [f"Cost of one enquiry in {result['currency']}: proven, and at most if every unknown check turns out badly", f"{kind}.", ""]
    names = list(result["workflows"])
    width = max(24, *(len(name) + 2 for name in names))

    def row(label, cells):
        rows.append(f"  {label:<42}" + "".join(f"{cell:>{width}}" for cell in cells))

    def span(ends):
        return _money(ends["proven"]) if ends["proven"] == ends["high"] else f"{_money(ends['proven'])} to {_money(ends['high'])}"

    row("", [f"{name}" + (" (today)" if name == result["today"] else "") for name in names])
    row("Enquiries", [f"{result['workflows'][name]['enquiries']:,}" for name in names])
    first = result["workflows"][names[0]]
    for key, line in first["lines"].items():
        row(line["name"], [span(result["workflows"][name]["lines"][key]["cost_per_enquiry"]) for name in names])
    for measure, label in {**{kind: f"= {label}" for kind, label in KINDS.items()}, "total": "= All three together"}.items():
        row(label, [span(result["workflows"][name]["cost_per_enquiry"][measure]) for name in names])
    if "ai_costs" in first["lines"]:
        shares = [f"{name} {_money(result['workflows'][name]['lines']['ai_costs']['company_estimates_per_enquiry'])}" for name in names]
        rows.append(f"  Of the AI cost, the company's own estimates and not bills: {', '.join(shares)}")
    row("Enquiries with an open check", [f"{len(result['workflows'][name]['to_check']):,}" for name in names])
    limits = {line["name"]: line["no_high_end"] for name in names for line in result["workflows"][name]["lines"].values() if "no_high_end" in line}
    rows.extend(f"  No limit for {label.lower()}: {reason}" for label, reason in limits.items())
    rows.extend(f"  {name}: {line['group_limit']}" for name in names for line in result["workflows"][name]["lines"].values() if "group_limit" in line)
    for name, option in result["alternatives"].items():
        rows += ["", f"{name} instead of {result['today']}, saving per enquiry (minus: it costs more)"]
        if option["status"] != "valued":
            rows.append(f"  No value: {option['reason']}")
            continue
        rows.append("  Result: " + {"saves": "it saves, in every case that is still possible", "costs_more": "it costs more, in every case that is still possible"}
                    .get(option["finding"], "not settled, because " + " and ".join(BECAUSE[why] for why in option["not_settled_because"])))
        if "holds_unless" in option:
            rows.append(f"  {unless_text(option['holds_unless'])}")
        rows.append(f"  {'':<34}{'worst to best case':>24}{'proven failures only':>24}")
        for measure, label in {**KINDS, "total": "All three together", "half_estimate": "With half of the estimated value"}.items():
            ends = option["saving_per_enquiry"][measure]
            both = _signed(ends["worst"]) if ends["worst"] == ends["best"] else f"{_signed(ends['worst'])} to {_signed(ends['best'])}"
            rows.append(f"  {label:<34}{both:>24}{_signed(ends['proven_only']):>24}")
        if option["interval_proven_only"]:
            spans = ["{} to {}".format(*map(_signed, option[key])) for key in ("range_with_unknowns_and_chance", "interval_proven_only")]
            rows.append(f"  {'All three, with chance':<34}{spans[0]:>24}{spans[1]:>24}")
        if "no_interval" in option:
            rows.append(f"  {option['no_interval']}")
        rows.append("  With half of the estimated value it " + ("still saves in every case" if option["holds_at_half_the_estimate"]["in_every_case"]
                                                                else "does not save in every case"))
        if "unknown_checks" in option["not_settled_because"]:
            rows.append("  A person can narrow the range by reviewing the enquiries with an open check (to_check in the output file)")
        for line in option["break_even"].values():
            price = f"{_money(line['break_even'])} per {line['per']}: " if line["break_even"] else ""
            sure = "" if line["holds_with_unknowns"] else " (counting proven failures only; open checks can change this)"
            rows.append(f"  {line['name']}, no price: {price}{READINGS[line['reading']]}{sure}")
    rows += ["", "Not included:"] + [f"  {CATALOGUE[key].name}: {reason}" for key, reason in result["not_included"].items()]
    if result["enquiries_left_out"]:
        rows.append("  Enquiries: " + ", ".join(f"{count:,} {reason.replace('_', ' ')}" for reason, count in result["enquiries_left_out"].items()))
    rows += [f"Note: {note}" for note in result["notes"]]
    rows.append("Freed staff time is money only if the company uses the time or pays for fewer hours.")
    return "\n".join(rows)


def criteria_note(bundle, criteria):
    """The run must have used the limits of the same document, or none."""
    used = (json.loads((Path(bundle) / "policy.json").read_text(encoding="utf-8")).get("company_criteria") or {}).get("sha256")
    if used is None:
        return "The analysis used the standard limits, not those of the criteria document."
    if used != criteria_sha256(criteria):
        raise ValueError("The analysis was made with another criteria document than the prices.")
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluator.value", description=__doc__.split("\n")[0])
    parser.add_argument("bundle", type=Path, help="Published run bundle directory (run-<id>).")
    parser.add_argument("--criteria", type=Path, required=True, help="Company criteria document (YAML).")
    parser.add_argument("--prices", type=Path, required=True, help="Price sheet that Finance approved for this document.")
    parser.add_argument("--today", required=True, help="The group that shows today's workflow.")
    parser.add_argument("--option", action="append", help="An alternative group. Default: every other group.")
    parser.add_argument("--finance-inputs", type=Path, help="Finance inputs JSON with posted credits, refunds and claims.")
    parser.add_argument("--staff-price-confirmed", metavar="WHO, WHERE",
                        help="Finance's confirmation, when the export holds another staff rate than the approved price.")
    parser.add_argument("--output", type=Path, help="Write the full result to this new JSON file.")
    args = parser.parse_args(argv)
    try:
        analysis, bundle_sha256 = load_run_bundle(args.bundle)
        sheet, criteria = read_sheet(args.prices), load_criteria(args.criteria)
        prices = approved_prices(sheet, args.criteria)
        note = criteria_note(args.bundle, criteria)
        inputs = json.loads(args.finance_inputs.read_bytes()) if args.finance_inputs else None
        result = value(analysis, prices, today=args.today, options=args.option, evidence=sheet["approval"]["evidence"],
                       finance_inputs=inputs, staff_price_confirmed=args.staff_price_confirmed)
        result["notes"] += [note] if note else []
        result.update(bundle_sha256=bundle_sha256, criteria_sha256=sheet["criteria"]["sha256"],
                      price_sheet_sha256=sha256(args.prices.read_bytes()).hexdigest(), price_approval=sheet["approval"])
        if args.output:
            with private_path(args.output, "The value of a workflow").open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    except (OSError, ValueError, KeyError, ArithmeticError) as error:
        parser.exit(2, f"No value: {error}\n")
    print(as_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
