"""The whole command on files shaped like a company's: with groups, and with only the minimum that we ask for."""

import json
import re

import pytest
from streamlit.testing.v1 import AppTest

from evaluator.decision_store import DecisionStore
from evaluator.exports import load_exports
from evaluator.findings import wrong_times_without_a_limit
from evaluator.one_group import ALL, as_one_group, measures
from evaluator.ranking import as_text
from evaluator.recommend import recommend, verify_recommendation
from pilot.approval import approve_exports
from pilot.salesforce import convert
from test_quantities import POLICY
from test_ranking import ROOT
from test_recommend import CRITERIA, FAST, prices  # noqa: F401 (a fixture)
from validation.company_files import make

WITH, WITHOUT = "3, every file", "1, no groups"


@pytest.fixture(scope="module")
def company(tmp_path_factory):
    """One invented company, converted and approved as a person would, at both levels."""
    folder, found = make(tmp_path_factory.mktemp("company"), "as_demo", 300, "first"), {}
    for level in (WITH, WITHOUT):
        exports = folder / level / "exports"
        convert(folder / level / "crm", exports)
        approve_exports(exports, folder / level / "approved", reviewer="Test", note="Invented data.")
        found[level] = next((folder / level / "approved").glob("*/exports"))
    return found


@pytest.fixture(scope="module")
def run(company, prices, tmp_path_factory):  # noqa: F811
    root, done = tmp_path_factory.mktemp("runs"), {}

    def once(level, **settings):
        key = (level, *sorted(settings.items()))
        if key not in done:
            store = DecisionStore(root / "store")
            folder, saved, ranking = recommend(company[level], CRITERIA, output_dir=root / level, base_policy=POLICY, prices_path=prices,
                                               staff_price_confirmed="Example", config=FAST, store=store, **settings)
            analysis = json.loads(next((root / level).glob("run-*/analysis.json")).read_text(encoding="utf-8"))
            done[key] = folder, saved, ranking, analysis, store
        return done[key]

    return once


def test_files_with_groups_give_a_full_page(run):
    folder, _, ranking, analysis, _ = run(WITH, today="human_baseline")
    assert set(ranking["table"]) == {"human_baseline", "agent_v1", "agent_v2"} and verify_recommendation(folder)
    # Contacts about which nobody can say what was asked have no checks. They once stopped the sheet of open checks.
    assert any("escalation" not in (row["checkpoint_result"] or {}).get("verification", {"escalation": 1}) for row in analysis["enquiries"])
    assert (folder / "to_review" / "open_checks.csv").stat().st_size > 1_000


def test_files_with_groups_need_the_name_of_todays_way(company, tmp_path):
    with pytest.raises(ValueError, match="Say which one is today's way of working .*agent_v1, agent_v2, human_baseline"):
        recommend(company[WITH], CRITERIA, output_dir=tmp_path, base_policy=POLICY, config=FAST, store=DecisionStore(tmp_path / "store"))


def test_files_without_groups_describe_todays_handling_and_credit_nobody(run):
    folder, saved, ranking, analysis, _ = run(WITHOUT)
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert ranking["status"] == "one_group" and ranking["first"] is None and ranking["next_step"] == "collect_evidence"
    assert "How enquiries are handled today" in page and "does not say what the AI agent alone is worth" in page
    assert not re.search(r"agent[ _]v[12]|human[ _](?:handling|baseline)|What the trial shows|ranked", page, re.IGNORECASE)
    assert "How enquiries are handled today" in as_text(ranking) and "Saving" not in as_text(ranking)
    kept = [row for row in analysis["episodes"] if not set(row["exclusion_reasons"]) - {"missing_or_invalid_assignment"}]
    assert f"{len(kept):,} enquiries, each followed for 7 days" in page and len(kept) > 300
    solved = ranking["table"][ALL]["solved"]
    states = [row["outcome"]["state"] for row in kept]
    assert solved["range"] == pytest.approx([states.count("resolved") / len(kept), (states.count("resolved") + states.count("unknown")) / len(kept)])
    assert "cost" not in ranking["table"][ALL]  # this company sent no working times and no bills: unknown, not zero
    worth = json.loads((folder / "value.json").read_text(encoding="utf-8"))
    assert list(worth["workflows"]) == [ALL] and worth["alternatives"] == {}
    assert worth["workflows"][ALL]["cost_per_enquiry"]["total"]["high"] is None
    assert saved["options"] == [ALL] and f"choose {saved['decision_id']} --option {ALL} --step collect_evidence" in page


def test_an_enquiry_without_its_records_shows_no_false_limit(run):
    folder, *_ = run(WITHOUT)
    worth = json.loads((folder / "value.json").read_text(encoding="utf-8"))["workflows"][ALL]["enquiry_costs"]
    assert all(sorted(row["incomplete"]) == ["ai_costs", "staff_minutes"] for row in worth)
    listed = (folder / "enquiries.html").read_text(encoding="utf-8")
    assert listed.count("not known") == len(worth)
    records = "".join(path.read_text(encoding="utf-8") for path in (folder / "records").glob("*.html"))
    assert records.count("and more is possible. Its records of") == len(worth) and "at most 0.00" not in records


def test_an_enquiry_with_all_its_records_keeps_its_limit(run):
    folder, *_ = run(WITH, today="human_baseline")
    for workflow in json.loads((folder / "value.json").read_text(encoding="utf-8"))["workflows"].values():
        assert sum("incomplete" in row for row in workflow["enquiry_costs"]) < 0.1 * workflow["enquiries"]


def test_a_group_that_the_files_do_not_name_is_mentioned_and_not_used(run):
    folder, _, ranking, *_ = run(WITHOUT, today="human_baseline")
    assert ranking["today"] == ALL
    assert "The files name no groups, so human_baseline could not be looked at alone." in (folder / "index.html").read_text(encoding="utf-8")


def test_an_enquiry_with_an_unclear_contact_can_stay_open(run):
    """A contact that nobody can judge has no last reply either. Its enquiry was once enough to stop the run."""
    analysis = as_one_group(run(WITHOUT)[3])
    row = next(row for row in analysis["enquiries"] if "last_reply" not in (row["checkpoint_result"] or {}).get("verification", {"last_reply": 1}))
    episode = next(one for one in analysis["episodes"] if one["eligible"] and one["outcome"]["state"] == "unknown")
    episode["all_contacts"] = [*episode["all_contacts"], row["enquiry_id"]]
    assert wrong_times_without_a_limit(analysis) >= 0


def _analysis(*rows, reasons=("assignment_unverified",)):
    episodes = [{"root_enquiry_id": str(number), "assigned_arm": None, "eligible": False, "exclusion_reasons": ["missing_or_invalid_assignment", *why],
                 "outcome": {"state": state}, "initial_failure": failed, "total_cost": None, "known_cost": None, "active_seconds": seconds}
                for number, (state, failed, seconds, why) in enumerate(rows)]
    entry = {"unknown_reasons": list(reasons), "complete": False, "total_cost": None, "known_cost": 2.5, "total_cost_exact": None, "known_cost_exact": "2.50"}
    return {"episodes": episodes, "comparisons": [1], "comparison_records": [1], "cost_ledger": {"per_episode": {row["root_enquiry_id"]: dict(entry) for row in episodes}}}


def test_only_the_missing_group_is_forgiven():
    before = _analysis(("resolved", False, 60, ()), ("unknown", None, 120, ()), ("failed", True, 0, ()), ("resolved", False, 60, ("incomplete_followup",)))
    after = as_one_group(before)
    assert [row["eligible"] for row in after["episodes"]] == [True, True, True, False] and before["episodes"][0]["assigned_arm"] is None
    assert after["comparison_records"] == [] and {row["total_cost"] for row in after["episodes"]} == {2.5}
    found = measures(after)
    assert found["verified_resolution_rate"]["assessable_rate"][ALL] == 0.5 and found["verified_resolution_rate"]["unknown_range"][ALL] == pytest.approx([1 / 3, 2 / 3])
    assert found["critical_initial_failure_rate"]["assessable_rate"][ALL] == 0.5
    assert found["human_minutes_per_request"]["mean_among_assessable"][ALL] == 1.0


def test_an_incomplete_cost_or_time_gives_no_average():
    after = as_one_group(_analysis(("resolved", False, None, ()), ("resolved", False, 60, ()), reasons=("assignment_unverified", "incomplete_human_effort")))
    assert measures(after)["cost_per_request"] == {} and measures(after)["human_minutes_per_request"] == {}


def test_the_page_says_where_the_ai_ran():
    from evaluator.recommend_page import Pages

    def sources(provider):
        page = object.__new__(Pages)
        page.analysis = {"run_provenance": {"run_id": "r", "input_files": {}}}
        page.ranking, page.causes, page.value = {"reader": {"model": "m", "provider": provider}}, {"reader": None}, None
        page.state = {"bundle": "b", "criteria_sha256": "c" * 64}
        return page._sources()

    assert "Local AI: m. It ran on this computer." in sources("ollama")
    assert "Hosted AI: m. It ran at openrouter." in sources("openrouter") and "this computer" not in sources("openrouter")


def test_the_data_of_the_run_is_the_approved_one(company):
    assert load_exports(company[WITHOUT], analysis=True, require_approval=True).intake_approval


@pytest.mark.parametrize("level, today", [(WITH, "human_baseline"), (WITHOUT, None)])
def test_every_view_of_the_app_opens(run, level, today):
    analysis = run(level, **({"today": today} if today else {}))[3]
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=120).run()
    app.session_state["shipment_analysis"] = (analysis, "Company files", POLICY)
    app.run()
    for view in app.radio(key="main_view").options:
        app.radio(key="main_view").set_value(view).run()
        assert not app.exception, view
        if view == "Comparison":
            assert any("there is nothing to compare" in info.value for info in app.info) == (level == WITHOUT)
    unclear = next(row["enquiry_id"] for row in analysis["enquiries"] if "escalation" not in row.get("verification", {"escalation": 1}))
    app.radio(key="main_view").set_value("Enquiry evidence").run()
    next(field for field in app.text_input if field.label == "Find an enquiry").set_value(unclear).run()
    assert not app.exception
