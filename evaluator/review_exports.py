"""Downloads for one comparison, finance package and suggested decision.

The JSON, CSV and HTML files are built from the same records, so they show the same scope,
counts, bounds, blockers, versions and review state. Nothing here recalculates a result.
"""

from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
from html import escape
from io import StringIO
import json

from .comparisons import percent
from .coverage import CONCLUSIONS, tipping_text


def money(value, places=2):
    """Display an exact decimal string rounded for reading; the exact value stays in JSON."""
    if value in (None, ""):
        return "Not available"
    try:
        return f"{Decimal(str(value)).quantize(Decimal(1).scaleb(-places)):,}"
    except (InvalidOperation, ValueError):
        return str(value)


def _rate(value):
    return "Not available" if value is None else f"{value:.1%}"


def _span(values, fmt=_rate):
    return "Not available" if not values else " to ".join(fmt(value) for value in values)


def metric_rows(record):
    """One row per metric and arm: verified, assessable and unknown-range rates plus the difference."""
    rows = []
    for key, metric in (record or {}).get("metrics", {}).items():
        difference = metric.get("difference") or {}
        interval = difference.get("interval")
        proportion = metric.get("unit") == "proportion"
        fmt = _rate if proportion else (lambda value: "Not available" if value is None else f"{value:,.3f}")
        for arm in (record["comparator"], record["candidate"]):
            counts = (metric.get("counts") or {}).get(arm, {})
            rows.append({
                "metric": key, "arm": arm, "role": "comparator" if arm == record["comparator"] else "candidate",
                "n": counts.get("n"), "verified": counts.get("true"), "unknown": counts.get("unknown"),
                "verified_rate": fmt((metric.get("verified_rate") or {}).get(arm)),
                "assessable_rate": fmt((metric.get("assessable_rate") or {}).get(arm)),
                "unknown_range": _span((metric.get("unknown_range") or {}).get(arm), fmt),
                "difference": fmt(difference.get("point")),
                "difference_unknown_range": _span(difference.get("unknown_range"), fmt),
                "interval": (f"{percent(interval['confidence'])} {interval['method'].replace('_', ' ')}: "
                             f"{fmt(interval['lower'])} to {fmt(interval['upper'])}") if interval else "Not estimated",
                "precision": difference.get("precision_status", "not_reported"),
                "could_be_checked": _rate((metric.get("coverage") or {}).get(arm)),
                "coverage_gap": "Too large" if (metric.get("coverage_gap") or {}).get("flagged") else "Within the limit"
                                if metric.get("coverage_gap") else "Not reported",
                "known_results_difference": fmt((metric.get("known_difference") or {}).get("point")),
                "tipping_point": tipping_text((metric.get("known_difference") or {}).get("tipping_point")) or "",
                "conclusion": CONCLUSIONS.get(metric.get("conclusion"), "Not estimated"),
            })
    return rows


def gate_rows(decision):
    return [{"gate": gate["gate"], "status": gate["status"], "detail": gate.get("detail") or "",
             "resolve_with": gate.get("resolve_with") or ""} for gate in (decision or {}).get("gates", ())]


def _csv(rows):
    if not rows:
        return b""
    stream = StringIO()
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def _table(rows):
    if not rows:
        return "<p>None recorded.</p>"
    head = "".join(f"<th>{escape(str(key))}</th>" for key in rows[0])
    body = "".join("<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in row.values()) + "</tr>"
                   for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def summary(record, package=None, decision=None, review=None):
    """The shared facts every download states."""
    validation = (record or {}).get("validation", {})
    return {
        "comparison_id": record.get("comparison_id"), "experiment_id": record.get("experiment_id"),
        "comparator": record.get("comparator"), "candidate": record.get("candidate"),
        "scope": record.get("scope"), "validation_status": validation.get("status"),
        "design_valid": validation.get("design_valid"),
        "blockers": [reason.get("code") for reason in validation.get("reasons", ())],
        "coverage_warnings": [warning["detail"] for warning in record.get("coverage_warnings") or ()],
        "safety_status": (record.get("safety") or {}).get("status"),
        "schema_versions": {"comparison": record.get("schema_version"),
                            "finance": (package or {}).get("schema_version"),
                            "decision": (decision or {}).get("schema_version")},
        "finance_package_id": (package or {}).get("package_id"),
        "finance_revision": (package or {}).get("revision"),
        "financial_effect": ((package or {}).get("financial_effect") or {}).get("status"),
        "decision_id": (decision or {}).get("decision_id"),
        "suggested_action": (decision or {}).get("suggested_action"),
        "open_gates": [gate["gate"] for gate in (decision or {}).get("gates", ()) if gate["status"] != "passed"],
        "review_state": (review or {}).get("approval_state") or ("unsaved" if decision else None),
        "authorizes_deployment_change": False,
    }


def make_review_downloads(record, package=None, decision=None, review=None):
    """Return {filename: bytes} for the selected pair."""
    facts = summary(record, package, decision, review)
    files = {
        "comparison_record.json": json.dumps(record, indent=2, sort_keys=True, default=str).encode("utf-8"),
        "comparison_metrics.csv": _csv(metric_rows(record)),
    }
    if package:
        files["finance_package.json"] = json.dumps(package, indent=2, sort_keys=True, default=str).encode("utf-8")
    if decision:
        files["decision.json"] = json.dumps({**decision, "review": review and {
            "approval_state": review.get("approval_state"), "approval": review.get("approval")}},
            indent=2, sort_keys=True, default=str).encode("utf-8")
        files["decision_gates.csv"] = _csv(gate_rows(decision))
    handling = ((package or {}).get("views") or {}).get("handling") or {}
    scenario = ((package or {}).get("views") or {}).get("scenario") or {}
    finance_rows = [{"view": "handling", "status": handling.get("status"),
                     "detail": f"delta per enquiry {money(handling.get('delta_per_enquiry'))}"},
                    {"view": "downstream", "status": ((package or {}).get("views") or {}).get("downstream", {}).get("status"),
                     "detail": ""},
                    {"view": "scenario", "status": scenario.get("status"),
                     "detail": f"break-even per extra success {money(scenario.get('break_even_per_extra_success'))}; "
                               f"worst case {scenario.get('worst_case')}"}] if package else []
    html = f"""<!doctype html><html><head><meta charset="utf-8"><title>Comparison and decision review</title>
<style>body{{font:12pt sans-serif;color:#000;background:#fff;max-width:60rem;margin:auto;padding:1rem}}
table{{border-collapse:collapse;margin:.5rem 0}}td,th{{border:1px solid #000;padding:.2rem .4rem;text-align:left}}</style>
</head><body><h1>Comparison and decision review</h1>
<p>{escape(facts['candidate'] or '')} versus {escape(facts['comparator'] or '')}. Comparison {escape(str(facts['comparison_id']))}
({escape(str(facts['validation_status']))}). Nothing in this file changes a deployment.</p>
<h2>Facts</h2>{_table([{"field": key, "value": json.dumps(value, default=str) if isinstance(value, (dict, list)) else value}
                       for key, value in facts.items()])}
<h2>Metrics</h2>{_table(metric_rows(record))}
<h2>Financial assessment</h2>{_table(finance_rows)}
<h2>Gates</h2>{_table(gate_rows(decision))}
</body></html>"""
    files["decision_review.html"] = html.encode("utf-8")
    files["review_summary.json"] = json.dumps(facts, indent=2, sort_keys=True, default=str).encode("utf-8")
    return files
