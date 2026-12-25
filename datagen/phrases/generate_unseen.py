"""Ask the local model for customer wordings that the label rules were not written against.

usage: python datagen/phrases/generate_unseen.py [ollama_model]   (run from the repository root)

Writes datagen/phrases/unseen.json. Every line is synthetic. This is not the T3 held-out benchmark. Do not tune pilot/crm_labels.py on it.
"""
import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen

MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen2.5:7b-instruct"
LANGUAGES = {"en": "English", "fr": "French", "ar": "Arabic"}
MEANINGS = {
    "status": "asks where the shipment is now or when it will arrive; no complaint about lateness",
    "delay": "says the shipment is late or its arrival date moved, and asks why or for the new date",
    "documents": "asks for a document or a correction to one (bill of lading, invoice, customs paper), not about location",
    "other": "asks about something else: a new booking, a price quote, a refund, a damaged container, an account change",
}
WRITERS = ["a freight forwarder writing briefly", "an annoyed small importer typing fast with small mistakes",
           "a polite logistics coordinator giving some background first"]
SCHEMA = {"type": "object", "required": ["messages"],
          "properties": {"messages": {"type": "array", "minItems": 8, "maxItems": 8, "items": {"type": "string"}}}}


def ask(prompt, seed):
    body = {"model": MODEL, "stream": False, "format": SCHEMA, "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": 0.9, "seed": seed, "num_predict": 1500}}
    request = Request("http://127.0.0.1:11434/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=180) as response:
        return json.loads(json.loads(response.read())["message"]["content"])["messages"]


def usable(text, language):
    arabic = sum("\u0600" <= c <= "\u06ff" for c in text) > 10
    return text.count("{ref}") == 1 and text.count("{") == 1 and 15 < len(text) < 600 and arabic == (language == "ar")


def main():
    bank, seed = {}, 0
    for kind, meaning in MEANINGS.items():
        for language, name in LANGUAGES.items():
            kept = []
            for writer in WRITERS:
                seed += 1
                prompt = (f"Write 8 different messages in {name} from a customer of a container shipping line to customer "
                          f"support. The writer is {writer}. Each message {meaning}. Put the literal placeholder {{ref}} "
                          "exactly once where the booking or container number goes. Do not invent other numbers, names "
                          "or brackets. Vary the wording and the length.")
                try:
                    kept += [m.strip() for m in ask(prompt, seed) if usable(m.strip(), language)]
                except (ValueError, KeyError, OSError) as error:
                    print("skipped", kind, language, type(error).__name__, flush=True)
            bank.setdefault(kind, {})[language] = sorted(set(kept))
            print(kind, language, len(bank[kind][language]), flush=True)
    Path("datagen/phrases/unseen.json").write_text(
        json.dumps({"written_by": MODEL, "customer": bank}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
