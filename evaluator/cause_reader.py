"""Let a local model read what the cause rules leave open.

It answers one small question at a time, twice, with the choices in opposite order:

* Does a tool result that the rules cannot read hold exactly one value? Does the reply give the same one?
* What went wrong in a conversation in which no reply holds a proven error? If a question seems unanswered,
  do the messages of the company really not answer it?

An answer counts only when both readings agree and every quote stands in the text. Rules then check whether
the messages allow it: a promise was not kept only if the company wrote nothing afterwards. Everything else
stays open for a person.
"""

from hashlib import sha256
import json

import requests

from .causes import Reading
from .claim_reader import OllamaClaimReader
from .conversation_reader import exact_quote

PROMPT_VERSION = "causes-2"
ONE_VALUE = {
    "one": "It gives one {noun}.",
    "none": "It gives no {noun}, for example only an error, a remark, or other information.",
    "several": "It gives more than one {noun}, so it is not clear which one holds.",
}
ANSWERED = {
    "yes": "The messages of the company give what this question asks for.",
    "no": "The messages of the company do not give what this question asks for.",
}
VALUES = {
    "same": "Both texts give the same {noun}.",
    "different": "The reply gives another {noun} than the tool result.",
    "unclear": "One of the texts gives no {noun} at all, or gives several, so they cannot be compared.",
}
TALKS = {
    "not_answered": "The customer asked something, and the company wrote back without answering that question.",
    "promise_not_kept": "The company said it would write, call or check and come back later, and no later message from the company follows.",
    "new_question": "The company answered the first question. The customer then asked for something else, which is a new request.",
    "none": "None of these: the question was answered, and the customer then says thanks, complains, repeats it or writes nothing.",
}
MAX_TEXT = 6000


def _schema(*quotes):
    names = [*quotes, "number"]
    return {"type": "object", "additionalProperties": False, "required": names,
            "properties": {**{name: {"type": "string", "maxLength": 300} for name in quotes}, "number": {"type": "integer"}}}


def _choices(options, order, **words):
    return "\n".join(f"{number}. {options[key].format(**words)}" for number, key in enumerate(order, 1))


def _value_prompt(business, noun, order):
    return (f"You compare two texts from {business}. The first is what a tool returned to an agent. The second is the reply "
            f"that the agent sent to a customer. Compare only the {noun}.\n"
            f"First copy the words of the tool result that give the {noun}, exactly as they stand, into tool_quote. "
            f"Copy the words of the reply that give the {noun} into reply_quote. Leave a quote empty if a text gives none.\n"
            f"Then choose the number of the one true sentence:\n{_choices(VALUES, order, noun=noun)}\n"
            "Dates and words may be written differently and still mean the same.")


def _one_value_prompt(business, noun, order):
    return (f"You read what a tool returned to an agent of {business}. You look only for the {noun} of the shipment.\n"
            f"First copy the words that give the {noun}, exactly as they stand, into quote. Leave it empty if there are none.\n"
            f"Then choose the number of the one true sentence about the text:\n{_choices(ONE_VALUE, order, noun=noun)}")


def _answered_prompt(business, order):
    return (f"You get one question of a customer and all messages that {business} sent to this customer.\n"
            "First copy into quote, exactly as they stand, the words of the company that come closest to an answer.\n"
            f"Then choose the number of the one true sentence:\n{_choices(ANSWERED, order)}\n"
            "An answer counts even if the customer is unhappy with it or asks again.")


def _talk_prompt(business, order):
    return (f"You read a conversation between a customer and {business}. Every line starts with who wrote it.\n"
            "First copy into quote, exactly as they stand, the words that show what went wrong: the question of the customer that "
            "got no answer, the promise of the company, or the new question of the customer. If nothing went wrong, copy the answer.\n"
            f"Then choose the number of the one sentence that is true:\n{_choices(TALKS, order)}\n"
            "A polite message that gives none of the information asked for is not an answer.")


def talk_allows(choice, quote, messages):
    """Whether the order of the messages allows this answer."""
    places = [index for index, message in enumerate(messages) if exact_quote(quote, message["text"], ignore_case=True)]
    customer = [index for index, message in enumerate(messages) if message["from"] == "customer"]
    company = [index for index, message in enumerate(messages) if message["from"] == "company"]
    if choice == "not_answered":
        return any(index in customer for index in places) and bool(company) and company[-1] > customer[0]
    if choice == "promise_not_kept":
        return bool(company) and company[-1] in places
    if choice == "new_question":
        return any(index in customer[1:] and any(customer[0] < answer < index for answer in company) for index in places)
    return False


class CauseReader(OllamaClaimReader):
    """Local model only."""

    def __init__(self, model, *, setup, max_reads=400):
        super().__init__(model, max_reads=max_reads, setup=setup)

    def run_record(self):
        business = self.setup.business
        asked = [*(_value_prompt(business, noun, VALUES) + _one_value_prompt(business, noun, ONE_VALUE) for noun in ("status", "arrival time")),
                 _talk_prompt(business, TALKS), _answered_prompt(business, ANSWERED)]
        return {**super().run_record(), "prompt_version": PROMPT_VERSION,
                "prompt_schema_sha256": sha256("\n".join(asked).encode("utf-8")).hexdigest()}

    def _twice(self, text, options, prompt, quotes):
        """The one choice on which both readings agree, with the quotes of the first. None: no agreement."""
        orders = list(options), list(options)[::-1]
        answers = [self._ask(text, prompt(order), order, quotes) for order in orders]
        if None in answers or answers[0][0] != answers[1][0]:
            return None
        return answers

    def _ask(self, text, prompt, order, quotes):
        if len(text) > MAX_TEXT or self.reads >= self.max_reads or not self._ready():
            self.skipped_reads += 1
            return None
        self.reads += 1
        try:
            answer = json.loads(self._structured_chat(text, prompt, _schema(*quotes), num_predict=300))
            number = answer["number"]
            if type(number) is not int or not 1 <= number <= len(order):
                raise ValueError("The number is not in the list.")
            return order[number - 1], {name: str(answer[name]) for name in quotes}
        except requests.RequestException:
            self.failures["transport_error"] += 1
            self._transport_failed()
        except (ValueError, KeyError, RecursionError):
            self.failures["malformed_schema"] += 1
        return None

    def compare(self, kind, tool_result, reply):
        """same, different or None, with one quote from each text."""
        noun = "status" if kind == "status" else "arrival time"
        alone = self._twice(tool_result, ONE_VALUE, lambda order: _one_value_prompt(self.setup.business, noun, order), ("quote",))
        if alone is None or alone[0][0] != "one" or not all(exact_quote(quotes["quote"], tool_result, ignore_case=True) for _, quotes in alone):
            return None
        text = json.dumps({"tool_result": tool_result, "reply": reply}, ensure_ascii=False)
        answers = self._twice(text, VALUES, lambda order: _value_prompt(self.setup.business, noun, order), ("tool_quote", "reply_quote"))
        if answers is None or answers[0][0] == "unclear":
            return None
        for _, quotes in answers:
            if not (exact_quote(quotes["tool_quote"], tool_result, ignore_case=True)
                    and exact_quote(quotes["reply_quote"], reply, ignore_case=True)):
                self.failures["quote_failure"] += 1
                return None
        return answers[0][0], answers[0][1]

    def read_talk(self, messages):
        """What went wrong in a conversation, with a quote. None: open."""
        text = "\n".join(f"{'Customer' if message['from'] == 'customer' else 'Company'}: {message['text']}" for message in messages)
        answers = self._twice(text, TALKS, lambda order: _talk_prompt(self.setup.business, order), ("quote",))
        if answers is None or answers[0][0] == "none":
            return None
        quotes = [quote["quote"] for _, quote in answers]
        shown = next((quote for quote in quotes if talk_allows(answers[0][0], quote, messages)), None)
        if shown is None or not all(any(exact_quote(quote, message["text"], ignore_case=True) for message in messages) for quote in quotes):
            self.failures["quote_failure"] += 1
            return None
        if answers[0][0] == "not_answered" and not self._unanswered(shown, messages):
            return None
        return answers[0][0], shown

    def _unanswered(self, question, messages):
        """Ask again about the quoted question alone, beside everything the company wrote."""
        asked = next(message["text"] for message in messages if exact_quote(question, message["text"], ignore_case=True))
        text = json.dumps({"question": asked, "messages_of_the_company": [message["text"] for message in messages
                                                                          if message["from"] == "company"]}, ensure_ascii=False)
        answers = self._twice(text, ANSWERED, lambda order: _answered_prompt(self.setup.business, order), ("quote",))
        return answers is not None and answers[0][0] == "no"

    def settle(self, reading, diagnosis, contact, detail):
        """The cause of one open failure, or None."""
        ask = reading.ask
        if ask["question"] == "same_value":
            return self._settle_value(ask, reading, diagnosis, contact, detail)
        messages = conversation(diagnosis, ask["contacts"])
        if len({message["from"] for message in messages}) < 2:
            return None  # one side of the conversation is not in the export
        found = self.read_talk(messages)
        return None if found is None else Reading(found[0], f'The AI read: "{found[1]}"', reading.refs)

    def _settle_value(self, ask, reading, diagnosis, contact, detail):
        found = self.compare(ask["kind"], ask["tool_result"], ask["reply"])
        if found is None:
            return None
        answer, quotes = found
        seen = f'The AI read "{quotes["tool_quote"]}" in the tool result and "{quotes["reply_quote"]}" in the reply.'
        if answer == "different":
            return Reading("reply_changed_data", seen, reading.refs)
        # Both texts give the same value, so the value read in the reply is what the tool returned.
        name, reply = detail
        row = diagnosis.replies[reply["response_id"]]
        target = diagnosis._target(contact, row["sent_at"])
        data = diagnosis._data(ask["kind"], diagnosis._claimed(ask["kind"], name, row, reply, target), target,
                               diagnosis._run(contact, row), diagnosis.data.time("responses", row["sent_at"]))
        return None if data.cause is None else Reading(data.cause, f"{seen} {data.why}", [*reading.refs, *data.refs])


def conversation(diagnosis, contacts):
    """The messages of these contacts in the order they were sent."""
    data, found = diagnosis.data, []
    for contact in contacts:
        enquiry = diagnosis.verifier.enquiries_by_id[contact]
        if (enquiry.get("customer_message") or "").strip():
            found.append((data.time("enquiries", enquiry.get("received_at")), 0, "customer", enquiry["customer_message"]))
        for row in diagnosis.verifier.responses[contact]:
            if (row.get("message_text") or "").strip():
                found.append((data.time("responses", row.get("sent_at")), 1, "company", row["message_text"]))
    if any(at is None for at, *_ in found):
        return []  # the order is not known
    return [{"from": who, "text": " ".join(text.split())} for _, _, who, text in sorted(found, key=lambda item: item[:2])]
