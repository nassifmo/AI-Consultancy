"""Draw the real conversations that two people will label (stage 2 plan, section 4).

usage: python validation/label_sample.py <conversations folder> <new output.json> [--exclude <JSON list of IDs>]

120 airline and 80 UPS conversations, drawn with a fixed seed. 60 are for improving the reader and 140 are
kept aside until the end. The file holds IDs only. ``reserved_ids`` lets every trial leave all 200 out, so
nobody tunes the reader on conversations that will measure it.
"""
import argparse
import csv
import json
from pathlib import Path
import random

SEED = 20261226
DRAW = {"airline": (120, 36), "UPSHelp": (80, 24)}  # group -> (drawn, of which for improving)


def conversation_ids(folder):
    with (Path(folder) / "exports" / "messages.csv").open(encoding="utf-8", newline="") as stream:
        return {row["conversation_id"] for row in csv.DictReader(stream)}


def draw(root, exclude=()):
    groups = {"airline": [], "UPSHelp": []}
    for folder in sorted(path for path in Path(root).iterdir() if (path / "exports").is_dir()):
        group = "UPSHelp" if folder.name == "UPSHelp" else "airline"
        groups[group] += [(folder.name, name) for name in sorted(conversation_ids(folder) - set(exclude))]
    chosen = random.Random(SEED)
    sample = {"improve": [], "final_test": []}
    for group, (total, improve) in DRAW.items():
        picked = chosen.sample(groups[group], total)
        sample["improve"] += picked[:improve]
        sample["final_test"] += picked[improve:]
    return {"seed": SEED, "excluded": sorted(exclude),
            **{part: [{"company": company, "conversation_id": name} for company, name in rows]
               for part, rows in sample.items()}}


def reserved_ids(path):
    sample = json.loads(Path(path).read_text(encoding="utf-8"))
    return {row["conversation_id"] for part in ("improve", "final_test") for row in sample[part]} | set(sample["excluded"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--exclude", type=Path)
    options = parser.parse_args()
    if options.output.exists():
        parser.error("The sample was already drawn. Keep it: drawing again would mix used and unused conversations.")
    result = draw(options.folder, json.loads(options.exclude.read_text(encoding="utf-8")) if options.exclude else ())
    options.output.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print({part: len(result[part]) for part in ("improve", "final_test")}, "excluded", len(result["excluded"]))
