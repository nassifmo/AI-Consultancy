"""The data level, what each gap blocks, and the questions that only the company can answer."""

import csv
import json
from pathlib import Path
import shutil

import pytest

from evaluator.data_level import data_statement
from evaluator.exports import load_exports
from evaluator.reporting import _summary_html
from evaluator.verification import verify_loaded
from pilot.importing import validate_profile
from pilot.inspection import inspect_exports

PROJECT = Path(__file__).resolve().parents[1]
TINY = PROJECT / "datagen" / "datasets" / "tiny" / "exports"
LEVEL_1 = ("export_metadata.json", "customers.csv", "shipments.csv", "tracking_events.json", "enquiries.csv",
           "responses.csv", "cases.csv", "case_history.csv")
CONFIRMED = "Synthetic test: creation time is the time of first view."


def _exports(tmp_path, files=None, drop=(), **metadata):
    """A copy that is not the reviewed fixture, so nothing about it is taken for granted."""
    out = tmp_path / "exports"
    out.mkdir()
    for path in TINY.iterdir():
        if (files is None or path.name in files) and path.name not in drop:
            shutil.copy(path, out / path.name)
    supplied = [path.name for path in out.iterdir() if path.name != "export_metadata.json"]
    path = out / "export_metadata.json"
    settings = {"tracking_creation_visibility_ref": CONFIRMED,
                "source_completeness": dict.fromkeys(
                    (name for name in supplied if name != "cost_parameters.json"), "complete"), **metadata}
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | settings), encoding="utf-8")
    return out


def _edit(path, change):
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        change(row)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, rows[0])
        writer.writeheader()
        writer.writerows(rows)


def _statement(exports):
    statement = data_statement(load_exports(exports, analysis=True))
    return (statement, {item["id"]: item for item in statement["results"]},
            {item["id"]: item for item in statement["questions"]})


def test_all_files_reach_level_3_but_never_show_cash(tmp_path):
    statement, results, questions = _statement(_exports(tmp_path))
    assert statement["level"] == "3"
    assert results["cost"]["status"] != "no" and results["cash"]["status"] == "no"
    assert {item["status"] for item in questions.values()} == {"answered"}


def test_the_minimum_files_reach_level_1_and_block_only_versions_and_cost(tmp_path):
    statement, results, _ = _statement(_exports(tmp_path, LEVEL_1))
    assert statement["level"] == "1"
    assert [key for key, item in results.items() if item["status"] == "no"] == ["versions", "cost", "cash"]


@pytest.mark.parametrize(("missing", "level", "blocked"), [
    ("tracking_events.json", "messages", {"correct", "solved", "versions", "cost"}),
    ("shipments.csv", "messages", {"correct", "solved", "versions", "cost"}),
    ("cases.csv", "messages", {"solved", "cost"}),
    ("agent_runs.json", "1", {"versions"}),
    ("rollout_log.csv", "1", {"versions"}),
    ("ai_invoice.csv", "2", {"cost"}),
    ("agent_work.csv", "2", {"cost"}),
    ("cost_parameters.json", "2", {"cost"}),
    ("responses.csv", "none", {"handling", "speed", "correct", "solved", "ai_human", "versions", "cost"}),
])
def test_one_missing_file_removes_only_the_results_that_need_it(tmp_path, missing, level, blocked):
    statement, results, _ = _statement(_exports(tmp_path, drop=(missing,)))
    assert statement["level"] == level
    assert {key for key, item in results.items() if item["status"] == "no"} == blocked | {"cash"}
    assert any(missing in need["files"] and need["blocks"] for need in statement["needs"])


def test_unconfirmed_tracking_times_block_correctness_and_ask_the_company(tmp_path):
    statement, results, questions = _statement(_exports(tmp_path, tracking_creation_visibility_ref=None))
    assert statement["level"] == "messages" and results["correct"]["status"] == "no"
    assert questions["tracking_times"]["status"] == "open"
    assert "has not said when" in results["correct"]["held_back_by"][0]


def test_files_nobody_confirmed_are_asked_about_and_known_gaps_are_not(tmp_path):
    exports = _exports(tmp_path, LEVEL_1, source_completeness={"responses": "partial", "cases": "complete"})
    _, results, questions = _statement(exports)
    found = questions["complete_files"]["found"]
    assert questions["complete_files"]["status"] == "open"
    assert "enquiries.csv" in found and "responses.csv" not in found and "cases.csv" not in found
    assert results["speed"]["status"] == "partly"
    assert any("leaves some records out" in reason for reason in results["speed"]["held_back_by"])


def test_unknown_senders_are_named_and_the_companys_answer_is_used(tmp_path):
    exports = _exports(tmp_path)
    kinds = {}

    def hide(row):
        kinds[row["actor_id"]] = row["actor_type"]
        row["actor_type"] = "unknown"

    _edit(exports / "responses.csv", hide)
    statement, results, questions = _statement(exports)
    assert statement["level"] == "1" and results["ai_human"]["status"] == "no"
    assert questions["ai_accounts"]["status"] == "open" and next(iter(kinds)) in questions["ai_accounts"]["found"]

    path = exports / "export_metadata.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"sender_accounts": kinds}), encoding="utf-8")
    statement, results, questions = _statement(exports)
    assert statement["level"] == "3" and questions["ai_accounts"]["status"] == "answered"
    data = load_exports(exports)
    assert all(row["actor_type"] == kinds[row["actor_id"]] for row in data.tables["responses"])
    assert {row["actor_type"] for row in data.input_rows["responses"]} == {"unknown"}, "the delivered rows stay as they were"


def test_the_companys_answer_gives_the_same_verdicts_as_a_file_that_names_the_senders(tmp_path):
    policy = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    named, hidden = _exports(tmp_path / "a"), _exports(tmp_path / "b")
    kinds = {}
    _edit(named / "responses.csv", lambda row: kinds.update({row["actor_id"]: row["actor_type"]}))
    _edit(hidden / "responses.csv", lambda row: row.update(actor_type="unknown"))
    path = hidden / "export_metadata.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"sender_accounts": kinds}), encoding="utf-8")
    verdicts = [verify_loaded(load_exports(path), policy)["enquiries"] for path in (named, hidden)]
    assert verdicts[0] == verdicts[1]


def test_an_answer_that_contradicts_the_file_makes_the_sender_unknown_and_is_reported(tmp_path):
    exports = _exports(tmp_path)
    row = next(row for row in load_exports(exports).tables["responses"] if row["actor_type"] == "human")
    path = exports / "export_metadata.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8"))
                               | {"sender_accounts": {row["actor_id"]: "ai_agent"}}), encoding="utf-8")
    data = load_exports(exports)
    assert {item["actor_type"] for item in data.tables["responses"] if item["actor_id"] == row["actor_id"]} == {"unknown"}
    assert any(issue["code"] == "sender_accounts_disagree" for issue in data.issues)


@pytest.mark.parametrize("bad", [["bot"], {"bot": "robot"}, {"": "human"}, "bot"])
def test_an_unreadable_account_list_is_reported_and_not_used(tmp_path, bad):
    data = load_exports(_exports(tmp_path, sender_accounts=bad))
    assert {"table": "export_metadata", "code": "invalid_sender_accounts", "detail": "sender_accounts"} in data.issues
    profile = json.loads((PROJECT / "pilot" / "examples" / "renamed_shipment" / "profile.json").read_text(encoding="utf-8"))
    profile["metadata"]["sender_accounts"] = bad
    with pytest.raises(ValueError, match="sender_accounts"):
        validate_profile(profile)


def test_messages_alone_are_the_first_level_and_the_account_list_applies(tmp_path):
    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / "messages.csv").write_text(
        "message_id,conversation_id,sent_at,sender_side,sender_kind,sender_id,message_text\n"
        "M1,C1,2026-01-01T10:00:00+00:00,customer,,P1,Where is it?\n"
        "M2,C1,2026-01-01T10:05:00+00:00,company,,desk,It has departed.\n", encoding="utf-8")
    metadata = {"data_cutoff": "2026-01-31T00:00:00+00:00", "source_completeness": {"messages": "complete"}}
    (exports / "export_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    statement, results, questions = _statement(exports)
    assert (statement["level"], statement["partly"]) == ("messages", False)
    assert results["handling"]["status"] == "yes" and results["correct"]["status"] == "no"
    assert "desk" in questions["ai_accounts"]["found"]
    assert "Do you keep past tracking updates" in questions["tracking_times"]["question"]
    assert any("not whether a reply was true" in note for note in statement["notes"])
    (exports / "export_metadata.json").write_text(
        json.dumps(metadata | {"sender_accounts": {"desk": "ai_agent"}}), encoding="utf-8")
    assert _statement(exports)[1]["ai_human"]["status"] == "yes"


def test_the_intake_and_the_report_open_with_the_statement(tmp_path):
    inspection = inspect_exports(_exports(tmp_path, LEVEL_1, tracking_creation_visibility_ref=None))
    assert next(iter(inspection)) == "data_statement"
    html = _summary_html({"data_statement": inspection["data_statement"],
                          "input_quality": {"summary": {"affected_rows": 0, "input_rows": 1, "affected_fraction": 0}}})
    first = html.index("What this data can and cannot show")
    assert first < html.index("Input data quality") and "When could your staff or AI see" in html
    assert "What this data can" not in _summary_html({}), "results written before this version still open"


def test_the_app_shows_the_results_and_only_the_open_questions(tmp_path):
    from streamlit.testing.v1 import AppTest

    exports = _exports(tmp_path, LEVEL_1, tracking_creation_visibility_ref=None)
    app = AppTest.from_string(
        "import json\nimport streamlit as st\nfrom input_quality_ui import render_data_statement\n"
        f"render_data_statement(json.loads({json.dumps(json.dumps(_statement(exports)[0]))}))").run(timeout=30)
    assert not app.exception
    assert app.subheader[0].value == "What this data can and cannot show"
    shown = [item.value for item in app.markdown if item.value.startswith("- ")]
    assert len(shown) == 1 and "tracking update" in shown[0]
