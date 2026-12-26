"""Pages on which two people label real conversations separately, then settle their differences together.

    python -m validation.label_sheet make <conversations folder> <label_sample.json> <new folder>
    python -m validation.label_sheet differences <first labels.json> <second labels.json> <page folder>

``make`` writes ``improve.html`` (60 conversations) and ``final_test.html`` (140). Both open in a browser without any
network and keep the labels in that browser until they are saved to a file. The pages hold real messages, so keep them
outside the repository. ``differences`` writes a third page with only the questions on which the two people differ.
The program prints counts only, and the pages never show what the evaluator thinks.
"""

import argparse
import hashlib
from itertools import islice
import json
from pathlib import Path

from evaluator.conversation_results import HANDLING
from evaluator.conversations import read_conversations
from evaluator.exports import load_exports
from fields import setup_for

ROOT = Path(__file__).resolve().parents[1]
PARTS = {"improve": "Conversations for improving the reader", "final_test": "Conversations for the final test"}
QUESTIONS = {
    "asks": {"ask": "Does this message ask for something or report a problem?",
             "choices": {"yes": "Yes", "no": "No: only thanks, a joke, a greeting or details the company asked for", "unclear": "Cannot tell"}},
    "topic": {"ask": "What is it mainly about?"},
    "handling": {"ask": "What did the company do about it, until the customer asks something else? Choose the first that fits.",
                 "choices": {**HANDLING, "answered": "Gave information, a reason or a decision, including no. It may be wrong.", "unclear": "Cannot tell"}},
}
HELP = (
    "Work alone. Do not discuss the conversations or show your labels before both of you have finished.",
    "Read the whole conversation first. Then answer the questions under each customer message.",
    "Judge only what the messages show. You do not need to know whether the company was right.",
    "Your labels stay in this browser. Save them to a file at the end of every session, and send only that file.",
)


def conversations(root, rows):
    """The drawn conversations in the drawn order, each with the setup of its field."""
    found = {}
    for company in sorted({row["company"] for row in rows}):
        data = load_exports(Path(root) / company / "exports")
        found[company] = read_conversations(data).by_id, setup_for(data)
    missing = [row for row in rows if row["conversation_id"] not in found[row["company"]][0]]
    if missing:
        raise ValueError(f"{len(missing)} drawn conversations are not in the exports. Build the exports again before labelling.")
    return [(row["company"], row["conversation_id"], found[row["company"]][0][row["conversation_id"]], found[row["company"]][1]) for row in rows]


def _page(folder, name, content):
    path = Path(folder).resolve()
    if ROOT in (path, *path.parents):
        raise ValueError("The pages hold real messages. Choose a folder outside the repository.")
    path.mkdir(parents=True, exist_ok=True)
    if (path / name).exists():
        raise ValueError(f"{name} exists in this folder. Keep it: labels belong to one page.")
    template = (Path(__file__).with_name("label_page.html")).read_text(encoding="utf-8")
    data = json.dumps(content, ensure_ascii=False).replace("<", "\\u003c")
    (path / name).write_text(template.replace("__DATA__", data), encoding="utf-8")
    return path / name


def make(root, sample, folder):
    """One page for each part of the sample."""
    drawn = json.loads(Path(sample).read_text(encoding="utf-8"))
    counts, talks_of = {}, iter(conversations(root, [row for part in PARTS for row in drawn[part]]))
    for part, title in PARTS.items():
        talks = [{"id": f"{company}/{name}", "company": company, "topics": {
            **{key: topic.description for key, topic in setup.topics.items()}, "unclear": "Cannot tell"}, "messages": [
            {"id": f"{company}/{message.ref}", "side": message.side, "at": message.at.strftime("%d %b %Y %H:%M"), "text": message.text or "(no text)"}
            for message in messages]} for company, name, messages, setup in islice(talks_of, len(drawn[part]))]
        content = {"part": part, "title": title, "help": HELP, "questions": QUESTIONS, "conversations": talks}
        content["page_id"] = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:16]
        _page(folder, f"{part}.html", content)
        counts[part] = {"conversations": len(talks), "customer_messages": sum(m["side"] == "customer" for t in talks for m in t["messages"])}
    return counts


def read_page(path):
    text = Path(path).read_text(encoding="utf-8")
    return json.loads(text.split('type="application/json">', 1)[1].split("</script>", 1)[0])


def read_labels(path, page_id=None):
    labels = json.loads(Path(path).read_text(encoding="utf-8"))
    if not labels.get("finished"):
        raise ValueError(f"{Path(path).name} is not finished. Every message needs its labels first.")
    if page_id and labels["page_id"] != page_id:
        raise ValueError(f"{Path(path).name} belongs to another page.")
    return labels


def differing(first, second):
    """The questions that the two people answered differently, for each message."""
    result = {}
    for message in first.keys() | second.keys():
        one, two = first.get(message, {}), second.get(message, {})
        if one.get("asks") != two.get("asks"):
            result[message] = ["asks", "topic", "handling"]
        elif names := [name for name in ("topic", "handling") if one.get(name) != two.get(name)]:
            result[message] = names
    return result


def differences(first_path, second_path, folder):
    """A page with only the differing questions. Both answers are shown, and the two people decide together."""
    first = read_labels(first_path)
    page = read_page(Path(folder) / f"{first['part']}.html")
    first, second = (read_labels(path, page["page_id"]) for path in (first_path, second_path))
    if first["name"] == second["name"]:
        raise ValueError("Both files carry the same name. Each person needs their own labels.")
    open_questions = differing(first["labels"], second["labels"])
    talks = []
    for talk in page["conversations"]:
        if any(message["id"] in open_questions for message in talk["messages"]):
            for message in talk["messages"]:
                if message["side"] == "customer":
                    message["questions"] = open_questions.get(message["id"], [])
                    message["seen"] = {who["name"]: who["labels"].get(message["id"], {}) for who in (first, second)}
            talks.append(talk)
    if talks:
        help_lines = ("Decide together. Both answers are shown under each question.",)
        _page(folder, f"{first['part']}_differences.html", {**page, "part": f"{first['part']}_decided", "title": "Settle the differences", "help": help_lines,
              "conversations": talks, "page_id": f"{page['page_id']}-decided"})
    return {"messages_with_a_difference": len(open_questions), "conversations": len(talks)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["make", "differences"])
    parser.add_argument("paths", nargs=3)
    options = parser.parse_args(argv)
    try:
        print(json.dumps((make if options.action == "make" else differences)(*options.paths)))
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
