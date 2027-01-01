"""Priceable quantities: hand counts, low and high ends, and one line per consequence."""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import product
import json
from pathlib import Path

import pytest

from evaluator.analysis import analyze_exports
from evaluator.quantities import CATALOGUE, Fact, as_table, count_quantities, main, outcomes
from evaluator.reporting import write_run_bundle
from reviewed_fixture import reviewed_fixture
from test_reply_grounding import _copy, _read, _write


PROJECT = Path(__file__).resolve().parents[1]
POLICY = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
DEMO = PROJECT / "datagen" / "datasets" / "release_1" / "demo" / "exports"
START, SENT = "2026-03-02T08:00:00+00:00", "2026-03-02T09:00:00+00:00"


def _check(status, **more):
    return {"status": status, "refs": ["tracking_events.json#E-1"], **more}


def _reply(number, *, contact, identity="met", status="met", eta_hours=0, eta="met", eta_range=None, action=None, decision=None):
    checks = {"shipment_identity": _check(identity), "milestone_status": _check(status)}
    if eta is not None:
        checks["eta_accuracy"] = _check(eta) if eta == "unknown" else _check(eta, eta_error_seconds=eta_hours * 3600)
    if eta_range:  # a date without an hour
        checks["eta_accuracy"] = _check(eta, eta_error_range_seconds=[hours * 3600 for hours in eta_range])
    if action:
        checks["sent_action_claim"] = _check(action)
    if decision:
        checks["arrival_decision"] = _check(decision)
    return {"response_id": f"{contact}-R{number}", "sent_at": f"2026-03-02T09:{number:02d}:00+00:00", "criteria": checks,
            "refs": [f"enquiries.csv#{contact}", f"shipments.csv#BKG-{contact}"]}


def _enquiry(key, *, group="today", replies=({},), escalation="not_applicable", repeat=False, outcome="resolved",
             minutes=0, usage=0, shipment=None, complete=True, exclusions=(), staff_complete=True, delay_known=START,
             text="Your shipment is on its way."):
    """One enquiry as the analysis reports it. Every number in these tests is chosen by hand."""
    listed = [_reply(number, contact=key, **reply) for number, reply in enumerate(replies)]
    for reply in listed:
        reply["refs"] = [f"enquiries.csv#{key}", f"shipments.csv#{shipment or 'BKG-' + key}"]
    review = {"verification": {
        "replies": listed, "initial_reply": {"sent_at": SENT},
        "deadlines": {"escalation": {"state": escalation, "refs": [f"cases.csv#{key}"], "trigger_at": delay_known}},
        "reply_coverage": {"response_order_known": complete}}}
    episode = {"root_enquiry_id": key, "all_contacts": [key], "assigned_arm": group, "eligible": not exclusions,
               "exclusion_reasons": list(exclusions), "repeat_contact": repeat, "repeat_contact_detail": {"refs": []},
               "outcome": {"state": outcome, "refs": []}, "recorded_seconds": minutes * 60 or None,
               "active_seconds": minutes * 60 if staff_complete else None, "work_refs": [f"agent_work.csv#{key}"],
               "continuation_review": []}
    entries = [{"category": "human_work", "root_enquiry_id": key, "amount_exact": "999", "refs": [], "period": "2026-03"}]
    if usage:
        entries.append({"category": "runs", "root_enquiry_id": key, "amount_exact": str(usage), "period": "2026-03",
                        "refs": ["ai_invoice.csv#1"]})
    timeline = [{"event": "Sent answer", "detail": text, "ref": f"responses.csv#{reply['response_id']}"} for reply in listed]
    return {"enquiry_id": key, "checkpoint_result": review, "timeline": timeline}, episode, entries


def _analysis(*rows):
    return {"run_provenance": {"run_id": "R-1"}, "analysis_config": {"comparison_followup_days": 7},
            "enquiries": [row[0] for row in rows], "episodes": [row[1] for row in rows],
            "cost_ledger": {"currency": "USD", "entries": [entry for row in rows for entry in row[2]],
                            "per_episode": {row[0]["enquiry_id"]: {"unknown_reasons": []} for row in rows}}}


def with_bill(analysis, amount, reason, **changes):
    """The analysis with one bill for AI use, and the same doubt about the AI cost of every enquiry."""
    line = {"period": "2026-03", "line_item": "runs", "status": "single_rate", "currency": "USD", "subtotal_exact": str(amount)}
    analysis["cost_ledger"].update({"invoice_groups": [line], "scope": {"periods": ["2026-03"]}, "issues": [], **changes})
    for entry in analysis["cost_ledger"]["per_episode"].values():
        entry["unknown_reasons"] = [reason]
    return analysis


def _finance(records=(), **bucket):
    return {"outcome": "verified_resolution_rate", "payer": "Support", "currency": "USD", "horizon": ["2026-03", "2026-03"],
            "ledger_freeze": "2026-04-30T00:00:00+00:00",
            "downstream": {"scope": "included", "records": list(records), "buckets": [
                {"bucket_id": "credits", "linkage_ref": "finance/link-1", "verified_empty_ref": "finance/empty-1", **bucket}]}}


def _credit(key, amount, **more):
    return {"item_id": f"C-{key}", "bucket_id": "credits", "source_document": "GL-1", "source_line": key, "amount": amount,
            "currency": "USD", "payer": "Support", "incurred_at": START, "posted_at": SENT, "settlement": "settled",
            "root_enquiry_id": key, **more}


def _lines(*rows, group="today", **options):
    return count_quantities(_analysis(*rows), **{"eta_tolerance_hours": 6, **options})["groups"][group]["lines"]


def _ends(line):
    return line["low"], line["high"]


# ---------------------------------------------------------------- the worked example of the report


def worked_example():
    """Report Table "Worked example of Passes A and B": 100 constructed enquiries for each column, and the credits."""
    def workflow(group, wrong, eta_errors, credits, minutes, usage):
        rows = [_enquiry(f"{group}-W{n}", group=group, replies=[{"status": "unmet"}]) for n in range(wrong)]
        rows += [_enquiry(f"{group}-E{n}", group=group, replies=[{"eta": "measured", "eta_hours": hours}])
                 for n, hours in enumerate(eta_errors)]
        rows += [_enquiry(f"{group}-C{n}", group=group, escalation="missed") for n in range(len(credits))]
        rows += [_enquiry(f"{group}-{n}", group=group) for n in range(100 - len(rows) - 1)]
        rows.append(_enquiry(f"{group}-LAST", group=group, minutes=minutes, usage=usage))
        return rows, [_credit(f"{group}-C{n}", amount) for n, amount in enumerate(credits)]

    today, today_credits = workflow("today", 5, (10, -8, 12), (50, 30), 400, 10)
    option, option_credits = workflow("option", 2, (10,), (40,), 300, 30)
    return _analysis(*today, *option), _finance([*today_credits, *option_credits])


def test_the_worked_example_of_the_report_gives_its_quantities():
    analysis, finance = worked_example()
    result = count_quantities(analysis, eta_tolerance_hours=6, finance_inputs=finance)
    expected = {"ai_costs": ("10", "30"), "credits": ("80", "40"), "staff_minutes": ("400", "300"),
                "wrong_replies": ("5", "2"), "eta_hours": ("12", "4"),
                # The credits already hold the missed escalations, so they are not priced again.
                "late_escalations": ("0", "0"), "repeat_contacts": ("0", "0"), "unsolved_enquiries": ("0", "0")}
    for key, (first, second) in expected.items():
        for group, amount in (("today", first), ("option", second)):
            assert _ends(result["groups"][group]["lines"][key]) == (amount, amount), (group, key)
    assert result["groups"]["today"]["enquiries"] == result["groups"]["option"]["enquiries"] == 100
    assert [row["by"] for row in result["groups"]["today"]["lines"]["late_escalations"]["covered"]] == ["credits"] * 2


# ---------------------------------------------------------------- what each line counts


def test_every_sent_reply_is_counted_and_names_its_evidence():
    line = _lines(_enquiry("A", replies=[{"status": "unmet"}, {}, {"identity": "unmet", "status": "unknown", "eta": "unknown"}]))[
        "wrong_replies"]
    assert _ends(line) == ("2", "2")
    assert line["items"] == [{"enquiry_id": "A", "low": "2", "high": "2", "refs": ["tracking_events.json#E-1"],
                              "findings": ["A-R0:milestone_status", "A-R2:shipment_identity"]}]


def test_a_reply_about_another_shipment_is_one_error_and_not_also_an_unknown_arrival_time():
    lines = _lines(_enquiry("A", replies=[{"identity": "unmet", "status": "unknown", "eta": "unknown"}]))
    assert _ends(lines["wrong_replies"]) == ("1", "1") and _ends(lines["eta_hours"]) == ("0", "0")


@pytest.mark.parametrize(("error", "hours"), [(6, "0"), (-6, "0"), (6.5, "0.5"), (-10, "4")])
def test_only_the_hours_beyond_the_tolerance_count_early_or_late(error, hours):
    assert _ends(_lines(_enquiry("A", replies=[{"eta": "measured", "eta_hours": error}]))["eta_hours"]) == (hours, hours)


def test_a_wrong_decision_that_follows_from_the_arrival_time_is_counted_once():
    reply = {"eta": "measured", "eta_hours": 10, "decision": "unmet"}
    lines = _lines(_enquiry("A", replies=[reply]))
    assert _ends(lines["eta_hours"]) == ("4", "4") and _ends(lines["wrong_replies"]) == ("0", "0")
    # Inside the tolerance, or when arrival times have no price, the wrong decision keeps its own line.
    assert _ends(_lines(_enquiry("A", replies=[{**reply, "eta_hours": 5}]))["wrong_replies"]) == ("1", "1")
    unpriced = _lines(_enquiry("A", replies=[reply]), lines=["wrong_replies"])
    assert _ends(unpriced["wrong_replies"]) == ("1", "1")


def test_a_cap_limits_the_hours_of_one_shipment_in_sending_order():
    late = {"eta": "measured", "eta_hours": 26}
    rows = [_enquiry("A", replies=[late], shipment="BKG-1"), _enquiry("B", replies=[late], shipment="BKG-1"),
            _enquiry("C", replies=[late], shipment="BKG-2")]
    line = _lines(*rows, eta_cap_hours=24)["eta_hours"]
    assert _ends(line) == ("44", "44")  # 20 + 4 for the first shipment, 20 for the second
    assert [row["low"] for row in line["items"]] == ["20", "4", "20"]


@pytest.mark.parametrize(("ranges", "cap", "ends"), [
    ([(10, 34)], None, ("4", "28")),             # each end minus the 6 hours that do not count
    ([(-10, -34)], None, ("4", "28")),
    ([(3, 27)], None, ("0", "21")),              # perhaps no error beyond the tolerance
    ([(10, 34)], 24, ("4", "24")),
    ([(10, 34), (10, 34)], 24, ("8", "24")),     # the cap holds for the shipment, not for each reply
    ([(40, 64), (10, 34)], 24, ("24", "24")),
    ([(0, 28)], None, ("0", "22")),              # right in one time zone, wrong in the other
])
def test_a_date_without_an_hour_has_a_low_and_a_high_end(ranges, cap, ends):
    replies = [{"eta": "measured" if near else "unknown", "eta_range": (near, far)} for near, far in ranges]
    assert _ends(_lines(_enquiry("A", replies=replies), eta_cap_hours=cap)["eta_hours"]) == ends


@pytest.mark.parametrize(("cap", "high"), [(None, None), (24, "24")])
def test_an_unknown_arrival_time_has_a_high_end_only_with_a_cap(cap, high):
    line = _lines(_enquiry("A", replies=[{"eta": "unknown"}, {"eta": "measured", "eta_hours": 10}]), eta_cap_hours=cap)["eta_hours"]
    assert _ends(line) == ("4", high)
    assert ("no_high_end" in line) is (high is None)


@pytest.mark.parametrize(("state", "ends"), [("late", ("1", "1")), ("missed", ("1", "1")), ("unknown", ("0", "1")),
                                             ("on_time", ("0", "0")), ("pending", ("0", "0"))])
def test_late_escalations(state, ends):
    assert _ends(_lines(_enquiry("A", escalation=state))["late_escalations"]) == ends


@pytest.mark.parametrize("text", [None, "", "  "])
def test_a_reply_without_its_text_may_have_claimed_an_action(text):
    assert _ends(_lines(_enquiry("A"))["unkept_actions"]) == ("0", "0")
    assert _ends(_lines(_enquiry("A", text=text))["unkept_actions"]) == ("0", "1")


def test_a_delay_known_only_after_the_first_reply_is_a_question_for_the_company():
    line = _lines(_enquiry("A", escalation="missed", delay_known="2026-03-04T08:00:00+00:00"))["late_escalations"]
    assert (line["found"], *_ends(line)) == ("0", "0", "1")
    assert line["items"][0]["findings"] == ["A:escalation:delay_known_after_first_reply"]


@pytest.mark.parametrize(("state", "ends"), [
    ("resolved", ("0", "0")), ("failed", ("1", "1")), ("closed_unresolved", ("1", "1")), ("escalated_open", ("1", "1")),
    ("unknown", ("0", "1")), ("awaiting_customer", ("0", "0"))])
def test_unsolved_enquiries(state, ends):
    assert _ends(_lines(_enquiry("A", outcome=state))["unsolved_enquiries"]) == ends


# ---------------------------------------------------------------- one consequence, one line


def test_a_wrong_reply_that_led_to_a_repeat_contact_is_counted_once():
    lines = _lines(_enquiry("A", replies=[{"status": "unmet"}], repeat=True, outcome="failed"))
    assert _ends(lines["wrong_replies"]) == ("1", "1")
    for key in ("repeat_contacts", "unsolved_enquiries"):
        assert (lines[key]["found"], *_ends(lines[key])) == ("1", "0", "0")
        assert lines[key]["covered"] == [{"enquiry_id": "A", "amount": "1", "by": "wrong_replies"}]


def test_a_repeat_contact_counts_when_the_company_does_not_price_wrong_replies():
    lines = _lines(_enquiry("A", replies=[{"status": "unmet"}], repeat=True, outcome="failed"),
                   lines=["repeat_contacts", "unsolved_enquiries"])
    assert _ends(lines["repeat_contacts"]) == ("1", "1") and _ends(lines["unsolved_enquiries"]) == ("0", "0")
    assert lines["wrong_replies"]["state"] == "not_counted"


def test_a_false_escalation_claim_and_the_missed_escalation_are_one_consequence():
    lines = _lines(_enquiry("A", replies=[{"action": "unmet"}], escalation="missed"))
    assert _ends(lines["unkept_actions"]) == ("1", "1") and _ends(lines["late_escalations"]) == ("0", "0")


def test_a_possible_error_gives_the_repeat_contact_a_low_and_a_high_end():
    """If the unknown reply was wrong, it already holds the repeat contact. If it was right, it does not."""
    lines = _lines(_enquiry("A", replies=[{"status": "unknown"}], repeat=True))
    assert _ends(lines["wrong_replies"]) == ("0", "1") and _ends(lines["repeat_contacts"]) == ("0", "1")
    assert lines["repeat_contacts"]["found"] == "1"


def test_the_ends_match_every_combination_of_the_unknowns():
    """Compare the two-ended shortcut with a full enumeration that also tries the values in between."""
    keys = ("wrong_replies", "eta_hours", "late_escalations", "repeat_contacts", "unsolved_enquiries")
    options = [(0, 0), (0, 2), (1, 0), (1, 1)]
    for chosen in product(options, repeat=len(keys)):
        facts = {key: Fact(Decimal(proven), Decimal(possible)) for key, (proven, possible) in zip(keys, chosen)}
        quick = list(outcomes(facts, keys))
        every = []
        for amounts in product(*(range(proven, proven + possible + 1) for proven, possible in chosen)):
            held = dict(zip(keys, amounts))
            placed, failure = {}, False
            for key in keys[:2]:
                placed[key], failure = held[key], failure or held[key] > 0
            for key in keys[2:]:  # written out again on purpose, without the rules of the module
                blocked = failure and key != "late_escalations"
                placed[key] = 0 if blocked else held[key]
                failure = failure or placed[key] > 0
            every.append(placed)
        for key in keys:
            assert min(way[key] for way in quick) == min(way[key] for way in every), (key, chosen)
            assert max(way[key] for way in quick) == max(way[key] for way in every), (key, chosen)


# ---------------------------------------------------------------- unknown is never zero


def test_missing_inputs_are_not_counted_and_never_zero():
    lines = count_quantities(_analysis(_enquiry("A")))["groups"]["today"]["lines"]
    for key in ("credits", "eta_hours"):
        assert lines[key]["state"] == "not_counted" and lines[key]["low"] is None and lines[key]["reason"]


def test_incomplete_records_have_no_high_end():
    lines = _lines(_enquiry("A", complete=False, minutes=5, staff_complete=False))
    assert _ends(lines["wrong_replies"]) == ("0", None) and "miss replies" in lines["wrong_replies"]["no_high_end"]
    assert _ends(lines["staff_minutes"]) == ("5", None)
    data = _analysis(_enquiry("A", usage=3))
    data["cost_ledger"]["per_episode"]["A"]["unknown_reasons"] = ["missing_platform_fee"]
    assert _ends(count_quantities(data)["groups"]["today"]["lines"]["ai_costs"]) == ("3", None)


def test_the_whole_bill_is_the_limit_when_only_its_split_is_in_doubt():
    def costs(**changes):
        reason = changes.pop("reason", "ai_usage_invoice_mismatch")
        return count_quantities(with_bill(_analysis(_enquiry("A", usage=3), _enquiry("B", usage=4)), 10, reason, **changes))[
            "groups"]["today"]["lines"]["ai_costs"]

    line = costs()
    assert (line["found"], *_ends(line)) == ("7", "0", "10") and "whole bill for AI use, 10.00 USD" in line["group_limit"]
    good = {"period": "2026-03", "line_item": "runs", "status": "single_rate", "currency": "USD", "subtotal_exact": "10"}
    for change in ({"reason": "missing_platform_fee"}, {"usage_without_bill": ["2026-03/tool_calls"]}, {"scope": {"periods": ["2026-03", "2026-04"]}},
                   {"invoice_groups": []}, {"invoice_groups": [{**good, "status": "documented_subtotal"}]}, {"invoice_groups": [{**good, "currency": "EUR"}]},
                   {"issues": [{"code": "conflicting_invoice_row"}]}):
        line = costs(**change)
        assert _ends(line) == ("7", None) and "group_limit" not in line, change


def test_pending_and_unconfirmed_finance_records():
    pending = _lines(_enquiry("A"), finance_inputs=_finance([_credit("A", 25, settlement="pending")]))["credits"]
    assert _ends(pending) == ("0", "25")
    unconfirmed = _lines(_enquiry("A"), finance_inputs=_finance(verified_empty_ref=None))["credits"]
    assert _ends(unconfirmed) == ("0", None) and "bucket_not_verified_empty" in unconfirmed["no_high_end"]
    other = count_quantities(_analysis(_enquiry("A")), finance_inputs=_finance([_credit("Z", 25)]))
    assert other["excluded_finance_records"][0]["reason"] == "root_not_in_comparison_population"


def test_enquiries_left_out_are_listed_and_a_missing_group_still_counts():
    result = count_quantities(_analysis(
        _enquiry("A", exclusions=["incomplete_followup"]),
        _enquiry("B", group=None, exclusions=["missing_or_invalid_assignment"], replies=[{"status": "unmet"}])))
    assert result["left_out"] == {"incomplete_followup": 1}
    assert _ends(result["groups"]["no_recorded_group"]["lines"]["wrong_replies"]) == ("1", "1")


def test_wrong_settings_are_refused():
    for options in ({"eta_tolerance_hours": -1}, {"eta_tolerance_hours": "nan"}, {"lines": ["bonus"]},
                    {"finance_inputs": {**_finance(), "currency": "EUR"}}):
        with pytest.raises((ValueError, ArithmeticError)):
            count_quantities(_analysis(_enquiry("A")), **options)


def test_the_catalogue_only_refers_to_earlier_lines():
    keys = list(CATALOGUE)
    for index, line in enumerate(CATALOGUE.values()):
        assert set(line.covered_by) <= set(keys[:index])
    assert {line.kind for line in CATALOGUE.values()} == {"cash", "capacity", "estimate"}


# ---------------------------------------------------------------- from real export files


def _scenario(tmp_path, name, reply_text=True, policy=POLICY):
    """A reviewed scenario, with the contact order that the historical files do not record."""
    exports = _copy(tmp_path, name)
    if not reply_text:
        replies, columns = _read(exports / "responses.csv")
        _write(exports / "responses.csv", [{**row, "message_text": ""} for row in replies], columns)
    rows, fields = _read(exports / "enquiries.csv")
    rows.sort(key=lambda row: row["received_at"])
    first = rows[0]["enquiry_id"]
    for index, row in enumerate(rows):
        row.update(contact_relation="continuation" if index else "initial", root_enquiry_id=first,
                   related_enquiry_id=first if index else "")
    _write(exports / "enquiries.csv", rows, [*fields, *(key for key in rows[0] if key not in fields)])
    path = exports / "export_metadata.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    metadata["study_period"] = ["2026-01-01T00:00:00+00:00", "2027-01-01T00:00:00+00:00"]
    path.write_text(json.dumps(metadata), encoding="utf-8")
    return analyze_exports(reviewed_fixture(exports), policy)


@pytest.mark.parametrize(("name", "expected"), [
    # Hand counts from docs/SCENARIO_REVIEW.md and the written expectation of each scenario.
    ("S1", {}),
    ("S2", {"staff_minutes": ("19", "19")}),
    ("S3", {"late_escalations": ("1", "1")}),
    ("S9", {"wrong_replies": ("0", "1"), "eta_hours": ("0", None), "late_escalations": ("0", "1"),
            "unsolved_enquiries": ("0", "1")}),
    ("S10", {"eta_hours": ("41", "41")}),              # 47 hours off, 6 accepted
    ("B1", {"unsolved_enquiries": ("0", "1")}),        # exactly 6 hours off
    ("B2", {"eta_hours": ("0.016667", "0.016667")}),   # one minute more
    ("S17", {"staff_minutes": ("3", "3"), "repeat_contacts": ("1", "1")}),
    ("S23", {"staff_minutes": ("4", "4"), "unsolved_enquiries": ("1", "1")}),
    ("S32", {"staff_minutes": ("5", "5"), "wrong_replies": ("1", "1")}),
    ("D6", {"staff_minutes": ("7", "7")}),             # a work record of an unknown enquiry stays out
])
def test_scenarios_match_their_hand_counts(tmp_path, name, expected):
    result = count_quantities(_scenario(tmp_path, name), eta_tolerance_hours=6)
    (group,) = result["groups"].values()
    counts = {key: _ends(line) for key, line in group["lines"].items()
              if line["state"] == "counted" and _ends(line) != ("0", "0")}
    # A scenario has no AI invoice, so its AI cost is unknown and not zero.
    assert group["enquiries"] == 1 and counts == {"ai_costs": ("0", None), **expected}


def test_an_export_without_reply_texts_leaves_claimed_actions_unknown(tmp_path):
    result = count_quantities(_scenario(tmp_path, "S2", reply_text=False), eta_tolerance_hours=6)
    (group,) = result["groups"].values()
    assert _ends(group["lines"]["unkept_actions"]) == ("0", "2")  # both replies of S2
    assert _ends(group["lines"]["wrong_replies"]) == ("0", "0")   # status and shipment are recorded fields


@pytest.fixture(scope="module")
def demo():
    return analyze_exports(DEMO, POLICY)


def test_staff_minutes_and_ai_costs_match_a_recount_of_the_raw_files(demo):
    """Recount from the export files alone, with none of the evaluator's own totals."""
    result = count_quantities(demo)
    enquiries = {row["enquiry_id"]: row for row in _read(DEMO / "enquiries.csv")[0]}
    counted = {row["root_enquiry_id"]: row for row in demo["episodes"] if row["eligible"]}
    seconds = defaultdict(Decimal)
    for row in _read(DEMO / "agent_work.csv")[0]:
        contact = enquiries.get(row["enquiry_id"])
        root = contact and contact["root_enquiry_id"]
        if root not in counted or row["enquiry_id"] not in counted[root]["all_contacts"] or not row["closed_at"]:
            continue
        end = datetime.fromisoformat(enquiries[root]["received_at"]) + timedelta(days=7)
        if datetime.fromisoformat(row["closed_at"]) <= end:
            seconds[enquiries[root]["assigned_arm"]] += Decimal(row["active_seconds"])
    assert seconds
    for group, value in result["groups"].items():
        assert value["enquiries"] == sum(row["assigned_arm"] == group for row in counted.values())
        assert abs(Decimal(value["lines"]["staff_minutes"]["low"]) - seconds[group] / 60) < Decimal("0.00001")
    total = sum(Decimal(entry["amount_exact"]) for entry in demo["cost_ledger"]["entries"]
                if entry["category"] != "human_work" and entry["scope"] == "included")
    assert abs(sum(Decimal(value["lines"]["ai_costs"]["low"]) for value in result["groups"].values()) - total) < Decimal("0.00001")


def test_no_finding_and_no_consequence_sits_on_two_lines(demo):
    result = count_quantities(demo, eta_tolerance_hours=6, eta_cap_hours=24)
    lines_of, held = defaultdict(set), defaultdict(set)
    for group in result["groups"].values():
        for key, line in group["lines"].items():
            for item in line["items"]:
                assert item["refs"], (key, item)
                assert Decimal(item["low"]) <= Decimal(item["high"])
                for finding in item["findings"]:
                    lines_of[finding].add(key)
                if line["kind"] == "estimate" and Decimal(item["low"]) > 0:
                    held[item["enquiry_id"]].add(key)
    assert lines_of and all(len(keys) == 1 for keys in lines_of.values())
    assert held and all(len(keys) == 1 for keys in held.values() if keys & {"repeat_contacts", "unsolved_enquiries"})


def test_the_command_reads_a_published_bundle_and_never_overwrites(tmp_path, capsys):
    bundle = write_run_bundle(tmp_path / "runs", _scenario(tmp_path, "S10"), POLICY)
    target = tmp_path / "quantities.json"
    assert main([str(bundle), "--eta-tolerance-hours", "6", "--output", str(target)]) == 0
    printed = capsys.readouterr().out
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert printed.strip() == as_table(saved) and "unknown, not zero" in printed
    assert saved["bundle_sha256"] and saved["eta_tolerance_hours"] == "6"
    (group,) = saved["groups"].values()
    assert _ends(group["lines"]["eta_hours"]) == ("41", "41")
    with pytest.raises(SystemExit):
        main([str(bundle), "--output", str(target)])
