"""Score the CRM conversion against known answers.

usage: python validation/crm_conversion.py [dev|unseen] [--outcomes | --reader]   (run from the repository root)

Labels: a generated dataset of about 1,000 enquiries is exported in CRM form, converted back, and compared
with the generator's truth. Wordings repeat, so results are also counted per distinct wording.
--reader: also label with the local model the wordings that no rule settles (needs Ollama).
--outcomes: verify the converted `tiny` written enquiries with the local reader (needs Ollama).
"""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, ".")
from datagen.crm_export import build, load_phrases  # noqa: E402
from datagen.generate import run as generate  # noqa: E402
from pilot.crm_labels import classify_enquiry  # noqa: E402
from pilot.salesforce import convert  # noqa: E402

SCOPE = {"status", "delay"}


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def wordings(name, reader=None):
    """One vote per distinct wording, so a phrase used many times counts once."""
    total, wrong = defaultdict(Counter), []
    for kind, languages in load_phrases(name).items():
        for language, texts in languages.items():
            for text in texts:
                text = text.replace("{ref}", "BKG000100001")
                label = classify_enquiry(text).value
                if label is None and reader is not None:
                    label = reader.classify(text).value
                same_scope = label is not None and (label in SCOPE) == (kind in SCOPE)
                result = "review" if label is None else "right" if label == kind else "right scope" if same_scope else "WRONG SCOPE"
                total[language][result] += 1
                if result == "WRONG SCOPE":
                    wrong.append((kind, label, text))
    for language, counts in total.items():
        print(f"  {language}: {dict(counts)}")
    return wrong


def labels(name, folder):
    config = folder / "mid.yaml"
    base = Path("datagen/config").resolve()
    for file in ("default.yaml", "service_rules.yaml"):
        (folder / file).write_bytes((base / file).read_bytes())
    config.write_text("extends: default.yaml\ndataset_name: mid\nperiod: {months: 2}\n"
                      "world: {n_customers: 150, n_shipments: 800}\ndefects: {enabled: false}\n", encoding="utf-8")
    dataset = generate(config, folder / "mid")
    print(build(dataset, folder / "crm", name))
    report = convert(folder / "crm" / "source", folder / "crm" / "exports")
    print("  cases", report["customer_cases"], "converted", report["converted"], "review", report["needs_review_by_reason"])
    got = {r["enquiry_id"]: r for r in rows(folder / "crm/exports/enquiries.csv")}
    truth = {r["case_id"]: r for r in rows(folder / "crm/ground_truth/enquiries.csv")}
    types, references = Counter(), Counter()
    for case, row in got.items():
        true = truth[case]
        types["right" if row["enquiry_type"] == true["enquiry_type"] else
              "right scope" if (row["enquiry_type"] in SCOPE) == (true["enquiry_type"] in SCOPE) else "WRONG SCOPE"] += 1
        found = row["stated_reference"] or row["confirmed_reference"]
        references["right" if found == true["stated_reference"] else "missing" if not found else "WRONG"] += 1
    replies = {r["response_id"]: r["purpose"] for r in rows(folder / "crm/exports/responses.csv")}
    pairs, matched = Counter(), 0
    chat_order = defaultdict(list)  # chat lines carry no message ID, so match them by order within the case
    for row in rows(folder / "crm/ground_truth/replies.csv"):
        if row["message_id"] in replies:
            pairs[(row["purpose"], replies[row["message_id"]])] += 1
        elif row["channel"] == "chat" and row["case_id"] in got:
            chat_order[row["case_id"]].append(row["purpose"])
    sent = defaultdict(list)
    for row in rows(folder / "crm/exports/responses.csv"):
        if "#" in row["response_id"]:
            sent[row["enquiry_id"]].append(row["purpose"])
    for case, purposes in chat_order.items():
        assert len(purposes) == len(sent[case]), case
        pairs.update(zip(purposes, sent[case]))
    print("  enquiry type", dict(types))
    print("  reference", dict(references))
    print("  reply purpose (true, derived)", {f"{a}->{b}": n for (a, b), n in sorted(pairs.items())})


def outcomes(name, folder):
    from evaluator.claim_reader import OllamaClaimReader
    from evaluator.exports import load_exports
    from evaluator.verification import verify_loaded

    build(Path("datagen/datasets/tiny"), folder / "crm", name)
    convert(folder / "crm" / "source", folder / "crm" / "exports")
    truth = {r["case_id"]: r["true_outcome"] for r in rows(folder / "crm/ground_truth/enquiries.csv")}
    data = load_exports(folder / "crm" / "exports", require_approval=False)
    policy = json.loads(Path("evaluator/policy.json").read_text(encoding="utf-8"))
    result = verify_loaded(data, policy, claim_reader=OllamaClaimReader("qwen2.5:7b-instruct", max_reads=400))
    pairs = Counter((truth[row["enquiry_id"]], row["outcome"]["state"]) for row in result["enquiries"])
    print("  outcome (true, found)", {f"{a}->{b}": n for (a, b), n in sorted(pairs.items())})
    return result, truth


if __name__ == "__main__":
    chosen = next((arg for arg in sys.argv[1:] if not arg.startswith("--")), "dev")
    with tempfile.TemporaryDirectory() as temporary:
        if "--outcomes" in sys.argv:
            outcomes(chosen, Path(temporary))
        else:
            print("distinct wordings", chosen)
            if "--reader" in sys.argv:
                from pilot.topic_reader import TopicReader
                wordings(chosen, TopicReader("qwen2.5:7b-instruct", max_reads=500))
                sys.exit()
            wrong_scope = wordings(chosen)
            if chosen == "dev":
                print("  wrong scope:", wrong_scope)
            labels(chosen, Path(temporary))
