"""Let a local model judge what matters most to the company when tested options differ.

The model answers two small questions:

* Which measure does a priority of the company put first? Asked twice with the choices in opposite order. An
  answer counts only when both agree and the quoted words stand in the sentence.
* Two options differ in several ways. Which one of these facts matters most to this company? The model sees letters
  instead of names and picks a number from the list, so it cannot invent a fact or an option.

``ranking`` derives the order from these choices. In trials the model picked the right facts, but then named the wrong
option as the better one or wrote the order backwards. Code does not make these mistakes.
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


def _choice_prompt(business, letters):
    return (f"You advise {business}. It tested {len(letters)} ways of handling customer enquiries, called "
            f"{', '.join(letters[:-1])} and {letters[-1]}. The test showed how they differ.\n"
            "You get the priorities of the company, the most important first, and the facts about each pair. In front of each fact stand "
            "its number, the priority that it belongs to and the weight that the company gives to it.\n"
            "For each pair choose the one fact that matters most to this company. Give its number and its priority (0 for none).\n"
            "Read the priorities first: a fact of priority 1 matters more than a fact of priority 2, and both matter more than a fact "
            "without a priority. Among facts without a priority, the larger weight matters more.")


def _choice_schema(pairs, priorities):
    """``pairs``: "A and B" -> the numbers of the facts about these two. Only these can be chosen."""
    def one(numbers):
        return {"type": "object", "additionalProperties": False, "required": ["fact", "priority"], "properties": {
            "fact": {"type": "integer", "enum": numbers}, "priority": {"type": "integer", "enum": list(range(priorities + 1))}}}
    return {"type": "object", "additionalProperties": False, "required": list(pairs),
            "properties": {name: one(numbers) for name, numbers in pairs.items()}}


class RankingReader(OllamaClaimReader):
    """Local model only."""

    def __init__(self, model, *, setup, max_reads=100):
        super().__init__(model, max_reads=max_reads, setup=setup)

    def run_record(self):
        asked = [_link_prompt(self.setup.business, FIRST), _choice_prompt(self.setup.business, list("ABC"))]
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

    def choose(self, names, facts, priorities, weights, seed):
        """One run: [(the fact that matters most, its priority or None)] with one entry for each pair, or None.

        ``names`` come in the order shown. ``facts`` hold a measure, a better and a worse option.
        """
        letters = dict(zip(names, ascii_uppercase))
        total = sum(weights.values())
        lines, numbers = {}, {}
        for number, fact in enumerate(facts, 1):
            pair = " and ".join(sorted((letters[fact.better], letters[fact.worse])))
            numbers.setdefault(pair, []).append(number)
            belongs = next((place for place, priority in enumerate(priorities, 1) if priority["measure"] == fact.measure), None)
            marks = [f"priority {belongs}" if belongs else "no priority"]
            if total:
                marks.append(f"weight {weights.get(fact.measure, 0) / total:.0%}")
            lines.setdefault(pair, []).append(f"{number}. [{', '.join(marks)}] {fact.sentence(letters)}")
        text = "\n".join([
            "Priorities of the company:", *([f"{place}. {priority['sentence']}" for place, priority in enumerate(priorities, 1)] or ["None stated. Only the weights count: the larger weight matters more."]),
            *(line for pair in sorted(lines) for line in ("", f"Facts about {pair}:", *lines[pair]))])

        def read(answer):
            chosen = []
            for pair, allowed in numbers.items():
                row = answer[pair]
                if row["fact"] not in allowed or not 0 <= row["priority"] <= len(priorities):
                    raise ValueError("The answer names an entry that is not in the list.")
                chosen.append((facts[row["fact"] - 1], row["priority"] or None))
            return chosen

        return self._ask(text, _choice_prompt(self.setup.business, list(letters.values())),
                         _choice_schema({pair: numbers[pair] for pair in sorted(numbers)}, len(priorities)), read, temperature=TEMPERATURE, seed=seed)
