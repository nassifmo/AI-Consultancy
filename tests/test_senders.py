"""Who wrote a reply: the CRM account, then a direct statement, otherwise unknown."""

import csv
import json
from pathlib import Path
import shutil

import pytest

from datagen.crm_export import build
from evaluator.conversations import read_conversations
from evaluator.exports import load_exports
from evaluator.senders import identify_sender, written_by_human
from evaluator.verification import verify_loaded
from pilot.salesforce import convert


PROJECT = Path(__file__).resolve().parents[1]
TINY = PROJECT / "datagen" / "datasets" / "tiny"
POLICY = json.loads((PROJECT / "evaluator" / "policy.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("text", [
    "Hi, I'm Nora, your virtual assistant. Your shipment has departed.",
    "I am an AI assistant.", "I'm a chatbot, so I cannot open a claim.", "This is the CMA virtual assistant.",
    "You are chatting with our automated support agent.", "As an AI, I can only read the tracking page.",
    "Je suis votre assistant virtuel.", "Bonjour, je suis Léo, un chatbot.", "أنا المساعد الافتراضي",
])
def test_an_ai_that_says_so_is_an_ai(text):
    sender = identify_sender("unknown", text)
    assert (sender.kind, sender.reason) == ("ai_agent", "stated_in_message") and sender.quote in text


@pytest.mark.parametrize("text", [
    "I'm not a bot! I just need more coffee. ^SO", "We're real people, Denise!", "I am a human! My name is Sam.",
    "No bots here, Ken.", "I'm 100% real human.", "Je suis une vraie personne.", "أنا شخص حقيقي",
])
def test_a_person_who_says_so_is_a_person(text):
    assert identify_sender("unknown", text).kind == "human"


@pytest.mark.parametrize("text", [
    "", None, "Your shipment has departed. ^TL", "I'm sorry the virtual assistant gave you a wrong date.",
    "I will transfer you to our virtual assistant.", "Our chatbot can help you day and night.",
    "This is an automatic reply. We received your message.", "I'm a virtual assistant specialist.",
    "As a fellow tall human, I understand.", "We're all human, Elizabeth!", "We're human and make mistakes.",
    "Nice looking bot!", "Please speak with Human Resources.", "Are you a bot?",
])
def test_anything_else_is_unknown(text):
    assert identify_sender("unknown", text).kind == "unknown"


def test_a_signature_is_noted_but_proves_nothing():
    sender = identify_sender(None, "Your flight has landed. -Andre")
    assert (sender.kind, sender.signature) == ("unknown", "Andre")


def test_the_account_decides_unless_the_message_contradicts_it():
    assert identify_sender("human", "It has departed.").reason == "account_type"
    assert identify_sender("ai_agent", "I'm a chatbot.").kind == "ai_agent"
    clash = identify_sender("human", "I'm Nora, your virtual assistant.")
    assert (clash.kind, clash.reason) == ("unknown", "account_and_message_disagree") and clash.quote
    assert identify_sender("unknown", "I'm a chatbot. I'm not a bot.").reason == "statement_unclear"


def test_unknown_is_never_read_as_not_human():
    assert [written_by_human(kind) for kind in ("human", "ai_agent", "unknown", None, "")] == [True, False, None, None, None]


# ---------------------------------------------------------------- in the exports


def _rows(path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_the_converter_keeps_replies_of_unlisted_accounts_as_unknown(tmp_path):
    build(TINY, tmp_path)
    source = tmp_path / "source"
    listed = convert(source, tmp_path / "listed" / "exports")
    (source / "User.csv").write_text("Id,UserType,Title\n", encoding="utf-8")
    emails = _rows(source / "EmailMessage.csv")
    stated = next(row for row in emails if row["Incoming"] == "false" and row["ParentId"] in {
        item["enquiry_id"] for item in _rows(tmp_path / "listed" / "exports" / "enquiries.csv")})
    stated["TextBody"] = "I am an AI assistant. " + stated["TextBody"]
    with (source / "EmailMessage.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(emails[0]))
        writer.writeheader()
        writer.writerows(emails)
    exports = tmp_path / "unlisted" / "exports"
    report = convert(source, exports)
    assert report["converted"] == listed["converted"]
    kinds = {row["response_id"]: row["actor_type"] for row in _rows(exports / "responses.csv")}
    assert kinds.pop(stated["Id"]) == "ai_agent" and set(kinds.values()) == {"unknown"}
    assert set(report["reply_senders"]) == {"ai_agent:stated_in_message", "unknown:not_stated"}
    messages = {m.message_id: m for thread in read_conversations(load_exports(exports)).by_id.values() for m in thread}
    assert messages[stated["Id"]].sender.quote == "I am an AI assistant"
    assert all(messages[key].kind == "unknown" for key in kinds)


def _verify(tmp_path, scenario, change):
    exports = tmp_path / scenario / "exports"
    shutil.copytree(PROJECT / "datagen" / "datasets" / "scenarios" / scenario / "exports", exports)
    replies = _rows(exports / "responses.csv")
    for row in replies:
        row["actor_type"] = change(row["actor_type"])
    with (exports / "responses.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(replies[0]))
        writer.writeheader()
        writer.writerows(replies)
    result, = verify_loaded(load_exports(exports), POLICY)["enquiries"]
    return result


def _find(tmp_path, wanted):
    """The first scenario whose unchanged result satisfies ``wanted``."""
    root = PROJECT / "datagen" / "datasets" / "scenarios"
    for path in sorted(root.glob("S*")):
        results = verify_loaded(load_exports(path / "exports"), POLICY)["enquiries"]
        if len(results) == 1 and wanted(results[0]):
            return path.name
    raise AssertionError("No scenario shows this case.")


def test_a_critical_failure_by_an_unknown_sender_may_be_an_ai_failure(tmp_path):
    scenario = _find(tmp_path, lambda row: row.get("any_reply_critical_ai_failure") is True)
    assert _verify(tmp_path, scenario, lambda kind: "unknown")["any_reply_critical_ai_failure"] is None


def test_a_recovery_by_an_unknown_sender_is_unknown_not_absent(tmp_path):
    scenario = _find(tmp_path, lambda row: row.get("verification", {}).get("human_recovery") is True)
    changed = _verify(tmp_path, scenario, lambda kind: "unknown" if kind == "human" else kind)
    assert changed["verification"]["human_recovery"] is None
