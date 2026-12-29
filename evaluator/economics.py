"""Cost evidence for shipment enquiries, using the same observation window as the analysis."""

from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .exports import MEASURED_WORK_METHODS


AI_ARMS = {"agent_v1", "agent_v2"}
# Billable meters. Optional provider-native meters appear only when the run reports them.
USAGE_ITEMS = ("voice_minutes", "llm_tokens_in", "llm_tokens_out", "runs",
               "llm_cached_tokens_in", "llm_cache_write_tokens", "tool_calls")
BASE_USAGE_ITEMS = ("voice_minutes", "llm_tokens_in", "llm_tokens_out", "runs")
FIXED_ITEMS = ("platform_fee", "maintenance", "oversight", "amortized_setup")
INVOICE_ITEMS = (*USAGE_ITEMS, "platform_fee")
# Invoice rows may identify what they bill for; production-agent usage is allocated to enquiries,
# replay and evaluator inference are reported separately and never allocated.
COST_PURPOSES = ("production_agent", "replay", "evaluator_inference")
TARIFF_FIELDS = ("provider", "account_id", "billed_model")
COST_PARAMETERS = "cost_parameters.json"
ZERO = Decimal(0)
CENT = Decimal("0.01")
DECIMAL_DIVISION_RESIDUE = Decimal("0.000000000001")


def _decimal(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    # Finite, bounded amounts can be safely sent back as JSON numbers.
    return number if number.is_finite() and ZERO <= number <= Decimal("1e18") else None


def _day(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _period(value):
    if isinstance(value, str) and re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", value) and _day(value + "-01"):
        return value
    return None


def _currency(value):
    return value if isinstance(value, str) and re.fullmatch("[A-Z]{3}", value) else None


def _number(value):
    return float(value) if value is not None else None


def _exact(value):
    """Decimal as a plain string for exact downstream arithmetic; rounding is for display only."""
    return format(value.normalize(), "f") if isinstance(value, Decimal) else None


def _ref(filename, key):
    return f"{filename}#{key}"


def _rate(params, key):
    return _decimal(params.get(key))


def overlapping_work_ids(data):
    """Map each overlapping work ID to its first overlapping instant."""
    by_actor = defaultdict(list)
    enquiries = {row["enquiry_id"] for row in data.tables.get("enquiries", ())}
    cases = {
        row["case_id"] for row in data.tables.get("cases", ()) if row.get("enquiry_id") in enquiries
    }
    for row in data.tables.get("agent_work", ()):
        if row.get("enquiry_id") not in enquiries and row.get("case_id") not in cases:
            continue  # An orphan cannot invalidate known colleagues' work.
        start = data.time("agent_work", row.get("accepted_at"))
        end = data.time("agent_work", row.get("closed_at"))
        actor, identifier = row.get("agent_id"), row.get("work_id")
        if actor and identifier and start is not None and end is not None and start < end:
            if data.cutoff is None or start <= data.cutoff:
                by_actor[actor].append((start, end, identifier))
    overlapping = {}
    for intervals in by_actor.values():
        furthest = None
        for start, end, identifier in sorted(intervals):
            if furthest is not None and start < furthest[0]:
                overlapping.setdefault(identifier, start)
                overlapping.setdefault(furthest[1], start)
            if furthest is None or end > furthest[0]:
                furthest = (end, identifier)
    return overlapping


def tariff_key(row):
    """Provider, account/project and billed model or configuration, as one comparable key.

    An empty key means the row does not say which tariff it uses (legacy or blended)."""
    model = row.get("billed_model") or row.get("model")
    account = row.get("account_id") or row.get("project_id")
    values = [row.get("provider"), account, model]
    if not any(isinstance(value, str) and value.strip() for value in values):
        return ""
    return "|".join(value.strip() if isinstance(value, str) else "" for value in values)


def _meter(run):
    """Billable quantities for one run, following the provider's usage semantics.

    OpenAI reports cached input tokens inside ``input_tokens``; they are billed separately, so the
    uncached input meter is the difference. Anthropic reports cache reads and writes separately
    from ``input_tokens``. Reasoning tokens are already part of the output total and are never
    added again. Billed retries are runs and are metered like any other run.
    """
    voice = _decimal(run.get("voice_seconds"))
    provider = (run.get("provider") or "").strip().lower()
    tokens_in = _decimal(run.get("tokens_in"))
    meters = {
        "voice_minutes": voice / 60 if voice is not None else None,
        "llm_tokens_in": tokens_in,
        "llm_tokens_out": _decimal(run.get("tokens_out")),
        "runs": Decimal(1),
    }
    if provider == "openai" and run.get("cached_input_tokens") not in (None, ""):
        cached = _decimal(run.get("cached_input_tokens"))
        meters["llm_cached_tokens_in"] = cached
        meters["llm_tokens_in"] = (tokens_in - cached if tokens_in is not None and cached is not None
                                   and cached <= tokens_in else None)
    elif provider == "anthropic":
        for field, item in (("cache_read_input_tokens", "llm_cached_tokens_in"),
                            ("cache_creation_input_tokens", "llm_cache_write_tokens")):
            if run.get(field) not in (None, ""):
                meters[item] = _decimal(run.get(field))
    if run.get("tool_calls") not in (None, ""):
        meters["tool_calls"] = _decimal(run.get("tool_calls"))
    return meters


def _signed_decimal(value):
    """Like _decimal but keeps credits (negative amounts) so they can be documented."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and abs(number) <= Decimal("1e18") else None


def invoice_grain(row):
    return "line_items" if row.get("invoice_line_id") not in (None, "") else "monthly_aggregate"


def _reconciliation_controls(data, issues):
    controls, conflicted = {}, set()
    for row in data.conflicts.get("ai_invoice_reconciliation", ()):
        conflicted.add((row.get("period"), row.get("line_item"), row.get("currency")))
    for row in data.tables.get("ai_invoice_reconciliation", ()):
        key = (_period(row.get("period")), row.get("line_item"), _currency(row.get("currency")))
        expected = _signed_decimal(row.get("expected_amount"))
        approver = (row.get("approved_by") or "").strip()
        ref = (row.get("source_ref") or "").strip()
        if None in key or expected is None or not approver or not ref:
            issues.append({"code": "invalid_invoice_reconciliation", "period": row.get("period"),
                           "line_item": row.get("line_item"), "currency": row.get("currency")})
            continue
        controls[key] = {"expected_amount": expected, "approved_by": approver, "source_ref": ref}
    return controls, conflicted


def _invoice_lines(data, issues, groups_out=None, rows=None, conflicts=None):
    """Read billed amounts per monthly category and currency.

    Synthetic benchmarks supply one monthly aggregate per category. Company invoices may supply
    identified line items (billing_account_id, invoice_id, invoice_line_id). Each line must
    reconcile units x rate to its amount; the group must reconcile to an approved finance
    control total (ai_invoice_reconciliation.csv) before company costs count as complete.
    A single-rate, reconciled group feeds the ledger. Groups with several rates, credits or
    unresolved identities keep a documented subtotal with their source IDs and never fall
    back to an estimate labelled as complete.
    """
    groups_out = groups_out if groups_out is not None else []
    needs_finance_control = not data.reviewed_synthetic_fixture
    controls, control_conflicts = _reconciliation_controls(data, issues)
    rows_by_key = defaultdict(list)
    blocked = set()
    rows = data.tables.get("ai_invoice", ()) if rows is None else rows
    conflicts = data.conflicts.get("ai_invoice", ()) if conflicts is None else conflicts
    for row in rows:
        period, item, currency = _period(row.get("period")), row.get("line_item"), _currency(row.get("currency"))
        if period is None or item not in INVOICE_ITEMS or currency is None:
            issues.append({"code": "unsupported_invoice_row", "period": row.get("period"),
                           "line_item": item, "currency": row.get("currency"),
                           "amount": _number(_decimal(row.get("amount")))})
            if period is not None and item in INVOICE_ITEMS:
                blocked.add((period, item))
            continue
        tariff = tariff_key(row)
        if row not in rows_by_key[period, item, currency, tariff]:  # exact copies count once
            rows_by_key[period, item, currency, tariff].append(row)

    conflicted_groups = set()
    for row in conflicts:
        blocked.add((row.get("period"), row.get("line_item")))
        conflicted_groups.add((row.get("period"), row.get("line_item"), row.get("currency")))
        issues.append({"code": "conflicting_invoice_row", "period": row.get("period"),
                       "line_item": row.get("line_item"), "currency": row.get("currency"),
                       "amount": _number(_decimal(row.get("amount"))),
                       "invoice_line": "|".join(str(row.get(k) or "") for k in
                                                ("billing_account_id", "invoice_id", "invoice_line_id")) or None})

    staged = []
    for (period, item, currency, tariff), rows in sorted(rows_by_key.items()):
        grains = {invoice_grain(row) for row in rows}
        grain = grains.pop() if len(grains) == 1 else "mixed"
        line_ids = sorted("|".join(str(row.get(k)) for k in ("billing_account_id", "invoice_id", "invoice_line_id"))
                          for row in rows if invoice_grain(row) == "line_items")
        source = _ref("ai_invoice.csv", f"{period}/{item}/{currency}" + (f"/{tariff}" if tariff else ""))
        group = {"period": period, "line_item": item, "currency": currency, "tariff": tariff or None,
                 "grain": grain, "line_ids": line_ids, "source": source, "status": None, "subtotal": None,
                 "subtotal_exact": None, "reconciliation": None, "reasons": []}
        groups_out.append(group)
        values = []
        for row in rows:
            quantity, rate, amount = (_signed_decimal(row.get(f)) for f in ("quantity", "unit_price", "amount"))
            if None in (quantity, rate, amount) or abs(quantity * rate - amount) > CENT:
                group["reasons"].append("line_amount_does_not_match_units")
            values.append((quantity, rate, amount))
        known_amounts = [amount for _, _, amount in values if amount is not None]
        subtotal = sum(known_amounts, ZERO) if len(known_amounts) == len(values) else None
        group["subtotal"] = _number(subtotal)
        group["subtotal_exact"] = str(subtotal) if subtotal is not None else None
        rates = {rate for _, rate, _ in values}
        if grain == "mixed":
            group["reasons"].append("mixed_line_and_aggregate_rows")
        if grain == "monthly_aggregate" and len(values) != 1:
            group["reasons"].append("conflicting_or_invalid_invoice")
        if any(amount is not None and amount < ZERO for _, _, amount in values):
            group["reasons"].append("credit_line")
        if len(rates) > 1:
            group["reasons"].append("multiple_rates")
        if (period, item, currency) in conflicted_groups:
            group["reasons"].append("conflicting_line_versions")
        if any(g is not group and g["period"] == period and g["line_item"] == item
               and g["currency"] != currency for g in groups_out[:-1]):
            group["reasons"].append("multiple_currencies")
        if any(g is not group and g["period"] == period and g["line_item"] == item and g["currency"] == currency
               and bool(g["tariff"]) != bool(tariff) for g in groups_out[:-1]):
            group["reasons"].append("mixed_tariffed_and_untariffed_rows")
        staged.append((group, values, subtotal, rates))

    # A finance control total covers the period, category and currency across all tariffs.
    totals = defaultdict(lambda: ZERO)
    unknown_total = set()
    for group, _, subtotal, _ in staged:
        key3 = (group["period"], group["line_item"], group["currency"])
        if subtotal is None:
            unknown_total.add(key3)
        else:
            totals[key3] += subtotal
    parsed = {}
    for group, values, subtotal, rates in staged:
        period, item, currency, tariff = group["period"], group["line_item"], group["currency"], group["tariff"] or ""
        key3 = (period, item, currency)
        control = controls.get(key3)
        if key3 in control_conflicts:
            group["reasons"].append("conflicting_reconciliation")
        elif control is not None:
            group["reconciliation"] = {"expected_amount": _number(control["expected_amount"]),
                                       "expected_amount_exact": str(control["expected_amount"]),
                                       "approved_by": control["approved_by"], "source_ref": control["source_ref"]}
            if key3 in unknown_total or abs(totals[key3] - control["expected_amount"]) > CENT:
                group["reasons"].append("reconciliation_mismatch")
        elif needs_finance_control or group["grain"] != "monthly_aggregate":
            # Imported costs, and any identified invoice lines, count as a complete total only
            # against an approved finance control total for the period, category and currency.
            group["reasons"].append("finance_reconciliation_missing")
        if group["reasons"]:
            blocked.add((period, item))
            documentable = subtotal is not None and set(group["reasons"]) <= {
                "multiple_rates", "credit_line", "finance_reconciliation_missing", "multiple_currencies"}
            group["status"] = "documented_subtotal" if documentable else "unverified"
            code = ("invoice_amount_does_not_match_units"
                    if "line_amount_does_not_match_units" in group["reasons"] and group["grain"] == "monthly_aggregate"
                    else "conflicting_or_invalid_invoice"
                    if group["reasons"] == ["conflicting_or_invalid_invoice"] else "unverified_invoice_group")
            issues.append({"code": code, "source": group["source"], "reasons": list(group["reasons"]),
                           "subtotal": group["subtotal"]})
            continue
        quantity = sum((q for q, _, _ in values), ZERO)
        group["status"] = "reconciled" if control is not None else "single_rate"
        rate = next(iter(rates))
        parsed[(period, item, tariff)] = {
            "quantity": quantity, "rate": rate, "amount": subtotal, "source": group["source"],
            "currency": currency, "line_ids": group["line_ids"], "tariff": tariff or None,
            "billing_period": period}
    return {key: line for key, line in parsed.items() if key[:2] not in blocked}, blocked


class _CostLedger:
    def __init__(self, data, episodes):
        self.data = data
        self.episodes = {episode["root_enquiry_id"]: episode for episode in episodes}
        self.issues = []
        self.not_billed = set()  # AI use for which the bill has no line
        self.entries = []
        self.reconciliation = []
        self.params = getattr(data, "cost_parameters", None) or {}
        self.labor_currency = _currency(self.params.get("currency"))
        self.labor_rate = _rate(self.params, "labor_rate_per_hour")
        self.valid_from = _day(self.params.get("valid_from"))
        self.company = data.metadata.get("dataset_origin") == "company"
        rule = self.params.get("billing_period_rule")
        self.billing_rule = rule if isinstance(rule, dict) and rule.get("approved_ref") else {}
        self.invoice_groups = []
        self.shared_costs = []
        self.known = defaultdict(lambda: ZERO)
        self.known_categories = defaultdict(lambda: defaultdict(lambda: ZERO))
        self.reasons = defaultdict(set)
        self.estimated = set()
        self.contacts = {}
        self.work_roots = {}
        for root, episode in self.episodes.items():
            for contact in episode.get("all_contacts", episode["contacts"]):
                if contact in self.contacts and self.contacts[contact] != root:
                    self.reasons[root].add("ambiguous_cost_link")
                    other = self.contacts[contact]
                    if other is not None:
                        self.reasons[other].add("ambiguous_cost_link")
                    self.contacts[contact] = None
                else:
                    self.contacts[contact] = root
            for ref in episode.get("work_refs") or ():
                if ref in self.work_roots and self.work_roots[ref] != root:
                    self.reasons[root].add("ambiguous_human_cost_link")
                    other = self.work_roots[ref]
                    if other is not None:
                        self.reasons[other].add("ambiguous_human_cost_link")
                    self.work_roots[ref] = None
                else:
                    self.work_roots[ref] = root

        timezone = data.metadata.get("billing_timezone", "UTC")
        try:
            self.zone = ZoneInfo(timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            self.zone = None
            self.issues.append({"code": "invalid_billing_timezone", "value": timezone})
        self.checkpoints = {
            root: data.time("enquiries", episode.get("checkpoint")) for root, episode in self.episodes.items()
        }
        self.received = {
            root: data.time("enquiries", episode.get("received_at")) for root, episode in self.episodes.items()
        }
        self.contact_received = {
            row["enquiry_id"]: data.time("enquiries", row.get("received_at"))
            for row in data.tables.get("enquiries", ())
        }
        # Scope the billing evidence (payer, account, period, purpose) before consolidating currencies.
        in_scope, in_conflicts, self.scope_summary = self.scope_invoices()
        self.rates, self.blocked_invoice_keys = _invoice_lines(data, self.issues, self.invoice_groups,
                                                               rows=in_scope, conflicts=in_conflicts)
        self.unrecognized_bill_periods = {
            _period(issue.get("period")) for issue in self.issues
            if issue["code"] in {"unsupported_invoice_row", "unrecognized_cost_purpose"}
        }
        currencies = {_currency(row.get("currency")) for row in (*in_scope, *in_conflicts)} - {None}
        if self.labor_currency:
            currencies.add(self.labor_currency)
        self.currency = next(iter(currencies)) if len(currencies) == 1 else None
        if len(currencies) > 1:
            self.issues.append({"code": "mixed_currencies", "currencies": sorted(currencies)})

    def analysis_months(self):
        """Billing months the analysis can touch: each root's receipt through its checkpoint,
        plus the months of usage linked to an analysed root. None when nothing is analysed."""
        if not self.episodes:
            return None
        months = set()
        for root in self.episodes:
            start, end = self.received.get(root), self.checkpoints.get(root)
            if start is None:
                continue
            cursor = self.local_date(start)
            last = self.local_date(end) if end is not None and end >= start else cursor
            if cursor is None or last is None:
                continue
            year, month = cursor.year, cursor.month
            while (year, month) <= (last.year, last.month):
                months.add(f"{year:04d}-{month:02d}")
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        for run in self.data.tables.get("agent_runs", ()):
            if self.contacts.get(run.get("enquiry_id")) is not None:
                month = self.month(self.data.time("agent_runs", run.get("started_at")))
                if month:
                    months.add(month)
        return months

    def scope_invoices(self):
        scope = self.params.get("cost_scope") or self.data.metadata.get("cost_scope") or {}
        payer = scope.get("payer") if isinstance(scope, dict) else None
        accounts = set(scope.get("accounts") or ()) if isinstance(scope, dict) else set()
        months = self.analysis_months()
        summary = {"payer": payer, "accounts": sorted(accounts),
                   "periods": sorted(months) if months is not None else None,
                   "excluded_rows": [], "separately_identified": defaultdict(lambda: defaultdict(lambda: ZERO)),
                   "in_scope_currency_subtotals": defaultdict(lambda: ZERO),
                   "out_of_scope_currency_subtotals": defaultdict(lambda: ZERO)}

        def reason(row):
            purpose = row.get("cost_purpose") or "production_agent"
            if purpose not in COST_PURPOSES:
                self.issues.append({"code": "unrecognized_cost_purpose", "period": row.get("period"),
                                    "line_item": row.get("line_item"), "cost_purpose": purpose})
                return None  # Unknown purposes stay in scope and keep affected costs incomplete.
            if purpose != "production_agent":
                return purpose
            if payer and row.get("payer") and row.get("payer") != payer:
                return "other_payer"
            account = row.get("billing_account_id") or row.get("account_id")
            if accounts and account and account not in accounts:
                return "other_account"
            if months is not None and _period(row.get("period")) and row["period"] not in months:
                return "outside_analysis_periods"
            return None

        kept, kept_conflicts = [], []
        for rows, target in ((self.data.tables.get("ai_invoice", ()), kept),
                             (self.data.conflicts.get("ai_invoice", ()), kept_conflicts)):
            for row in rows:
                why = reason(row)
                amount = _signed_decimal(row.get("amount"))
                currency = _currency(row.get("currency")) or str(row.get("currency"))
                if why is None:
                    target.append(row)
                    if amount is not None and target is kept:
                        summary["in_scope_currency_subtotals"][currency] += amount
                    continue
                summary["excluded_rows"].append({
                    "period": row.get("period"), "line_item": row.get("line_item"), "currency": currency,
                    "amount_exact": _exact(amount), "reason": why, "tariff": tariff_key(row) or None,
                    "source": _ref("ai_invoice.csv", "|".join(str(row.get(k) or "") for k in
                                                              ("period", "line_item", "currency", "invoice_line_id")))})
                if amount is not None:
                    if why in COST_PURPOSES:
                        summary["separately_identified"][why][currency] += amount
                    else:
                        summary["out_of_scope_currency_subtotals"][currency] += amount
        summary["separately_identified"] = {purpose: {cur: _exact(v) for cur, v in by.items()}
                                            for purpose, by in summary["separately_identified"].items()}
        for key in ("in_scope_currency_subtotals", "out_of_scope_currency_subtotals"):
            summary[key] = {cur: _exact(v) for cur, v in sorted(summary[key].items())}
        return kept, kept_conflicts, summary

    def local_date(self, when):
        return when.astimezone(self.zone).date() if when is not None and self.zone is not None else None

    def month(self, when):
        day = self.local_date(when)
        return day.isoformat()[:7] if day is not None else None

    def entry(self, category, period, amount, currency, refs, root, scope, allocation_rule, *, estimated=False,
              tariff=None):
        self.entries.append({
            "category": category, "period": period, "amount": _number(amount), "amount_exact": _exact(amount),
            "currency": currency, "root_enquiry_id": root, "scope": scope, "allocation_rule": allocation_rule,
            "refs": refs, "estimated": estimated, "tariff": tariff,
            "cost_purpose": "production_agent" if category in USAGE_ITEMS else None,
        })
        if root is not None and scope in {"included", "excluded"} and self.currency is not None and currency == self.currency:
            self.known[root] += amount
            self.known_categories[root][category] += amount
            if estimated:
                self.estimated.add(root)

    def scope(self, root):
        if root is None:
            return "unallocated"
        return "included" if self.episodes[root]["eligible"] else "excluded"

    def reconcile(self, category, period, amount, currency, source, known, *, estimated=False, **details):
        included = known.get("included", ZERO)
        excluded = known.get("excluded", ZERO) + known.get("outside_checkpoint", ZERO)
        documented = known.get("documented_excluded", ZERO)
        unallocated = amount - included - excluded - documented
        if abs(unallocated) < DECIMAL_DIVISION_RESIDUE:
            unallocated = ZERO
        self.reconciliation.append({
            "category": category, "period": period, "currency": currency, "source": source,
            "amount": _number(amount), "included": _number(included), "excluded": _number(excluded),
            "unallocated": _number(unallocated), "estimated": estimated,
            "amount_exact": _exact(amount), "included_exact": _exact(included), "excluded_exact": _exact(excluded),
            "documented_excluded_exact": _exact(documented), "unallocated_exact": _exact(unallocated), **details,
        })
        return unallocated

    def labor(self):
        by_id = {_ref("agent_work.csv", row["work_id"]): row for row in self.data.tables.get("agent_work", ())}
        for root, episode in self.episodes.items():
            scope = self.scope(root)
            active = _decimal(episode.get("active_seconds"))
            measured = ZERO
            if active is None:
                self.reasons[root].add("incomplete_human_effort")
            for ref in dict.fromkeys(episode.get("work_refs") or ()):
                row = by_id.get(ref)
                if row is None or self.work_roots[ref] != root or self.contacts.get(row.get("enquiry_id")) not in {root, None}:
                    self.reasons[root].add("unverified_human_cost_link")
                    continue
                start = self.data.time("agent_work", row.get("accepted_at"))
                end = self.data.time("agent_work", row.get("closed_at"))
                day = self.local_date(start)
                duration = _decimal(row.get("active_seconds"))
                method = row.get("measurement_method")
                if (
                    duration is None or day is None or end is None or self.checkpoints[root] is None
                    or end > self.checkpoints[root] or duration > Decimal(str((end - start).total_seconds()))
                    or method not in MEASURED_WORK_METHODS or not row.get("agent_id")
                ):
                    self.reasons[root].add("incomplete_human_effort")
                    continue
                measured += duration
                if self.valid_from is None or day < self.valid_from or self.labor_rate is None or self.labor_currency is None:
                    if duration:
                        self.reasons[root].add("missing_labor_rate")
                    continue
                self.entry("human_work", day.isoformat()[:7], duration * self.labor_rate / 3600, self.labor_currency,
                           [ref, _ref(COST_PARAMETERS, "labor_rate_per_hour")], root, scope,
                           method + "_active_seconds")
            if active is not None and measured != active:
                self.reasons[root].add("human_effort_without_matching_records")

    def run_period(self, run, started, ended):
        """Billing period of a run. Company data needs an approved rule for runs crossing periods."""
        start_period, end_period = self.month(started), self.month(ended)
        rule = self.billing_rule.get("cross_period_runs")
        if start_period == end_period or rule == "start_period":
            return start_period, None
        if rule == "end_period":
            return end_period, None
        if self.company:
            return start_period, "cross_period_run_unconfirmed"
        return start_period, None

    def usage(self):
        meters = defaultdict(list)
        crossing = set()
        run_contacts = set()
        analysis_periods = set()
        known_enquiries = {row.get("enquiry_id") for row in self.data.tables.get("enquiries", ())}
        for run in sorted(self.data.tables.get("agent_runs", ()), key=lambda row: row["run_id"]):
            contact = run.get("enquiry_id")
            root = self.contacts.get(contact)
            started = self.data.time("agent_runs", run.get("started_at"))
            ended = self.data.time("agent_runs", run.get("ended_at"))
            period, period_problem = self.run_period(run, started, ended) if started and ended else (None, None)
            cp = self.checkpoints.get(root)
            begin = self.contact_received.get(contact) or self.received.get(root)
            scope = self.scope(root)
            if period is None or ended is None or ended < started:
                self.issues.append({"code": "invalid_billable_run_timing", "run_id": run.get("run_id")})
                if root is not None:
                    self.reasons[root].add("incomplete_ai_metering")
                continue
            if period_problem and root is not None:
                self.reasons[root].add(period_problem)
            if root is None and contact not in self.contacts:
                # Second reconciliation link: is this billed usage tied to an in-scope enquiry?
                documented = run.get("usage_scope") == "excluded" and bool(run.get("usage_exclusion_ref"))
                if contact in known_enquiries or documented:
                    scope = "documented_excluded"  # a known enquiry outside the population, or a documented exclusion
                else:
                    scope = "orphan"  # potentially in scope; leaves affected costs incomplete
            elif root is not None and (begin is None or started < begin):
                scope = "unallocated"
                self.reasons[root].add("invalid_run_episode_link")
            elif root is not None and (cp is None or ended > cp):
                scope = "outside_checkpoint"
                if cp is not None and started <= cp:
                    crossing.add(root)
            elif root is not None:
                run_contacts.add(root)
                analysis_periods.add((period, root))
            source = _ref("agent_runs.json", run["run_id"])
            tariff = tariff_key(run)
            for item, quantity in _meter(run).items():
                meters[period, item].append((root, scope, source, quantity, tariff))

        keys = set(meters) | {key[:2] for key in self.rates if key[1] in USAGE_ITEMS}
        for period, item in sorted(keys):
            records = meters[period, item]
            lines = {key[2]: line for key, line in self.rates.items() if key[:2] == (period, item)}
            run_tariffs = {record[4] for record in records if record[4]}
            if set(lines) == {""}:
                # One untariffed (blended) line proves the overall charge; it cannot split arms that
                # used different tariffs.
                matches = [("", lines[""], records, len(run_tariffs) > 1 and lines[""]["amount"] != ZERO)]
            elif lines:
                matches = [(tariff, line, [r for r in records if r[4] == tariff], False)
                           for tariff, line in sorted(lines.items())]
                for record in records:
                    if record[4] not in lines and record[0] is not None and record[1] in {"included", "excluded"}:
                        self.reasons[record[0]].add("usage_without_matching_tariff")
            else:
                matches = [("", None, records, False)]
            for tariff, line, group_records, blended in matches:
                self.price_usage(period, item, tariff, line, group_records, blended)

        bad_run_roots = {
            self.contacts.get(row.get("enquiry_id")) for row in self.data.conflicts.get("agent_runs", ())
        }
        for root, episode in self.episodes.items():
            if root in crossing or root in bad_run_roots or "agent_runs" in self.data.unscoped:
                self.reasons[root].add("incomplete_ai_metering")
            if root not in run_contacts:
                if episode["assigned_arm"] in AI_ARMS:
                    self.reasons[root].add("ai_assignment_without_verified_run")
                elif self.data.metadata.get("agent_run_usage_complete") is not True:
                    self.reasons[root].add("zero_ai_usage_unverified")
        return analysis_periods

    def price_usage(self, period, item, tariff, line, records, blended):
        key = (period, item)
        groups = defaultdict(lambda: ZERO)
        known_quantity = sum((record[3] for record in records if record[3] is not None), ZERO)
        missing_units = sum(record[3] is None for record in records)
        quantity_tolerance = CENT if item == "voice_minutes" else ZERO
        mismatch = line is not None and bool(
            missing_units or abs(known_quantity - line["quantity"]) > quantity_tolerance
            or abs(known_quantity * line["rate"] - line["amount"]) > CENT
            or known_quantity == ZERO and line["amount"] != ZERO
        )
        orphan_quantity = sum((r[3] for r in records if r[1] == "orphan" and r[3] is not None), ZERO)
        excluded_quantity = sum((r[3] for r in records if r[1] == "documented_excluded" and r[3] is not None), ZERO)
        remaining = line["amount"] if line is not None else ZERO
        remaining_quantity = known_quantity
        for root, scope, source, quantity, _ in records:
            attributable = root is not None and scope in {"included", "excluded"}
            if line is None and key in self.blocked_invoice_keys:
                if attributable:
                    self.reasons[root].add("invalid_ai_usage_invoice")
                continue
            if line is None and quantity != ZERO:
                self.not_billed.add(f"{period}/{item}")
            if quantity is None or (line is None and quantity != ZERO):
                if attributable:
                    self.reasons[root].add("missing_ai_meter_or_rate")
                continue
            if line is None:
                continue
            amount = quantity * line["rate"]
            if not mismatch and quantity != ZERO:
                amount = remaining if quantity == remaining_quantity else line["amount"] * quantity / known_quantity
                remaining -= amount
                remaining_quantity -= quantity
            groups[scope] += amount
            basis = ("blended_rate_split_unverified" if blended else
                     "unreconciled_meter_estimate" if mismatch else "metered_units_with_invoice_rounding")
            self.entry(item, period, amount, line["currency"], [source, line["source"]],
                       root, scope, basis, estimated=mismatch or blended, tariff=tariff or None)
            if attributable and mismatch:
                self.reasons[root].add("ai_usage_invoice_mismatch")
            if attributable and blended:
                self.reasons[root].add("blended_tariff_split_unverified")
            if attributable and orphan_quantity:
                self.reasons[root].add("in_scope_orphan_usage")
        if line is not None:
            self.reconcile(item, period, line["amount"], line["currency"], line["source"],
                           {} if mismatch else groups,
                           tariff=tariff or None, billed_quantity=_number(line["quantity"]),
                           matched_meter_quantity=_number(known_quantity),
                           known_unlinked_meter_cost=_number(groups["unallocated"] + groups["orphan"]),
                           modelled_meter_cost=_number(sum(groups.values(), ZERO)),
                           missing_meter_count=missing_units, matched=not mismatch,
                           link_meters_to_invoice="matched" if not mismatch else "mismatch",
                           link_meters_to_enquiries=("orphan_usage" if orphan_quantity else "complete"),
                           orphan_meter_quantity=_number(orphan_quantity),
                           documented_excluded_quantity=_number(excluded_quantity),
                           documented_excluded_cost=_number(groups["documented_excluded"]),
                           blended_tariff=blended)

    def fixed_costs(self, analysis_periods):
        ai_roots = defaultdict(list)
        roots_with_usage = defaultdict(set)
        for period, root in analysis_periods:
            roots_with_usage[period].add(root)
        for root, episode in self.episodes.items():
            period = self.month(self.received[root])
            if episode["assigned_arm"] in AI_ARMS and period is not None:
                ai_roots[period].append(root)
        for period, root in set(analysis_periods) | {(period, root) for period, roots in ai_roots.items() for root in roots}:
            if period in self.unrecognized_bill_periods or None in self.unrecognized_bill_periods:
                self.reasons[root].add("unsupported_invoice_charge")
        # Include months with charges or attributable follow-up even if no newly assigned root exists.
        billed = {key[0] for key in self.rates if key[1] == "platform_fee"}
        blocked = {period for period, item in self.blocked_invoice_keys if item == "platform_fee" and _period(period)}
        months = sorted(set(ai_roots) | billed | blocked | {period for period, _ in analysis_periods})
        for period in months:
            roots = sorted(ai_roots[period])
            affected_roots = roots or roots_with_usage[period]
            platform_lines = [line for key, line in self.rates.items() if key[:2] == (period, "platform_fee")]
            platform = None
            if platform_lines:
                platform = {"amount": sum((line["amount"] for line in platform_lines), ZERO),
                            "currency": platform_lines[0]["currency"],
                            "source": platform_lines[0]["source"] if len(platform_lines) == 1
                            else _ref("ai_invoice.csv", f"{period}/platform_fee")}
            maintenance, setup = self.fixed_parameters(period)
            items = [
                ("platform_fee", platform["amount"] if platform else _rate(self.params, "platform_fee_month"),
                 platform["currency"] if platform else self.labor_currency,
                 platform["source"] if platform else _ref(COST_PARAMETERS, "platform_fee_month"), not platform),
                ("maintenance", maintenance, self.labor_currency, _ref(COST_PARAMETERS, "maintenance_month"), True),
                ("amortized_setup", setup, self.labor_currency, _ref(COST_PARAMETERS, "setup_cost"), True),
            ]
            if "oversight_month" in self.params:  # human oversight of the agent, when the client supplies it
                items.append(("oversight", _rate(self.params, "oversight_month"), self.labor_currency,
                              _ref(COST_PARAMETERS, "oversight_month"), True))
            for category, amount, currency, source, estimated in items:
                if category == "platform_fee" and period in blocked:
                    # An absent invoice can use the disclosed estimate. Contradictions need review.
                    amount = None
                if estimated and (
                    self.valid_from is None or self.valid_from.isoformat()[:7] > period
                ):
                    amount = None
                if amount is None or currency is None:
                    for root in affected_roots:
                        self.reasons[root].add("missing_" + category)
                    if affected_roots or category == "platform_fee" and period in blocked:
                        self.issues.append({"code": "unresolved_fixed_cost", "period": period, "category": category})
                    continue
                if amount and not roots and affected_roots:
                    for root in affected_roots:
                        self.reasons[root].add("unallocated_fixed_cost")
                    self.issues.append({"code": "unallocated_fixed_cost", "period": period,
                                        "category": category, "source": source})
                self.allocate_fixed(period, category, amount, currency, source, estimated, roots)

    def fixed_parameters(self, period):
        months = _rate(self.params, "amortization_months")
        setup = _rate(self.params, "setup_cost")
        maintenance = _rate(self.params, "maintenance_month")
        if months is None or not months or months != months.to_integral_value() or setup is None or self.valid_from is None:
            return maintenance, None
        first = _day(period + "-01")
        months_since_setup = 12 * (first.year - self.valid_from.year) + first.month - self.valid_from.month
        return maintenance, setup / months if 0 <= months_since_setup < months else ZERO

    def allocate_fixed(self, period, category, amount, currency, source, estimated, roots):
        by_scope = defaultdict(lambda: ZERO)
        if roots:
            share = amount / len(roots)
            assigned = ZERO
            for index, root in enumerate(roots):
                value = amount - assigned if index == len(roots) - 1 else share
                scope = self.scope(root)
                by_scope[scope] += value
                assigned += value
                self.entry(category, period, value, currency, [source], root, scope,
                           "ai_root_request_count", estimated=estimated)
        elif amount:
            self.entry(category, period, amount, currency, [source], None, "unallocated",
                       "no_ai_root_volume_for_billing_month", estimated=estimated)
        unallocated = self.reconcile(category, period, amount, currency, source, by_scope, estimated=estimated,
                                     allocation_population=len(roots))
        periods = ("approved" if self.billing_rule else "unapproved" if self.company else "modeled_calendar_month")
        if self.company and not self.billing_rule:
            for root in roots:
                self.reasons[root].add("shared_cost_billing_periods_unapproved")
        self.shared_costs.append({
            "period": period, "category": category, "currency": currency, "amount_exact": _exact(amount),
            "effective_from": (self.valid_from.isoformat() if estimated and self.valid_from else period + "-01"),
            "basis": "modeled" if estimated else "invoiced",
            "included_scope": "AI-assigned root requests received in the billing month",
            "allocation_rule": "equal share per AI root request" if roots else "no allocation population",
            "allocation_denominator": len(roots),
            "allocated_exact": _exact(sum(by_scope.values(), ZERO)), "unallocated_exact": _exact(unallocated),
            "billing_periods": periods, "billing_period_rule_ref": self.billing_rule.get("approved_ref"),
            "source": source,
        })

    def result(self):
        self.labor()
        self.fixed_costs(self.usage())
        if "source_completeness" in self.data.metadata:
            actual_ai_roots = {
                self.contacts.get(run.get("enquiry_id")) for run in self.data.tables.get("agent_runs", ())
            }
            for root, episode in self.episodes.items():
                needed = {"enquiries", "agent_work", "agent_runs"}
                if episode["assigned_arm"] in {"agent_v1", "agent_v2"} or root in actual_ai_roots:
                    needed.add("ai_invoice")
                for table in needed:
                    if not self.data.is_complete(table):
                        self.reasons[root].add("incomplete_source_" + table)
        per_episode = {}
        for root in self.episodes:
            if self.episodes[root]["assigned_arm"] is None:
                self.reasons[root].add("assignment_unverified")
            if self.currency is None:
                self.reasons[root].add("consolidated_currency_unavailable")
            reasons = sorted(self.reasons[root])
            known = self.currency and (root in self.known_categories or not reasons)
            per_episode[root] = {
                "total_cost": _number(self.known[root]) if not reasons else None,
                "known_cost": _number(self.known[root]) if known else None,
                "total_cost_exact": _exact(self.known[root]) if not reasons else None,
                "known_cost_exact": _exact(self.known[root]) if known else None,
                "by_category_exact": {category: _exact(amount)
                                      for category, amount in sorted(self.known_categories[root].items())},
                "complete": not reasons,
                "estimated": root in self.estimated,
                "unknown_reasons": reasons,
                "by_category": {category: _number(amount) for category, amount in sorted(self.known_categories[root].items())},
            }
        return {
            "currency": self.currency,
            "labor_rate_per_hour": _number(self.labor_rate) if self.currency == self.labor_currency and self.currency else None,
            "entries": self.entries,
            "per_episode": per_episode,
            "reconciliation": self.reconciliation,
            "invoice_groups": self.invoice_groups,
            "invoice_grain": sorted({group["grain"] for group in self.invoice_groups}),
            "scope": self.scope_summary,
            "shared_costs": self.shared_costs,
            "arithmetic": "Money and durations are calculated as decimals; *_exact fields carry the unrounded "
                          "values and numeric fields are rounded for display.",
            "issues": self.issues,
            **({"usage_without_bill": sorted(self.not_billed)} if self.not_billed else {}),
            "staffing": self.data.tables.get("staffing", []),
            "realized_cash_savings": None,
            "cash_savings_reason": "Comparable realized spending and the counterfactual spend are unavailable.",
            "full_deployment_scenario": {
                "total_cost": None,
                "reason": "A deployment forecast needs its expected volume, staff capacity and applicable contract rates.",
            },
        }


def build_cost_ledger(data, episodes):
    """Return evidence-based episode costs, monthly reconciliations and financial gaps."""
    return _CostLedger(data, episodes).result()
