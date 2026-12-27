"""Prices: words give the numbers, the AI only links, people answer, and Finance approves the exact files."""

from decimal import Decimal
import json
from pathlib import Path

import pytest

from evaluator import prices
from evaluator.claim_reader import OllamaClaimReader
from evaluator.price_text import names_money, number, read_price
from evaluator.quantities import CATALOGUE
from fields import get_field


PROJECT = Path(__file__).resolve().parents[1]
EXAMPLE = PROJECT / "fields" / "shipping" / "criteria.example.yaml"
SENTENCES = [
    "Each wrong answer costs us about $50 in lost business.",
    "We count $5 for every hour the arrival time is off by more than 6 hours, up to 24 hours per shipment.",
    "Support staff cost $20 per hour, all included.",
    "Refunds and credits count in full.",
    "Safety comes before savings.",
]
LINKS = ["wrong_replies", "eta_hours", "staff_minutes", "credits", "none"]


class ScriptedReader:
    provider, model = "scripted", "none"

    def __init__(self, *picks):
        self.picks = [pick if isinstance(pick, tuple) else (pick, pick) for pick in picks]

    def link(self, sentences):
        assert len(sentences) == len(self.picks)
        return [tuple({"quantity": pick, "quote": None} if pick else None for pick in pair) for pair in self.picks]


def _document(tmp_path, sentences=SENTENCES, extra="currency: USD\n"):
    text = EXAMPLE.read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if not line.startswith(("currency:", "prices:", "rates:", "  - \""))]
    path = tmp_path / "criteria.yaml"
    path.write_text("\n".join(kept) + "\n" + extra + "prices: " + json.dumps(sentences, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _draft(tmp_path, sentences=SENTENCES, links=LINKS, extra="currency: USD\n"):
    document = _document(tmp_path, sentences, extra)
    return document, prices.draft(document, ScriptedReader(*links))


def _one(tmp_path, sentence, quantity):
    _, sheet = _draft(tmp_path, [sentence], [quantity])
    return sheet["items"][0]["result"]


# ---------------------------------------------------------------- numbers and words


@pytest.mark.parametrize(("text", "value"), [
    ("50", "50"), ("7.5", "7.5"), ("7,50", "7.50"), ("4,000", "4000"), ("1,234.50", "1234.50"), ("1.234,50", "1234.50"),
    ("1 200", "1200"), ("1\u202f200,5", "1200.5"), ("1,200,000", "1200000"), ("fifty", "50"), ("Quinze", "15"),
    ("1.200", None), ("1.2.3", None),
])
def test_a_number_is_read_or_left_open(text, value):
    assert number(text) == (None if value is None else Decimal(value))


@pytest.mark.parametrize(("sentence", "unit", "amount", "per", "tolerance", "cap"), [
    ("Each wrong answer costs $1,250.", "reply", "1250", "reply", None, None),
    ("Chaque réponse fausse coûte 1 200 €.", "reply", "1200", "reply", None, None),
    ("An hour of work costs 22 dollars.", "minute", "22", "hour", None, None),
    ("Work is charged at $0.45 per minute.", "minute", "0.45", "minute", None, None),
    ("Le coût est de 26 euros de l’heure.", "minute", "26", "hour", None, None),
    ("$8 per hour beyond 3 hours, at most 48 hours per shipment.", "hour", "8", "hour", "3", "48"),
    ("After the first twelve hours, each hour costs 3 dollars.", "hour", "3", "hour", "12", None),
    ("Au-delà de 6 heures d'écart, chaque heure coûte 5 euros.", "hour", "5", "hour", "6", None),
])
def test_a_clear_sentence_gives_its_price(sentence, unit, amount, per, tolerance, cap):
    reading = read_price(sentence, unit, "EUR" if "€" in sentence or "euro" in sentence else "USD")
    show = lambda value: None if value is None else str(value)  # noqa: E731
    assert (show(reading.amount), reading.per, show(reading.tolerance_hours), show(reading.cap_hours)) == (amount, per, tolerance, cap)
    assert reading.questions == {}


@pytest.mark.parametrize(("sentence", "unit", "question"), [
    ("Wrong answers cost us $12,000 last year.", "reply", "unit"),
    ("Wrong answers cost us $12,000.", "reply", "unit"),
    ("Each wrong answer costs $5 per hour.", "reply", "unit"),
    ("Staff cost 2,900 dollars a month.", "minute", "unit"),
    ("Staff cost 30 dollars.", "minute", "unit"),
    ("Karim is paid 24 dollars an hour.", "minute", "salary"),
    ("Our average salary is 24 dollars an hour.", "minute", "salary"),
    ("Each wrong answer costs between 40 and 60 dollars.", "reply", "number"),
    ("Each wrong answer costs $40 or $60.", "reply", "amount"),
    ("Each wrong answer costs up to $500.", "reply", "amount"),
    ("Each wrong answer costs $3k.", "reply", "amount"),
    ("Each wrong answer costs two hundred dollars.", "reply", "amount"),
    ("Each wrong answer costs 1.200 dollars.", "reply", "amount"),
    ("Each wrong answer costs 50 cents.", "reply", "amount"),
    ("Each wrong answer costs a lot.", "reply", "amount"),
    ("Every 100 wrong answers cost $4,000.", "reply", "number"),
    ("Each wrong answer costs $50 and 2% of the freight.", "reply", "number"),
    ("Each wrong answer costs 40 euros.", "reply", "currency"),
    ("We no longer count $50 per wrong answer.", "reply", "cancelled"),
    ("Each wrong answer to a large customer only costs $50.", "reply", "condition"),
    ("Refunds count in full, except those of 2025.", "currency", "condition"),
    ("Each hour of error costs $10.", "hour", "tolerance"),
    ("Each day of error beyond 6 hours costs $100.", "hour", "unit"),
    ("The AI costs 2,000 dollars.", "currency", "amount"),
])
def test_a_doubtful_sentence_asks_a_person(sentence, unit, question):
    assert question in read_price(sentence, unit, "USD").questions


def test_an_ordinary_word_is_not_a_currency():
    assert not names_money("We try 5 times to call the customer.")
    assert names_money("A wrong answer costs 5 TRY.") and names_money("It costs 5 usd.")


# ---------------------------------------------------------------- from sentences to a sheet


def test_the_sheet_shows_each_sentence_with_its_formula(tmp_path):
    _, sheet = _draft(tmp_path)
    results = [item["result"] for item in sheet["items"]]
    assert [result["status"] for result in results] == ["priced"] * 4 + ["not_used"]
    assert [result.get("formula") for result in results] == [
        "wrong replies × 50 USD", "hours of error beyond 6, at most 24 per shipment, × 5 USD", "minutes ÷ 60 × 20 USD",
        "the amounts in the bills and finance records", None]
    text = prices.as_text(sheet)
    assert all(sentence in text for sentence in SENTENCES)
    assert "Without a price: AI invoices and fees, Actions claimed but not done" in text
    assert text.endswith("Not approved. Ready for Finance.")


def test_the_same_price_in_another_field_uses_that_fields_word(tmp_path):
    item = {"text": SENTENCES[1], "links": [{"quantity": "eta_hours", "quote": None}] * 2}
    assert "per flight" in prices.settle(item["text"], item["links"], None, "USD", get_field("airline").item)["formula"]


@pytest.mark.parametrize("pick", [("wrong_replies", "none"), ("wrong_replies", None), (None, None), ("credits", "ai_costs")])
def test_without_two_equal_answers_a_person_is_asked(tmp_path, pick):
    result = _one(tmp_path, SENTENCES[0], pick)
    assert result["status"] == "open" and list(result["questions"]) == ["quantity"]


@pytest.mark.parametrize("sentence", ["A lost container costs 3,500 dollars.", "Use the invoice of the provider.",
                                      "Lost goods cost five hundred dollars."])
def test_money_that_fits_nothing_is_never_dropped_silently(tmp_path, sentence):
    assert _one(tmp_path, sentence, "none")["status"] == "open"


def test_two_prices_for_one_quantity_are_a_question_and_two_equal_ones_are_not(tmp_path):
    second = "Per incorrect reply we assume 60 USD."
    document, sheet = _draft(tmp_path, [SENTENCES[0], second], ["wrong_replies"] * 2)
    assert [list(item["result"]["questions"]) for item in sheet["items"]] == [["conflict"]] * 2
    with pytest.raises(ValueError, match="still have questions: 1, 2"):
        prices.approve(sheet, document, "Finance", "mail 1")
    solved = prices.answer(sheet, 2, "Bahaa", "none")
    assert [item["result"]["status"] for item in solved["items"]] == ["priced", "not_used"]
    _, equal = _draft(tmp_path, [SENTENCES[0], second.replace("60", "50")], ["wrong_replies"] * 2)
    assert prices.open_items(equal) == []


def test_a_rate_from_the_table_follows_the_same_path(tmp_path):
    rates = "currency: USD\nrates: [{name: Staff work, amount: 20, currency: USD, per: hour, source: approval 7}]\n"
    _, sheet = _draft(tmp_path, [], ["staff_minutes"], rates)
    item, = sheet["items"]
    assert (item["text"], item["source"]) == ("Staff work: 20 USD per hour", "rates (approval 7)")
    assert item["result"]["formula"] == "minutes ÷ 60 × 20 USD"


def test_a_document_without_currency_or_prices_is_refused(tmp_path):
    with pytest.raises(ValueError, match="State the currency"):
        _draft(tmp_path, extra="")
    with pytest.raises(ValueError, match="no price sentences"):
        _draft(tmp_path, [], [])


# ---------------------------------------------------------------- answers of a person


def test_an_answer_settles_only_what_it_states(tmp_path):
    _, sheet = _draft(tmp_path, ["Each hour of error costs $10."], ["eta_hours"])
    assert list(sheet["items"][0]["result"]["questions"]) == ["tolerance"]
    result = prices.answer(sheet, 1, "Bahaa", tolerance_hours="6")["items"][0]["result"]
    assert (result["status"], result["amount"], result["tolerance_hours"], result["decided_by"]) == ("priced", "10", "6", "person")

    _, sheet = _draft(tmp_path, ["Wrong answers cost us $12,000 last year."], ["wrong_replies"])
    result = prices.answer(sheet, 1, "Bahaa", amount="45")["items"][0]["result"]
    assert (result["status"], result["amount"], result["per"]) == ("priced", "45", "reply")

    _, sheet = _draft(tmp_path, ["Karim is paid 24 dollars an hour."], ["staff_minutes"])
    assert sheet["items"][0]["result"]["status"] == "open"
    assert prices.answer(sheet, 1, "Bahaa", amount="22", per="hour")["items"][0]["result"]["formula"] == "minutes ÷ 60 × 22 USD"

    _, sheet = _draft(tmp_path, ["The AI costs 2,000 dollars a month."], ["ai_costs"])
    assert prices.answer(sheet, 1, "Bahaa", as_billed=True)["items"][0]["result"]["status"] == "priced"


def test_naming_only_the_quantity_keeps_the_other_questions(tmp_path):
    _, sheet = _draft(tmp_path, ["A mistake costs us 40 euros."], [("wrong_replies", "none")])
    result = prices.answer(sheet, 1, "Bahaa", "wrong_replies")["items"][0]["result"]
    assert result["status"] == "open" and "currency" in result["questions"]


@pytest.mark.parametrize(("arguments", "message"), [
    ({"number": 9, "quantity": "none"}, "no sentence 9"),
    ({"quantity": "politeness"}, "Choose what sentence 1 prices"),
    ({"quantity": "none", "amount": "5"}, "takes no amount"),
    ({"quantity": "credits", "amount": "5"}, "takes no amount"),
    ({"quantity": "wrong_replies", "as_billed": True}, "Only AI invoices and credits"),
    ({"quantity": "wrong_replies", "amount": "5", "cap_hours": "3"}, "arrival-time line"),
    ({"quantity": "wrong_replies", "amount": "-5"}, "zero or more"),
    ({"quantity": "wrong_replies", "amount": "NaN"}, "zero or more"),
    ({"quantity": "wrong_replies", "amount": "a lot"}, "must be a number"),
    ({"quantity": "staff_minutes", "amount": "2900", "per": "month"}, "hour or minute"),
    ({"quantity": "wrong_replies", "by": " "}, "who answers"),
])
def test_a_wrong_answer_is_refused_with_a_reason(tmp_path, arguments, message):
    _, sheet = _draft(tmp_path)
    with pytest.raises(ValueError, match=message):
        prices.answer(sheet, **{"number": 1, "by": "Bahaa", **arguments})


# ---------------------------------------------------------------- Finance approval


def _approved(tmp_path, **options):
    document, sheet = _draft(tmp_path)
    return document, prices.approve(sheet, document, "Finance reviewer", "mail of 27 Dec", **options)


def test_approved_prices_are_exact(tmp_path):
    document, sheet = _approved(tmp_path, illustrative=True)
    found = prices.approved_prices(json.loads(json.dumps(sheet)), document)
    assert set(found) == {"wrong_replies", "eta_hours", "staff_minutes", "credits"}
    eta = found["eta_hours"]
    assert (eta.amount, eta.per, eta.tolerance_hours, eta.cap_hours, eta.sentences) == (Decimal(5), "hour", Decimal(6), Decimal(24), (2,))
    assert found["credits"].amount is None
    assert "example prices, not a company's" in prices.as_text(sheet)


def test_no_price_without_an_approval(tmp_path):
    document, sheet = _draft(tmp_path)
    with pytest.raises(ValueError, match="has not approved"):
        prices.approved_prices(sheet, document)


def test_a_changed_document_loses_its_approval(tmp_path):
    document, sheet = _approved(tmp_path)
    document.write_text(document.read_text(encoding="utf-8") + "# a comment\n", encoding="utf-8")
    with pytest.raises(ValueError, match="criteria document changed"):
        prices.approved_prices(sheet, document)


def test_a_changed_sheet_loses_its_approval(tmp_path):
    document, sheet = _approved(tmp_path)
    changed = json.loads(json.dumps(sheet))
    changed["items"][0]["result"]["amount"] = "5"
    with pytest.raises(ValueError, match="changed after Finance approved"):
        prices.approved_prices(changed, document)
    assert prices.answer(sheet, 1, "Bahaa", "wrong_replies", amount="60")["approval"] is None


@pytest.mark.parametrize("edit", [
    lambda sheet: sheet["items"][0]["result"].update(amount="5"),
    lambda sheet: sheet["items"][0]["result"].update(status="not_used"),
    lambda sheet: sheet["items"].pop(),
    lambda sheet: sheet["items"][0].update(text="Each wrong answer costs $5."),
    lambda sheet: sheet.update(currency="EUR"),
])
def test_finance_cannot_approve_a_sheet_that_was_edited_by_hand(tmp_path, edit):
    document, sheet = _draft(tmp_path)
    edit(sheet)
    with pytest.raises(ValueError, match="changed by hand|does not show the sentences"):
        prices.approve(sheet, document, "Finance", "mail")


def test_an_approval_needs_a_name_a_reference_and_a_price(tmp_path):
    document, sheet = _draft(tmp_path)
    with pytest.raises(ValueError, match="who approves"):
        prices.approve(sheet, document, "", "mail")
    with pytest.raises(ValueError, match="approval reference"):
        prices.approve(sheet, document, "Finance", " ")
    document, sheet = _draft(tmp_path, SENTENCES[-1:], ["none"])
    with pytest.raises(ValueError, match="no price to approve"):
        prices.approve(sheet, document, "Finance", "mail")


# ---------------------------------------------------------------- the local model


def _model(monkeypatch, answers):
    """A local model that gives the prepared answers, by choice text."""
    calls = []

    def post(self, endpoint, body):
        if endpoint == "show":
            return {"capabilities": ["completion"]}
        prompt, sentence = body["messages"][0]["content"], body["messages"][1]["content"]
        calls.append((prompt, sentence))
        quantity, quote = answers[len(calls) - 1]
        number = next(int(line.split(".")[0]) for line in prompt.splitlines() if line.endswith(prices.CHOICES[quantity]))
        return {"done": True, "message": {"role": "assistant", "content": json.dumps({"quote": quote, "number": number})}}

    monkeypatch.setattr(OllamaClaimReader, "_post", post)
    return calls


def test_the_model_is_asked_in_two_orders_and_its_quote_is_checked(monkeypatch):
    calls = _model(monkeypatch, [("wrong_replies", "each wrong answer"), ("wrong_replies", "a wrong reply")])
    pair, = prices.PriceReader("local:instruct", setup=get_field("shipping")).link(SENTENCES[:1])
    assert pair == ({"quantity": "wrong_replies", "quote": "Each wrong answer"}, None)  # the second quote is not in the sentence
    first, second = (prompt.splitlines() for prompt, _ in calls)
    assert [line.split(". ", 1)[1] for line in first if line[:1].isdigit()] == \
        [line.split(". ", 1)[1] for line in second if line[:1].isdigit()][::-1] == list(prices.CHOICES.values())
    assert "a shipping company" in calls[0][0]


def test_the_model_cannot_supply_a_number():
    assert set(prices._SCHEMA["properties"]) == {"quote", "number"}  # number is the number of a choice
    assert prices._SCHEMA["properties"]["number"]["maximum"] == len(prices.CHOICES) == len(CATALOGUE) + 1


# ---------------------------------------------------------------- files and command line


def test_from_draft_to_approval_on_the_command_line(tmp_path, monkeypatch, capsys):
    document = _document(tmp_path, ["Each hour of error costs $10."])
    sheet = tmp_path / "prices.json"
    _model(monkeypatch, [("eta_hours", "hour of error")] * 2)
    assert prices.main(["draft", str(sheet), "--criteria", str(document), "--ollama-model", "local:instruct"]) == 0
    assert "QUESTION: How many hours of error are accepted" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        prices.main(["approve", str(sheet), "--criteria", str(document), "--approver", "F", "--reference", "R"])
    assert "still have questions: 1" in capsys.readouterr().err
    prices.main(["answer", str(sheet), "--sentence", "1", "--by", "Bahaa", "--tolerance-hours", "6"])
    prices.main(["approve", str(sheet), "--criteria", str(document), "--approver", "F", "--reference", "R", "--illustrative"])
    prices.main(["show", str(sheet)])
    assert "Approved by F" in capsys.readouterr().out
    assert prices.approved_prices(prices.read_sheet(sheet), document)["eta_hours"].tolerance_hours == 6
    with pytest.raises(SystemExit):
        prices.main(["draft", str(sheet), "--criteria", str(document), "--ollama-model", "local:instruct"])


def test_a_sheet_is_not_written_into_the_code_folder(tmp_path):
    _, sheet = _draft(tmp_path)
    with pytest.raises(ValueError, match="holds company prices"):
        prices.write_sheet(PROJECT / "docs" / "prices.json", sheet)
