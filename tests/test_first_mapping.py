"""A first mapping for an export in an unknown format: proposed, checked, completed by a person, then approved."""

import csv
from datetime import datetime
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from evaluator.verification import verify_exports
from pilot.__main__ import main
from pilot.approval import approve_exports
from pilot.first_mapping import MappingReader, person_answers, propose_mapping
from pilot.importing import import_source, validate_profile
from pilot.inspection import inspect_exports, review_limitations
from pilot.target_fields import STEP_FIELDS, TARGETS
from test_claim_verification import POLICY
from validation.unknown_format import STEPS, VALUES, rename

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "pilot" / "examples" / "renamed_shipment"
TINY = ROOT / "datagen" / "datasets" / "tiny" / "exports"


class Reader:
    """A model that answers from the known truth. ``wrong`` replaces its answers for chosen keys."""

    model = "test"

    def __init__(self, answer=None, style=None, wrong=None):
        self.answer, self.style, self.wrong = answer or {}, style, wrong or {}
        self.reads, self.asked = 0, []

    def _field(self, column, fields):
        for table, columns in self.answer.values():
            if columns.get(column) in fields:
                return columns[column]
        return next((field for field, name in STEPS.items() if name == column and field in fields), None)

    def choose(self, prompt, facts, choices):
        self.reads += 1
        self.asked.append((facts, choices))
        if "one_row_is_a" in choices or "choice_number" in choices:
            table = self.answer[facts["file"]][0]
            both = {"one_row_is_a": TARGETS[table].label, "choice_number": str(list(TARGETS).index(table) + 1)}
            truth = {key: both[key] for key in choices}
        elif "fields" in facts:
            found = {self._field(column["column"], facts["fields"]): column["column"] for column in facts["columns"]}
            truth = {field: found.get(field, "none") for field in choices}
        elif "meanings" in facts:
            all_fields = {target.meaning: field for kind in (*(table.fields for table in TARGETS.values()), STEP_FIELDS)
                          for field, target in kind.items() if target.meaning in facts["meanings"].values()}
            numbers = {all_fields[meaning]: number for number, meaning in facts["meanings"].items() if meaning != "none"}
            truth = {column: numbers.get(self._field(column, numbers), "0") for column in choices}
        else:
            words = {word: value for pairs in VALUES[self.style].values() for value, word in pairs.items()}
            truth = {value: words.get(value, "unclear") for value in choices}
        result = {key: self.wrong.get(key, value) for key, value in truth.items()}
        return {key: value if value in choices[key] else "none" if "none" in choices[key] else choices[key][0] for key, value in result.items()}


def _write(folder, name, rows, delimiter=","):
    folder.mkdir(exist_ok=True)
    with (folder / name).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)


def _tickets(folder, times, **extra):
    _write(folder, "tickets.csv", [{"ticket_id": f"T{n}", "customer_id": "C1", "received_at": time, "enquiry_type": "status",
                                    "customer_message": "Where is my shipment now?", **{key: value[n] for key, value in extra.items()}}
                                   for n, time in enumerate(times)])


def _questions(proposal):
    return [item["question"] for item in proposal["profile"]["metadata"]["mapping_review"]["questions"]]


def _answered(profile):
    for item in profile["metadata"]["mapping_review"]["questions"]:
        item["answer"] = "Checked with the company."
    return profile


def _rows(exports, table):
    path = next(path for path in (Path(exports) / f"{table}.csv", Path(exports) / f"{table}.json") if path.exists())
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _same(first, second):
    """Equal values. Times are equal when they are the same instant."""
    if first in (None, "") or second in (None, ""):
        return first in (None, "") and second in (None, "")
    if isinstance(first, list):
        return len(first) == len(second) and all(_same(a.get(key), b[key]) for a, b in zip(first, second) for key in b)
    try:
        return datetime.fromisoformat(str(first)) == datetime.fromisoformat(str(second))
    except ValueError:
        return str(first) == str(second)


def test_names_alone_give_the_reviewed_mapping_of_the_renamed_example():
    reviewed = json.loads((EXAMPLE / "profile.json").read_text(encoding="utf-8"))
    proposal = propose_mapping(EXAMPLE / "source")

    def paths(profile):
        return {(table, field): spec["path"] if isinstance(spec, dict) else spec
                for table, part in profile["tables"].items() for field, spec in part["columns"].items()}

    assert paths(proposal["profile"]) == paths(reviewed)
    assert {part["file"] for part in proposal["profile"]["tables"].values()} == {part["file"] for part in reviewed["tables"].values()}
    assert proposal["profile"]["tables"]["responses"]["columns"]["actor_type"]["values"] == {"BOT": "ai_agent", "STAFF": "human"}
    assert not [check for check in proposal["checks"] if check["state"] == "failed"] and proposal["model_calls"] == 0


def test_a_proposed_mapping_gives_the_same_verdicts_after_a_person_answers(tmp_path):
    reviewed = json.loads((EXAMPLE / "profile.json").read_text(encoding="utf-8"))
    profile = propose_mapping(EXAMPLE / "source")["profile"]
    draft = import_source(EXAMPLE / "source", profile, tmp_path / "draft")["exports_path"]
    blocks = inspect_exports(draft)["blocking_reasons"]
    assert blocks == ["The mapping was proposed automatically. Answer its 3 open questions in the mapping profile before approval."]

    profile = _answered(profile)
    known = {key: value for key, value in reviewed["metadata"].items() if key not in {"study_period", "data_cutoff"}}
    profile["metadata"].update(known, study_period=reviewed["metadata"]["study_period"], data_cutoff=reviewed["metadata"]["data_cutoff"])
    results = []
    for name, chosen in (("proposed", profile), ("reviewed", reviewed)):
        exports = import_source(EXAMPLE / "source", chosen, tmp_path / name)["exports_path"]
        inspection = inspect_exports(exports)
        assert inspection["blocking_reasons"] == []
        approved = approve_exports(exports, tmp_path / "approved", reviewer="Test", note="Checked", limitations=review_limitations(inspection))
        result, = verify_exports(approved["exports_path"], POLICY)["enquiries"]
        results.append((result["outcome"], [(reply["verdict"], reply["reason"]) for reply in result["verification"]["replies"]]))
    assert results[0] == results[1]
    assert any("proposed automatically" in text for text in review_limitations(inspect_exports(
        import_source(EXAMPLE / "source", profile, tmp_path / "again")["exports_path"])))


@pytest.mark.parametrize("style", ["vendor", "german"])
def test_an_unfamiliar_export_becomes_the_same_records(tmp_path, style):
    """Other names, separators, nested JSON, local day-first times and other words, and still the original rows."""
    answer = rename(TINY, tmp_path / "source", style)
    options = {"timezone": "Europe/Paris", "day_first": True} if style == "german" else {}
    proposal = propose_mapping(tmp_path / "source", Reader(answer, style), **options)
    assert {name: item["table"] for name, item in proposal["files"].items()} == {name: table for name, (table, _) in answer.items()}
    picked = {(item["file"], item["column"]): item["field"] for item in proposal["columns"] if item["column"]}
    truth = {(name, column): field for name, (_, columns) in answer.items() for column, field in columns.items()}
    assert picked.items() <= truth.items() and len(truth) - len(picked) <= 2  # columns without any value stay open
    assert not [check for check in proposal["checks"] if check["state"] == "failed"]

    senders = proposal["profile"]["tables"]["responses"]["columns"]["actor_type"]["values"]
    senders.update({"KI": "ai_agent", "Mensch": "human"} if style == "german" else {"virtual_assistant": "ai_agent", "employee": "human"})
    exports = import_source(tmp_path / "source", _answered(proposal["profile"]), tmp_path / "out")["exports_path"]
    for table, _ in answer.values():
        mapped, original = _rows(exports, table), _rows(TINY, table)
        assert len(mapped) == len(original)
        fields = proposal["profile"]["tables"][table]["columns"]
        assert all(_same(row[field], source.get(field)) for row, source in zip(mapped, original) for field in fields), table


def test_the_model_is_only_offered_columns_that_fit(tmp_path):
    answer = rename(TINY, tmp_path / "source", "vendor")
    reader = Reader(answer, "vendor")
    propose_mapping(tmp_path / "source", reader)
    offered = {}
    for facts, choices in reader.asked:
        if "fields" in facts:
            for field, options in choices.items():
                offered.setdefault(field, set()).update(options)
    assert offered["planned_departure"] == {"plannedDepartureDate", "plannedArrivalDate", "none"}  # only times
    assert "requester_org" not in offered.get("enquiry_id", set())  # its values are no ticket numbers
    values = [facts for facts, _ in reader.asked if "standard_values" in facts]
    assert values and all(facts["column"] != "author_role" for facts in values)  # the company says who is an AI


def test_two_different_answers_are_not_used_and_become_a_question(tmp_path):
    answer = rename(TINY, tmp_path / "source", "vendor")
    reader = Reader(answer, "vendor", wrong={"planned_departure": "plannedArrivalDate", "planned_arrival": "plannedDepartureDate"})
    proposal = propose_mapping(tmp_path / "source", reader)
    assert not {"planned_departure", "planned_arrival"} & proposal["profile"]["tables"]["shipments"]["columns"].keys()
    assert any("two different answers" in question and "plannedArrivalDate" in question for question in _questions(proposal))

    reader = Reader(answer, "vendor", wrong={"choice_number": "0"})
    proposal = propose_mapping(tmp_path / "source", reader, table_names={"helpdesk_tickets.csv": "enquiries"})
    assert proposal["files"]["clients.csv"]["table"] is None
    assert any(question.startswith("What do these files hold?") and "clients.csv" in question for question in _questions(proposal))


def test_a_person_can_say_what_files_and_columns_hold(tmp_path):
    rename(TINY, tmp_path / "source", "numbered")
    with pytest.raises(ValueError, match="for example tickets.csv=enquiries"):
        propose_mapping(tmp_path / "source")
    answers = person_answers(["extract_4.csv=enquiries", "extract_4.csv:F04 = received_at", ""])
    proposal = propose_mapping(tmp_path / "source", **answers)
    columns = proposal["profile"]["tables"]["enquiries"]["columns"]
    assert columns["received_at"] == {"path": "F04", "type": "datetime"} and columns["enquiry_id"] == "F01"
    assert any("customer who wrote" in question for question in _questions(proposal))
    for lines, message in ((["extract_4.csv"], "Write FILE=TABLE"), (["other.csv=enquiries"], "Not found: other.csv"),
                           (["extract_4.csv=tickets"], "Not found: tickets"), (["extract_4.csv:F99=received_at"], "does not fit")):
        with pytest.raises(ValueError, match=message):
            propose_mapping(tmp_path / "source", **person_answers(lines))


def test_times_without_a_zone_or_a_clear_day_are_never_guessed(tmp_path):
    _tickets(tmp_path / "a", ["03/04/2026 10:00", "05/04/2026 11:30"])
    open_order = propose_mapping(tmp_path / "a", day_first=True)
    assert any("Which time zone" in question for question in _questions(open_order))
    result = import_source(tmp_path / "a", propose_mapping(tmp_path / "a", day_first=True, timezone="Asia/Beirut")["profile"])
    assert [row["received_at"] for row in result["exports"]["enquiries.csv"]] == ["2026-04-03T07:00:00+00:00", "2026-04-05T08:30:00+00:00"]
    result = import_source(tmp_path / "a", propose_mapping(tmp_path / "a", day_first=False, timezone="UTC")["profile"])
    assert result["exports"]["enquiries.csv"][0]["received_at"] == "2026-03-04T10:00:00+00:00"
    with pytest.raises(ValueError, match="day or the month comes first"):
        propose_mapping(tmp_path / "a")

    _tickets(tmp_path / "b", ["03/04/2026 10:00", "25/04/2026 11:30"])  # the 25th cannot be a month
    column = propose_mapping(tmp_path / "b", timezone="UTC")["profile"]["tables"]["enquiries"]["columns"]["received_at"]
    assert column == {"path": "received_at", "type": "datetime", "format": "%d/%m/%Y %H:%M", "timezone": "UTC"}
    with pytest.raises(ValueError, match="no known time zone"):
        propose_mapping(tmp_path / "b", timezone="Beirut")


def test_failed_checks_become_questions(tmp_path):
    source = tmp_path / "source"
    _tickets(source, ["2026-03-01T10:00:00+00:00", "2026-03-02T10:00:00+00:00", "2026-03-03T10:00:00+00:00"])
    _write(source, "customers.csv", [{"customer_id": "C2", "country": "LB"}])
    _write(source, "replies.csv", [{"response_id": f"R{n}", "enquiry_id": ticket, "sent_at": f"2026-03-0{day}T09:00:00+00:00", "actor_type": "human",
                                    "purpose": "answer", "message_text": "The vessel has arrived in port."}
                                   for n, (ticket, day) in enumerate([("T0", 2), ("T1", 1), ("T9", 5), ("T2", 5)])])
    asked = _questions(propose_mapping(source))
    assert any(question.startswith("Links to customers.csv: only 0 of 3") for question in asked)
    assert any(question.startswith("Links to tickets.csv: only 3 of 4") for question in asked)
    assert any(question.startswith("Replies come after their request: only 2 of 3") for question in asked)


def test_a_repeated_id_a_second_file_and_unusable_files_are_reported(tmp_path):
    source = tmp_path / "source"
    _tickets(source, ["2026-03-01T10:00:00+00:00"] * 60)
    lines = (source / "tickets.csv").read_text(encoding="utf-8").splitlines()
    (source / "tickets.csv").write_text("\n".join([*lines, lines[-1].replace("T59", "T58")]), encoding="utf-8")
    (source / "report.xlsx").write_bytes(b"PK")
    (source / "settings.json").write_text('{"currency": "USD"}', encoding="utf-8")
    proposal = propose_mapping(source)
    assert any(question.startswith("Each record has its own ID: only 60 of 61") for question in _questions(proposal))
    assert "Save this file as CSV" in proposal["unused_files"]["report.xlsx"] and "settings.json" in proposal["unused_files"]
    assert any("report.xlsx" in question for question in _questions(proposal))

    (source / "tickets_2.csv").write_bytes((source / "tickets.csv").read_bytes())
    with pytest.raises(ValueError, match="Not recognised: tickets.csv, tickets_2.csv"):
        propose_mapping(source)
    for name in ("Case.csv", "EmailMessage.csv"):
        (source / name).write_text("Id\n1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="python -m pilot.salesforce"):
        propose_mapping(source)


def test_an_email_address_is_not_taken_for_a_numeric_id(tmp_path):
    source = tmp_path / "source"
    _tickets(source, ["2026-03-01T10:00:00+00:00"])
    _write(source, "people.csv", [{"nr": number, "mail": f"p{number}@example.com"} for number in (4711, 1035, 9002, 3310)])
    proposal = propose_mapping(source, table_names={"people.csv": "customers"})
    assert "customers" not in proposal["profile"]["tables"]  # two possible IDs and no name to tell them apart
    assert any("No column was found in people.csv" in question for question in _questions(proposal))


def test_two_columns_never_share_a_shortened_name(tmp_path):
    source = tmp_path / "source"
    _tickets(source, ["2026-03-01T10:00:00+00:00"], channel=["email"], channel__c=["chat"])
    columns = propose_mapping(source)["profile"]["tables"]["enquiries"]["columns"]
    assert columns["channel"] == "channel"


def test_expected_arrivals_do_not_move_the_end_of_the_evidence(tmp_path):
    source = tmp_path / "source"
    _tickets(source, ["2026-03-01T10:00:00+00:00"])
    _write(source, "shipments.csv", [{"booking_ref": "B1", "customer_id": "C1", "planned_arrival": "2026-09-01T00:00:00+00:00"}])
    metadata = propose_mapping(source)["profile"]["metadata"]
    assert metadata["data_cutoff"] == "2026-03-01T10:00:00+00:00"
    assert metadata["study_period"] == ["2026-03-01T10:00:00+00:00", "2026-03-01T10:00:01+00:00"]
    assert metadata["dataset_origin"] == "unconfirmed"


def test_unknown_words_stay_unknown_and_are_shown(tmp_path):
    source = tmp_path / "source"
    _tickets(source, ["2026-03-01T10:00:00+00:00", "2026-03-02T10:00:00+00:00"], topic=["Late", "Zebra"])
    text = (source / "tickets.csv").read_text(encoding="utf-8").replace("enquiry_type", "old", 1)
    (source / "tickets.csv").write_text(text, encoding="utf-8")
    proposal = propose_mapping(source)
    assert proposal["profile"]["tables"]["enquiries"]["columns"]["enquiry_type"]["values"] == {"Late": "delay", "Zebra": None}
    assert any("Late = delay, Zebra = unknown" in question for question in _questions(proposal))
    rows = import_source(source, proposal["profile"])["exports"]["enquiries.csv"]
    assert [row["enquiry_type"] for row in rows] == ["delay", ""]


@pytest.mark.parametrize("change", [
    {"format": "%d/%m/%Y"}, {"format": "%d/%m %H:%M"}, {"format": 5}, {"format": "%d/%m/%Y %H:%M", "type": "string"}])
def test_a_time_format_that_loses_information_is_refused(change):
    profile = json.loads((EXAMPLE / "profile.json").read_text(encoding="utf-8"))
    profile["tables"]["enquiries"]["columns"]["received_at"].update(change)
    with pytest.raises(ValueError, match="time format"):
        validate_profile(profile)


def test_separators_and_questions_are_validated():
    profile = json.loads((EXAMPLE / "profile.json").read_text(encoding="utf-8"))
    profile["tables"]["enquiries"]["delimiter"] = "x"
    with pytest.raises(ValueError, match="delimiter"):
        validate_profile(profile)
    del profile["tables"]["enquiries"]["delimiter"]
    for review in ([], {"questions": [{"question": "Right?"}]}, {"questions": "none"}):
        profile["metadata"]["mapping_review"] = review
        with pytest.raises(ValueError, match="mapping_review"):
            validate_profile(profile)


def test_no_choice_can_be_mistaken_for_an_article():
    assert not [table.label for table in TARGETS.values() if table.label.lower().startswith(("a ", "an ", "ai "))]


def test_the_reader_accepts_only_offered_answers():
    reader = MappingReader("qwen2.5:7b-instruct", max_reads=2)
    with patch.object(reader, "_ready", return_value=True), \
            patch.object(reader, "_structured_chat", side_effect=['{"x": "b"}', '{"x": "z"}']) as chat:
        assert reader.choose("p", {}, {"x": ["a", "b"]}) == {"x": "b"}
        assert reader.choose("p", {}, {"x": ["a", "b"]}) is None
        assert reader.choose("p", {}, {"x": ["a", "b"]}) is None  # the limit
    assert chat.call_count == 2


def test_command_writes_a_draft_and_keeps_an_answered_one(tmp_path, capsys):
    draft = tmp_path / "draft.json"
    command = ["propose", "--source", str(EXAMPLE / "source"), "--output", str(draft)]
    main(command)
    printed = capsys.readouterr().out
    assert "Open questions: 3" in printed and "external_received_at" in printed
    validate_profile(json.loads(draft.read_text(encoding="utf-8")))
    for wrong in (command, ["propose", "--source", str(EXAMPLE / "source")],
                  ["inspect", "--source", str(EXAMPLE / "source"), "--profile", str(draft), "--timezone", "UTC"]):
        with pytest.raises(SystemExit):
            main(wrong)
    assert "may hold your answers" in capsys.readouterr().err


def test_the_app_proposes_a_mapping_and_waits_for_the_answers(tmp_path):
    class Upload:
        def __init__(self, path):
            self.name, self.content = path.name, path.read_bytes()

        def getvalue(self):
            return self.content

    files = [Upload(path) for path in sorted((EXAMPLE / "source").iterdir())]

    def uploader(label, *_, key=None, **__):
        return files if key == "company_loose_source" else None

    with patch("intake_ui.IMPORTS", tmp_path), patch("intake_ui.st.file_uploader", uploader):
        app = AppTest.from_file(ROOT / "app.py", default_timeout=30).run()

        def press(text):
            next(button for button in app.button if button.label == text).click().run()
            assert not app.exception

        press("Propose a mapping")
        assert not app.error or [item.value for item in app.error] == [
            "The mapping was proposed automatically. Answer its 3 open questions in the mapping profile before approval."]
        assert any("Chosen by" in frame.value for frame in app.dataframe)
        questions = [item for item in app.text_input if item.label.endswith("?") or item.label.startswith("Is this translation")]
        assert len(questions) == 3
        for item in questions:
            item.set_value("Yes, confirmed by the company.")
        press("Save answers")
        assert app.session_state["company_review"]["inspection"]["blocking_reasons"] == []
        next(item for item in app.text_input if item.label == "Reviewer name").set_value("Test reviewer")
        next(item for item in app.text_area if item.label == "Review basis and unresolved evidence").set_value("Checked.")
        next(item for item in app.checkbox if item.label.startswith("I reviewed the mapping")).check()
        app.run()
        press("Approve for evaluation")
        assert app.selectbox(key="shipment_source").value == "Approved company files"
    profile = json.loads(next(tmp_path.glob("approved-*/audit/profile.json")).read_text(encoding="utf-8"))
    assert all(item["answer"] for item in profile["metadata"]["mapping_review"]["questions"])
