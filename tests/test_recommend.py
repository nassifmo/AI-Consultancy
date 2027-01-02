"""One command: from an approved export and a criteria document to a page whose every number opens its records."""

import csv
import json
from pathlib import Path
import re
import shutil

import pytest

import evaluator.__main__ as command
import evaluator.recommend as pipeline
from evaluator.causes import confirm
from evaluator.decision_store import DecisionStore
from evaluator.decisions import main as decisions
from evaluator.exports import load_exports
from evaluator import prices as price_sheets
from evaluator.ranking import _cell
from evaluator.recommend import recommend, verify_recommendation
from test_causes import _repeated
from test_prices import ScriptedReader
from test_quantities import DEMO, POLICY
from test_ranking import ROOT, Careful

CRITERIA = ROOT / "fields" / "shipping" / "criteria.example.yaml"
TODAY, FAST = "human_baseline", {"bootstrap_resamples": 200}


def _draft():
    return price_sheets.draft(CRITERIA, ScriptedReader("wrong_replies", "eta_hours", "staff_minutes", "ai_costs", "credits"))


class Page:
    """The files of one recommendation."""

    def __init__(self, folder):
        self.folder = folder
        self.html = {path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8") for path in folder.rglob("*.html")}
        self.index = self.html["index.html"]

    def result(self, name):
        return json.loads((self.folder / f"{name}.json").read_text(encoding="utf-8"))

    def rows(self, group):
        """The cells of a group's list of enquiries, with the row of totals last."""
        part = self.html["enquiries.html"].split(f'<h2 id="{group}">')[1].split("</table>")[0]
        return [[re.sub("<[^>]+>", "", cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row)] for row in part.split("<tr")[2:]]


@pytest.fixture(scope="module")
def prices(tmp_path_factory):
    path = tmp_path_factory.mktemp("prices") / "prices.json"
    price_sheets.write_sheet(path, price_sheets.approve(_draft(), CRITERIA, "Project", "Example, criteria document", illustrative=True))
    return path


@pytest.fixture(scope="module")
def first(tmp_path_factory, prices):
    """The demo without the local AI."""
    root = tmp_path_factory.mktemp("recommend")
    folder, saved, ranking = recommend(DEMO, CRITERIA, today=TODAY, output_dir=root / "runs", base_policy=POLICY, prices_path=prices,
                                       staff_price_confirmed="Example, criteria document", config=FAST, store=DecisionStore(root / "decisions"))
    return root, Page(folder), saved, ranking


# ---------------------------------------------------------------- the page


def test_every_link_leads_to_a_place_that_exists(first):
    _, page, _, _ = first
    places = {name: set(re.findall(r'\bid="([^"]+)"', text)) for name, text in page.html.items()}
    count = 0
    for name, text in page.html.items():
        for link in re.findall(r'href="([^"]+)"', text):
            file, _, place = link.partition("#")
            target = (page.folder / name).parent / file if file else page.folder / name
            assert target.exists(), link
            assert not place or place in places[target.resolve().relative_to(page.folder.resolve()).as_posix()], link
            count += 1
    assert count > 1000


def test_the_pages_need_no_network_and_run_no_script(first):
    for text in first[1].html.values():
        assert "<script" not in text and not re.search(r"""(?:src|href)=["']?(?:https?:)?//""", text)


@pytest.mark.parametrize("group", ["human_baseline", "agent_v1", "agent_v2"])
def test_each_number_is_the_average_of_the_list_behind_it(first, group):
    _, page, _, ranking = first
    *rows, total = page.rows(group)
    assert len(rows) == len({row[0] for row in rows})
    table = ranking["table"][group]
    for column, measure in ((3, "cost"), (4, "staff_time")):
        average = sum(float(row[column].replace(",", "")) for row in rows) / len(rows)
        assert average == pytest.approx(table[measure]["value"], abs=0.06) and total[column].startswith("average ")
    solved = [row[1] == "resolved" for row in rows if row[1] != "unknown"]
    failed = [row[2] == "yes" for row in rows if row[2] != "unknown"]
    assert sum(solved) / len(solved) == pytest.approx(table["solved"]["value"])
    assert sum(failed) / len(failed) == pytest.approx(table["risk"]["value"])
    cost = page.result("value")["workflows"][group]["cost_per_enquiry"]["total"]
    for column, end in ((5, "proven"), (6, "high")):
        assert sum(float(row[column].replace(",", "")) for row in rows) / len(rows) == pytest.approx(float(cost[end]), abs=0.01)


def test_the_first_table_shows_the_whole_range_of_the_saving(first):
    """The worst case alone would read like the result."""
    _, page, _, _ = first
    table = page.index.split("What the trial shows")[0]
    for name, option in page.result("value")["alternatives"].items():
        total = {end: float(amount) for end, amount in option["saving_per_enquiry"]["total"].items() if end in {"worst", "best"}}
        assert total["worst"] < total["best"] and f"{total['worst']:+.2f} to {total['best']:+.2f}" in table, name
    assert "It does not cover a wrong result" in table  # a range is no guarantee: it holds unknown results only


@pytest.mark.parametrize("ends, shown", [((-2, 3.5), "-2.00 to +3.50"), ((1, 1), "+1.00"), ((-2, None), "-2.00 to no limit")])
def test_a_saving_without_a_limit_says_so(ends, shown):
    assert _cell("value", {"value": ends[0], "range": list(ends)}) == shown


def test_the_record_of_an_enquiry_shows_its_messages_checks_costs_and_rows(first):
    _, page, _, _ = first
    failure = next(row for row in page.result("causes")["failures"] if row["cause"] == "reply_changed_data")
    text = next(text for text in page.html.values() if f'<article id="{failure["enquiry_id"]}">' in text)
    record = text.split(f'<article id="{failure["enquiry_id"]}">')[1].split("</article>")[0]
    data = load_exports(DEMO, analysis=True)
    reply = next(row for row in data.tables["responses"] if row["enquiry_id"] == failure["enquiry_id"])
    assert reply["message_text"] in record and failure["why"] in record
    assert "AI invoices and fees" in record and "ai_invoice.csv#2026-01/platform_fee/USD" in record and "cost_parameters.json#setup_cost" in record
    assert all(f"<td>{ref}</td>" in record for ref in failure["refs"])


def test_the_page_says_what_it_does_not_know(first):
    _, page, _, ranking = first
    assert ranking["status"] == "not_run" and "The local model was not run." in page.index
    for words in ("Synthetic data", "Example prices, not a company", "Not priced: repeat contacts", "The local AI did not read them",
                  "Nothing on this page changes a deployment", "open checks",
                  "In 12 enquiries the last reply gives a wrong arrival time", "eta_failed_after_hours"):
        assert words in page.index, words


def test_words_from_the_records_cannot_change_the_page(tmp_path, prices):
    """A customer message with HTML in it is shown as text."""
    from reviewed_fixture import reviewed_fixture
    from test_reply_grounding import _read, _write
    exports = shutil.copytree(DEMO, tmp_path / "exports")
    rows, fields = _read(exports / "enquiries.csv")
    row = next(row for row in rows if row["enquiry_id"] == "ENQ-000026")
    row["customer_message"] = '<script>alert(1)</script><a href="https://example.com">x</a>'
    _write(exports / "enquiries.csv", rows, fields)
    folder, _, _ = recommend(reviewed_fixture(exports), CRITERIA, today=TODAY, output_dir=tmp_path / "runs", base_policy=POLICY, prices_path=prices,
                             staff_price_confirmed="Example", config=FAST, store=DecisionStore(tmp_path / "decisions"))
    texts = Page(folder).html.values()
    assert any("&lt;script&gt;alert(1)" in text for text in texts) and not any("<script" in text for text in texts)


# ---------------------------------------------------------------- what people settle, and the next run


class Reader(Careful):
    def check_ready(self):
        return None


@pytest.fixture
def local_ai(monkeypatch):
    monkeypatch.setattr(pipeline, "RankingReader", lambda *_, **__: Reader())
    monkeypatch.setattr(pipeline, "CauseReader", lambda *_, **__: None)
    monkeypatch.setattr(pipeline, "_ready", lambda reader: reader)


def test_the_next_run_takes_back_what_people_settled(first, tmp_path, local_ai):
    root, page, saved, _ = first
    review = Path(shutil.copytree(page.folder / "to_review", tmp_path / "reviewed"))
    with (review / "open_checks.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    status = [row for row in rows if row["check"] == "status"]
    for row in status:
        row.update(answer="yes", checked_in="tracking system", by="Reviewer")
    with (review / "open_checks.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, rows[0])
        writer.writeheader()
        writer.writerows(rows)
    causes = json.loads((review / "causes.json").read_text(encoding="utf-8"))
    causes = confirm(causes, group="agent_v1", cause="reply_changed_data", by="Reviewer", reference="review 7")
    (review / "causes.json").write_text(json.dumps(causes), encoding="utf-8")

    store = DecisionStore(root / "decisions")
    folder, again, ranking = recommend(DEMO, CRITERIA, today=TODAY, output_dir=tmp_path / "runs", base_policy=POLICY, reviewed=review, model="stand-in",
                                       staff_price_confirmed="Example, criteria document", config=FAST, store=store)
    after = Page(folder)
    assert len(list(csv.DictReader((folder / "to_review" / "open_checks.csv").open(encoding="utf-8-sig")))) >= len(status)
    assert f"A person answered {len(status)} checks" in after.index
    # The real rows of the causes reach the ranking: a confirmed cause becomes a proposed test.
    assert [(test["option"], test["because"], test["confirmed_by"]) for test in ranking["tests"]] == [
        ("agent_v1", "The reply differs from the data the agent received", "Reviewer")]
    assert "Send only values that the tool returned." in after.index
    assert after.result("value")["evidence"] == "illustrative"  # the approved prices came back as well
    assert bool(ranking["order"]) is ("Order that the AI proposes" in after.index)
    assert store.open(saved["decision_id"])["approval_state"] == "superseded"
    assert store.open(again["decision_id"])["approval_state"] in {"draft", "decided"}


def test_a_sheet_that_nobody_filled_changes_nothing(first, tmp_path, prices):
    root, page, _, _ = first
    folder, _, _ = recommend(DEMO, CRITERIA, today=TODAY, output_dir=tmp_path / "runs", base_policy=POLICY, prices_path=prices, reviewed=page.folder / "to_review",
                             staff_price_confirmed="Example, criteria document", config=FAST, store=DecisionStore(tmp_path / "decisions"))
    assert folder.name == page.folder.name


def test_a_confirmation_of_other_cases_is_dropped():
    from evaluator.causes import carry_confirmations
    earlier = confirm(_repeated(), group="today", cause="old_data", by="Reviewer", reference="review-1")
    kept, dropped = carry_confirmations(_repeated(), earlier)
    assert dropped == 0 and kept["confirmations"] == earlier["confirmations"]
    kept, dropped = carry_confirmations(_repeated(count=3), earlier)
    assert dropped == 1 and kept["confirmations"] == []


def test_without_prices_the_page_says_why_there_is_no_value(tmp_path):
    folder, _, ranking = recommend(DEMO, CRITERIA, today=TODAY, output_dir=tmp_path / "runs", base_policy=POLICY, config=FAST,
                                   store=DecisionStore(tmp_path / "decisions"))
    page = Page(folder)
    assert "The price sentences need the local AI" in page.index and not (folder / "value.json").exists()
    assert "No approved prices" in page.index and ranking["prices"] is None
    assert not (folder / "to_review" / "prices.json").exists()


def test_drafted_prices_wait_for_finance(tmp_path, monkeypatch, local_ai):
    """The AI may read the price sentences. Until Finance approves them there is no value in money."""
    monkeypatch.setattr(pipeline, "PriceReader", lambda *_, **__: ScriptedReader("wrong_replies", "eta_hours", "staff_minutes", "ai_costs", "credits"))
    folder, _, _ = recommend(DEMO, CRITERIA, today=TODAY, output_dir=tmp_path / "runs", base_policy=POLICY, config=FAST, model="stand-in",
                             store=DecisionStore(tmp_path / "decisions"))
    page = Page(folder)
    assert "Finance has not approved the prices yet" in page.index and not (folder / "value.json").exists()
    assert "python -m evaluator.prices show THIS_FOLDER/to_review/prices.json" in page.index
    assert (folder / "to_review" / "prices.json").is_file()


# ---------------------------------------------------------------- what is refused


def test_a_changed_page_is_noticed(first, tmp_path):
    _, page, _, _ = first
    copy = Path(shutil.copytree(page.folder, tmp_path / "copy"))
    assert verify_recommendation(copy) == verify_recommendation(page.folder)
    (copy / "to_review" / "open_checks.csv").write_text("people edit this", encoding="utf-8")
    assert verify_recommendation(copy)
    (copy / "index.html").write_text("other", encoding="utf-8")
    with pytest.raises(ValueError, match="was changed after it was written"):
        verify_recommendation(copy)
    (copy / "index.html").unlink()
    with pytest.raises(ValueError, match="differ from its manifest"):
        verify_recommendation(copy)


@pytest.mark.parametrize(("change", "message"), [
    ({"output_dir": ROOT / "docs"}, "holds company data"),
    ({"reviewed": ROOT / "nowhere"}, "no folder"),
    ({"criteria_path": ROOT / "fields" / "airline" / "criteria.example.yaml"}, "is for airline"),
    ({"today": "nobody"}, "nobody"),
])
def test_wrong_inputs_are_refused(tmp_path, change, message):
    settings = {"criteria_path": CRITERIA, "today": TODAY, "output_dir": tmp_path / "runs", "base_policy": POLICY, "config": FAST,
                "store": DecisionStore(tmp_path / "decisions")} | change
    with pytest.raises(ValueError, match=message):
        recommend(DEMO, settings.pop("criteria_path"), **settings)


@pytest.mark.parametrize("arguments", [
    ["--recommend"],
    ["--exports", "x", "--today", "human_baseline"],
    ["--exports", "x", "--criteria", "y", "--today", "a", "--output-dir", "z", "--recommend", "--analyze"],
])
def test_the_command_needs_its_inputs(monkeypatch, capsys, arguments):
    monkeypatch.setattr("sys.argv", ["evaluator", *arguments])
    with pytest.raises(SystemExit):
        command.main()
    assert "--recommend" in capsys.readouterr().err


def test_the_command_writes_the_page_and_the_proposal(first, tmp_path, prices, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["evaluator", "--exports", str(DEMO), "--criteria", str(CRITERIA), "--recommend", "--today", TODAY,
                                     "--option", "agent_v2", "--output-dir", str(tmp_path / "runs"), "--store", str(tmp_path / "decisions"),
                                     "--prices", str(prices), "--staff-price-confirmed", "Example, criteria document"])
    assert command.main() == 0
    printed = capsys.readouterr().out
    folder, = (tmp_path / "runs").glob("recommendation-*")
    assert str(folder / "index.html") in printed and "in the store of decisions (draft)" in printed
    assert "Agent v1" not in Page(folder).index


# ---------------------------------------------------------------- the decision of the company


def _choose(root, saved, **changes):
    given = {"option": "agent_v2", "step": "targeted_retest", "by": "A. Person", "role": "Head of service", "reason": "We test it again.",
             "reference": "minutes of 12 January, item 3", "fingerprint": saved["decision_fingerprint"]} | changes
    return decisions(["--store", str(root), "choose", saved["decision_id"], *(part for name, text in given.items() for part in (f"--{name}", text))])


@pytest.fixture
def proposal(first, tmp_path):
    root, _, saved, _ = first
    store = DecisionStore(tmp_path / "decisions")
    decision = {**json.loads(json.dumps({key: value for key, value in saved.items() if key not in {"approval", "approval_state", "decision_fingerprint", "bundle_check", "events"}})),
                "suggested_action": "targeted_retest", "first": None, "proposed_options": ["human_baseline", "agent_v2"]}
    return tmp_path / "decisions", store, store.save(decision)


@pytest.mark.parametrize(("change", "follows"), [({}, True), ({"option": "agent_v1"}, False), ({"step": "retain_comparator"}, False)])
def test_the_decision_is_stored_with_the_result(proposal, capsys, change, follows):
    root, store, saved = proposal
    assert saved["approval_state"] == "draft" and saved["authorizes_deployment_change"] is False
    assert _choose(root, saved, **change) == 0
    capsys.readouterr()
    decided = store.open(saved["decision_id"])
    choice = decided["approval"]["choice"]
    assert decided["approval_state"] == "decided" and choice["follows_proposal"] is follows
    assert (choice["chosen_by"], choice["reference"]) == ("A. Person", "minutes of 12 January, item 3")
    assert decided["approval"]["authorizes_deployment_change"] is False


@pytest.mark.parametrize(("change", "message"), [
    ({"option": "agent_v9"}, "Choose one of the compared options"),
    ({"reference": "tbd"}, "not a placeholder"),
    ({"by": " "}, "who decided"),
    ({"fingerprint": "0" * 64}, "not the saved version"),
])
def test_a_decision_without_a_person_or_a_record_is_refused(proposal, capsys, change, message):
    root, store, saved = proposal
    with pytest.raises(SystemExit):
        _choose(root, saved, **change)
    assert message in capsys.readouterr().err
    assert store.open(saved["decision_id"])["approval_state"] == "draft"


def test_a_proposal_takes_a_decision_and_no_review(proposal):
    _, store, saved = proposal
    with pytest.raises(ValueError, match="what the company decides"):
        store.review(saved["decision_id"], reviewer="A", role="B", scope="operations", disposition="approve", fingerprint=saved["decision_fingerprint"])
