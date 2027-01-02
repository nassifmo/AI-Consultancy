"""Compare hosted models with the local one, on our invented data only.

    python -m validation.compare_models --models anthropic/claude-sonnet-5.6 qwen/qwen4-35b-a3b --out <folder>
    python -m validation.compare_models --models ... --out <the same folder> --spend-up-to 20

The first command only shows what the comparison would cost. It needs no key and sends nothing of ours. The second one
asks the models, and never spends more than the limit, which counts for all models and all runs with the same folder.
Every answer is kept there, so a run that stops continues where it stopped, and a later run asks only what is new.

Every model gets the same questions as the local one, and its answers pass the same checks. The parts:

* ``sentences``: the 104 invented sentences of replies in three languages (``sentence_reading``).
* ``causes``, ``prices``, ``ranking``: the unseen texts for the other three questions that we put to a model.
* ``companies``: whole synthetic companies in files like a company's (``company_files``). This is the test that counts.

``--local-readings`` names the kept answers of the local model. Then its results, and those of a reader without mistakes,
stand beside the others, and the page says whether each model meets the marks that we wrote down before (plan of stage 4,
section 10). Ollama has to run only for questions that the file does not answer yet.
"""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import shutil
import time

from evaluator.analysis import analyze_loaded
from evaluator.cause_reader import CauseReader
from evaluator.claim_reader import OllamaClaimReader
from evaluator.openrouter import EFFORTS, OpenRouter, Stopped, find_model
from evaluator.prices import PriceReader
from evaluator.ranking_reader import RankingReader
from fields import get_field
from pilot.salesforce import convert
from pilot.topic_reader import TopicReader
from validation import cause_texts, price_links, ranking_cases, sentence_reading
from validation.company_files import MODEL, Saved, make, measure, opened, rows, table
from validation.whole_system import WORLDS

LEVEL = "3, every file"
SMALL = {  # part -> (the reader that it tests, how to score it, the questions of one run, their characters)
    "sentences": (OllamaClaimReader, lambda reader: sentence_reading.score(reader, "test"), 250, 360_000),
    "causes": (CauseReader, lambda reader: cause_texts.score(reader, "test_2"), 90, 90_000),
    "prices": (PriceReader, lambda reader: price_links.score(reader, "test"), 122, 180_000),
    "ranking": (RankingReader, lambda reader: sum(ranking_cases.score(reader, "test"), []), 115, 160_000),
}
COMPANY = (2_400, 7_800_000)  # the questions and characters of one company
PARTS = (*SMALL, "companies")
THINKING = (40, 400)     # output tokens of one answer, without and with a little thinking. Only for the estimate
# What we expect from a stronger model, written down on 1 Jan 2027: shares of what the local model leaves open or gets wrong.
MARKS = {"settled": 110 / 130, "false_alarms": 7 / 9}


# ---------------------------------------------------------------- only what we invented


def allow_invented(connection, folder=None):
    """The texts of our own test files may be sent. A company folder must carry the answer key that our generator wrote."""
    if folder is not None:
        key = folder / "crm" / "ground_truth" / "enquiries.csv"
        known = {row["case_id"] for row in rows(key)} if key.is_file() else set()
        asked = {row["Id"] for row in rows(folder / LEVEL / "crm" / "Case.csv") if not row["ParentId"]}
        if not asked or not asked <= known:
            raise ValueError(f"{folder} is not a company that our generator made. Only the local model may read it.")
    connection.generated = connection.allowed = True


# ---------------------------------------------------------------- who answers


class Local:
    """The local model, with its kept answers."""

    label = MODEL

    def __init__(self, path):
        self.path = Path(path)

    def reader(self, reader_class, **settings):
        saved = type(f"Saved{reader_class.__name__}", (Saved, reader_class), {})
        return saved(MODEL, **{"max_reads": reader_class.max_reads_allowed, **settings}).keep(self.path)

    def in_rounds(self, run):
        return run()


def read_company(answers, folder):
    """Let one model read one company. The answers are kept; ``measure`` then works from them."""
    exports = folder / LEVEL / "exports"

    def convert_again():
        shutil.rmtree(exports, ignore_errors=True)
        return convert(folder / LEVEL / "crm", exports, answers.reader(TopicReader))

    def read_replies():
        data, policy, _ = opened(folder, LEVEL)
        return analyze_loaded(data, policy, claim_reader=answers.reader(OllamaClaimReader, setup=get_field()))

    answers.in_rounds(convert_again)
    answers.in_rounds(read_replies)


def name_of(label):
    return "".join(letter if letter.isalnum() or letter in ".-" else "_" for letter in label)


def ask(answers, args, companies, pool):
    """Everything that one model is asked. Returns its results."""
    hosted, result = not isinstance(answers, Local), {"model": answers.label}
    for part in args.parts:
        if part in SMALL:
            if hosted:
                allow_invented(answers)
            reader_class, score, *_ = SMALL[part]
            found = answers.in_rounds(lambda: score(answers.reader(reader_class, setup=get_field())))
            result[part] = dict(Counter(row.get("verdict") or row["kind"] for row in found))
            print(f"  {part}: {result[part]}", flush=True)
    if companies:
        mine = args.out / "read_by" / name_of(answers.label)
        folders = []
        for folder in companies:
            copy = mine / folder.name
            if not copy.exists():
                shutil.copytree(folder, copy)
            if hosted:
                allow_invented(answers, copy)
            read_company(answers, copy)
            folders.append(copy)
        readers = ("local AI",) if hosted else ("local AI", "perfect reader")
        jobs = [(reader, pool.submit(measure, folder, folder.name.rsplit("_", 1)[0], LEVEL, reader, answers.label, answers.path))
                for folder in folders for reader in readers]
        runs = [(reader, job.result()) for reader, job in jobs]
        result["companies"] = company_result([run for reader, run in runs if reader == "local AI"])
        if not hosted:
            result["perfect reader"] = company_result([run for reader, run in runs if reader == "perfect reader"])
    return result


def company_result(runs):
    who = runs[0]["reader"]
    line = next(line for line in table([{"runs": runs}]) if (line["level"], line["reader"]) == (LEVEL, who))
    readings = sum((Counter(run["reading"] or {}) for run in runs), Counter())
    return {**{key: line[key] for key in ("judged", "right", "unknown", "true_failures", "true_failures_found", "missed_failure", "false_alarm", "language", "options")},
            "wrong_status": sum(count for key, count in readings.items() if key.startswith("status") and key.endswith("wrong")),
            "wrong_time": sum(count for key, count in readings.items() if key.startswith(("exact", "date")) and key.endswith("wrong")),
            "cases": {f"{number}:{one['case']}": [one["verdict"], one["truth"]] for number, run in enumerate(runs) for one in run["contacts"]
                      if one["truth"] != "out of scope"}}


# ---------------------------------------------------------------- the marks, and the page


def marks(local, perfect, found):
    """What a better reader could repair (a reader without mistakes does), and how much of it this model repairs."""
    def right(cases, case):
        return case in cases and cases[case][0] == cases[case][1]

    able = [case for case, (verdict, _) in local["cases"].items() if verdict == "unknown" and right(perfect["cases"], case)]
    alarms = [case for case, both in local["cases"].items() if both == ["failed", "solved"] and perfect["cases"].get(case) != ["failed", "solved"]]
    settled, gone = sum(right(found["cases"], case) for case in able), sum(found["cases"].get(case) != ["failed", "solved"] for case in alarms)
    wrong, before = (one["wrong_status"] + one["wrong_time"] for one in (found, local))
    return [
        (f"settles at least {MARKS['settled']:.0%} of what only a better reader can settle", f"{settled} of {len(able)}", settled >= MARKS["settled"] * len(able)),
        ("reads no more statuses and times wrongly than the local model", f"{wrong} against {before}", wrong <= before),
        (f"removes at least {MARKS['false_alarms']:.0%} of the false alarms that come from the reading", f"{gone} of {len(alarms)}", gone >= MARKS["false_alarms"] * len(alarms)),
    ]


def page(results, spending):
    """The comparison as a short text with tables."""
    lines = ["# Hosted models beside the local one", "", "Invented data only. Every model got the same questions, and its answers passed the same checks.", ""]
    asked = [one for one in results if one.get("companies")]
    if asked:
        lines += ["## Whole companies", "", "| Reader | Right verdicts | Unknown | Failures found | Failures that count as solved | False alarms | Wrong status or time |",
                  "|---|---|---|---|---|---|---|"]
        perfect = [{"model": "a reader without mistakes", "companies": one["perfect reader"]} for one in asked if "perfect reader" in one]
        for one in asked + perfect:
            row = one["companies"]
            lines.append(f"| {one['model']} | {row['right']:,} of {row['judged']:,} ({row['right'] / row['judged']:.0%}) | {row['unknown']:,} ({row['unknown'] / row['judged']:.0%}) | "
                         f"{row['true_failures_found']} of {row['true_failures']} | {row['missed_failure']} | {row['false_alarm']} | {row['wrong_status'] + row['wrong_time']} |")
        local = next((one for one in asked if "perfect reader" in one), None)
        for one in asked if local else ():
            if one is not local:
                lines += ["", f"**{one['model']}**, against the marks that we wrote down before:", ""]
                lines += [f"- {'Yes' if met else '**No**'}: {text} ({number})." for text, number, met in marks(local["companies"], local["perfect reader"], one["companies"])]
        lines.append("")
    small = [part for part in SMALL if any(part in one for one in results)]
    if small:
        lines += ["## Short tests", "", "| Reader | " + " | ".join(small) + " |", "|---|" + "---|" * len(small)]
        for one in results:
            lines.append(f"| {one['model']} | " + " | ".join(", ".join(f"{count} {verdict}" for verdict, count in sorted(one.get(part, {}).items(), key=lambda item: -item[1])) or "-"
                                                             for part in small) + " |")
        lines.append("")
    lines += ["## What it cost", "", *([f"- {line}" for line in spending] or ["- Nothing was asked at OpenRouter."])]
    return "\n".join(lines) + "\n"


def estimate(models, parts, companies):
    """What the questions would cost: the lowest and the highest expected price for each model."""
    questions = sum(SMALL[part][2] for part in parts if part in SMALL) + COMPANY[0] * companies
    characters = sum(SMALL[part][3] for part in parts if part in SMALL) + COMPANY[1] * companies
    found = []
    for model in models:
        low, high = (float(model.about(characters, questions * tokens)) for tokens in THINKING)
        found.append((model.label, low, low if model.effort in {None, "none"} else high))
    return questions, found


def spent(path):
    """One line per model from the ledger, with the thinking that was paid."""
    totals = {}
    for line in path.read_text(encoding="utf-8").split("\n") if path.is_file() else ():
        if line:
            entry = json.loads(line)
            one = totals.setdefault(entry["model"], Counter())
            one.update(requests=1, usd=float(entry["usd"]), input=entry["input_tokens"] or 0, output=entry["output_tokens"] or 0, thinking=entry["thinking_tokens"] or 0)
    return [f"{model}: {one['usd']:.2f} dollars for {one['requests']:,} requests, {one['input']:,.0f} tokens in, {one['output']:,.0f} out ({one['thinking']:,.0f} of them thinking)."
            for model, one in totals.items()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--models", nargs="+", required=True, metavar="MODEL", help="Names as at OpenRouter, for example anthropic/claude-sonnet-5.6.")
    parser.add_argument("--out", type=Path, required=True, help="Folder outside the repository. Use the same one to continue.")
    parser.add_argument("--spend-up-to", metavar="USD", help="The most that all models together may cost, in dollars. Without it, only the estimate is shown.")
    parser.add_argument("--thinking", choices=EFFORTS, default="low", help="How much a model may think before it answers (default: low).")
    parser.add_argument("--parts", nargs="+", choices=PARTS, default=list(PARTS))
    parser.add_argument("--local-readings", type=Path, help="Kept answers of the local model, to put its results beside the others.")
    parser.add_argument("--worlds", nargs="+", choices=WORLDS, default=["as_demo", "clearly_better"])
    parser.add_argument("--seeds", type=int, default=1, help="Companies of each world.")
    parser.add_argument("--first-seed", type=int, default=40000)
    parser.add_argument("--replies", choices=["first", "second"], default="second")
    parser.add_argument("--processes", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        models = [find_model(name, args.thinking) for name in args.models]
    except ValueError as error:
        parser.error(str(error))
    trials = [(world, args.first_seed + number) for number in range(args.seeds) for world in args.worlds] if "companies" in args.parts else []
    questions, costs = estimate(models, args.parts, len(trials))
    print(f"About {questions:,} questions for each model. Expected cost:")
    for label, low, high in costs:
        print(f"  {label}: {low:.2f} to {high:.2f} dollars" if high > low else f"  {label}: about {low:.2f} dollars")
    print(f"  together: up to {sum(high for *_, high in costs):.2f} dollars. Buying credits costs a fee on top.")
    if args.spend_up_to is None:
        print("Nothing was sent. Add --spend-up-to <dollars> to ask the models.")
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    answers, start, results = args.out / "answers.jsonl", time.time(), []

    def say(text):
        print(f"{time.time() - start:6.0f} s  {text}", flush=True)

    try:
        connections = [OpenRouter(model, limit_usd=args.spend_up_to, answers=answers, say=say) for model in models]
        say(f"{connections[0].check_key():.2f} dollars are left on the key")
    except ValueError as error:
        parser.error(str(error))
    with ProcessPoolExecutor(args.processes) as pool:
        made = args.out / "companies"
        missing = [trial for trial in trials if not (made / f"{trial[0]}_{trial[1]}" / "criteria.yaml").is_file()]
        for world, seed in missing:  # what an interrupted run left behind
            shutil.rmtree(made / f"{world}_{seed}", ignore_errors=True)
        list(pool.map(make, [made] * len(missing), *(zip(*missing) if missing else ((), ())), [args.replies] * len(missing)))
        companies = [made / f"{world}_{seed}" for world, seed in trials]
        if args.local_readings:
            say(f"the local model, {MODEL}")
            results.append(ask(Local(args.local_readings), args, companies, pool))
        for model in models:
            # A new connection for each model, because the ledger has grown since the last one.
            connection = OpenRouter(model, limit_usd=args.spend_up_to, answers=answers, say=say)
            say(model.label)
            try:
                results.append(ask(connection, args, companies, pool))
            except Stopped as stop:
                say(str(stop))
                break
    (args.out / "comparison.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    text = page(results, spent(answers.with_name("answers.spending.jsonl")))
    (args.out / "comparison.md").write_text(text, encoding="utf-8")
    print("\n" + text)
    return 0 if len(results) == len(models) + bool(args.local_readings) else 1


if __name__ == "__main__":
    raise SystemExit(main())
