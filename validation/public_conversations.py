"""Turn the public "Customer Support on Twitter" set into messages-only exports, one per company.

usage: python validation/public_conversations.py <archive.zip or twcs.csv> <folder outside the repository> [company ...]

Reads local files only. The rows are public posts, listed as CC BY-NC-SA 4.0: keep them on our machines and never
commit them. Prints totals only, never a message.

A conversation is kept when one customer wrote first, one company answered and its first message is in the
set. The others are counted by reason: with several customers in one thread we cannot say who was answered.
"""
from collections import Counter, defaultdict
import csv
from datetime import datetime
import html
import io
import json
from pathlib import Path
import sys
import zipfile

AIRLINES = ("Delta", "AmericanAir", "SouthwestAir", "AlaskaAir", "JetBlue", "VirginAmerica")
FIELD = {**dict.fromkeys(AIRLINES, "airline"), "UPSHelp": "shipping"}
COLUMNS = ["message_id", "conversation_id", "sent_at", "sender_side", "sender_kind", "sender_id", "message_text"]
SOURCE = "Customer Support on Twitter (public)"
NEEDED = {"tweet_id", "author_id", "inbound", "created_at", "text", "in_response_to_tweet_id"}


def read_rows(source):
    """Yield (ID, author, from a customer, time, text, ID it answers or 0)."""
    source = Path(source)
    if source.suffix == ".zip":
        archive = zipfile.ZipFile(source)
        stream = archive.open(next(name for name in archive.namelist() if name.endswith("twcs.csv")))
    else:
        stream = source.open("rb")
    with io.TextIOWrapper(stream, "utf-8", newline="") as text:
        reader = csv.DictReader(text)
        if missing := NEEDED - set(reader.fieldnames or ()):
            raise ValueError(f"The file has no column {', '.join(sorted(missing))}.")
        for row in reader:
            answers = row["in_response_to_tweet_id"]
            yield (int(row["tweet_id"]), row["author_id"], row["inbound"] == "True", row["created_at"], html.unescape(row["text"]),
                   int(float(answers)) if answers else 0)


def set_aside(thread, known):
    """Why a thread cannot be used as one conversation, or None. The first message comes first."""
    first = thread[0]
    if first[5] and first[5] not in known:
        return "first message is not in the set"
    if not first[2]:
        return "company wrote first"
    if len({row[1] for row in thread if row[2]}) > 1:
        return "several customers"
    if len({row[1] for row in thread if not row[2]}) > 1:
        return "several companies"
    return None


def convert(source, out, companies):
    if Path(__file__).resolve().parents[1] in [Path(out).resolve(), *Path(out).resolve().parents]:
        raise ValueError("Choose a folder outside the repository. These rows must not be committed.")
    answers, authors = {}, defaultdict(list)
    for identifier, author, _, _, _, parent in read_rows(source):
        answers[identifier] = parent
        if author in companies:
            authors[author].append(identifier)

    def root(identifier):
        seen = set()
        while answers.get(identifier) in answers and identifier not in seen:
            seen.add(identifier)
            identifier = answers[identifier]
        return identifier

    company_of = {root(identifier): name for name, identifiers in authors.items() for identifier in identifiers}
    threads, last = defaultdict(list), None
    for row in read_rows(source):
        at = datetime.strptime(row[3], "%a %b %d %H:%M:%S %z %Y")
        last = max(last or at, at)
        if (start := root(row[0])) in company_of:
            threads[start].append((row[0], row[1], row[2], at, row[4], row[5]))

    totals = {}
    for name in companies:
        kept, reasons = [], Counter()
        for start in sorted(key for key, value in company_of.items() if value == name):
            # The thread's first message leads; the rest follow in time, then in ID order.
            thread = sorted(threads[start], key=lambda row: (row[0] != start, row[3], row[0]))
            if reason := set_aside(thread, answers):
                reasons[reason] += 1
            elif any(row[3] < thread[0][3] for row in thread):
                reasons["a reply is dated before the first message"] += 1
            else:
                kept.append(thread)
        exports = Path(out) / name / "exports"
        exports.mkdir(parents=True, exist_ok=True)
        with (exports / "messages.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(COLUMNS)
            for thread in kept:
                for identifier, author, customer, at, text, _ in thread:
                    writer.writerow([identifier, thread[0][0], at.isoformat(), "customer" if customer else "company",
                                     "" if customer else "unknown", author, text])
        (exports / "export_metadata.json").write_text(json.dumps({
            "schema_version": "1.0", "field": FIELD.get(name, "shipping"), "dataset_origin": "unconfirmed",
            "source": SOURCE, "data_cutoff": last.isoformat(), "source_completeness": {"messages": "partial"},
        }, indent=2) + "\n", encoding="utf-8", newline="\n")
        totals[name] = {"conversations": len(kept), "messages": sum(map(len, kept)), "set aside": dict(reasons)}
    return totals


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    for company, total in convert(sys.argv[1], sys.argv[2], tuple(sys.argv[3:]) or tuple(FIELD)).items():
        print(company, total)
