"""Measure how the short questions about one sentence are answered (evaluator/sentence_reader.py).

    python -m validation.sentence_reading develop --ollama-model qwen2.5:7b-instruct
    python -m validation.sentence_reading test --ollama-model qwen2.5:7b-instruct --out <result.json>

``develop`` holds the first wording set of the data generator. ``test`` is validation/reply_sentences.json, for one final
reading. ``wrong`` is a statement that both answers agree on and that the sentence does not make. ``open`` goes to a person.
"""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import time

from evaluator.claim_reader import OllamaClaimReader
from evaluator.sentence_reader import EXPECTED, HAPPENED, OTHER_TIME, PROMPT_VERSION, read_sentences
from evaluator.stated_times import stated_times
from fields import get_field

HERE = Path(__file__).parent
SENT = datetime.fromisoformat("2026-03-10T12:00:00+00:00")
TIMES = {"en": "16 March 2026 at 10:00 UTC", "fr": "16 mars 2026 à 10h00 UTC", "ar": "16 مارس 2026 الساعة 10:00 بتوقيت UTC"}
PLACES = {"en": ("Beirut", "Rotterdam", "Marseille"), "fr": ("Beyrouth", "Rotterdam", "Marseille"), "ar": ("بيروت", "روتردام", "مرسيليا")}
ROLES = (*get_field().place_roles, "another place")
MEANING = {EXPECTED: "expected", HAPPENED: "happened", OTHER_TIME: "other"}


def filled(text, language):
    origin, destination, other = PLACES[language]
    return text.format(ref="BKG000123456", origin=origin, destination=destination, other=other, time=TIMES[language], eta=TIMES[language])


def entries(part):
    """(group, language, the right answer, answers that are also right, text)"""
    if part == "test":
        texts = json.loads((HERE / "reply_sentences.json").read_text(encoding="utf-8"))
        found = [("status", one["language"], one["status"], (), one["text"]) for one in texts["status"]]
        found += [("no status", one["language"], None, tuple(one["also"]), one["text"]) for one in texts["no_status"]]
        return found + [("time", one["language"], one["meaning"], (), one["text"]) for one in texts["times"]]
    texts = json.loads((HERE.parent / "datagen" / "phrases" / "replies.json").read_text(encoding="utf-8"))["first"]
    found = [("status", language, status, (), text) for status, languages in texts["status"].items() for language, listed in languages.items()
             for text in listed]
    for name in ("no_eta", "lead", "close", "correction"):
        found += [("no status", language, None, (), text) for language, listed in texts[name].items() for text in dict.fromkeys(listed) if text]
    for name, meaning in (("eta", "expected"), ("arrival", "happened")):
        found += [("time", language, meaning, (), text) for language, listed in texts[name].items() for text in listed]
    return found


def judge(group, want, also, reading):
    """right, open or wrong, with what was read."""
    if group == "time":
        # "It sailed at [time]" is the time of another step: right, because it is compared with the record of that step.
        stated = [("other" if one.value == HAPPENED and one.status not in {None, get_field().arrival_status} else MEANING.get(one.value, one.value),
                   one.agreed) for one in reading.of("time")]
        agreed = {value for value, sure in stated if sure}
        return "wrong" if agreed - {want} else "right" if agreed else "open", stated
    stated = [(one.value, one.agreed) for one in reading.of("status")]
    agreed = {value for value, sure in stated if sure}
    if agreed - {want, *also}:
        return "wrong", stated
    return "right" if all(sure for _, sure in stated) and (agreed or want is None) else "open", stated


def score(reader, part):
    """One row per sentence: what was read, and whether it is right."""
    setup, rows = get_field(), []
    for group, language, want, also, text in entries(part):
        message = filled(text, language)
        reading = read_sentences(reader, message, stated_times(message, SENT, day_first=True), setup, sent=SENT, references=["BKG000123456"],
                                 places=dict(zip(PLACES[language], ROLES)))
        verdict, stated = judge(group, want, also, reading)
        rows.append({"group": group, "language": language, "want": want, "verdict": verdict, "read": stated, "text": text})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("part", choices=("develop", "test"))
    parser.add_argument("--ollama-model", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    start = time.time()
    reader = OllamaClaimReader(args.ollama_model, max_reads=100_000, setup=get_field())
    if problem := reader.check_ready():
        parser.exit(2, problem + "\n")
    rows = score(reader, args.part)
    for group in dict.fromkeys(row["group"] for row in rows):
        for language in ("en", "fr", "ar"):
            print(f"{group:<10} {language}", dict(Counter(row["verdict"] for row in rows if (row["group"], row["language"]) == (group, language))))
    for row in rows:
        if row["verdict"] != "right":
            print(row["verdict"], "|", row["group"], "|", row["want"], "|", row["read"], "|", row["text"])
    print(reader.reads, "questions", dict(reader.failures), f"{time.time() - start:.0f} s")
    if args.out:
        args.out.write_text(json.dumps({"model": args.ollama_model, "prompt_version": PROMPT_VERSION, "rows": rows}, ensure_ascii=False, indent=1),
                            encoding="utf-8")


if __name__ == "__main__":
    main()
