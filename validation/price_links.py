"""Measure how the price reader handles invented criteria sentences (validation/price_sentences.json).

    python -m validation.price_links develop --ollama-model qwen2.5:7b-instruct
    python -m validation.price_links test --ollama-model qwen2.5:7b-instruct --out <result.json>

Each sentence is read alone. ``wrong`` counts only what would reach Finance without a question: a wrong
quantity, amount or unit, a price where a person had to be asked, or a price that is silently not used.
"""

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import time

from evaluator.prices import NONE, PROMPT_VERSION, PriceReader, settle
from evaluator.quantities import CATALOGUE
from fields import get_field

SENTENCES = Path(__file__).with_name("price_sentences.json")


def expected(entry):
    want = entry["want"]
    if isinstance(want, str):
        return want
    unit = CATALOGUE[want["quantity"]].unit
    per = None if unit == "currency" else want.get("per", unit)
    numbers = [Decimal(want[name]) if name in want else None for name in ("amount", "tolerance", "cap")]
    return want["quantity"], per, *numbers


def judge(entry, result):
    """right, person or wrong."""
    want = expected(entry)
    if result["status"] == "open":
        return "person"
    if result["status"] == "not_used":
        return "right" if want == NONE else "wrong"
    numbers = [Decimal(result[name]) if result[name] is not None else None for name in ("amount", "tolerance_hours", "cap_hours")]
    return "right" if want == (result["quantity"], result["per"], *numbers) else "wrong"


def score(reader, part):
    """One row per sentence: the price that was read, and whether it is right."""
    rows, entries = [], json.loads(SENTENCES.read_text(encoding="utf-8"))[part]
    for entry, links in zip(entries, reader.link([entry["text"] for entry in entries])):
        result = settle(entry["text"], links, None, entry.get("currency", "USD"))
        rows.append({"text": entry["text"], "want": entry["want"], "verdict": judge(entry, result), "links": links, "result": result})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("part", choices=["develop", "test"])
    parser.add_argument("--ollama-model", required=True)
    parser.add_argument("--field", default="shipping")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    reader = PriceReader(args.ollama_model, setup=get_field(args.field))
    if problem := reader.check_ready():
        parser.exit(2, problem + "\n")
    counts, started = Counter(), time.time()
    rows = score(reader, args.part)
    for row in rows:
        kind = "price" if isinstance(row["want"], dict) else row["want"]
        counts[kind, row["verdict"]] += 1
        picked = "/".join(link["quantity"] if link else "-" for link in row["links"])
        print(f"{row['verdict']:7}{kind:6}{picked:38}{', '.join(row['result']['questions']):28}{row['text'][:90]}")
    summary = {kind: {verdict: counts[kind, verdict] for verdict in ("right", "person", "wrong")} for kind in ("price", "ask", "none")}
    print(json.dumps(summary), f"{reader.reads} reads, {time.time() - started:.0f} s")
    if args.out:
        args.out.write_text(json.dumps({"part": args.part, "model": args.ollama_model, "prompt_version": PROMPT_VERSION,
                                        "summary": summary, "rows": rows}, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
