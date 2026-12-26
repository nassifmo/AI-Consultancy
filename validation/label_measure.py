"""Compare the two people, the evaluator and the wording rules alone on the labelled conversations.

    python -m validation.label_measure <conversations folder> <label_sample.json> <first labels.json> <second labels.json> \\
        --answers <new or earlier answers.jsonl> --out <result.json> [--decided <decided labels.json>] [--ollama-model ...]

The people's label is the shared one. Where they differ, it is the one they decided together (``--decided``), otherwise
the message is left out and counted. The result holds counts only, no message text.

The final test may be used once. The program notes its use beside the sample and refuses a second run, unless
``--again`` gives the reason, which is noted as well.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import random

from evaluator import conversation_rules as rules
from evaluator.conversation_reader import PROMPT_VERSION, ConversationReader, Reading
from evaluator.conversation_results import _handling

from .label_sheet import conversations, differing, read_labels

TARGETS = {"requests_missed": ("at most", 0.10), "reply_judged_the_same": ("at least", 0.85), "sent_to_review": ("at most", 0.25)}
DRAWS = 2000


class RulesAlone(ConversationReader):
    """The same reading with the wording rules only, to show what the AI adds. The rules never ask a person."""

    def __init__(self, setup):
        super().__init__("rules-alone", setup=setup)

    def ask(self, name, text):
        raise AssertionError("The rules never ask the model.")

    @staticmethod
    def _found(value):
        return Reading("accepted", value, "rules_alone")

    def _asks(self, text, context):
        asks = not rules.only_references(text) and (rules.request_words(text) or rules.topic_words(text, self.setup.topics))
        return self._found("request" if asks else "none")

    def _topic(self, text):
        return self._found(next(iter(rules.topic_words(text, self.setup.topics)), "other"))

    def _reply(self, request, text):
        for value, rule in (("moves_to_private", rules.moves_to_private), ("sends_elsewhere", rules.sends_elsewhere),
                            ("asks_details", rules.asks_details), ("none", rules.only_courtesy)):
            if rule(text):
                return self._found(value)
        return self._found("gives_answer")

    def _promise(self, text):
        return self._found("yes" if rules.promise_words(text) else "no")

    def _again(self, earlier, reply, later):
        return self._found("yes" if rules.again_words(later) else "no")

    def _contradiction(self, earlier, text):
        return self._found("no")


def read_all(talks, reader_for):
    """The evaluator's reading of every customer message: asks, topic and handling. None is a question for a person."""
    found = {}
    for company, name, messages, _ in talks:
        for item in reader_for(company).read(name, messages).customer:
            asks = None if item.asks.state != "accepted" else item.asks.value != "none"
            found[f"{company}/{item.ref}"] = {
                "asks": asks, "talk": f"{company}/{name}",
                "topic": item.topic.value if asks and item.topic.state == "accepted" else None,
                "handling": _handling(item, True)[0] if asks else None}
    return found


def shared_labels(first, second, decided=None):
    """One label for each message, and the questions that stay without one."""
    result, left_out = {}, Counter()
    differ = differing(first, second)
    for message in first:
        labels = {**first[message], **{name: None for name in differ.get(message, ())}, **(decided or {}).get(message, {})}
        if labels.get("asks") != "yes":
            labels["topic"] = labels["handling"] = None
        for name in ("asks", "topic", "handling"):
            if labels.get(name) == "unclear":
                labels[name] = None
            if labels.get(name) is None and (name == "asks" or labels.get("asks") == "yes"):
                left_out[name] += 1
        result[message] = labels
    return result, dict(left_out)


def agreement(first, second, name):
    """How often two people give the same answer, and Cohen's kappa, which takes out agreement by chance."""
    pairs = [(first[key][name], second[key][name]) for key in first if name in first[key] and name in second[key]]
    if not pairs:
        return {"same": 0, "of": 0, "share": None, "kappa": None}
    same = sum(one == two for one, two in pairs) / len(pairs)
    left, right = Counter(one for one, _ in pairs), Counter(two for _, two in pairs)
    chance = sum(left[value] * right[value] for value in left) / len(pairs) ** 2
    return {"same": sum(one == two for one, two in pairs), "of": len(pairs), "share": same,
            "kappa": None if chance == 1 else (same - chance) / (1 - chance)}


def _share(rows):
    """A share with a 95% interval from redrawing whole conversations, because their messages belong together."""
    if not rows:
        return {"count": 0, "of": 0, "share": None, "interval": None}
    talks = {}
    for talk, hit in rows:
        talks.setdefault(talk, []).append(hit)
    groups, chosen, shares = [(sum(hits), len(hits)) for hits in talks.values()], random.Random(1), []
    for _ in range(DRAWS):
        drawn = chosen.choices(groups, k=len(groups))
        shares.append(sum(hits for hits, _ in drawn) / sum(size for _, size in drawn))
    shares.sort()
    return {"count": sum(hit for _, hit in rows), "of": len(rows), "share": sum(hit for _, hit in rows) / len(rows),
            "interval": [shares[int(DRAWS * 0.025)], shares[int(DRAWS * 0.975) - 1]]}


def score(read, truth):
    """The three measures of the plan, with topics and wrongly seen requests beside them."""
    if read.keys() != truth.keys():
        raise ValueError("The labels and the conversations hold different messages. Use the exports that made the pages.")
    wanted = [key for key in truth if truth[key]["asks"] == "yes"]
    quiet = [key for key in truth if truth[key]["asks"] == "no"]

    def rows(keys, hit):
        return _share([(read[key]["talk"], hit(key)) for key in keys])

    def judged(name):
        return [key for key in wanted if truth[key][name] is not None and read[key][name] is not None]

    return {
        "requests_missed": rows(wanted, lambda key: read[key]["asks"] is False),
        "reply_judged_the_same": rows(judged("handling"), lambda key: read[key]["handling"] == truth[key]["handling"]),
        "sent_to_review": rows(list(read), lambda key: read[key]["asks"] is None or read[key]["asks"] and read[key]["handling"] is None),
        "topic_the_same": rows(judged("topic"), lambda key: read[key]["topic"] == truth[key]["topic"]),
        "seen_where_people_see_no_request": rows(quiet, lambda key: read[key]["asks"] is True),
    }


def on_the_same_messages(ai, alone, truth):
    """The AI leaves hard replies to a person and the rules never do, so compare both on the replies that the AI judged."""
    keys = [key for key in truth if truth[key]["asks"] == "yes" and truth[key]["handling"] is not None and ai[key]["handling"] is not None]
    return {name: _share([(read[key]["talk"], read[key]["handling"] == truth[key]["handling"]) for key in keys])
            for name, read in (("evaluator", ai), ("rules_alone", alone))}


def against_targets(ai, same):
    result = {}
    for name, (side, limit) in TARGETS.items():
        share = ai[name]["share"]
        result[name] = {"target": f"{side} {limit:.0%}",
                        "met": None if share is None else share <= limit if side == "at most" else share >= limit}
    pair = same["evaluator"]["share"], same["rules_alone"]["share"]
    result["better_than_rules_alone"] = {"target": "yes", "met": None if None in pair else pair[0] > pair[1]}
    return result


def final_test_uses(sample, reason):
    """The noted uses of the final test. A second use needs a reason."""
    log = Path(sample).with_name("final_test_used.json")
    uses = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
    if uses and not reason:
        raise ValueError(f"The final test was already used on {uses[0]['at']}. A second result is no independent check. Give --again <reason> if you must.")
    return log, uses


def note_use(sample, reason):
    """Write down a use of the final test beside the sample."""
    log, uses = final_test_uses(sample, reason)
    uses.append({"at": datetime.now(timezone.utc).isoformat(timespec="minutes"), "prompt_version": PROMPT_VERSION, "reason": reason or "first use"})
    log.write_text(json.dumps(uses, indent=1), encoding="utf-8")


def measure(root, sample, first_path, second_path, answers, *, decided_path=None, model="qwen2.5:7b-instruct", again=None):
    first = read_labels(first_path)
    second = read_labels(second_path, first["page_id"])
    if first["name"] == second["name"]:
        raise ValueError("Both files carry the same name. Each person needs their own labels.")
    decided = read_labels(decided_path, f"{first['page_id']}-decided")["labels"] if decided_path else {}
    part = first["part"]
    talks = conversations(root, json.loads(Path(sample).read_text(encoding="utf-8"))[part])
    setups = {company: setup for company, _, _, setup in talks}
    readers = {company: ConversationReader(model, setup=setup, saved=Path(answers)) for company, setup in setups.items()}
    if problem := next(iter(readers.values())).check_ready():
        raise ValueError(problem)
    if part == "final_test":
        final_test_uses(sample, again)
    truth, left_out = shared_labels(first["labels"], second["labels"], decided)
    read = read_all(talks, readers.get)
    if any(reader.skipped_reads or reader.failures["transport_error"] for reader in readers.values()):
        raise ValueError("The local model stopped answering, so there is no result. Run the same command again: finished answers are kept.")
    rules_read = read_all(talks, {company: RulesAlone(setup) for company, setup in setups.items()}.get)
    ai, alone, same = score(read, truth), score(rules_read, truth), on_the_same_messages(read, rules_read, truth)
    if part == "final_test":  # from here on the result is known
        note_use(sample, again)
    return {
        "part": part, "conversations": len(talks), "customer_messages": len(truth), "prompt_version": PROMPT_VERSION, "model": model,
        "people": {name: agreement(first["labels"], second["labels"], name) for name in ("asks", "topic", "handling")},
        "decided_together": len(decided), "questions_without_a_shared_label": left_out,
        "evaluator": ai, "rules_alone": alone, "reply_on_the_same_messages": same,
        "targets": against_targets(ai, same),
        "seconds_per_conversation": {who["name"]: round(sum(who["seconds"].values()) / len(talks)) for who in (first, second)},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("conversations", "sample", "first", "second"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--answers", type=Path, required=True, help="File for the model's answers, so that a stopped run continues.")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--decided", type=Path)
    parser.add_argument("--ollama-model", default="qwen2.5:7b-instruct")
    parser.add_argument("--again", help="Why the final test is used a second time.")
    options = parser.parse_args(argv)
    try:
        result = measure(options.conversations, options.sample, options.first, options.second, options.answers,
                         decided_path=options.decided, model=options.ollama_model, again=options.again)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    options.out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(f"{'':<36}{'evaluator':>22}{'rules alone':>22}")
    for name in result["evaluator"]:
        cells = [f"{row['share']:.0%} ({row['interval'][0]:.0%} to {row['interval'][1]:.0%})" if row["share"] is not None else "nothing to compare"
                 for row in (result["evaluator"][name], result["rules_alone"][name])]
        print(f"{name.replace('_', ' '):<36}{cells[0]:>22}{cells[1]:>22}")
    print("reply judged the same, on the replies that the evaluator judged: "
          + ", ".join(f"{name.replace('_', ' ')} {row['count']} of {row['of']}" for name, row in result["reply_on_the_same_messages"].items()))
    for name, row in result["people"].items():
        print(f"two people agree on {name:<16}{row['same']} of {row['of']}" + (f", kappa {row['kappa']:.2f}" if row["kappa"] is not None else ""))
    print("targets:", ", ".join(f"{name.replace('_', ' ')} {row['target']}: {'unknown' if row['met'] is None else 'met' if row['met'] else 'NOT met'}"
                                for name, row in result["targets"].items()))


if __name__ == "__main__":
    main()
