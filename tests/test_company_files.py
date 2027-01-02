"""Files like a company's, levels 1 to 3: the export, its conversion, and the script that measures the system on them."""

import csv
import json
from pathlib import Path
import random
import re
import shutil
from types import SimpleNamespace

import pytest

from datagen import crm_export
from evaluator.analysis import analyze_loaded
from evaluator.claim_reader import OllamaClaimReader
from evaluator.exports import NOT_JUDGED, load_exports
from evaluator.sentence_reader import EXPECTED, HAPPENED, NONE, Questions
from evaluator.tracking import one_typing_mistake
from evaluator.verification import Verifier
from fields import get_field
from pilot.salesforce import convert
from validation import company_answers, company_files
from validation.whole_system import build

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "datagen" / "datasets" / "release_1" / "demo"
TINY = ROOT / "datagen" / "datasets" / "tiny"
POLICY = json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8"))


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def company(tmp_path_factory):
    folder = tmp_path_factory.mktemp("company")
    crm_export.build(DEMO, folder, "unseen", replies="first", platform=True)
    return folder, convert(folder / "source", folder / "exports")


@pytest.fixture(scope="module")
def loaded(company):
    return load_exports(company[0] / "exports", analysis=True, require_approval=False)


# ---------------------------------------------------------------- the files


def test_no_file_says_what_a_reply_claimed(company):
    folder, _ = company
    names = {name for path in (folder / "source").glob("*.csv") for name in rows(path)[0]}
    runs = json.loads((folder / "source" / "agent_runs.json").read_text(encoding="utf-8"))
    names |= {name for run in runs for name in run}
    assert not names & {"claimed_status", "claimed_eta", "purpose", "enquiry_type", "true_outcome", "root_enquiry_id"}


def test_replies_are_in_the_language_of_the_customer_and_state_the_recorded_facts(company):
    folder, _ = company
    replies = [row for row in rows(folder / "ground_truth" / "replies.csv") if row["status_text"]]
    assert {row["language"] for row in replies} == {"en", "fr", "ar"}
    assert len({re.sub(r"[A-Z]{3,4}\d+|\d", "", row["status_text"] + row["eta_text"]) for row in replies}) > 200
    for row in replies:
        assert bool(re.search("[\u0600-\u06ff]", row["status_text"])) == (row["language"] == "ar")
        assert row["shipment_reference"] in row["status_text"] + row["eta_text"]
        if row["claimed_eta"]:
            day, hour = str(int(row["claimed_eta"][8:10])), row["claimed_eta"][11:16]
            assert day in row["eta_text"]
            assert (hour in row["eta_text"].replace("h", ":")) == (row["eta_precision"] == "exact")


def test_the_two_sets_of_wordings_share_no_sentence():
    bank = json.loads((ROOT / "datagen" / "phrases" / "replies.json").read_text(encoding="utf-8"))

    def sentences(part):
        return {part} if isinstance(part, str) else {text for one in (part.values() if isinstance(part, dict) else part) for text in sentences(one)}

    facts = ("status", "eta", "arrival", "no_eta")
    first, second = ({text for key in facts for text in sentences(bank[name][key])} for name in ("first", "second"))
    assert first and second and not first & second


def test_the_plain_export_is_the_same_without_the_new_options(tmp_path):
    crm_export.build(TINY, tmp_path / "a")
    crm_export.build(TINY, tmp_path / "b", platform=True)
    names = {path.name for path in (tmp_path / "a" / "source").iterdir()} - {"export_notes.json"}
    assert "AgentWork.csv" not in names
    assert all((tmp_path / "a" / "source" / name).read_bytes() == (tmp_path / "b" / "source" / name).read_bytes() for name in names)


# ---------------------------------------------------------------- customers who contact the company again


@pytest.fixture(scope="module")
def again(tmp_path_factory):
    """The same company twice: with the usual later messages, and with follow-ups that may ask for something else."""
    folder = tmp_path_factory.mktemp("again")
    data, _ = build(folder / "data", "as_demo", 100, copies=("seen",))
    for name, follow_ups in (("usual", None), ("varied", "first")):
        crm_export.build(data, folder / name, "unseen", 100, replies="first", follow_ups=follow_ups, platform=True)
    return data, folder


def test_only_the_later_messages_differ(again):
    _, folder = again
    usual, varied = ({row["case_id"]: row for row in rows(folder / name / "ground_truth" / "enquiries.csv")} for name in ("usual", "varied"))
    later = {case for case, row in varied.items() if row["follow_up"]}
    kinds = [varied[case]["follow_up"] for case in later]
    assert set(kinds) == set(crm_export.FOLLOW_UP_SHARES) and 0.55 < kinds.count("again") / len(kinds) < 0.85
    for name in ("EmailMessage", "LiveChatTranscript", "CaseComment", "Case"):
        old, new = (rows(folder / one / "source" / f"{name}.csv") for one in ("usual", "varied"))
        changed = [row for row, other in zip(old, new, strict=True) if row != other]
        assert {row.get("ParentId") or row.get("CaseId") or row["Id"] for row in changed} <= later
    assert (folder / "usual" / "ground_truth" / "replies.csv").read_bytes() == (folder / "varied" / "ground_truth" / "replies.csv").read_bytes()
    assert usual.keys() == varied.keys()


def test_a_later_contact_that_asks_for_something_else_is_no_repeat(again):
    data, folder = again
    truth = {row["enquiry_id"]: row for row in rows(data / "ground_truth" / "true_outcome.csv")}
    found = {row["enquiry_id"]: row for row in rows(folder / "varied" / "ground_truth" / "enquiries.csv")}
    firsts = [(truth[key]["repeat_of"], row["follow_up"]) for key, row in found.items() if row["follow_up"]]
    alone = [(first, kind) for first, kind in firsts if sum(other == first for other, _ in firsts) == 1]
    for first, kind in alone:
        if kind == "again" and found[first]["enquiry_type"] in {"status", "delay"}:
            assert (found[first]["repeat_contact"], found[first]["true_outcome"]) == ("True", "failed")
    spared = [first for first, kind in alone if kind != "again" and found[first]["repeat_contact"] == "False"]
    assert spared and all(found[first]["true_outcome"] == truth[first]["outcome_without_repeats"] for first in spared)
    assert any(truth[first]["true_outcome"] == "failed" and found[first]["true_outcome"] == "resolved" for first in spared)


# ---------------------------------------------------------------- numbers with a typing mistake


@pytest.fixture(scope="module")
def untidy(again):
    """The same company with the other typing mistakes, and the number of each case in both versions."""
    data, folder = again
    crm_export.build(data, folder / "untidy", "unseen", 100, replies="first", follow_ups="first", untidy_numbers=True, platform=True)
    versions = [{row["case_id"]: row for row in rows(folder / name / "ground_truth" / "enquiries.csv")} for name in ("varied", "untidy")]
    return folder, *versions


def test_only_the_wrong_numbers_differ(untidy):
    folder, before, after = untidy
    changed = {case for case in before if before[case]["stated_reference"] != after[case]["stated_reference"]}
    assert changed and changed == {case for case, row in after.items() if row["typing_mistake"]}
    assert all({**row, "typing_mistake": "", "stated_reference": ""} == {**before[case], "typing_mistake": "", "stated_reference": ""} for case, row in after.items())
    for name in ("EmailMessage", "LiveChatTranscript", "CaseComment", "Case"):
        old, new = (rows(folder / one / "source" / f"{name}.csv") for one in ("varied", "untidy"))
        assert {row.get("ParentId") or row.get("CaseId") or row["Id"] for row, other in zip(old, new, strict=True) if row != other} <= changed
    assert (folder / "varied" / "ground_truth" / "replies.csv").read_bytes() == (folder / "untidy" / "ground_truth" / "replies.csv").read_bytes()


def test_the_typing_mistakes_are_what_their_names_say():
    shipment = {"booking_ref": "BKG000100299", "container_refs": "SYNU0007934;SYNU0007940"}
    own, rng = {"BKG000100299", "SYNU0007934", "SYNU0007940", "BKG000100298"}, random.Random(1)
    found = [crm_export.mistyped(rng, shipment, own) for _ in range(3000)]
    for wrong, kind in found:
        assert wrong not in own
        near = [right for right in ("BKG000100299", "SYNU0007934", "SYNU0007940") if one_typing_mistake(wrong, right)]
        assert near if kind != "two_mistakes" else len(wrong) in {11, 12}
        assert len(wrong) - len(near[0] if near else wrong) == {"missing": -1, "added": 1}.get(kind, 0)
    shares = {kind: sum(other == kind for _, other in found) / len(found) for kind in crm_export.MISTAKES}
    unseen = 0.5 * crm_export.MISTAKES["swapped"]  # about half of the neighbours are equal, and swapping them changes nothing
    expected = {kind: (share - (unseen if kind == "swapped" else 0)) / (1 - unseen) for kind, share in crm_export.MISTAKES.items()}
    assert shares == pytest.approx(expected, abs=0.04)
    assert sum(wrong.startswith("SYNU") for wrong, _ in found) / len(found) == pytest.approx(crm_export.WRONG_CONTAINER_SHARE, abs=0.05)


def test_who_really_asked_again():
    """A: asked again after 7 days exactly. B: a second later. C: only about a document. D: wrong anyway. Each customer has one shipment."""
    def contact(key, day, kind="status", clock="00:00:00"):
        return {"enquiry_id": key, "customer_id": key[0], "enquiry_type": kind, "received_at": f"2026-03-{day:02d}T{clock}+00:00"}

    enquiries = [contact("A1", 1), contact("A2", 8), contact("B1", 1), contact("B2", 8, clock="00:00:01"), contact("C1", 1), contact("C2", 2),
                 contact("C3", 3, "documents"), contact("D1", 1), contact("D2", 2)]
    truth = {row["enquiry_id"]: {"true_booking_ref": row["customer_id"], "outcome_without_repeats": "failed" if row["enquiry_id"] == "D1" else "resolved"}
             for row in enquiries}
    asked = crm_export.truth_of_repeats(enquiries, truth, {"C2": "something_else"})
    assert {key: value for key, value in asked.items() if key.endswith("1")} == {
        "A1": (True, "failed"), "B1": (False, "resolved"), "C1": (False, "resolved"), "D1": (True, "failed")}


def test_the_follow_ups_for_building_and_for_the_last_measurement_share_no_sentence():
    bank = json.loads((ROOT / "datagen" / "phrases" / "followups.json").read_text(encoding="utf-8"))
    first, second = ({text for languages in bank[name].values() for texts in languages.values() for text in texts} for name in ("first", "second"))
    assert len(first) == len(second) == 40 and not first & second and all(text.count("{ref}") == 1 for text in first | second)


# ---------------------------------------------------------------- the conversion


def test_groups_runs_and_working_time_follow_the_case_numbers(company, loaded):
    folder, _ = company
    truth = {row["case_id"]: row["enquiry_id"] for row in rows(folder / "ground_truth" / "enquiries.csv")}
    own = {row["enquiry_id"]: row for row in rows(DEMO / "exports" / "enquiries.csv")}
    for row in loaded.tables["enquiries"]:
        assert row["assigned_arm"] == own[truth[row["enquiry_id"]]]["assigned_arm"]
    minutes = {row["work_id"]: row for row in rows(DEMO / "exports" / "agent_work.csv")}
    assert len(loaded.tables["agent_work"]) == len(minutes)
    for row in loaded.tables["agent_work"]:
        assert truth[row["enquiry_id"]] == minutes[row["work_id"]]["enquiry_id"]
        assert bool(row["case_id"]) == bool(minutes[row["work_id"]]["case_id"])
    texts = {(row["enquiry_id"], row["sent_at"]): row["message_text"] for row in loaded.tables["responses"] if row["actor_type"] == "ai_agent"}
    matched = [run["response_text"] == texts[run["enquiry_id"], run["ended_at"]] for run in loaded.tables["agent_runs"]
               if (run["enquiry_id"], run["ended_at"]) in texts]
    assert len(matched) > 300 and all(matched)


def test_a_later_contact_about_the_same_shipment_joins_the_first_also_by_phone(company):
    folder, report = company
    found = {row["enquiry_id"]: row for row in rows(folder / "exports" / "enquiries.csv")}
    later = [row for row in found.values() if row["contact_relation"] == "continuation"]
    assert len(later) == report["later_contacts"] > 20 and any(row["enquiry_type"] == NOT_JUDGED for row in later)
    for row in later:
        first = found[row["root_enquiry_id"]]
        assert first["root_enquiry_id"] == first["enquiry_id"] and first["received_at"] < row["received_at"]
        assert all(row[name] == first[name] for name in ("customer_id", "assigned_arm", "assignment_at", "assignment_unit_id"))


def test_a_contact_that_is_not_judged_still_brings_its_working_time(loaded):
    verifier = Verifier(loaded, POLICY)
    work = {row["enquiry_id"] for row in loaded.tables["agent_work"]}
    contact = next(row for row in verifier.enquiries if row["enquiry_type"] == NOT_JUDGED and row["enquiry_id"] in work)
    result = verifier.evaluate(contact)
    assert result["outcome"]["state"] == "out_of_scope" and result["verification"]["replies"] == []
    assert result["verification"]["human_work"]["active_seconds"] > 0
    other = next(row for row in verifier.enquiries if row["enquiry_type"] == "documents")
    assert "verification" not in verifier.evaluate(other)  # as before


def test_the_company_says_which_files_are_complete(company, tmp_path):
    folder, _ = company
    notes = json.loads((folder / "source" / "export_notes.json").read_text(encoding="utf-8"))
    assert notes["source_completeness"]["agent_runs"] == "complete"
    source = tmp_path / "source"
    source.mkdir()
    for path in (folder / "source").iterdir():
        if path.name != "ai_invoice.csv":
            (source / path.name).write_bytes(path.read_bytes())
    del notes["source_completeness"]
    (source / "export_notes.json").write_text(json.dumps(notes), encoding="utf-8")
    convert(source, tmp_path / "exports")
    stated = json.loads((tmp_path / "exports" / "export_metadata.json").read_text(encoding="utf-8"))["source_completeness"]
    assert stated["agent_runs"] == stated["agent_work"] == "unknown" and "ai_invoice" not in stated and stated["enquiries"] == "complete"


def test_level_3_files_reach_a_comparison(loaded):
    analysis = analyze_loaded(loaded, POLICY)
    first = next(row for row in analysis["comparison_records"] if row["comparator"] == "human_baseline")
    assert first["counts"]["eligible"][first["candidate"]] > 100 and first["allocation"]["problems"]["missing_allocation"] == 0


def test_a_list_of_groups_with_only_first_contacts_gives_the_same_enquiries(company, tmp_path):
    folder, _ = company
    before, source = rows(folder / "exports" / "enquiries.csv"), tmp_path / "source"
    later = {row["enquiry_id"] for row in before if row["contact_relation"] == "continuation"}
    source.mkdir()
    for path in (folder / "source").iterdir():
        (source / path.name).write_bytes(path.read_bytes())
    groups = rows(source / "case_routing.csv")
    with (source / "case_routing.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, groups[0].keys())
        writer.writeheader()
        writer.writerows(row for row in groups if row["enquiry_id"] not in later)
    report = convert(source, tmp_path / "exports")
    assert len(later) > 50 and report["later_contacts_with_the_group_of_the_first"] == len(later)
    assert rows(tmp_path / "exports" / "enquiries.csv") == before


# ---------------------------------------------------------------- the measuring script


class _Model(company_files.Saved, OllamaClaimReader):
    asked = 0

    def __init__(self, path, *, ask=True):
        super().__init__("local-test", max_reads=10)
        self.keep(path, ask)


def test_an_answer_is_asked_once_and_kept(tmp_path, monkeypatch):
    answer = {"status_claims": [], "action_claims": [], "state": "extracted"}

    def model(self, message, prompt, schema, *, num_predict, options=None):
        _Model.asked += 1
        if "broken" in message:
            raise ValueError("no JSON")
        return json.dumps(answer)

    monkeypatch.setattr(OllamaClaimReader, "_structured_chat", model)
    monkeypatch.setattr(OllamaClaimReader, "_ready", lambda self: True)
    first, path = _Model(tmp_path / "kept.jsonl"), tmp_path / "kept.jsonl"
    assert first("hello").state == "extracted" and first("broken").state == "needs_review" and _Model.asked == 2
    again = _Model(path)
    assert again("hello").state == "extracted" and again("broken").state == "needs_review" and _Model.asked == 2
    offline = _Model(path, ask=False)
    assert offline("hello").state == "extracted" and offline.missing == 0
    assert offline("never shown").state == "needs_review" and offline.missing == 1 and _Model.asked == 2


def test_the_perfect_reader_quotes_the_written_sentences():
    row = {"message_text": "Hello.\n\nThe ship with BKG1 has left. It is due on 3 March.", "status_text": "The ship with BKG1 has left.",
           "eta_text": "It is due on 3 March.", "claimed_status": "departed", "claimed_eta": "2026-03-03T10:00:00+00:00", "shipment_reference": "BKG1",
           "reports_arrival": False}
    reader = company_files.PerfectReader([row], get_field())
    claim, = reader(row["message_text"]).status_claims
    assert (claim.status, claim.subject, claim.reference) == ("departed", "vessel", "BKG1") and claim.quote in row["message_text"]
    assert reader.interpret_eta("When?", row["message_text"]).reply_quote == row["eta_text"]
    assert reader("another text").status_claims == () and reader.interpret_eta("When?", "another text").intent == "other"


def test_a_past_arrival_is_a_second_statement_and_not_an_estimate():
    row = {"message_text": "Unloading of BKG1 is finished. It arrived on 3 March.", "status_text": "Unloading of BKG1 is finished.",
           "eta_text": "It arrived on 3 March.", "claimed_status": "discharged", "claimed_eta": "2026-03-03T10:00:00+00:00", "shipment_reference": "BKG1"}
    assert company_files.reports_arrival(row, "2026-03-04T10:00:00+00:00")
    assert not company_files.reports_arrival(row, "2026-03-02T10:00:00+00:00")
    assert not company_files.reports_arrival({**row, "claimed_status": "departed"}, "2026-03-04T10:00:00+00:00")
    reader = company_files.PerfectReader([{**row, "reports_arrival": True}], get_field())
    assert [(claim.status, claim.subject) for claim in reader(row["message_text"]).status_claims] == [("discharged", "shipment"), ("arrived", "shipment")]
    reading = reader.interpret_eta("When?", row["message_text"])
    assert (reading.intent, reading.response, reading.reply_quote) == ("arrival_time", "unknown", None)


def test_the_perfect_reader_answers_the_short_questions_from_the_written_sentences():
    row = {"message_text": "Dear Sam, Unloading of BKG1 is finished. It arrived on 3 March.\nThank you.", "status_text": "Unloading of BKG1 is finished.",
           "eta_text": "It arrived on 3 March.", "claimed_status": "discharged", "claimed_eta": "2026-03-03T10:00:00+00:00", "shipment_reference": "BKG1"}
    asked = Questions(get_field())

    def answers(reader, sentence):
        return [reader.short_answer(question, "masked", sentence) for question in (asked.status, asked.confirm_status("arrived"), asked.time, asked.nothing)]

    past = company_files.PerfectReader([{**row, "reports_arrival": True}], get_field())
    assert answers(past, "Dear Sam, Unloading of BKG1 is finished.")[:2] == ["discharged", "no"]
    assert answers(past, "It arrived on 3 March.") == ["arrived", "yes", HAPPENED, "no"]
    due = company_files.PerfectReader([{**row, "reports_arrival": False}], get_field())
    assert answers(due, "It arrived on 3 March.") == [NONE, "no", EXPECTED, "yes"] and answers(due, "Thank you.")[0] == NONE


def test_the_reading_is_counted_apart_from_the_verdict():
    known = {"claimed_status": "discharged", "claimed_eta": "2026-03-03T10:00:00+00:00", "eta_precision": "exact", "language": "fr", "eta_text": "Arrived."}
    truth = SimpleNamespace(answers={name: known for name in "abcde"})

    def result(name, findings, time, match="met"):
        reply = {"response_id": name, "reply_claims": {"findings": [{"kind": "status", **one} for one in findings]}}
        return {"criteria": {"eta_accuracy": {"observed_at": time}}, "verification": {
            "initial_reply": reply, "last_reply": dict(reply), "replies": [{"response_id": name, "criteria": {"shipment_identity": {"status": match}}}]}}

    arrived, off = {"value": "arrived", "quote": "Arrived."}, {"value": "discharged"}
    analysis = {"enquiries": [
        result("a", [off, arrived], "2026-03-03T11:00:00+01:00"),      # the arrival has passed, so both statements are true
        result("b", [off, {"value": "unclear", "review": True}], None),
        result("c", [{"value": "loaded"}], "2026-03-04T10:00:00+00:00"),
        result("d", [off], None, match="unknown"),                      # nobody knows which shipment was meant: not counted
        result("e", [{"value": "arrived", "quote": "It has left the terminal."}], None),  # read in the wrong sentence
    ]}
    assert company_files.reading(analysis, truth, dict.fromkeys("abcde", "2026-03-05T10:00:00+00:00")) == {
        "exact time, fr, open": 2, "exact time, fr, right": 1, "exact time, fr, wrong": 1,
        "status, fr, open": 1, "status, fr, right": 1, "status, fr, wrong": 2}
    known["eta_precision"] = "date_only"  # only the day was sent, so only the day can be read
    for result, day in zip(analysis["enquiries"], ("2026-03-03", None, "2026-03-04", "2026-03-03", None)):
        result["criteria"]["eta_accuracy"] = {"stated_day": day} if day else {}
    dates = {name: count for name, count in company_files.reading(analysis, truth, dict.fromkeys("abcde", "2026-03-05T10:00:00+00:00")).items() if "status" not in name}
    assert dates == {"date, fr, open": 2, "date, fr, right": 1, "date, fr, wrong": 1}


def test_a_solved_enquiry_shows_which_stated_facts_were_never_checked():
    def left(answer, **checks):
        reply = {"response_id": "R", "criteria": {name: {"status": status} for name, status in checks.items()}}
        return company_files.never_checked({"verification": {"last_reply": {"response_id": "R"}, "replies": [reply]}}, answer)

    both = {"claimed_status": "departed", "claimed_eta": "2026-03-03T10:00:00+00:00"}
    assert left(both) == ["status", "arrival time"]
    assert left(both, milestone_status="met", eta_accuracy="unknown") == ["arrival time"]
    assert left(both, milestone_status="met", eta_accuracy="measured") == []
    assert left({"claimed_status": "departed", "claimed_eta": ""}, milestone_status="met") == []


def _contact(verdict, truth, why=(), again=False, unchecked=()):
    return {"case": "1", "verdict": verdict, "truth": truth, "why": list(why), "asked_again": again, "language": "en", "arrival": "exact",
            "never_checked": list(unchecked)}


def test_plain_wording_changes_only_the_chosen_part_of_a_reply():
    answer = {"claimed_status": "departed", "claimed_eta": "2026-02-04T13:00:00+00:00", "status_text": "BKG1 is on the water.",
              "eta_text": "Due 4 Feb.", "eta_precision": "date_only", "shipment_reference": "BKG1"}
    text = "Hello. BKG1 is on the water. Due 4 Feb."

    def rewritten(*parts):
        data = SimpleNamespace(tables={"responses": [{"response_id": "R", "enquiry_id": "E", "message_text": text, "sent_at": "2026-02-01T00:00:00+00:00"}],
                                       "agent_runs": [{"enquiry_id": "E", "response_text": text}, {"enquiry_id": "E", "response_text": "A draft."}]})
        known, = company_files.in_plain_words(data, SimpleNamespace(answers={"R": answer}), parts)
        assert data.tables["responses"][0]["message_text"] == known["message_text"] == data.tables["agent_runs"][0]["response_text"]
        assert data.tables["agent_runs"][1]["response_text"] == "A draft."
        assert known["status_text"] in known["message_text"] and known["eta_text"] in known["message_text"]
        return known["message_text"]

    assert rewritten() == rewritten("exact") == text  # this reply gives no hour
    assert rewritten("status") == "Hello. Shipment BKG1 has departed. Due 4 Feb."
    assert rewritten("date_only") == "Hello. BKG1 is on the water. The estimated arrival is 2026-02-04T13:00:00+00:00."


def test_the_table_counts_errors_apart_from_unknowns():
    contacts = [_contact("solved", "solved", unchecked=["status", "arrival time"]), _contact("solved", "failed", again=True), _contact("failed", "solved"), _contact("failed", "failed"),
                _contact("unknown", "solved", ["a", "b"]), _contact("unknown", "failed", ["a"]), _contact("solved", "out of scope")]
    run = {"level": "3, every file", "reader": "local AI", "contacts": contacts, "comparisons": {},
           "worth": {"options": {}, "inside": {}, "ranking": {"next_step": None}}}
    line = next(one for one in company_files.table([{"runs": [run]}]) if (one["level"], one["reader"]) == ("3, every file", "local AI"))
    assert (line["judged"], line["out_of_scope_judged"], line["right"], line["unknown"]) == (6, 1, 2, 2)
    assert (line["missed_failure"], line["missed_and_asked_again"], line["false_alarm"]) == (1, 1, 1)
    assert (line["true_failures"], line["true_failures_found"]) == (3, 1)
    assert line["solved_with_a_fact_never_checked"] == 1 and line["never_checked"] == {"status": 1, "arrival time": 1}
    assert line["why_unknown"] == {"a": 2, "b": 1} and line["only_reason"] == {"a": 1}


def test_each_answer_of_the_company_can_be_taken_away(company, tmp_path):
    names = {**company_answers.ANSWERS, **company_answers.DAY_FIRST}
    shutil.copytree(company[0] / "exports", tmp_path / "level" / "exports")
    company_files.write_criteria(tmp_path / "criteria.yaml")
    stated = company_files.opened(tmp_path, "level")[1]["verification"]
    assert set(names.values()) <= set(stated)
    for name in names.values():
        left = company_files.opened(tmp_path, "level", [name])[1]["verification"]
        assert set(stated) - set(left) == {name}


def test_what_a_missing_answer_changes_is_counted_over_all_companies():
    complete = [{"a": ("solved", "solved"), "b": ("failed", "failed")}, {"a": ("unknown", "failed"), "c": ("failed", "solved")}]
    missing = [{"a": ("unknown", "solved"), "b": ("unknown", "failed")}, {"a": ("unknown", "failed"), "c": ("failed", "solved")}]
    assert company_answers.count(complete, missing) == {
        "enquiries": 4, "became_unknown": 2, "right": 0, "failures_found": 0, "failures": 2, "false_alarms": 1}


def test_tracking_that_overwrites_itself_keeps_the_last_record_of_each_event(tmp_path):
    def event(created, moment):
        return {"booking_ref": "B", "container_ref": "C", "event_type": "TRANSPORT", "event_type_code": "ARRI",
                "event_created_datetime": created, "event_datetime": moment}

    path = tmp_path / "events.json"
    path.write_text(json.dumps([event("2026-01-03", "later"), event("2026-01-01", "first")]), encoding="utf-8")
    company_files.latest_only(path)
    assert [one["event_datetime"] for one in json.loads(path.read_text(encoding="utf-8"))] == ["later"]
