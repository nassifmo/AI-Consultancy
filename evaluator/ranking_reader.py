"""Let a local model put the tested options in order.

The model answers two small questions:

* Which measure does a priority of the company put first? Asked twice with the choices in opposite order. An
  answer counts only when both agree and the quoted words stand in the sentence.
* In which order would the company put the options? For each pair the model first picks the fact that matters most.
  It sees letters instead of names and can only pick numbers from the list, so it cannot invent a fact or an option.

``ranking`` checks each reason and compares the five runs.
"""

from hashlib import sha256
import json
from string import ascii_uppercase

import requests

from .cause_reader import _choices
from .claim_reader import OllamaClaimReader
from .conversation_reader import exact_quote

PROMPT_VERSION = "ranking-1"
TEMPERATURE = 0.7
FIRST = {
    "value": "Money in general: a larger saving, a lower total cost.",
    "cost": "Only the running costs: the monthly bills for the AI and the staff.",
    "staff_time": "Less work for the staff.",
    "risk": "Fewer serious errors, less risk.",
    "solved": "More customer enquiries solved.",
    "none": "Something else, or it is not clear.",
}


def _link_prompt(business, order):
    return (f"You read one sentence in which {business} says what matters to it when it chooses a way to handle customer enquiries.\n"
            "First copy into quote, exactly as they stand, the words that say what matters most.\n"
            f"Then choose the number of the one thing that the sentence puts first:\n{_choices(FIRST, order)}\n"
            "If the sentence compares two things, choose the one that it prefers.")


def _order_prompt(business, letters):
    return (f"You advise {business}. It tested {len(letters)} ways of handling customer enquiries, called "
            f"{', '.join(letters[:-1])} and {letters[-1]}. Put them in the order in which this company would prefer them.\n"
            "You get the priorities of the company, the most important first, and what the test showed about each pair. Each fact has a "
            "number, its measure, the priority that it belongs to (0 for none) and the weight that the company gives to the measure.\n"
            "First fill pairs. For each pair choose the one fact that matters most to this company. Give its number, its priority, and the "
            "letter of the option that is better by this fact.\n"
            "A fact of priority 1 matters more than a fact of priority 2, and both matter more than a fact without a priority. Among facts "
            "without a priority, the larger weight matters more.\n"
            "Then fill order with every letter once, the best first. The order must agree with your pairs.")


def _order_schema(letters, pairs, priorities):
    """``pairs``: "A and B" -> the numbers of the facts about these two. Only these can be chosen."""
    def one(name, numbers):
        return {"type": "object", "additionalProperties": False, "required": ["fact", "priority", "better"], "properties": {
            "fact": {"type": "integer", "enum": numbers}, "priority": {"type": "integer", "enum": list(range(priorities + 1))},
            "better": {"type": "string", "enum": name.split(" and ")}}}
    return {"type": "object", "additionalProperties": False, "required": ["pairs", "order"], "properties": {
        "pairs": {"type": "object", "additionalProperties": False, "required": list(pairs),
                  "properties": {name: one(name, numbers) for name, numbers in pairs.items()}},
        "order": {"type": "array", "minItems": len(letters), "maxItems": len(letters), "items": {"type": "string", "enum": letters}}}}


class RankingReader(OllamaClaimReader):
    """Local model only."""

    def __init__(self, model, *, setup, max_reads=100):
        super().__init__(model, max_reads=max_reads, setup=setup)

    def run_record(self):
        asked = [_link_prompt(self.setup.business, FIRST), _order_prompt(self.setup.business, list("ABC"))]
        return {**super().run_record(), "prompt_version": PROMPT_VERSION, "temperature": TEMPERATURE,
                "prompt_schema_sha256": sha256("\n".join(asked).encode("utf-8")).hexdigest()}

    def _ask(self, text, prompt, schema, read, **options):
        """One bounded call. ``read`` checks the answer and raises ValueError when it cannot be used."""
        if self.reads >= self.max_reads or not self._ready():
            self.skipped_reads += 1
            return None
        self.reads += 1
        try:
            return read(json.loads(self._structured_chat(text, prompt, schema, num_predict=400, options=options)))
        except requests.RequestException:
            self.failures["transport_error"] += 1
            self._transport_failed()
        except (ValueError, KeyError, TypeError, RecursionError):
            self.failures["malformed_schema"] += 1
        return None

    def link(self, sentence):
        """The measure that a priority puts first, "none", or None when the two readings differ."""
        schema = {"type": "object", "additionalProperties": False, "required": ["quote", "number"],
                  "properties": {"quote": {"type": "string", "maxLength": 300}, "number": {"type": "integer", "minimum": 1, "maximum": len(FIRST)}}}
        found = []
        for order in (list(FIRST), list(FIRST)[::-1]):
            def read(answer, order=order):
                if not exact_quote(answer["quote"], sentence, ignore_case=True):
                    raise ValueError("The quote is not in the sentence.")
                return order[answer["number"] - 1]
            found.append(self._ask(sentence, _link_prompt(self.setup.business, order), schema, read))
        return found[0] if found[0] == found[1] else None

    def propose(self, names, facts, not_shown, priorities, weights, seed):
        """One run, or None: the order of the names, and for each pair the fact chosen with its priority.

        ``names`` come in the order shown. ``facts`` hold a measure, a better and a worse option. ``misread`` lists
        the facts for which the model named the wrong option as the better one.
        """
        letters = dict(zip(names, ascii_uppercase))
        total = sum(weights.values())
        of_priority = {}
        for number, priority in enumerate(priorities, 1):
            of_priority.setdefault(priority["measure"], number)
        shown, numbers = {}, {}
        for number, fact in enumerate(facts, 1):
            pair = " and ".join(sorted((letters[fact.better], letters[fact.worse])))
            numbers.setdefault(pair, []).append(number)
            shown.setdefault(pair, {})[number] = {
                "fact": fact.sentence(letters), "measure": fact.name, "priority": of_priority.get(fact.measure, 0),
                "weight": f"{weights.get(fact.measure, 0) / total:.0%}" if total else "none stated"}
        text = json.dumps({"priorities": {number: priority["sentence"] for number, priority in enumerate(priorities, 1)} or "none stated",
                           "facts": shown, "no_difference_shown": not_shown(letters)}, ensure_ascii=False, indent=1)

        def read(answer):
            back = {letter: name for name, letter in letters.items()}
            order = [back[letter] for letter in answer["order"]]
            if sorted(order) != sorted(names):
                raise ValueError("The order does not hold every option once.")
            reasons, misread = [], []
            for pair, allowed in numbers.items():
                row = answer["pairs"][pair]
                if row["fact"] not in allowed or not 0 <= row["priority"] <= len(priorities):
                    raise ValueError("A reason names an entry that is not in the list.")
                fact = facts[row["fact"] - 1]
                if back[row["better"]] == fact.better:
                    reasons.append((fact, row["priority"] or None))
                else:
                    misread.append(fact)
            return {"order": order, "reasons": reasons, "misread": misread}

        return self._ask(text, _order_prompt(self.setup.business, list(letters.values())),
                         _order_schema(list(letters.values()), numbers, len(priorities)), read, temperature=TEMPERATURE, seed=seed)
