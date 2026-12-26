"""Whole conversations, in order, from the optional ``messages.csv``.

A conversation with a message that cannot be placed is set aside with its reason, because a
missing or misplaced message can change what the others mean. Nothing here judges a reply.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from .exports import ExportData, reference
from .senders import Sender, identify_sender

SIDES = ("customer", "company")
KINDS = ("human", "ai_agent", "unknown")  # who wrote a company message


@dataclass(frozen=True)
class Message:
    message_id: str
    at: datetime
    side: str
    sender: Sender | None  # who wrote a company message and why we think so; None for a customer
    sender_id: str | None
    text: str         # empty when the message had no text, such as an attachment alone
    ref: str

    @property
    def kind(self) -> str | None:
        return self.sender.kind if self.sender else None


@dataclass
class Conversations:
    supplied: bool
    by_id: dict[str, tuple[Message, ...]] = field(default_factory=dict)
    set_aside: dict[str, str] = field(default_factory=dict)  # conversation -> reason
    unplaced_rows: int = 0  # rows that name no conversation


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def read_conversations(data: ExportData) -> Conversations:
    """Group the messages sent up to the data cutoff. Equal times keep the order of the file."""
    result = Conversations(supplied="messages" in data.tables)
    if not result.supplied:
        return result
    for row in data.input_rows.get("messages", ()):
        conversation = _text(row.get("conversation_id")) if isinstance(row, dict) else None
        if conversation is None:
            result.unplaced_rows += 1
        elif _text(row.get("message_id")) is None:
            result.set_aside.setdefault(conversation, "message_without_id")
    for row in data.conflicts.get("messages", ()):
        if conversation := _text(row.get("conversation_id")):
            result.set_aside.setdefault(conversation, "message_versions_disagree_or_malformed")

    groups = defaultdict(list)
    for row in data.tables["messages"]:
        conversation = _text(row["conversation_id"])
        if conversation is None:
            continue
        at, side = data.time("messages", row["sent_at"]), row["sender_side"]
        kind = _text(row.get("sender_kind"))
        if at is None or data.cutoff is None:
            result.set_aside.setdefault(conversation, "message_time_unreadable" if at is None else "no_data_cutoff")
        elif side not in SIDES or (kind is not None and (side == "customer" or kind not in KINDS)):
            result.set_aside.setdefault(conversation, "sender_not_recognized")
        elif at <= data.cutoff:
            text = (row.get("message_text") or "").strip()
            groups[conversation].append(Message(
                row["message_id"], at, side, None if side == "customer" else identify_sender(kind, text),
                _text(row.get("sender_id")), text, reference("messages", row)))
    result.by_id = {key: tuple(sorted(items, key=lambda item: item.at))
                    for key, items in groups.items() if key not in result.set_aside}
    return result
