"""When no record shows which enquiries went to which way of handling.

Then nothing can be compared, and nothing may be attributed to the AI agent. What can still be measured is today's
handling as a whole: how many enquiries were solved, what the errors cost, why they happened and what people can still
settle. For that, every enquiry with a full follow-up belongs to one group. Nothing else about an enquiry changes.
"""

from .quantities import GROUP_REASONS

ALL = "all_enquiries"
NO_LINK = "assignment_unverified"  # the cost ledger's word for an enquiry without a group


def without_groups(analysis) -> bool:
    episodes = analysis.get("episodes") or ()
    return bool(episodes) and not any(row["assigned_arm"] for row in episodes)


def as_one_group(analysis) -> dict:
    """The same analysis with all enquiries in one group. Its published files stay as they are."""
    ledger = analysis["cost_ledger"]
    costs = {root: _without_group_reason(entry) for root, entry in ledger["per_episode"].items()}
    episodes = []
    for row in analysis["episodes"]:
        reasons = [reason for reason in row["exclusion_reasons"] if reason not in GROUP_REASONS]
        cost = costs.get(row["root_enquiry_id"])
        episodes.append({**row, "assigned_arm": ALL, "eligible": not reasons, "exclusion_reasons": reasons,
                         **({"total_cost": cost["total_cost"], "known_cost": cost["known_cost"]} if cost else {})})
    return {**analysis, "episodes": episodes, "comparisons": [], "comparison_records": [], "cost_ledger": {**ledger, "per_episode": costs}}


def _without_group_reason(entry):
    reasons = [reason for reason in entry["unknown_reasons"] if reason != NO_LINK]
    if reasons or not entry["unknown_reasons"]:
        return {**entry, "unknown_reasons": reasons}
    known, exact = entry["known_cost"] or 0.0, entry["known_cost_exact"] or "0"  # every record is there, and this is their sum
    return {**entry, "unknown_reasons": [], "complete": True, "total_cost": known, "known_cost": known,
            "total_cost_exact": exact, "known_cost_exact": exact}


def measures(analysis) -> dict:
    """The rates and averages of the one group, in the form of a comparison record."""
    rows = [row for row in analysis["episodes"] if row["eligible"]]
    solved = [None if row["outcome"]["state"] == "unknown" else row["outcome"]["state"] == "resolved" for row in rows]
    return {
        "verified_resolution_rate": _rate(solved),
        "critical_initial_failure_rate": _rate([row["initial_failure"] for row in rows]),
        "cost_per_request": _average([row["total_cost"] for row in rows]),
        "human_minutes_per_request": _average([None if row["active_seconds"] is None else row["active_seconds"] / 60 for row in rows]),
    }


def _rate(found):
    known, good = sum(one is not None for one in found), sum(one is True for one in found)
    return {"counts": {ALL: {"n": len(found), "unknown": len(found) - known}},
            **({"assessable_rate": {ALL: good / known},
                "unknown_range": {ALL: [good / len(found), (good + len(found) - known) / len(found)]}} if known else {})}


def _average(numbers):
    """Only if it is known for every enquiry. An average over some of them would look like a result for all."""
    return {"mean_among_assessable": {ALL: sum(numbers) / len(numbers)}} if numbers and None not in numbers else {}
