"""Section 3 ledger acceptance examples: tariffs, reconciliation links, scoping and exact arithmetic."""

from decimal import Decimal
from unittest import TestCase

from evaluator.economics import build_cost_ledger
from tests.test_economics import finance_data, run


def line(item, quantity, rate, amount, *, currency="USD", model=None, period="2026-01", **extra):
    row = {"period": period, "line_item": item, "quantity": quantity, "unit_price": rate,
           "amount": amount, "currency": currency, **extra}
    if model:
        row.update(provider="openai", account_id="acct-1", billed_model=model)
    return row


def tariffed(*, blended=False):
    """A1 uses a small model and A2 a large one; both bill only input tokens and a free run meter."""
    data, episodes = finance_data()
    episodes[2]["eligible"] = True
    for row, model in zip(data.tables["agent_runs"], ("m-small", "m-large")):
        row.update(provider="openai", account_id="acct-1", billed_model=model, voice_seconds=0, tokens_out=0)
    tokens = ([line("llm_tokens_in", "8", "0.50", "4.00")] if blended else
              [line("llm_tokens_in", "4", "0.10", "0.40", model="m-small"),
               line("llm_tokens_in", "4", "0.90", "3.60", model="m-large")])
    data.tables["ai_invoice"] = [*tokens, line("runs", "2", "0", "0"), line("platform_fee", "1", "12", "12")]
    return data, episodes


def tokens_cost(ledger, root):
    return Decimal(ledger["per_episode"][root]["by_category_exact"]["llm_tokens_in"])


def reconciliation(ledger, category, tariff=None):
    return [row for row in ledger["reconciliation"] if row["category"] == category
            and (tariff is None or row.get("tariff") == tariff)]


class TariffMatchingTests(TestCase):
    def test_separate_tariffs_keep_each_arm_charge(self):
        ledger = build_cost_ledger(*tariffed())
        self.assertEqual((tokens_cost(ledger, "A1"), tokens_cost(ledger, "A2")), (Decimal("0.4"), Decimal("3.6")))
        for root in ("A1", "A2"):
            self.assertTrue(ledger["per_episode"][root]["complete"], ledger["per_episode"][root]["unknown_reasons"])
        small = reconciliation(ledger, "llm_tokens_in", "openai|acct-1|m-small")[0]
        self.assertEqual((small["link_meters_to_invoice"], small["link_meters_to_enquiries"]), ("matched", "complete"))
        self.assertFalse(small["blended_tariff"])

    def test_blended_invoice_proves_total_but_blocks_the_arm_split(self):
        ledger = build_cost_ledger(*tariffed(blended=True))
        group = reconciliation(ledger, "llm_tokens_in")[0]
        self.assertEqual(group["amount_exact"], "4")
        self.assertTrue(group["blended_tariff"])
        for root in ("A1", "A2"):
            result = ledger["per_episode"][root]
            self.assertEqual(Decimal(result["by_category_exact"]["llm_tokens_in"]), Decimal(2))
            self.assertIsNone(result["total_cost"])
            self.assertIn("blended_tariff_split_unverified", result["unknown_reasons"])

    def test_billed_retries_are_metered_and_attributed_to_the_root(self):
        data, episodes = tariffed()
        retry = run("r1-retry", "A1", start="2026-01-03T10:02:00Z", end="2026-01-03T10:02:30Z")
        retry.update(provider="openai", account_id="acct-1", billed_model="m-small", voice_seconds=0, tokens_out=0)
        data.tables["agent_runs"].append(retry)
        data.tables["ai_invoice"][0] = line("llm_tokens_in", "8", "0.10", "0.80", model="m-small")
        data.tables["ai_invoice"][2] = line("runs", "3", "0", "0")
        ledger = build_cost_ledger(data, episodes)
        self.assertEqual(tokens_cost(ledger, "A1"), Decimal("0.8"))
        self.assertTrue(ledger["per_episode"]["A1"]["complete"])

    def test_provider_cache_meters_are_not_double_counted(self):
        data, episodes = tariffed()
        data.tables["agent_runs"][0]["cached_input_tokens"] = 3  # OpenAI: included in tokens_in
        data.tables["ai_invoice"][0] = line("llm_tokens_in", "1", "0.10", "0.10", model="m-small")
        data.tables["ai_invoice"].append(line("llm_cached_tokens_in", "3", "0.05", "0.15", model="m-small"))
        ledger = build_cost_ledger(data, episodes)
        by_category = ledger["per_episode"]["A1"]["by_category_exact"]
        self.assertEqual((by_category["llm_tokens_in"], by_category["llm_cached_tokens_in"]), ("0.1", "0.15"))
        self.assertTrue(ledger["per_episode"]["A1"]["complete"])

    def test_usage_without_a_matching_tariff_leaves_cost_incomplete(self):
        data, episodes = tariffed()
        data.tables["agent_runs"][1]["billed_model"] = "m-unbilled"
        result = build_cost_ledger(data, episodes)["per_episode"]["A2"]
        self.assertIsNone(result["total_cost"])
        self.assertIn("usage_without_matching_tariff", result["unknown_reasons"])


class ReconciliationLinkTests(TestCase):
    def test_orphan_usage_breaks_the_enquiry_link(self):
        data, episodes = tariffed()
        orphan = run("r-orphan", "UNKNOWN")
        orphan.update(provider="openai", account_id="acct-1", billed_model="m-small", voice_seconds=0, tokens_out=0)
        data.tables["agent_runs"].append(orphan)
        data.tables["ai_invoice"][0] = line("llm_tokens_in", "8", "0.10", "0.80", model="m-small")
        data.tables["ai_invoice"][2] = line("runs", "3", "0", "0")
        ledger = build_cost_ledger(data, episodes)
        group = reconciliation(ledger, "llm_tokens_in", "openai|acct-1|m-small")[0]
        self.assertEqual((group["link_meters_to_invoice"], group["link_meters_to_enquiries"]), ("matched", "orphan_usage"))
        self.assertIn("in_scope_orphan_usage", ledger["per_episode"]["A1"]["unknown_reasons"])

    def test_documented_excluded_usage_is_shown_separately(self):
        data, episodes = tariffed()
        excluded = run("r-test", "QA-1")
        excluded.update(provider="openai", account_id="acct-1", billed_model="m-small", voice_seconds=0,
                        tokens_out=0, usage_scope="excluded", usage_exclusion_ref="change-ticket-7")
        data.tables["agent_runs"].append(excluded)
        data.tables["ai_invoice"][0] = line("llm_tokens_in", "8", "0.10", "0.80", model="m-small")
        data.tables["ai_invoice"][2] = line("runs", "3", "0", "0")
        ledger = build_cost_ledger(data, episodes)
        group = reconciliation(ledger, "llm_tokens_in", "openai|acct-1|m-small")[0]
        self.assertEqual(group["link_meters_to_enquiries"], "complete")
        self.assertEqual(group["documented_excluded_cost"], 0.4)
        self.assertEqual(tokens_cost(ledger, "A1"), Decimal("0.4"))
        self.assertTrue(ledger["per_episode"]["A1"]["complete"])


class ScopingTests(TestCase):
    def test_out_of_scope_foreign_currency_invoice_does_not_break_the_comparison(self):
        data, episodes = tariffed()
        data.cost_parameters["cost_scope"] = {"payer": "payer-1", "accounts": ["acct-1"]}
        data.tables["ai_invoice"].append(line("llm_tokens_in", "9", "1", "9", currency="EUR", account_id="acct-eu"))
        data.tables["ai_invoice"].append(line("platform_fee", "1", "50", "50", period="2025-06"))
        ledger = build_cost_ledger(data, episodes)
        self.assertEqual(ledger["currency"], "USD")
        self.assertEqual(tokens_cost(ledger, "A2"), Decimal("3.6"))
        self.assertTrue(ledger["per_episode"]["A2"]["complete"])
        reasons = {row["reason"] for row in ledger["scope"]["excluded_rows"]}
        self.assertEqual(reasons, {"other_account", "outside_analysis_periods"})
        self.assertEqual(ledger["scope"]["out_of_scope_currency_subtotals"], {"EUR": "9", "USD": "50"})

    def test_replay_and_evaluator_costs_are_identified_separately(self):
        data, episodes = tariffed()
        data.tables["ai_invoice"].append(line("llm_tokens_in", "100", "0.01", "1.00", cost_purpose="replay"))
        data.tables["ai_invoice"].append(line("llm_tokens_out", "10", "0.03", "0.30", cost_purpose="evaluator_inference"))
        ledger = build_cost_ledger(data, episodes)
        self.assertEqual(ledger["scope"]["separately_identified"],
                         {"replay": {"USD": "1"}, "evaluator_inference": {"USD": "0.3"}})
        self.assertTrue(ledger["per_episode"]["A1"]["complete"])

    def test_rate_change_prices_each_period_at_its_own_tariff(self):
        data, episodes = tariffed()
        february = run("r3", "A3", start="2026-02-03T10:00:10Z", end="2026-02-03T10:01:10Z")
        february.update(provider="openai", account_id="acct-1", billed_model="m-small", voice_seconds=0, tokens_out=0)
        data.tables["agent_runs"].append(february)
        data.tables["enquiries"].append({"enquiry_id": "A3"})
        data.tables["ai_invoice"] += [line("llm_tokens_in", "4", "0.20", "0.80", model="m-small", period="2026-02"),
                                      line("runs", "1", "0", "0", period="2026-02"),
                                      line("platform_fee", "1", "12", "12", period="2026-02")]
        data.cutoff = data.cutoff.replace(month=2, day=28)
        episodes.append({**episodes[1], "root_enquiry_id": "A3", "contacts": ["A3"], "work_refs": [],
                         "active_seconds": 0, "received_at": "2026-02-03T10:00:00Z",
                         "checkpoint": "2026-02-10T10:00:00Z"})
        ledger = build_cost_ledger(data, episodes)
        self.assertEqual(tokens_cost(ledger, "A1"), Decimal("0.4"))
        self.assertEqual(tokens_cost(ledger, "A3"), Decimal("0.8"))


class ExactArithmeticTests(TestCase):
    def test_fractional_active_work_is_priced_exactly(self):
        data, episodes = finance_data()
        data.tables["agent_work"][0]["active_seconds"] = "60.5"
        episodes[0]["active_seconds"] = 60.5
        result = build_cost_ledger(data, episodes)["per_episode"]["H"]
        self.assertTrue(result["complete"])
        self.assertEqual(Decimal(result["total_cost_exact"]), Decimal("60.5") * 60 / 3600)
        self.assertAlmostEqual(result["total_cost"], 1.0083333333333333)

    def test_shared_costs_are_reviewable(self):
        ledger = build_cost_ledger(*tariffed())
        platform = next(row for row in ledger["shared_costs"] if row["category"] == "platform_fee")
        self.assertEqual((platform["amount_exact"], platform["allocation_denominator"], platform["unallocated_exact"],
                          platform["basis"]), ("12", 2, "0", "invoiced"))
        setup = next(row for row in ledger["shared_costs"] if row["category"] == "amortized_setup")
        self.assertEqual((setup["basis"], setup["billing_periods"]), ("modeled", "modeled_calendar_month"))
