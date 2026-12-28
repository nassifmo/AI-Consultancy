"""Does a difference between two groups come from the work, or from how much of it we could check?

A verified rate counts an unknown outcome as "not verified". The group with more missing records therefore
looks worse than it is. For every compared measure this module reports:

* the share of each group that could be checked, and a warning when the two shares lie too far apart;
* the difference among the enquiries whose result is known, with the assumption behind it;
* the tipping point: the rate that the unknown enquiries of the better group would need for the difference
  to disappear. The closer it is to that group's known rate, the weaker the conclusion;
* what the difference supports.

The limits are settings of the analysis (report Table "Parameter and target values").
"""

from math import isclose

GAP_LIMIT = 0.05      # the shares of two groups that could be checked may differ by at most this much
UNKNOWN_LIMIT = 0.10  # largest share of unknown outcomes in one group
LOWER_IS_BETTER = {"critical_initial_failure_rate"}
ASSUMPTION = ("Within each group, the enquiries with an unknown result would have turned out like those with a known "
              "result. The records cannot prove this; the tipping point shows how much it matters.")
CONCLUSIONS = {
    "holds_in_every_case": "Holds however the unknown enquiries turned out",
    "estimated": "Supported by the interval, and by the enquiries with a known result",
    "needs_judgement": "Seen among known results only: a person must judge whether missing records could explain it",
    "not_settled": "Not settled",
}


def gap(first, second, limit):
    """Second minus first share that could be checked."""
    if first is None or second is None:
        return {"difference": None, "limit": limit, "flagged": False}
    difference = second - first
    return {"difference": difference, "limit": limit,
            "flagged": abs(difference) > limit and not isclose(abs(difference), limit, abs_tol=1e-9)}


def tipping_point(metric, names, groups):
    """The rate that the better group's unknown enquiries need for the difference among known results to disappear.

    The unknown enquiries of the other group are kept at that group's known rate.
    """
    rates = [group["assessable_rate"] for group in groups]
    if None in rates:
        return None
    if isclose(*rates, abs_tol=1e-12):
        return {"status": "no_difference"}
    better = (rates[1] > rates[0]) != (metric in LOWER_IS_BETTER)
    group = groups[better]
    result = {"arm": names[better], "known_rate": rates[better], "unknown": group["unknown"]}
    if not group["unknown"]:
        return {**result, "status": "nothing_unknown"}
    needed = (rates[not better] * group["n"] - group["true"]) / group["unknown"]
    return {**result, "status": "can_disappear", "rate_needed": needed} if 0 <= needed <= 1 else {
        **result, "status": "cannot_disappear"}


def tipping_text(tip):
    """The tipping point as one sentence, or None."""
    if not tip or tip["status"] == "no_difference":
        return None
    unknown = f"{tip['unknown']:,} unknown {'enquiry' if tip['unknown'] == 1 else 'enquiries'} of {tip['arm']}"
    return {
        "nothing_unknown": f"Every enquiry of {tip['arm']} has a known result.",
        "cannot_disappear": f"The {unknown} alone cannot remove the difference.",
        "can_disappear": f"The difference disappears if the {unknown} have a rate of {tip.get('rate_needed', 0):.1%} "
                         f"instead of {tip['known_rate']:.1%}.",
    }[tip["status"]]


def _side(interval):
    """+1 or -1 when the interval lies on one side of zero, otherwise 0."""
    if not interval:
        return 0
    return 1 if interval["lower"] > 0 else -1 if interval["upper"] < 0 else 0


def conclusion(difference, known, flagged):
    """What a difference supports, or None when no interval could be estimated.

    ``known`` is the difference among known results, or None for an average, which has no other estimate.
    """
    if difference["precision_status"] != "estimated":
        return None
    side, spread = _side(difference["interval"]), difference["unknown_range"]
    if side and spread and (spread[0] if side > 0 else -spread[1]) > 0:
        return "holds_in_every_case"
    if known is None:
        return "not_settled" if not side else "needs_judgement" if flagged else "estimated"
    if side and not flagged and (known["point"] or 0) * side > 0:
        return "estimated"
    return "needs_judgement" if _side(known["interval"]) else "not_settled"


def unknown_outcomes(arm, unknown, count, limit):
    """A warning when too many outcomes of one group are unknown, or None."""
    if not count or unknown / count <= limit:
        return None
    return {"code": "unknown_outcomes_above_limit", "arm": arm, "unknown": unknown, "enquiries": count, "limit": limit,
            "detail": f"The outcome of {unknown:,} of {count:,} enquiries of {arm} is unknown ({unknown / count:.1%}, limit "
                      f"{limit:.0%}). Ask the company for the records that close them before using this comparison."}


def warnings(metrics, arms, unknown_limit):
    """Every coverage warning of one comparison, for a person."""
    found = []
    outcomes = (metrics.get("verified_resolution_rate") or {}).get("counts") or {}
    for arm in arms:
        counts = outcomes.get(arm) or {}
        if notice := unknown_outcomes(arm, counts.get("unknown", 0), counts.get("n", 0), unknown_limit):
            found.append(notice)
    for metric, values in metrics.items():
        shares, difference = [values["coverage"][arm] for arm in arms], values["coverage_gap"]
        if difference["flagged"]:
            found.append({"code": "coverage_gap", "metric": metric, "detail":
                          f"We could check {shares[0]:.1%} of {arms[0]} and {shares[1]:.1%} of {arms[1]}, "
                          f"{abs(difference['difference']) * 100:.1f} points apart (limit {difference['limit'] * 100:g}). "
                          "The difference can come from this gap alone."})
    return found
