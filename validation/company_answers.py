"""How much does each answer of a company settle?

    python -m validation.company_answers <folder of company_files> --readings <its file> [--reader "perfect reader"]

Some questions only the company can answer, such as the meaning of its case words. Each answer is an entry of its
criteria document. Here one answer at a time is missing, and then all of them. We count the enquiries that become
unknown, and the failures that we no longer find. No model is asked: the kept answers of ``company_files`` are used.
"""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path

from validation.company_files import MODEL, measure

# Entry of the criteria document -> its name among the limits of the checks.
ANSWERS = {
    "cases": "case_words", "status_if_units_differ": "status_if_units_differ", "dates_in": "dates_in",
    "eta_failed_after_hours": "eta_failed_after_hours", "repeat_counts_after_news": "repeat_counts_after_news",
    "mistyped_numbers": "mistyped_numbers", "unit_then_whole_is_repeat": "unit_then_whole_is_repeat",
}
# The order of day and month changes what the model is shown, so only the reader without mistakes can do without it.
DAY_FIRST = {"day_first": "day_first"}
NOTHING, ALL = "nothing missing", "all of these missing"


def verdicts(folder, who, readings, without):
    found = measure(folder, folder.name.rsplit("_", 1)[0], "3, every file", who, MODEL, readings, without)
    return {row["case"]: (row["verdict"], row["truth"]) for row in found["contacts"]}


def count(complete, missing):
    """What one missing answer changes, over all companies. Both hold one {case: (verdict, truth)} for each company."""
    pairs = [(before[case], after[case]) for before, after in zip(complete, missing) for case in before]
    found = Counter(after for _, after in pairs)
    return {"enquiries": len(pairs), "became_unknown": sum(before[0] != "unknown" == after[0] for before, after in pairs),
            "right": sum(number for (verdict, truth), number in found.items() if verdict == truth),
            "failures_found": found["failed", "failed"], "failures": sum(number for (_, truth), number in found.items() if truth == "failed"),
            "false_alarms": found["failed", "solved"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("companies", type=Path, help="The --out folder of company_files.")
    parser.add_argument("--readings", type=Path, required=True)
    parser.add_argument("--reader", choices=["local AI", "perfect reader"], default="local AI")
    parser.add_argument("--processes", type=int, default=5)
    args = parser.parse_args()
    folders = sorted(path.parent for path in args.companies.glob("*/criteria.yaml"))
    answers = ANSWERS if args.reader == "local AI" else {**ANSWERS, **DAY_FIRST}
    cases = {NOTHING: (), **{entry: (name,) for entry, name in answers.items()}, ALL: tuple(ANSWERS.values())}
    with ProcessPoolExecutor(args.processes) as pool:
        jobs = {case: [pool.submit(verdicts, folder, args.reader, args.readings, without) for folder in folders] for case, without in cases.items()}
        found = {case: [job.result() for job in jobs[case]] for case in jobs}
    for case, missing in found.items():
        print(json.dumps({"missing": case, **count(found[NOTHING], missing)}))


if __name__ == "__main__":
    main()
