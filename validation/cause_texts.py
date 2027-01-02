"""Measure how the cause reader handles invented texts (validation/cause_texts.json).

    python -m validation.cause_texts develop --ollama-model qwen2.5:7b-instruct
    python -m validation.cause_texts test_2 --ollama-model qwen2.5:7b-instruct --out <result.json>

``person`` means that the reader leaves the case open. ``wrong`` is an answer that a person would not give.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import time

from evaluator.cause_reader import PROMPT_VERSION, CauseReader
from fields import get_field

TEXTS = Path(__file__).with_name("cause_texts.json")
OPEN = {"unclear", "none"}


def judge(want, got):
    if got is None:
        return "right (left open)" if want in OPEN else "person"
    return "right" if got == want else "wrong"


def score(reader, part):
    """One row per text: the cause or value that was read, and whether it is right."""
    texts, rows = json.loads(TEXTS.read_text(encoding="utf-8")), []
    for entry in texts["values"][part]:
        rows.append(("value", entry, reader.compare(entry["kind"], entry["tool_result"], entry["reply"])))
    for entry in texts["conversations"][part]:
        rows.append(("conversation", entry, reader.read_talk(entry["messages"])))
    return [{"set": name, **entry, "got": got[0] if got else None, "quote": got[1] if got else None,
             "verdict": judge(entry["want"], got[0] if got else None)} for name, entry, got in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("part", choices=("develop", "test", "test_2"))
    parser.add_argument("--ollama-model", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    reader, start = CauseReader(args.ollama_model, setup=get_field("shipping")), time.time()
    if problem := reader.check_ready():
        parser.exit(2, problem + "\n")
    results = score(reader, args.part)
    for name in ("value", "conversation"):
        print(name)
        for want in dict.fromkeys(row["want"] for row in results if row["set"] == name):
            print(f"  {want:<18}", dict(Counter(row["verdict"] for row in results if row["set"] == name and row["want"] == want)))
    for row in results:
        if row["verdict"] == "wrong" or args.part == "develop" and row["verdict"] == "person":
            print(row["verdict"], "| want", row["want"], "| got", row["got"], "|", json.dumps(row.get("messages") or [row["tool_result"], row["reply"]], ensure_ascii=False)[:300])
    print(reader.run_record()["failures"], f"{time.time() - start:.0f} s")
    if args.out:
        args.out.write_text(json.dumps({"model": args.ollama_model, "prompt_version": PROMPT_VERSION, "results": results},
                                       ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
