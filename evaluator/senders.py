"""Who wrote a company message: an AI agent, a person, or unknown. Always with the reason.

1. The account decides: its type in the CRM, or the company's own list of accounts.
2. If the account does not say, only a direct statement by the writer counts ("I'm your virtual
   assistant", "I'm not a bot"), in English, French or Arabic.
3. Otherwise the sender is unknown. So is a sender whose account and message disagree.

A signature such as ``^TL`` is noted but proves nothing: an AI agent can sign too. A statement counts
for its own message only, because one account can be shared by a team or by an AI agent and people.
"""

from dataclasses import dataclass
import re

KNOWN_KINDS = ("ai_agent", "human")

_END = r"(?=\s*(?:[.,;:!?)\n–—-]|and\b|here\b|for\b|from\b|that\b|who\b|powered\b|$))"
_AI = re.compile(
    r"\b(?:(?:I am|I['’]m|this is)\s+(?:(?-i:[A-Z])\w*,\s+)?|as\s+|you(?: are|['’]re) (?:chatting|speaking|talking) (?:with|to)\s+)"
    r"(?:an?|the|your|our)\s+(?:(?-i:[A-Z])[\w&]*(?:['’]s)?\s+){0,2}?"
    r"(?:(?:AI|AI-powered|virtual|digital|automated)\s+(?:(?:support|service|customer service)\s+)?(?:assistant|agent|bot)"
    r"|(?:chat|ro)?bot|AI)" + _END
    + r"|\bje suis\s+(?:(?-i:[A-Z])\w*,\s+)?(?:une?\s+|votre\s+|l['’])(?:(?:assistante?|agent) (?:virtuel(?:le)?|automatique|IA)|chatbot|robot)\b"
    r"|أنا\s+(?:\S+\s+)?(?:(?:المساعدة?|مساعد(?:ك|كم|تك|تكم)?)\s+(?:ال)?(?:افتراضية?|آلية?|ذكية?)|روبوت)",
    re.IGNORECASE)
_HUMAN = re.compile(
    r"\b(?:I am|I['’]m|we are|we['’]re)\s+(?:(?:all|just|very|100%)\s+)*(?:a\s+)?(?:real|actual|live)\s+(?:live\s+)?(?:people|persons?|humans?)\b"
    r"|\bI(?: am|['’]m)\s+(?:(?:just|very|100%)\s+)*(?:a\s+)?human\b(?!\s+(?:too|and|like|being who))"
    r"|\bwe(?: are|['’]re)\s+humans?\s+here\b"
    r"|\b(?:I am|I['’]m|we are|we['’]re)\s+not\s+(?:a\s+)?(?:chat|ro)?bots?" + _END
    + r"|\bwe aren['’]t\s+(?:chat|ro)?bots?" + _END + r"|\bno\s+(?:ro)?bots?\s+here\b"
    r"|\bje (?:suis une vraie personne|ne suis pas un (?:ro|chat)?bot)\b|\bje suis un (?:être )?humain\b"
    r"|أنا\s+(?:إنسان|شخص حقيقي)|لست\s+روبوت",
    re.IGNORECASE)
_SIGNATURE = re.compile(
    r"(?:[\^*~]\s?|(?:^|[\s.!?])[-–—]{1,2}\s?)((?-i:[A-Z])[A-Za-z]{0,14})\s*(?:\d/\d)?\s*(?:https?://\S+\s*)*$")


@dataclass(frozen=True)
class Sender:
    kind: str           # ai_agent, human or unknown
    reason: str         # account_type, stated_in_message, account_and_message_disagree, statement_unclear, not_stated
    quote: str | None   # the words that decided it
    signature: str | None


def identify_sender(account_kind: str | None, text: str | None) -> Sender:
    """``account_kind`` is what the CRM says: ai_agent, human, or anything else when it does not say."""
    text = text or ""
    signature = match[1] if (match := _SIGNATURE.search(text.rstrip())) else None
    ai, human = _AI.search(text), _HUMAN.search(text)
    stated = None if bool(ai) == bool(human) else "ai_agent" if ai else "human"
    quote = (ai or human)[0].strip() if stated else None
    if account_kind in KNOWN_KINDS:
        if stated not in (None, account_kind):
            return Sender("unknown", "account_and_message_disagree", quote, signature)
        return Sender(account_kind, "account_type", None, signature)
    if stated:
        return Sender(stated, "stated_in_message", quote, signature)
    return Sender("unknown", "statement_unclear" if ai else "not_stated", None, signature)


def valid_accounts(declared: object) -> bool:
    """The company's own list: account -> ai_agent or human."""
    return isinstance(declared, dict) and all(
        name.strip() and isinstance(kind, str) and kind in KNOWN_KINDS for name, kind in declared.items())


def apply_accounts(data) -> None:
    """Use the company's answer to "which accounts are AI?" (``sender_accounts`` in the metadata).

    It fills in senders the files leave unknown. Where a file says the opposite, the sender becomes
    unknown and the difference is reported. The rows as delivered stay in ``input_rows``.
    """
    declared = data.metadata.get("sender_accounts")
    if declared is None:
        return
    if not valid_accounts(declared):
        data.issues.append({"table": "export_metadata", "code": "invalid_sender_accounts", "detail": "sender_accounts"})
        return
    for table, record, kind_key, id_key in (("responses", "response_id", "actor_type", "actor_id"),
                                            ("messages", "message_id", "sender_kind", "sender_id")):
        rows = data.tables.get(table, [])
        for index, row in enumerate(rows):
            kind = declared.get(row.get(id_key))
            stated = row.get(kind_key)
            if kind is None or stated == kind or (table == "messages" and row.get("sender_side") != "company"):
                continue
            if stated in KNOWN_KINDS:
                data.issues.append({"table": table, "code": "sender_accounts_disagree", "record_id": row[record]})
                kind = "unknown"
            elif table == "responses":
                kind = identify_sender(kind, row.get("message_text")).kind
            rows[index] = {**row, kind_key: kind}


def written_by_human(actor_type: str | None) -> bool | None:
    """None when the sender is unknown: neither a person nor an AI agent may be assumed."""
    return {"human": True, "ai_agent": False}.get(actor_type)
