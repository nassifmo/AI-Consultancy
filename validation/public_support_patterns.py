"""Measure real support conversations, to set how our generated messages behave. Prints totals only, never a message.

usage: python validation/public_support_patterns.py <ups_conversations.jsonl>

The conversations are the UPSHelp rows of the public "Customer Support on Twitter" set, kept outside
this repository. See docs/CRM_DATA_MODEL.md, section 4.
"""
from collections import Counter
import json
from pathlib import Path
import re
import statistics
import sys

sys.path.insert(0, ".")
from pilot.crm_labels import classify_enquiry  # noqa: E402

TURN = re.compile(r"^(Customer|Support): ", re.MULTILINE)
CODE = re.compile(r"\b1Z[0-9A-Z]{10,}\b|\b\d{9,}\b|__\w*(?:number|tracking|id)\w*__", re.IGNORECASE)
ASKS_DETAILS = re.compile(r"\b(?:DM|direct message|email|send|provide|share)\b.{0,80}\b(?:tracking|number|info|details|us|me)\b", re.IGNORECASE)


def turns(text):
    parts = TURN.split(text)
    return [(parts[i], parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2)]


def share(count, total):
    return f"{100 * count / total:.0f}%"


def main(path):
    talks = [turns(json.loads(line)["conversation"]) for line in Path(path).open(encoding="utf-8")]
    talks = [talk for talk in talks if talk and talk[0][0] == "Customer"]
    total = len(talks)
    first = [talk[0][1] for talk in talks]
    words = sorted(len(text.split()) for text in first)
    replies = [next((text for who, text in talk if who == "Support"), None) for talk in talks]
    answered = [text for text in replies if text]
    print("conversations starting with the customer", total)
    print("messages per conversation: median", statistics.median(map(len, talks)), "| 4 or more", share(sum(len(t) >= 4 for t in talks), total))
    print("words in the first message: median", words[total // 2], "| 90th percentile", words[int(total * 0.9)])
    print("first message has a number like a reference", share(sum(bool(CODE.search(t)) for t in first), total))
    print("first reply asks for details or a private message", share(sum(bool(ASKS_DETAILS.search(t)) for t in answered), len(answered)))
    print("first message has a question mark", share(sum("?" in t for t in first), total))
    labels = Counter((label := classify_enquiry(text)).value or label.reason.split(":")[0] for text in first)
    print("our topic rules on the real first messages", {k: share(v, total) for k, v in labels.most_common()})


if __name__ == "__main__":
    main(sys.argv[1])
