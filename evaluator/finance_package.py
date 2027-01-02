"""Bind cost, service and downstream financial evidence to one reviewed comparison.

A finance package reads a published run bundle and one comparison record from it. It never edits
the analysis: the package is stored beside the run bundles under ``finance_packages/``, versioned
and content-addressed. Money is decimal throughout; durations are integer microseconds.

Three views stay separate: handling cost (from the reconciled cost ledger), downstream
transactions (incidents, refunds, claims posted by finance), and a conditional scenario (the
price per extra success at which a cost increase breaks even). Released active work is capacity,
not money, and is reported on its own. Realized savings stay unknown.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .comparisons import percent
from .pilot_economics import break_even_thresholds


SCHEMA_VERSION = "finance-1.0"
ZERO = Decimal(0)
CENT = Decimal("0.01")
MICRO = Decimal("0.000001")
SETTLEMENTS = ("settled", "pending")
RECORD_KINDS = ("charge", "credit", "reversal")
DOWNSTREAM_SCOPES = ("included", "out_of_scope", "not_assessed")
EVIDENCE_STATUSES = ("illustrative", "company_reviewed")
REVIEW_STATES = ("draft", "reviewed")
PLACEHOLDER = re.compile(r"^(?:|-+|\.+|n/?a|none|null|tbd|tbc|todo|placeholder|pending|unknown|x+|\?+|example.*)$",
                         re.IGNORECASE)
INPUT_FIELDS = {"outcome", "payer", "currency", "horizon", "ledger_freeze", "evidence_status", "downstream",
                "scenario", "projection", "uncertainty", "review"}


# ----------------------------------------------------------------------------- helpers

def _canonical(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _pretty(payload) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
    return (body + "\n").encode("utf-8")


def _hash(payload) -> str:
    return sha256(_canonical(payload)).hexdigest()[:24]


def _decimal(value, field, *, signed=True) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"{field} must be a decimal string or an integer (floats are not exact).")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValueError(f"{field} is not a decimal number.") from exc
    if not number.is_finite() or abs(number) > Decimal("1e15") or (not signed and number < 0):
        raise ValueError(f"{field} is out of range.")
    return number


def _optional_decimal(value):
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def money(value: Decimal | None) -> str | None:
    """Exact decimal string with at least two decimal places ($0.40, not $0.4)."""
    if value is None:
        return None
    value = value.normalize()
    if value == 0:
        return "0.00"
    if value.as_tuple().exponent > -2:
        value = value.quantize(CENT)
    return format(value, "f")


def _number_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value.normalize(), "f") if value else "0"


def _ref(value, field) -> str:
    if not isinstance(value, str) or PLACEHOLDER.match(value.strip()) or len(value) > 200:
        raise ValueError(f"{field} must be a specific reviewed reference, not a placeholder.")
    return value.strip()


def _time(value, field) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO 8601 timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO 8601 timestamp.") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a time zone.")
    return parsed.astimezone(timezone.utc)


def _month(value, field) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise ValueError(f"{field} must be a YYYY-MM month.")
    return value


def _microseconds(seconds) -> int | None:
    number = _optional_decimal(seconds)
    if number is None or number < 0:
        return None
    return int((number / MICRO).to_integral_value())


# ----------------------------------------------------------------------------- bundle and record

def load_run_bundle(bundle_path) -> tuple[dict, str]:
    """Read a published run bundle, verify every artifact hash and return (analysis, bundle_sha256)."""
    bundle = Path(bundle_path)
    manifest_bytes = (bundle / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict) or "analysis.json" not in artifacts:
        raise ValueError("The run bundle manifest does not list analysis.json.")
    for name, expected in artifacts.items():
        path = bundle / name
        if Path(name).name != name or path.is_symlink() or not path.is_file():
            raise ValueError(f"The run bundle artifact is missing or unsafe: {name}")
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"The run bundle artifact does not match its manifest hash: {name}")
    analysis = json.loads((bundle / "analysis.json").read_bytes())
    return analysis, sha256(manifest_bytes).hexdigest()


def find_comparison(analysis: dict, comparison_id: str) -> dict:
    for record in analysis.get("comparison_records") or ():
        if isinstance(record, dict) and record.get("comparison_id") == comparison_id:
            if record.get("schema_version") != "comparison-1.0":
                raise ValueError("The comparison record has an unsupported schema version.")
            return record
    raise ValueError(f"The run bundle has no comparison record {comparison_id!r}.")


# ----------------------------------------------------------------------------- inputs

def validate_inputs(inputs: dict) -> dict:
    """Check the finance inputs. Pasted intervals and placeholder references are rejected."""
    if not isinstance(inputs, dict):
        raise ValueError("Finance inputs must be a JSON object.")
    extra = set(inputs) - INPUT_FIELDS
    if extra:
        raise ValueError(f"Unknown finance inputs: {', '.join(sorted(extra))}.")
    for field in ("outcome", "payer", "currency", "horizon", "ledger_freeze"):
        if field not in inputs:
            raise ValueError(f"Finance inputs need {field}.")
    if not isinstance(inputs["outcome"], str) or not inputs["outcome"]:
        raise ValueError("outcome must name a metric in the comparison record.")
    _ref(inputs["payer"], "payer")
    if not isinstance(inputs["currency"], str) or not re.fullmatch(r"[A-Z]{3}", inputs["currency"]):
        raise ValueError("currency must be a three-letter ISO code.")
    horizon = inputs["horizon"]
    if not isinstance(horizon, list) or len(horizon) != 2:
        raise ValueError("horizon must be [first month, last month].")
    if _month(horizon[0], "horizon start") > _month(horizon[1], "horizon end"):
        raise ValueError("The horizon ends before it starts.")
    _time(inputs["ledger_freeze"], "ledger_freeze")
    if inputs.get("evidence_status", "illustrative") not in EVIDENCE_STATUSES:
        raise ValueError("evidence_status must be illustrative or company_reviewed.")

    uncertainty = inputs.get("uncertainty")
    if uncertainty is not None:
        if not isinstance(uncertainty, dict) or set(uncertainty) - {"source", "review_ref"}:
            raise ValueError("uncertainty must reference the comparison record's interval "
                             "({\"source\": \"comparison_record\", \"review_ref\": ...}); pasted intervals are rejected.")
        if uncertainty.get("source") != "comparison_record":
            raise ValueError("uncertainty must come from the comparison record; pasted intervals are rejected.")
        _ref(uncertainty.get("review_ref"), "uncertainty.review_ref")

    downstream = inputs.get("downstream") or {"scope": "not_assessed"}
    if not isinstance(downstream, dict) or downstream.get("scope") not in DOWNSTREAM_SCOPES:
        raise ValueError("downstream.scope must be included, out_of_scope or not_assessed.")
    if downstream["scope"] != "included" and (downstream.get("records") or downstream.get("buckets")):
        raise ValueError("Downstream records need downstream.scope = included.")
    buckets = downstream.get("buckets") or []
    seen = set()
    for bucket in buckets:
        if not isinstance(bucket, dict) or set(bucket) - {"bucket_id", "linkage_ref", "verified_empty_ref"}:
            raise ValueError("Each downstream bucket needs bucket_id, linkage_ref and optionally verified_empty_ref.")
        _ref(bucket.get("bucket_id"), "bucket_id")
        if bucket["bucket_id"] in seen:
            raise ValueError("Duplicate downstream bucket identifier.")
        seen.add(bucket["bucket_id"])
        if bucket.get("linkage_ref") is not None:
            _ref(bucket["linkage_ref"], "linkage_ref")
        if bucket.get("verified_empty_ref") is not None:
            _ref(bucket["verified_empty_ref"], "verified_empty_ref")
    for name in downstream.get("required_buckets") or ():
        _ref(name, "required bucket")
    if set(downstream) - {"scope", "buckets", "records", "required_buckets"}:
        raise ValueError("Unknown downstream fields.")
    for index, record in enumerate(downstream.get("records") or ()):
        _validate_record(record, f"downstream.records[{index}]")

    scenario = inputs.get("scenario") or {}
    if not isinstance(scenario, dict) or set(scenario) - {"values_per_success"}:
        raise ValueError("scenario accepts values_per_success only.")
    for value in scenario.get("values_per_success") or ():
        _decimal(value, "values_per_success", signed=False)
    projection = inputs.get("projection")
    if projection is not None:
        if not isinstance(projection, dict) or set(projection) != {"enquiries_per_month", "months", "basis_ref"}:
            raise ValueError("projection needs enquiries_per_month, months and basis_ref.")
        for field in ("enquiries_per_month", "months"):
            if type(projection[field]) is not int or not 0 < projection[field] <= 10**9:
                raise ValueError(f"projection.{field} must be a positive integer.")
        _ref(projection["basis_ref"], "projection.basis_ref")
    review = inputs.get("review") or {}
    if not isinstance(review, dict) or set(review) - {"state", "reviewer", "evidence_refs"}:
        raise ValueError("review accepts state, reviewer and evidence_refs.")
    if review.get("state", "draft") not in REVIEW_STATES:
        raise ValueError("review.state must be draft or reviewed.")
    if review.get("state") == "reviewed":
        _ref(review.get("reviewer"), "review.reviewer")
        if not review.get("evidence_refs"):
            raise ValueError("A reviewed package needs evidence references.")
    for value in review.get("evidence_refs") or ():
        _ref(value, "review.evidence_refs")
    return inputs


RECORD_FIELDS = {"item_id", "bucket_id", "source_document", "source_line", "kind", "amount", "currency",
                 "payer", "incurred_at", "posted_at", "settlement", "root_enquiry_id", "allocations", "reverses"}


def _validate_record(record, field):
    if not isinstance(record, dict) or set(record) - RECORD_FIELDS:
        raise ValueError(f"{field} has unknown or missing fields.")
    for key in ("item_id", "bucket_id", "source_document", "source_line", "payer"):
        _ref(record.get(key), f"{field}.{key}")
    if record.get("kind", "charge") not in RECORD_KINDS:
        raise ValueError(f"{field}.kind must be charge, credit or reversal.")
    if record.get("settlement") not in SETTLEMENTS:
        raise ValueError(f"{field}.settlement must be settled or pending.")
    amount = _decimal(record.get("amount"), f"{field}.amount")
    kind = record.get("kind", "charge")
    if (kind == "charge") != (amount > 0) and amount != 0:
        raise ValueError(f"{field}: charges are positive; credits and reversals are negative.")
    if kind == "reversal" and not record.get("reverses"):
        raise ValueError(f"{field}: a reversal names the item it reverses.")
    _time(record.get("incurred_at"), f"{field}.incurred_at")
    _time(record.get("posted_at"), f"{field}.posted_at")
    if not isinstance(record.get("currency"), str):
        raise ValueError(f"{field}.currency is required.")
    allocations = record.get("allocations")
    if (allocations is None) == (record.get("root_enquiry_id") is None):
        raise ValueError(f"{field} needs either root_enquiry_id or explicit allocations.")
    if allocations is not None:
        if not isinstance(allocations, list) or not allocations:
            raise ValueError(f"{field}.allocations must list root_enquiry_id and amount.")
        total = ZERO
        for share in allocations:
            if not isinstance(share, dict) or set(share) != {"root_enquiry_id", "amount"}:
                raise ValueError(f"{field}.allocations entries need root_enquiry_id and amount.")
            total += _decimal(share["amount"], f"{field}.allocations.amount")
        if total != amount:
            raise ValueError(f"{field}: allocations must sum exactly to the amount.")


# ----------------------------------------------------------------------------- views

def comparison_population(analysis, record, arms):
    """The comparison record's own enquiries per arm: ``record["population_ids"]``, never the dataset-wide arms.

    Returns ({arm: [episode rows in ID order]}, reasons). Every finance view uses exactly these
    enquiries, so the cost, the downstream items and the outcome gain describe the same population.
    """
    reasons = []
    ids = record.get("population_ids")
    if not isinstance(ids, dict) or not all(isinstance(ids.get(arm), list) for arm in arms):
        return {arm: [] for arm in arms}, [{
            "code": "comparison_population_unavailable",
            "detail": "The comparison record does not list its enquiries (population_ids); finance cannot "
                      "be restricted to the compared population."}]
    episodes = {row.get("root_enquiry_id"): row for row in analysis.get("episodes") or ()}
    population = {}
    for arm in arms:
        rows, absent = [], []
        for root in sorted(set(ids[arm])):
            row = episodes.get(root)
            if row is None:
                absent.append(root)
            else:
                rows.append(row)
        if absent:
            reasons.append({"code": "population_id_not_in_analysis",
                            "detail": f"{arm}: {len(absent)} ({', '.join(absent[:5])})"})
        expected = (record.get("counts") or {}).get("eligible", {}).get(arm)
        if expected is not None and expected != len(set(ids[arm])):
            reasons.append({"code": "eligible_count_differs_from_comparison", "detail": arm})
        population[arm] = rows
    return population, reasons


def _named_difference(arms, values):
    """Candidate minus comparator, read by policy name (never by dictionary order)."""
    comparator, candidate = arms
    left, right = values.get(comparator), values.get(candidate)
    delta = right - left if left is not None and right is not None else None
    return delta, {"comparator": comparator, "candidate": candidate, "direction": "candidate_minus_comparator",
                   "candidate_minus_comparator": money(delta)}


def _in_horizon(month, horizon):
    return month is not None and horizon[0] <= month <= horizon[1]


def _handling_view(analysis, record, arms, currency, population, population_reasons, horizon):
    """Handling cost per compared enquiry, counting only ledger entries whose period lies in the horizon.

    Entries for a compared enquiry outside the horizon are excluded and listed, as downstream items
    incurred outside the horizon are; an entry without a period leaves that enquiry's cost unknown.
    """
    ledger = analysis.get("cost_ledger") or {}
    per_episode = ledger.get("per_episode") or {}
    reasons = list(population_reasons)
    if ledger.get("currency") != currency:
        reasons.append({"code": "ledger_currency_differs", "detail": f"ledger={ledger.get('currency')}"})
    compared = {row.get("root_enquiry_id") for rows in population.values() for row in rows}
    outside, undated = defaultdict(lambda: ZERO), set()
    excluded_entries = []
    for entry in ledger.get("entries") or ():
        root = entry.get("root_enquiry_id")
        if root not in compared or entry.get("currency") != ledger.get("currency"):
            continue
        amount = _optional_decimal(entry.get("amount_exact"))
        period = entry.get("period")
        if amount is None:
            continue
        if not isinstance(period, str) or not re.fullmatch(r"\d{4}-\d{2}", period):
            undated.add(root)
        elif not _in_horizon(period, horizon):
            outside[root] += amount
            excluded_entries.append({"root_enquiry_id": root, "category": entry.get("category"), "period": period,
                                     "amount": money(amount), "reason": "incurred_outside_horizon",
                                     "refs": entry.get("refs")})
    received_outside = {arm: sorted(row.get("root_enquiry_id") for row in rows
                                    if not _in_horizon(str(row.get("received_at") or "")[:7] or None, horizon))
                        for arm, rows in population.items()}
    if any(received_outside.values()):
        reasons.append({"code": "compared_enquiries_received_outside_horizon",
                        "detail": ", ".join(f"{arm}: {len(ids)}" for arm, ids in received_outside.items() if ids)})
    per_enquiry, totals, counts, missing, modeled = {}, {}, {}, {}, False
    for arm in arms:
        rows = population[arm]
        counts[arm] = len(rows)
        known, unknown = ZERO, 0
        for row in rows:
            root = row.get("root_enquiry_id")
            cost = per_episode.get(root) or {}
            value = _optional_decimal(cost.get("total_cost_exact"))
            if value is None or root in undated:
                unknown += 1
                continue
            known += value - outside.get(root, ZERO)
            modeled = modeled or bool(cost.get("estimated"))
        missing[arm] = unknown
        totals[arm] = known
        per_enquiry[arm] = known / len(rows) if rows and not unknown and not reasons else None
    complete = all(value is not None for value in per_enquiry.values())
    if not complete and not reasons:
        reasons.append({"code": "episode_costs_incomplete",
                        "detail": ", ".join(f"{arm}: {n} without a complete cost" for arm, n in missing.items() if n)
                        or "no eligible enquiries"})
    unallocated = sum((_optional_decimal(row.get("unallocated_exact")) or ZERO
                       for row in ledger.get("reconciliation") or () if row.get("currency") == currency), ZERO)
    status = "partial" if not complete else "modeled" if modeled else "complete"
    delta, difference = _named_difference(arms, per_enquiry)
    return {
        "status": status,
        "per_enquiry": {arm: money(value) for arm, value in per_enquiry.items()},
        "delta_per_enquiry": money(delta),
        "difference": difference,
        "population_ids": {arm: [row.get("root_enquiry_id") for row in population[arm]] for arm in arms},
        "excluded_entries": excluded_entries,
        "period_rule": ("Ledger entries for the compared enquiries count when their period lies in the horizon "
                        f"{horizon[0]} to {horizon[1]}; others are excluded and listed."),
        "unallocated": money(unallocated),
        "observed_pilot_expense": {arm: money(value) for arm, value in totals.items()},
        "eligible_enquiries": counts,
        "enquiries_without_complete_cost": missing,
        "shared_cost_basis": sorted({row.get("basis") for row in ledger.get("shared_costs") or () if row.get("basis")}),
        "reasons": reasons,
        "denominator": {arm: f"{money(totals[arm])} / {counts[arm]} eligible enquiries = {money(per_enquiry[arm])}"
                        for arm in arms if per_enquiry[arm] is not None},
    }, delta


def _roots_of(record):
    if record.get("allocations") is not None:
        return frozenset(share["root_enquiry_id"] for share in record["allocations"])
    return frozenset({record.get("root_enquiry_id")})


def _reconcile_reversal(record, original, remaining):
    """Why a credit or reversal cannot be applied against the item it names, or None if it can."""
    if original is None:
        return "reversal_without_original"
    if original.get("kind", "charge") != "charge":
        return "reversal_of_non_charge"
    if record["payer"] != original["payer"]:
        return "reversal_payer_differs"
    if record["currency"] != original["currency"]:
        return "reversal_currency_differs"
    if _roots_of(record) != _roots_of(original):
        return "reversal_allocation_differs"
    if -Decimal(str(record["amount"])) > remaining:
        return "reversal_exceeds_original"
    return None


def _downstream_view(inputs, analysis, arms, freeze, horizon, population=None, population_reasons=()):
    spec = inputs.get("downstream") or {"scope": "not_assessed"}
    scope = spec["scope"]
    if scope != "included":
        zero = None if scope == "not_assessed" else ZERO
        _, difference = _named_difference(arms, {arm: zero for arm in arms})
        return {"status": "unknown" if scope == "not_assessed" else "reconciled", "scope": scope,
                "net_per_enquiry": {arm: None if scope == "not_assessed" else "0.00" for arm in arms},
                "delta_per_enquiry": None if scope == "not_assessed" else "0.00", "difference": difference,
                "items": [], "excluded_items": [], "buckets": [], "reasons": []}, zero
    root_arm = {row["root_enquiry_id"]: arm for arm in arms for row in (population or {}).get(arm, ())}
    counts = {arm: sum(1 for value in root_arm.values() if value == arm) for arm in arms}
    items, excluded, buckets, reasons = reconcile_records(inputs, root_arm, freeze, horizon)
    reasons = [*population_reasons, *reasons]

    pending = {arm: sum(1 for i in items if i["arm"] == arm and i["settlement"] == "pending") for arm in arms}
    for arm, n in pending.items():
        if n:
            reasons.append({"code": "pending_settlement", "detail": f"{arm}: {n} unsettled item(s) are unknown"})
    blocked = any(r["code"] != "pending_settlement" for r in reasons)
    settled = {arm: sum((Decimal(i["net"]) for i in items if i["arm"] == arm and i["settlement"] == "settled"), ZERO)
               for arm in arms}
    net = {arm: (settled[arm] / counts[arm] if counts[arm] and not pending[arm] and not blocked else None)
           for arm in arms}
    status = "reconciled" if all(v is not None for v in net.values()) else (
        "partial" if any(v is not None for v in net.values()) or any(settled.values()) else "unknown")
    delta, difference = _named_difference(arms, net if status == "reconciled" else {})
    return {
        "status": status, "scope": scope,
        "net_per_enquiry": {arm: money(v) for arm, v in net.items()},
        "settled_subtotal": {arm: money(v) for arm, v in settled.items()},
        "delta_per_enquiry": money(delta),
        "difference": difference,
        "items": items, "excluded_items": excluded, "buckets": buckets, "reasons": reasons,
        "eligibility": ("Items for the comparison record's enquiries incurred within the horizon and posted on "
                        "or before the ledger freeze count, including late postings; pending items are unknown; "
                        "later postings and credits enter a new revision; each source document line counts once; "
                        "a credit or reversal counts only against its original's payer, currency and enquiries, "
                        "up to the original's remaining amount."),
    }, delta


def reconcile_records(inputs, root_arm, freeze, horizon):
    """The posted finance records that count for these enquiries: (items, excluded, buckets, reasons).

    ``root_arm`` maps each enquiry to its group. A record outside it is excluded, never dropped silently.
    """
    spec = inputs.get("downstream") or {}
    payer, currency = inputs["payer"], inputs["currency"]
    first, last = horizon
    items, excluded, reasons = [], [], []
    by_identity = {}
    item_ids = {}
    unique = []
    for record in spec.get("records") or ():
        identity = (record["source_document"], record["source_line"])
        canonical = _canonical({**record, "item_id": None})  # the same source line under another item ID
        source = f"{identity[0]}#{identity[1]}"
        if identity in by_identity:
            same = by_identity[identity] == canonical
            if not same:
                reasons.append({"code": "conflicting_source_line", "detail": source})
            excluded.append({"item_id": record["item_id"], "source": source,
                             "reason": "duplicate_source_line" if same else "conflicting_source_line"})
            continue
        by_identity[identity] = canonical
        if record["item_id"] in item_ids:
            raise ValueError(f"Duplicate downstream item_id with different source lines: {record['item_id']}")
        item_ids[record["item_id"]] = record
        unique.append(record)

    # Credits and reversals are applied against the original they name, in posting order: same payer,
    # currency and enquiry allocation, and never more than the original's remaining amount.
    remaining = {item: Decimal(str(record["amount"])) for item, record in item_ids.items()
                 if record.get("kind", "charge") == "charge"}
    rejected = {}
    for record in sorted((r for r in unique if r.get("reverses")), key=lambda r: (r["posted_at"], r["item_id"])):
        original = item_ids.get(record["reverses"])
        why = _reconcile_reversal(record, original, remaining.get(record["reverses"], ZERO))
        if why:
            rejected[record["item_id"]] = why
            reasons.append({"code": why, "detail": f"{record['item_id']} against {record['reverses']}"})
        else:
            remaining[record["reverses"]] += Decimal(str(record["amount"]))

    for record in unique:
        why = rejected.get(record["item_id"])
        incurred, posted = _time(record["incurred_at"], "incurred_at"), _time(record["posted_at"], "posted_at")
        if why:
            pass
        elif record["payer"] != payer:
            why = "other_payer"
        elif record["currency"] != currency:
            why = "other_currency"
        elif not first <= incurred.strftime("%Y-%m") <= last:
            why = "incurred_outside_horizon"
        elif posted > freeze:
            why = "posted_after_ledger_freeze"  # enters a later revision with a later freeze
        if why:
            excluded.append({"item_id": record["item_id"], "reason": why,
                             "source": f"{record['source_document']}#{record['source_line']}",
                             "amount": money(Decimal(str(record["amount"]))), "payer": record["payer"]})
            continue
        shares = (record["allocations"] if record.get("allocations") is not None
                  else [{"root_enquiry_id": record["root_enquiry_id"], "amount": record["amount"]}])
        for share in shares:
            root = share["root_enquiry_id"]
            arm = root_arm.get(root)
            entry = {"item_id": record["item_id"], "bucket_id": record["bucket_id"], "root_enquiry_id": root,
                     "arm": arm, "net": money(Decimal(str(share["amount"]))), "settlement": record["settlement"],
                     "payer": record["payer"], "kind": record.get("kind", "charge"),
                     "reverses": record.get("reverses"),
                     "source": f"{record['source_document']}#{record['source_line']}",
                     "posted_at": record["posted_at"], "allocation": "explicit" if record.get("allocations") else "single"}
            if arm is None:
                excluded.append({**entry, "reason": "root_not_in_comparison_population"})
            else:
                items.append(entry)
    counted = {entry["item_id"] for entry in items}
    for entry in items:
        target = entry.get("reverses")
        if target and target not in counted:
            # The original is excluded (outside the horizon, the freeze or the population) while its
            # reversal counts: the pair cannot be reconciled.
            reasons.append({"code": "reversal_original_not_counted", "detail": f"{entry['item_id']} against {target}"})

    declared = {bucket["bucket_id"]: bucket for bucket in spec.get("buckets") or ()}
    buckets = []
    for name in sorted(set(declared) | set(spec.get("required_buckets") or ()) | {i["bucket_id"] for i in items}):
        bucket = declared.get(name)
        bucket_items = [i for i in items if i["bucket_id"] == name]
        if bucket is None:
            state = "missing"
            reasons.append({"code": "missing_bucket" if not bucket_items else "undeclared_bucket", "detail": name})
        elif not bucket.get("linkage_ref"):
            state = "unlinked"
            reasons.append({"code": "bucket_without_enquiry_linkage", "detail": name})
        elif bucket_items:
            state = "records"
        elif bucket.get("verified_empty_ref"):
            state = "verified_empty"  # a reviewed empty bucket is zero
        else:
            state = "missing"  # an empty bucket without verification is unknown, not zero
            reasons.append({"code": "bucket_not_verified_empty", "detail": name})
        buckets.append({"bucket_id": name, "state": state, "items": len(bucket_items),
                        "linkage_ref": (bucket or {}).get("linkage_ref"),
                        "verified_empty_ref": (bucket or {}).get("verified_empty_ref")})
    return items, excluded, buckets, reasons


def _capacity(population, arms):
    means = {}
    for arm in arms:
        rows = population[arm]
        values = [_microseconds(row.get("active_seconds")) for row in rows]
        if not rows or any(value is None for value in values):
            means[arm] = None
            continue
        means[arm] = Decimal(sum(values)) / len(rows)
    comparator, candidate = arms  # released = comparator minus candidate, by name
    if means[comparator] is None or means[candidate] is None:
        return {"status": "unavailable", "active_hours_released_per_1000": None,
                "active_microseconds_per_enquiry": {arm: _number_text(v) for arm, v in means.items()}}
    released = (means[comparator] - means[candidate]) * 1000 / Decimal(3_600_000_000)
    return {"status": "measured", "active_hours_released_per_1000": _number_text(released),
            "active_microseconds_per_enquiry": {arm: _number_text(v) for arm, v in means.items()},
            "note": "Released active hours are capacity, not cash; they are not added to financial totals."}


def _assumption_sensitivity(cost_delta, gain, bounds, interval):
    """Break-even under the largest evidence assumptions: the gain's point, sampling and unknown-outcome limits."""
    if cost_delta is None:
        return []
    cases = [("Observed difference (point estimate)", gain)]
    if isinstance(interval, dict):
        level = percent(interval.get("confidence", 0.95))
        cases += [(f"Lower limit of the {level} sampling interval", _optional_decimal(interval.get("lower"))),
                  (f"Upper limit of the {level} sampling interval", _optional_decimal(interval.get("upper")))]
    if bounds:
        cases += [("Unknown outcomes least favourable", bounds[0]),
                  ("Unknown outcomes most favourable", bounds[1])]
    rows = []
    for assumption, value in cases:
        if value is None:
            continue
        if cost_delta == 0:
            threshold, reading = "0.00", "same handling cost: the service difference decides"
        elif value > 0:
            threshold = money(cost_delta / value) if cost_delta > 0 else "0.00"
            reading = "break-even value per extra success" if cost_delta > 0 else "cheaper and better: no threshold"
        elif cost_delta < 0:
            threshold = money(cost_delta / value) if value < 0 else "0.00"
            reading = "value per lost success that cancels the saving" if value < 0 else "cheaper with no loss"
        else:
            threshold, reading = "unbounded", "no gain: no price recovers the extra cost"
        rows.append({"assumption": assumption, "extra_successes_per_enquiry": _number_text(value),
                     "threshold": threshold, "reading": reading})
    return rows


def _scenario(record, outcome, cost_delta, basis, values):
    metric = (record.get("metrics") or {}).get(outcome)
    if not metric:
        return {"status": "unavailable", "reason": f"The comparison record has no metric {outcome!r}.",
                "break_even_per_extra_success": None, "worst_case": None, "sensitivity": []}
    difference = metric.get("difference") or {}
    gain = _optional_decimal(difference.get("point"))
    bounds = difference.get("unknown_range")
    bounds = tuple(_optional_decimal(v) for v in bounds) if isinstance(bounds, list) and len(bounds) == 2 else None
    if bounds and None in bounds:
        bounds = None
    shared = break_even_thresholds(cost_delta, gain, bounds)
    explanation = []
    if cost_delta is not None:
        explanation.append(f"Extra cost per enquiry ({basis}): {money(cost_delta)}.")
    if gain is not None:
        explanation.append(f"Extra successes per enquiry ({outcome}): {_number_text(gain)} "
                           f"({_number_text(gain * 1000)} per 1,000 enquiries).")
    if shared["point"] is not None:
        explanation.append(f"{money(cost_delta)} / {_number_text(gain)} = {money(shared['point'])} per extra success.")
    worst = None
    if shared["status"] in ("conditional_range", "no_finite_worst_case_threshold"):
        worst = money(shared["range"][1]) if shared["range"][1] is not None else "unbounded"
        if worst == "unbounded":
            explanation.append("The lower bound of the gain is not positive, so no price guarantees break-even.")
    sensitivity = []
    if gain is not None and cost_delta is not None:
        for value in values:
            price = Decimal(str(value))
            sensitivity.append({"value_per_success": money(price),
                                "net_value_per_enquiry": money(price * gain - cost_delta),
                                "net_value_bounds": [money(price * b - cost_delta) for b in bounds] if bounds else None})
    return {
        "status": "conditional" if cost_delta is not None and gain is not None else "unavailable",
        "basis": basis, "threshold_status": shared["status"],
        "assumption_sensitivity": _assumption_sensitivity(cost_delta, gain, bounds, difference.get("interval")),
        "break_even_per_extra_success": money(shared["point"]),
        "worst_case": worst, "best_case": money(shared["range"][0]) if shared["range"] else None,
        "sensitivity": sensitivity, "explanation": explanation,
        "note": "Conditional on the value per success, which is an assumption rather than evidence.",
    }


def _financial_effect(record, inputs, handling, downstream, outcome):
    reasons = []
    validation = record.get("validation") or {}
    if validation.get("status") != "decision_grade":
        reasons.append({"code": "comparison_not_decision_grade", "detail": validation.get("status")})
    metric = (record.get("metrics") or {}).get(outcome) or {}
    interval = (metric.get("difference") or {}).get("interval")
    uncertainty = inputs.get("uncertainty")
    if not isinstance(interval, dict) or (metric.get("difference") or {}).get("precision_status") != "estimated":
        reasons.append({"code": "no_applicable_interval_in_comparison_record", "detail": outcome})
    if uncertainty is None:
        reasons.append({"code": "uncertainty_not_reviewed", "detail": "Reference the record's interval with a review."})
    if handling["status"] == "partial":
        reasons.append({"code": "handling_cost_partial", "detail": None})
    if downstream["status"] != "reconciled":
        reasons.append({"code": "downstream_not_reconciled", "detail": downstream["status"]})
    return {"status": "unsupported" if reasons else "supported", "reasons": reasons,
            "uncertainty": ({"source": "comparison_record", "comparison_id": record.get("comparison_id"),
                             "metric": outcome, "interval": interval, "review_ref": uncertainty.get("review_ref")}
                            if uncertainty and isinstance(interval, dict) else None)}


# ----------------------------------------------------------------------------- build and store

def default_store(bundle_path) -> Path:
    """finance_packages/ beside the directory that holds the run bundles (git-ignored)."""
    return Path(bundle_path).resolve().parent.parent / "finance_packages"


def assess_finance(analysis: dict, bundle_sha256: str, comparison_id: str, inputs: dict) -> dict:
    """Build the package content (without a revision) from a verified analysis."""
    validate_inputs(inputs)
    record = find_comparison(analysis, comparison_id)
    arms = (record.get("comparator"), record.get("candidate"))
    if not all(isinstance(arm, str) for arm in arms) or arms[0] == arms[1]:
        raise ValueError("The comparison record must name two different arms.")
    ledger = analysis.get("cost_ledger") or {}
    ledger_payer = (ledger.get("scope") or {}).get("payer")
    if ledger_payer and ledger_payer != inputs["payer"]:
        raise ValueError(f"The package payer {inputs['payer']!r} differs from the cost ledger payer {ledger_payer!r}; "
                         "assess one payer at a time.")
    if ledger.get("currency") and ledger["currency"] != inputs["currency"]:
        raise ValueError(f"The package currency {inputs['currency']} differs from the cost ledger currency "
                         f"{ledger['currency']}; assess one currency at a time.")
    freeze = _time(inputs["ledger_freeze"], "ledger_freeze")
    provenance = analysis.get("run_provenance") or {}
    approval = provenance.get("intake_approval") or {}
    bindings = {
        "run_id": provenance.get("run_id"), "bundle_sha256": bundle_sha256, "comparison_id": comparison_id,
        "intake_approval_id": approval.get("approval_id") if isinstance(approval, dict) else None,
        "outcome": inputs["outcome"], "payer": inputs["payer"], "currency": inputs["currency"],
        "horizon": list(inputs["horizon"]), "ledger_freeze": freeze.isoformat().replace("+00:00", "Z"),
    }
    origin = (analysis.get("data_readiness") or {}).get("dataset_origin")
    evidence_status = inputs.get("evidence_status", "illustrative")
    if origin != "company":
        evidence_status = "illustrative"
    with localcontext() as context:
        context.prec = 36
        population, population_reasons = comparison_population(analysis, record, arms)
        handling, handling_delta = _handling_view(analysis, record, arms, inputs["currency"], population,
                                                  population_reasons, inputs["horizon"])
        downstream, downstream_delta = _downstream_view(inputs, analysis, arms, freeze, inputs["horizon"],
                                                        population, population_reasons)
        if handling_delta is not None and downstream_delta is not None:
            cost_delta, basis = handling_delta + downstream_delta, "handling and downstream"
        else:
            cost_delta, basis = handling_delta, "handling only"
        scenario = _scenario(record, inputs["outcome"], cost_delta, basis,
                             (inputs.get("scenario") or {}).get("values_per_success") or ())
        capacity = _capacity(population, arms)
        projection = None
        if inputs.get("projection") and handling["per_enquiry"].get(arms[1]) is not None:
            spec = inputs["projection"]
            volume = spec["enquiries_per_month"] * spec["months"]
            projection = {
                "basis_ref": spec["basis_ref"], "enquiries": volume,
                "projected_operating_cost": money(Decimal(handling["per_enquiry"][arms[1]]) * volume),
                "projected_handling_change": money(handling_delta * volume) if handling_delta is not None else None,
                "label": "projection from explicit inputs; not observed",
            }
    net = {
        "comparator": arms[0], "candidate": arms[1], "direction": "candidate_minus_comparator",
        "change_per_enquiry": money(cost_delta) if basis == "handling and downstream" else None,
        "reduction_per_enquiry": money(-cost_delta) if basis == "handling and downstream" else None,
        "explanation": (f"handling {handling['delta_per_enquiry']} + downstream {downstream['delta_per_enquiry']} "
                        f"= {money(cost_delta)} per enquiry" if basis == "handling and downstream" else
                        "Net change needs complete handling cost and reconciled downstream items."),
    }
    effect = _financial_effect(record, inputs, handling, downstream, inputs["outcome"])
    review = inputs.get("review") or {}
    body = {
        "schema_version": SCHEMA_VERSION,
        "bindings": bindings,
        "comparison": {"comparator": arms[0], "candidate": arms[1],
                       "validation_status": (record.get("validation") or {}).get("status"),
                       "population_size": {arm: len(population[arm]) for arm in arms}},
        "views": {"handling": handling, "downstream": downstream, "scenario": scenario},
        "net": net,
        "capacity": capacity,
        "projection": projection,
        "realized_savings": {"status": "unknown",
                             "reason": "Realized savings need post-decision finance records; none are assessed here."},
        "financial_effect": effect,
        "evidence_status": evidence_status,
        "review": {"state": review.get("state", "draft"), "reviewer": review.get("reviewer"),
                   "evidence_refs": list(review.get("evidence_refs") or ())},
    }
    body["package_id"] = _hash({"bindings": bindings, "inputs": inputs})
    return body


def _lineage_id(bindings):
    keys = ("run_id", "bundle_sha256", "comparison_id", "outcome", "payer", "currency", "horizon")
    return _hash({key: bindings[key] for key in keys})


def _publish(directory: Path, artifacts: dict[str, bytes]) -> Path:
    """Atomically publish a content-addressed directory, as reporting.write_run_bundle does."""
    directory.parent.mkdir(parents=True, exist_ok=True)

    def verify_existing():
        if directory.is_symlink() or not directory.is_dir():
            raise FileExistsError(f"The package destination is occupied: {directory}")
        if {path.name for path in directory.iterdir()} != set(artifacts):
            raise FileExistsError(f"Existing package contents differ: {directory}")
        for name, expected in artifacts.items():
            path = directory / name
            if path.is_symlink() or not path.is_file() or path.read_bytes() != expected:
                raise FileExistsError(f"Existing package content differs: {path}")

    if directory.exists() or directory.is_symlink():
        verify_existing()
        return directory
    with TemporaryDirectory(dir=directory.parent, prefix=".staging-") as temporary:
        staged = Path(temporary) / "package"
        staged.mkdir()
        for name, content in artifacts.items():
            (staged / name).write_bytes(content)
        try:
            staged.rename(directory)
        except OSError:
            if not directory.exists():
                raise
            verify_existing()
    return directory


def list_revisions(store, lineage_id) -> list[dict]:
    folder = Path(store) / lineage_id
    revisions = []
    if folder.is_dir():
        for path in sorted(folder.glob("r*-*/package.json")):
            revisions.append(json.loads(path.read_bytes()))
    return sorted(revisions, key=lambda package: package["revision"])


def build_finance_package(bundle_path, comparison_id, inputs, *, store=None, write=True) -> dict:
    """Return the finance package for one comparison in a run bundle, stored as a new revision.

    Rebuilding with identical inputs returns the stored revision. Changed inputs (a later
    freeze, a new posting or credit) create the next revision, which supersedes the previous one.
    """
    analysis, bundle_sha = load_run_bundle(bundle_path)
    body = assess_finance(analysis, bundle_sha, comparison_id, inputs)
    store = Path(store) if store is not None else default_store(bundle_path)
    lineage = _lineage_id(body["bindings"])
    existing = list_revisions(store, lineage)
    for package in existing:
        if package["package_id"] == body["package_id"]:
            return package
    previous = existing[-1] if existing else None
    package = {**body, "lineage_id": lineage, "revision": (previous["revision"] + 1) if previous else 1,
               "supersedes": previous["package_id"] if previous else None}
    if write:
        directory = store / lineage / f"r{package['revision']:04d}-{package['package_id']}"
        content = {"package.json": _pretty(package), "inputs.json": _pretty(inputs)}
        _publish(directory, content)
        package["path"] = str(directory)
    return package


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluator.finance_package", description=__doc__.split("\n")[0])
    parser.add_argument("bundle", type=Path, help="Published run bundle directory (run-<id>).")
    parser.add_argument("--comparison-id", required=True, help="comparison_id from the bundle's comparison records.")
    parser.add_argument("--inputs", type=Path, required=True, help="Finance inputs JSON (payer, currency, horizon, ...).")
    parser.add_argument("--store", type=Path, help="Package store (default: finance_packages/ beside the runs folder).")
    parser.add_argument("--dry-run", action="store_true", help="Print the package without storing a revision.")
    args = parser.parse_args(argv)
    try:
        inputs = json.loads(args.inputs.read_bytes())
        package = build_finance_package(args.bundle, args.comparison_id, inputs, store=args.store,
                                        write=not args.dry_run)
    except (OSError, ValueError, FileExistsError) as exc:
        parser.exit(2, f"Finance package rejected: {exc}\n")
    print(json.dumps(package, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
