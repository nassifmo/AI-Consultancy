"""Ask a hosted model through OpenRouter. For synthetic data only, and never above a spending limit.

Every reader of this project asks a local model and then checks the answer. ``OpenRouter.reader`` gives the same reader
another model to ask, so each check on an answer stays as it is. Four rules hold for every question:

* **Only synthetic data.** Nothing is sent before ``allow`` has seen the data, and it refuses everything that is not one of
  our reviewed synthetic sets. A label in the files is not enough. Company data is read by the local model only.
* **A limit in dollars.** The most that a question can cost is reserved before it is sent. The sum of all questions, also
  of earlier runs with the same answer file, stays below the limit. A question that costs more than its reservation stops
  the run. The key itself must have a limit as well, which OpenRouter enforces.
* **Nothing is asked twice.** Each answer is kept in a file. A run that stops continues where it stopped.
* **No training on our texts, and no silent change.** Only providers that do not keep the data for training, that support
  every setting we send and that stay near the listed price may answer. The record names the model that answered.

Questions are asked in rounds (``in_rounds``). A round runs the evaluation, notes every question without an answer, and asks
them all at the same time. The next round uses the answers, until no question is left.

The key is read from ``OPENROUTER_API_KEY`` in the environment. It is never stored, printed or written to a file.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import threading
import time

import requests
from urllib3.exceptions import NewConnectionError

from .claim_reader import _unique_object
from .hosted_readers import _UNREVIEWED, strict_wire_schema

URL = "https://openrouter.ai/api/v1"
KEY = "OPENROUTER_API_KEY"
MODEL_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}/[a-z0-9][a-z0-9._-]{0,127}(:[a-z0-9-]{1,32})?\Z", re.IGNORECASE)
EFFORTS = ("none", "minimal", "low", "medium", "high")  # how much a model may think before it answers
ROOM = 4_000            # output tokens for thinking, on top of the answer. Thinking is paid like an answer
MAX_LIMIT = Decimal(150)
PRICE_MARGIN = 2        # a provider may cost up to twice the listed price, and the reservation counts with it
TIMEOUT = (10, 180)     # seconds to connect, to answer
ATTEMPTS = 8            # for one question, with pauses of 2 to 60 seconds: new accounts often meet a limit on questions per minute
TOGETHER = 16           # questions at the same time
NOT_SENT = 0            # instead of a status: no connection was made, so the question never left this computer
MAX_ANSWER_BYTES = 1024 * 1024
PLAIN_KEY = re.compile(r"[^A-Za-z0-9_.-]")


class Stopped(Exception):
    """The run cannot go on: the limit is reached, or the service refuses. All answers so far are kept."""


class NotAllowed(RuntimeError):
    """The data may not leave this computer."""


def answer_key(model, prompt, schema, num_predict, options, message):
    """One question to one model. The same question always has the same key."""
    return sha256(json.dumps([model, prompt, schema, num_predict, options, message], ensure_ascii=False).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- the model


class Model:
    """What OpenRouter publishes about one model: its prices per token, and which settings it accepts."""

    def __init__(self, entry, effort="low"):
        self.id = entry["id"]
        self.accepts = frozenset(entry.get("supported_parameters") or ())
        self.price_in, self.price_out = (Decimal(str(entry["pricing"][name])) for name in ("prompt", "completion"))
        if not all(price.is_finite() and price >= 0 for price in (self.price_in, self.price_out)):
            raise ValueError(f"{self.id} has no fixed price. Name one model, not a router.")
        if "structured_outputs" not in self.accepts:
            raise ValueError(f"{self.id} cannot be held to a fixed form of answer. Choose a model with structured outputs.")
        self.effort = self._effort(entry.get("reasoning"), effort)
        # The thinking is part of the name, because the same model answers differently with more of it.
        self.label = f"{self.id}@{self.effort}" if self.effort else self.id

    def _effort(self, reasoning, wanted):
        """The wanted amount of thinking, or the nearest higher one that the model offers. None: the model has no such setting."""
        if wanted not in EFFORTS:
            raise ValueError(f"Choose the thinking from: {', '.join(EFFORTS)}.")
        offered = (reasoning or {}).get("supported_efforts") or ()
        if "reasoning" not in self.accepts or not offered:
            return None
        return next((name for name in EFFORTS[EFFORTS.index(wanted):] if name in offered), None)

    def most(self, characters, room):
        """The highest possible price of one question. Two characters for each token is a deliberately high count."""
        return PRICE_MARGIN * ((characters // 2 + 500) * self.price_in + room * self.price_out)

    def about(self, characters, answer_tokens):
        """The expected price of one question, for an estimate before a run."""
        return Decimal(characters) / Decimal("3.2") * self.price_in + answer_tokens * self.price_out


def find_model(model_id, effort="low", session=None, url=URL):
    """Look the model up in the public list of OpenRouter. Needs no key and sends nothing of ours."""
    if not isinstance(model_id, str) or not MODEL_ID.fullmatch(model_id):
        raise ValueError("Name the model as OpenRouter does, for example anthropic/claude-sonnet-5.6.")
    session = session or _session()
    try:
        answer = session.get(f"{url}/models", timeout=TIMEOUT, allow_redirects=False)
        answer.raise_for_status()
        listed = {entry["id"]: entry for entry in answer.json()["data"]}
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        raise ValueError("The list of models at OpenRouter cannot be read. Check the connection and try again.") from error
    if model_id not in listed:
        family = model_id.partition("/")[0] + "/"
        near = sorted(name for name in listed if name.startswith(family))[:8]
        raise ValueError(f"OpenRouter does not list {model_id}." + (f" From the same maker: {', '.join(near)}." if near else ""))
    return Model(listed[model_id], effort)


def _session():
    session = requests.Session()
    session.trust_env = False  # no proxy or password from the environment
    session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=TOGETHER))
    return session


# ---------------------------------------------------------------- what is sent, and what may come back


def wire_schema(schema):
    """The same form of answer in the words that every provider accepts. Returns (the form, new name -> our name).

    A list of numbers replaces a smallest and a largest one, a list of choices states its type, and a field name has no
    spaces. The full form is checked here when the answer comes back.
    """
    def walk(node):
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        node = {name: walk(value) for name, value in node.items()}
        if node.get("type") == "integer" and {"minimum", "maximum"} <= node.keys():
            node["enum"] = list(range(node.pop("minimum"), node.pop("maximum") + 1))
        if "enum" in node and "type" not in node and all(isinstance(value, str) for value in node["enum"]):
            node["type"] = "string"
        return node

    found = walk(schema)
    names = {PLAIN_KEY.sub("_", name): name for name in found["properties"]}
    if len(names) != len(found["properties"]):
        raise ValueError("Two fields of the answer would get the same name.")
    found["properties"] = {PLAIN_KEY.sub("_", name): value for name, value in found["properties"].items()}
    return strict_wire_schema(found), names


def request_body(model, message, prompt, schema, num_predict, options):
    """Only settings that the model lists are sent. The others would be refused or dropped in silence."""
    form, _ = wire_schema(schema)
    wanted = {"temperature": 0, **(options or {})}
    body = {
        "model": model.id,
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": message}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": form}},
        "max_tokens": room_for(model, num_predict),
        "provider": {"require_parameters": True, "data_collection": "deny", "max_price": {
            name: float(PRICE_MARGIN * price * 1_000_000) for name, price in (("prompt", model.price_in), ("completion", model.price_out))}},
        **{name: value for name, value in wanted.items() if name in {"temperature", "seed"} & model.accepts},
    }
    if model.effort:
        body["reasoning"] = {"effort": model.effort}
    return body


def room_for(model, num_predict):
    """Output tokens for one question. Other models count tokens differently, so an answer gets twice the local room."""
    return 2 * num_predict + 50 + (ROOM if model.effort not in {None, "none"} else 0)


def read_answer(payload, schema):
    """(the answer as text, or None, why there is none)"""
    choices = payload.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return None, "bad form"
    message, end = choices[0].get("message"), choices[0].get("finish_reason")
    if end == "length":
        return None, "cut off"
    if end == "content_filter" or isinstance(message, dict) and message.get("refusal"):
        return None, "refused"
    if end != "stop" or not isinstance(message, dict) or not isinstance(message.get("content"), str) or message.get("tool_calls"):
        return None, "bad form"
    _, names = wire_schema(schema)
    try:
        fields = json.loads(message["content"], object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None, "bad form"
    if not isinstance(fields, dict) or {names.get(name) for name in fields} != set(schema["required"]):
        return None, "bad form"
    return json.dumps({names[name]: value for name, value in fields.items()}, ensure_ascii=False), None


# ---------------------------------------------------------------- the connection


class OpenRouter:
    """One model, one limit and one file of answers, shared by all readers of a run."""

    def __init__(self, model, *, limit_usd, answers, environ=None, session=None, url=URL, say=lambda text: None, wait=time.sleep):
        limit = Decimal(str(limit_usd))
        if not limit.is_finite() or not 0 < limit <= MAX_LIMIT:
            raise ValueError(f"The spending limit must be above 0 and at most {MAX_LIMIT} dollars.")
        self._key = (os.environ if environ is None else environ).get(KEY, "").strip()
        if not self._key:
            raise ValueError(f"Set {KEY} in your own environment. Never write the key into a file or a chat.")
        self.model, self.label, self.limit = model, model.label, limit
        self.path = Path(answers)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ledger = self.path.with_name(self.path.stem + ".spending.jsonl")
        self.url, self.say, self._wait, self._session = url, say, wait, session or _session()
        self.allowed = self.generated = False
        self.waiting, self.answers, self.used = {}, {}, set()
        self.counts = Counter()  # how the questions of this run ended
        self._lock, self._stop, self._held = threading.Condition(), None, Decimal(0)
        for path in (self.path, self.ledger):
            _end_line(path)
        for entry in _lines(self.path):
            self.answers[entry["key"]] = entry
        self.spent_before = sum((Decimal(entry["usd"]) for entry in _lines(self.ledger)), Decimal(0))
        self.spent = self.spent_before

    def __repr__(self):
        return f"OpenRouter({self.label!r})"

    # ---- may these texts leave the computer?

    def allow(self, data):
        """Called with the loaded data before the first question. Company data and unreviewed data are refused."""
        if not (data.reviewed_synthetic_fixture or self.generated):
            raise ValueError(_UNREVIEWED)
        self.allowed = True

    # ---- the key

    def check_key(self):
        """The dollars that are left on the key. A key without a limit of its own is refused."""
        status, payload = self._send("GET", "key")
        facts = payload.get("data") if isinstance(payload.get("data"), dict) else None
        if status != 200 or facts is None:
            raise ValueError(f"OpenRouter does not accept the key in {KEY}." if status in {401, 403} else "OpenRouter does not answer. Try again later.")
        if facts.get("limit") is None or facts.get("limit_remaining") is None:
            raise ValueError("This key has no spending limit. Set one at openrouter.ai for this key, then run the same command again.")
        return Decimal(str(facts["limit_remaining"]))

    # ---- readers

    def reader(self, reader_class, **settings):
        """A reader of this class that asks this model. All its own checks on an answer stay."""
        return _hosted(reader_class)(self, **settings)

    def answer(self, message, prompt, schema, num_predict, options=None):
        """The kept answer. A question without one is noted for the next round and counts as unanswered in this one."""
        if not self.allowed:
            raise NotAllowed(_UNREVIEWED)
        key = answer_key(self.label, prompt, schema, num_predict, options, message)
        if key not in self.answers:
            self.waiting[key] = (message, prompt, schema, num_predict, options)
            raise ValueError("This question waits for its round.")
        self.used.add(key)
        if self.answers[key]["answer"] is None:
            raise ValueError("The model gave no usable answer.")
        return self.answers[key]["answer"]

    def in_rounds(self, run):
        """Repeat ``run`` until each of its questions has an answer. It must make new readers each time."""
        number = 0
        while True:
            self.waiting, self.used = {}, set()
            result = run()
            if not self.waiting:
                return result
            number += 1
            self.say(f"round {number}: {len(self.waiting):,} questions to {self.label}, {self.spent:.2f} of {self.limit} dollars used so far")
            self.ask_waiting()

    def ask_waiting(self):
        questions, self.waiting = self.waiting, {}
        with ThreadPoolExecutor(TOGETHER) as pool:
            for job in as_completed([pool.submit(self._ask, key, *question) for key, question in questions.items()]):
                job.result()
        if self._stop:
            raise Stopped(self._stop)

    # ---- one question

    def _ask(self, key, message, prompt, schema, num_predict, options):
        body = request_body(self.model, message, prompt, schema, num_predict, options)
        most = self.model.most(len(message) + len(prompt) + len(json.dumps(body["response_format"])), body["max_tokens"])
        for attempt in range(ATTEMPTS):
            if not self._reserve(most):
                return
            start = time.time()
            try:
                status, payload = self._send("POST", "chat/completions", body)
            except BaseException:
                self._settle(most, most, "broke off", {}, start)
                raise
            error = _error(payload)
            if status == 200 and error is None:
                answer, why = read_answer(payload, schema)
                self._settle(most, _cost(payload, self.model, most), why or "answered", payload, start)
                self._keep(key, answer, why, payload, time.time() - start)
                return
            code = error[0] if error and status == 200 else status
            # Without an answer nobody tells us the price. A lost connection may have been paid, so it counts in full.
            self._settle(most, most if code in {None, 408} or status == 200 else Decimal(0), "not sent" if code == NOT_SENT else f"error {code}", payload, start)
            if code == 403 and error and error[2]:  # only this text was refused, so the others can go on
                self._keep(key, None, "refused", payload, time.time() - start)
                return
            if code not in {None, NOT_SENT, 408, 409, 425, 429} and not (isinstance(code, int) and code >= 500):
                self._halt(_reason(code, error[1] if error else ""))
                return
            if attempt + 1 < ATTEMPTS:
                self._wait(min(60, 2 ** (attempt + 1)))
        self._halt("OpenRouter does not answer at the moment.")

    def _reserve(self, most):
        """Hold the highest price of one question. Near the limit it waits for the running ones, which mostly cost far less than they hold."""
        with self._lock:
            self._lock.wait_for(lambda: self._stop or not self._held or self.spent + self._held + most <= self.limit)
            if self._stop:
                return False
            if self.spent + most > self.limit:
                self._stop = (f"The limit of {self.limit} dollars is reached: {self.spent:.2f} are used, and the next question could cost up to {most:.2f}. "
                              "Every answer is kept. A higher limit continues from here.")
                return False
            self._held += most
            return True

    def _halt(self, why):
        with self._lock:
            self._stop = self._stop or f"{why} {self.spent:.2f} dollars are used. Every answer is kept: the same command continues from here."
            self._lock.notify_all()

    def _settle(self, held, usd, outcome, payload, start):
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "model": self.label, "usd": str(usd), "outcome": outcome,
                 "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
                 "thinking_tokens": details.get("reasoning_tokens"), "seconds": round(time.time() - start, 2)}
        with self._lock:
            self._held -= held
            self.spent += usd
            self.counts[outcome] += 1
            _append(self.ledger, entry)
            self._lock.notify_all()
        if usd > held:  # the price is not what we think, so the limit is no longer safe
            self._halt(f"One question cost {usd:.4f} dollars, more than the {held:.4f} that we expected at most. Check the price of {self.label}.")

    def _keep(self, key, answer, why, payload, seconds):
        by = " at ".join(payload[name][:80] for name in ("model", "provider") if isinstance(payload.get(name), str))
        entry = {"key": key, "answer": answer, "seconds": round(seconds, 2), "by": by or None, **({"why": why} if why else {})}
        with self._lock:
            self.answers[key] = entry
            _append(self.path, entry)

    def _send(self, method, path, body=None):
        """(status, content). Status None means that the connection was lost, and nobody knows whether the question was paid."""
        try:
            with self._session.request(method, f"{self.url}/{path}", json=body, headers={"Authorization": f"Bearer {self._key}"}, timeout=TIMEOUT,
                                       allow_redirects=False, stream=True) as response:
                data = bytearray()
                for piece in response.iter_content(chunk_size=8192):
                    data.extend(piece)
                    if len(data) > MAX_ANSWER_BYTES:
                        return None, {}
                status = response.status_code
        except requests.ConnectTimeout:
            return NOT_SENT, {}
        except requests.RequestException as error:
            reason = getattr(error.args[0], "reason", None) if error.args else None
            return (NOT_SENT if isinstance(reason, NewConnectionError) else None), {}
        try:
            payload = json.loads(data)
        except (ValueError, RecursionError):
            payload = None
        return (status, payload) if isinstance(payload, dict) else (None if status == 200 else status, {})

    def record(self):
        """What a result says about the model that read for it. The same answers give the same record, so no money and no time."""
        used = [self.answers[key] for key in self.used]
        return {"provider": "openrouter", "model": self.label, "answers_used": len(used), "answered_by": sorted({entry["by"] for entry in used if entry.get("by")}),
                "without_a_usable_answer": dict(sorted(Counter(entry["why"] for entry in used if entry.get("why")).items()))}

    def spending(self):
        """One line for the person who pays."""
        return (f"{self.spent - self.spent_before:.2f} dollars for {sum(self.counts.values()) - self.counts['not sent']:,} requests to {self.label} in this run, "
                f"{self.spent:.2f} of {self.limit} with earlier runs. Details: {self.ledger.name}. The invoice of OpenRouter decides.")


def _lines(path):
    """The entries of a file that only grows. A last line that was cut off by a crash is left out."""
    found = []
    for line in path.read_text(encoding="utf-8").split("\n") if path.is_file() else ():
        try:
            found += [json.loads(line)] if line else []
        except ValueError:
            continue
    return found


def _end_line(path):
    """After a crash the last line may have no end. The next entry would then be lost with it."""
    if path.is_file() and (content := path.read_bytes()) and not content.endswith(b"\n"):
        with path.open("ab") as handle:
            handle.write(b"\n")


def _append(path, entry):
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _error(payload):
    """(code, text, whether a filter refused this one text) of an error, which may also come with the status 200."""
    choices = payload.get("choices")
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    error = payload.get("error") or first.get("error")
    if not error:
        return None
    if not isinstance(error, dict):
        return None, str(error)[:200], False
    details = error.get("metadata") if isinstance(error.get("metadata"), dict) else {}
    return error.get("code"), str(error.get("message", ""))[:200], bool(details.get("reasons") or details.get("flagged_input"))


def _reason(code, text):
    known = {401: f"OpenRouter does not accept the key in {KEY}.", 402: "The credit or the limit of the key is used up.",
             403: "OpenRouter refuses this key or this text.", 404: "No provider of this model meets our conditions (fixed form, no training on the data, price)."}
    return known.get(code, f"OpenRouter refuses the question (code {code}).") + (f" It says: {text}." if text else "")


def _cost(payload, model, most):
    """What the answer cost. Without a stated cost, the tokens at the highest price we accept; without tokens, the whole reservation."""
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    stated = usage.get("cost")
    if isinstance(stated, (int, float)) and not isinstance(stated, bool) and 0 <= stated < float("inf"):
        return Decimal(str(stated))
    tokens = [usage.get(name) for name in ("prompt_tokens", "completion_tokens")]
    if all(type(count) is int and count >= 0 for count in tokens):
        return PRICE_MARGIN * (tokens[0] * model.price_in + tokens[1] * model.price_out)
    return most


# ---------------------------------------------------------------- the same readers, with another model


@lru_cache(maxsize=None)
def _hosted(reader_class):
    """The reader class with one thing changed: where its questions go."""

    class Hosted(reader_class):
        provider = "openrouter"

        def __init__(self, connection, **settings):
            self.connection = connection
            super().__init__(connection.label, **{"max_reads": self.max_reads_allowed, **settings})

        def _check_name(self, model):
            """The name was looked up at OpenRouter."""

        def _ready(self):
            return True

        def check_ready(self):
            return None

        def _post(self, endpoint, body):
            raise RuntimeError("A hosted reader never asks the local model.")

        def _structured_chat(self, message, prompt, schema, *, num_predict, options=None):
            return self.connection.answer(message, prompt, schema, num_predict, options)

        def run_record(self):
            # The counts of this object belong to the last round only. The answers that were used are what matters.
            record = {name: value for name, value in super().run_record().items()
                      if name not in {"max_reads", "attempted_requests", "cache_hits", "skipped_reads"}}
            return {**record, **self.connection.record()}

    Hosted.__name__ = Hosted.__qualname__ = f"Hosted{reader_class.__name__}"
    return Hosted
