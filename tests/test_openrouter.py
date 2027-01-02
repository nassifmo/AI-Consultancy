"""The connection to a hosted model: only synthetic data, never above the limit, nothing twice. No test uses the internet."""

from contextlib import contextmanager
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Lock, Thread
from types import SimpleNamespace

import pytest

from evaluator.cause_reader import CauseReader
from evaluator.claim_reader import OllamaClaimReader
from evaluator.openrouter import KEY, Model, NotAllowed, OpenRouter, Stopped, find_model, read_answer, request_body, wire_schema
from evaluator.ranking_reader import RankingReader
from fields import get_field

SECRET = "sk-or-invented-for-this-test"
STRONG = {"id": "maker/strong-1", "pricing": {"prompt": "0.000002", "completion": "0.00001"},
          "supported_parameters": ["max_tokens", "reasoning", "response_format", "structured_outputs"],
          "reasoning": {"mandatory": True, "supported_efforts": ["high", "medium", "low"]}}
SMALL = {"id": "maker/small-1", "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
         "supported_parameters": ["max_tokens", "response_format", "seed", "structured_outputs", "temperature"]}
YES_NO = {"type": "object", "properties": {"answer": {"enum": ["yes", "no"]}}, "required": ["answer"], "additionalProperties": False}
SYNTHETIC = SimpleNamespace(reviewed_synthetic_fixture="demo")


def said(content, *, end="stop", cost=0.0001, **message):
    return 200, {"id": "x", "model": "maker/small-1-dated", "provider": "Example host", "usage": {"prompt_tokens": 100, "completion_tokens": 10, "cost": cost},
                 "choices": [{"finish_reason": end, "message": {"role": "assistant", "content": content, **message}}]}


@contextmanager
def service(answer, listed=(STRONG, SMALL), key={"limit": 20, "limit_remaining": 12.5}):
    """A small copy of the service on this computer. ``answer`` gets the request body and returns (status, content)."""
    asked, lock = [], Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _reply(self, status, content):
            data = json.dumps(content).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._reply(200, {"data": list(listed)} if self.path == "/models" else {"data": key})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with lock:
                asked.append({"path": self.path, "body": body, "key": self.headers["Authorization"]})
            self._reply(*answer(body))

    class Server(ThreadingHTTPServer):
        request_queue_size = 64  # the usual five turn connections away when sixteen questions come at once

        def handle_error(self, *_):
            """An ``answer`` that fails closes the connection without a word."""

    server = Server(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_address[1]}", asked=asked)
    finally:
        server.shutdown()
        server.server_close()


def connect(tmp_path, url, entry=SMALL, limit=1, allow=True, **settings):
    connection = OpenRouter(Model(entry), limit_usd=limit, answers=tmp_path / "answers.jsonl", environ={KEY: SECRET}, url=url,
                            wait=lambda seconds: None, **settings)
    if allow:
        connection.allow(SYNTHETIC)
    return connection


def ask(connection, *texts):
    """Ask whether each text is true, in rounds. None: no usable answer."""
    def run():
        found = []
        for text in texts:
            try:
                found.append(json.loads(connection.answer(text, "Is it true?", YES_NO, 20))["answer"])
            except ValueError:
                found.append(None)
        return found

    return connection.in_rounds(run)


# ---------------------------------------------------------------- what may leave the computer


def test_nothing_is_sent_before_the_data_was_seen(tmp_path):
    with service(lambda body: said('{"answer": "yes"}')) as copy:
        connection = connect(tmp_path, copy.url, allow=False)
        with pytest.raises(NotAllowed):
            ask(connection, "A text.")
        with pytest.raises(ValueError, match="reviewed synthetic"):
            connection.allow(SimpleNamespace(reviewed_synthetic_fixture=None))
        with pytest.raises(NotAllowed):
            ask(connection, "A text.")
        assert copy.asked == []


def test_a_verification_of_unreviewed_data_refuses_the_hosted_reader(tmp_path):
    from evaluator.hosted_readers import enforce_hosted_input

    with service(lambda body: said('{"answer": "yes"}')) as copy:
        connection = connect(tmp_path, copy.url, allow=False)
        reader = connection.reader(OllamaClaimReader)
        with pytest.raises(ValueError, match="reviewed synthetic"):
            enforce_hosted_input(SimpleNamespace(reviewed_synthetic_fixture=None), reader)
        enforce_hosted_input(SYNTHETIC, reader)
        assert connection.allowed and copy.asked == []


def test_the_key_comes_from_the_environment_and_is_kept_nowhere(tmp_path):
    with pytest.raises(ValueError, match="your own environment"):
        OpenRouter(Model(SMALL), limit_usd=1, answers=tmp_path / "answers.jsonl", environ={})
    with service(lambda body: said('{"answer": "yes"}')) as copy:
        connection = connect(tmp_path, copy.url)
        assert ask(connection, "A text.") == ["yes"]
        assert copy.asked[0]["key"] == f"Bearer {SECRET}"
    files = "".join(path.read_text(encoding="utf-8") for path in tmp_path.iterdir())
    assert SECRET not in files + repr(connection) + json.dumps(connection.record()) + connection.spending() and "A text." not in files


def test_a_key_without_its_own_limit_is_refused(tmp_path):
    with service(None, key={"limit": None, "limit_remaining": None}) as copy, pytest.raises(ValueError, match="no spending limit"):
        connect(tmp_path, copy.url).check_key()
    with service(None) as copy:
        assert connect(tmp_path, copy.url).check_key() == Decimal("12.5")


# ---------------------------------------------------------------- the limit


def test_the_limit_is_never_passed_even_with_many_questions_at_once(tmp_path):
    with service(lambda body: said('{"answer": "yes"}', cost=0.009)) as copy:
        connection = connect(tmp_path, copy.url, STRONG, limit=Decimal("0.5"))
        with pytest.raises(Stopped, match="limit of 0.5 dollars is reached"):
            ask(connection, *(f"Text {number}." for number in range(200)))
        assert connection.spent == Decimal("0.009") * len(copy.asked) <= connection.limit
        assert 1 < len(copy.asked) < 200 and len(connection.answers) == len(copy.asked)


def test_near_the_limit_it_waits_for_running_questions_instead_of_stopping(tmp_path):
    """Three questions may hold the whole limit at the same time, although all sixty together cost less than half of it."""
    with service(lambda body: said('{"answer": "yes"}', cost=0.002)) as copy:
        connection = connect(tmp_path, copy.url, STRONG, limit=0.3)
        assert ask(connection, *(f"Text {number}." for number in range(60))) == ["yes"] * 60
        assert connection.spent == Decimal("0.120")


def test_one_refused_text_does_not_end_the_run(tmp_path):
    def answer(body):
        if "flagged" in body["messages"][1]["content"]:
            return 403, {"error": {"code": 403, "message": "Your input was flagged", "metadata": {"reasons": ["other"], "flagged_input": "..."}}}
        return said('{"answer": "yes"}')

    with service(answer) as copy:
        assert ask(connect(tmp_path, copy.url), "A.", "A flagged text.", "B.") == ["yes", None, "yes"]
        again = connect(tmp_path, copy.url)
        assert ask(again, "A.", "A flagged text.", "B.") == ["yes", None, "yes"] and len(copy.asked) == 3
        assert again.record()["without_a_usable_answer"] == {"refused": 1}
    with service(lambda body: (403, {"error": {"code": 403, "message": "Key limit exceeded (total limit)"}})) as copy:
        with pytest.raises(Stopped, match="Key limit exceeded"):
            ask(connect(tmp_path, copy.url), "C.")


def test_after_a_crash_no_later_line_is_lost(tmp_path):
    (tmp_path / "answers.jsonl").write_text('{"key": "cut o', encoding="utf-8")
    (tmp_path / "answers.spending.jsonl").write_text('{"usd": "0.5", "model": "m"}\n{"usd": "0.', encoding="utf-8")
    with service(lambda body: said('{"answer": "yes"}', cost=0.0001)) as copy:
        first = connect(tmp_path, copy.url)
        assert first.spent == Decimal("0.5") and ask(first, "A.") == ["yes"]
        again = connect(tmp_path, copy.url)
        assert again.spent == Decimal("0.5001") and ask(again, "A.") == ["yes"] and len(copy.asked) == 1


def test_a_later_run_counts_the_money_and_the_answers_of_the_earlier_one(tmp_path):
    with service(lambda body: said('{"answer": "no"}', cost=0.01)) as copy:
        assert ask(connect(tmp_path, copy.url, STRONG), "One.", "Two.") == ["no", "no"]
        again = connect(tmp_path, copy.url, STRONG)
        assert again.spent == Decimal("0.02") and ask(again, "One.", "Two.", "Three.") == ["no"] * 3
        assert len(copy.asked) == 3 and "0.01 dollars for 1 requests" in again.spending() and "0.03 of 1" in again.spending()
        with pytest.raises(ValueError, match="above 0 and at most 150"):
            connect(tmp_path, copy.url, limit=151)


def test_a_price_above_our_reservation_stops_the_run(tmp_path):
    with service(lambda body: said('{"answer": "yes"}', cost=0.01)) as copy:
        connection = connect(tmp_path, copy.url, limit=100)
        with pytest.raises(Stopped, match="more than the 0.000. that we expected at most"):
            ask(connection, *(f"Text {number}." for number in range(300)))
        assert len(copy.asked) <= 40  # those that were on their way


def test_an_unknown_price_counts_in_full(tmp_path):
    def without_usage(body):
        status, content = said('{"answer": "yes"}')
        return status, {name: value for name, value in content.items() if name != "usage"}

    with service(without_usage) as copy:
        connection = connect(tmp_path, copy.url, STRONG)
        ask(connection, "A text.")
        assert connection.spent > Decimal("0.04")  # 2 x the room of the answer at the listed price


# ---------------------------------------------------------------- answers and failures


def test_answers_that_cannot_be_used_are_counted_and_not_asked_again(tmp_path):
    answers = {"cut": said('{"answer": "y', end="length"), "refused": said(None, end="content_filter", refusal="No."), "other": said('{"answer": "yes", "more": 1}'),
               "words": said("Yes, it is."), "good": said('{"answer": "yes"}')}
    with service(lambda body: answers[body["messages"][1]["content"]]) as copy:
        connection = connect(tmp_path, copy.url)
        assert ask(connection, *answers) == [None, None, None, None, "yes"]
        assert ask(connect(tmp_path, copy.url), *answers) == [None, None, None, None, "yes"] and len(copy.asked) == 5
        assert connection.record() == {"provider": "openrouter", "model": "maker/small-1", "answers_used": 5, "answered_by": ["maker/small-1-dated at Example host"],
                                       "without_a_usable_answer": {"bad form": 2, "cut off": 1, "refused": 1}}


def test_a_busy_service_is_asked_again_and_a_refused_key_is_not(tmp_path):
    turns = iter([(429, {"error": {"code": 429, "message": "busy"}}), (200, {"error": {"code": 502, "message": "down"}}), said('{"answer": "yes"}')])
    with service(lambda body: next(turns)) as copy:
        assert ask(connect(tmp_path, copy.url), "A text.") == ["yes"] and len(copy.asked) == 3
    with service(lambda body: (401, {"error": {"code": 401, "message": "no"}})) as copy:
        connection = connect(tmp_path, copy.url)
        with pytest.raises(Stopped, match="does not accept the key"):
            ask(connection, "Another text.")
        assert len(copy.asked) == 1 and connection.spent < Decimal("0.01")


def test_a_lost_connection_stops_the_run_and_counts_in_full(tmp_path, monkeypatch):
    monkeypatch.setattr("evaluator.openrouter.ATTEMPTS", 2)
    def broken(body):
        raise ConnectionAbortedError

    with service(broken) as copy:
        connection = connect(tmp_path, copy.url, STRONG, limit=5)
        with pytest.raises(Stopped, match="does not answer at the moment"):
            ask(connection, "A text.")
        assert len(copy.asked) == 2 and connection.counts == {"error None": 2} and connection.spent > 0 and not connection.answers


# ---------------------------------------------------------------- what is sent


def test_a_question_that_never_left_the_computer_costs_nothing(tmp_path, monkeypatch):
    """Without this, a short internet failure would use up the limit on paper."""
    monkeypatch.setattr("evaluator.openrouter.ATTEMPTS", 2)
    with service(lambda body: said('{"answer": "yes"}')) as copy:
        closed = copy.url
    connection = connect(tmp_path, closed)
    with pytest.raises(Stopped, match="does not answer"):
        ask(connection, "A text.")
    assert connection.spent == 0 and connection.counts == {"not sent": 2} and "for 0 requests" in connection.spending()


def test_only_settings_that_the_model_lists_are_sent():
    small, strong = Model(SMALL), Model(STRONG)
    first = request_body(small, "text", "task", YES_NO, 20, {"temperature": 0.7, "seed": 3})
    assert (first["temperature"], first["seed"], "reasoning" in first, first["max_tokens"]) == (0.7, 3, False, 90)
    second = request_body(strong, "text", "task", YES_NO, 20, {"temperature": 0.7, "seed": 3})
    assert "temperature" not in second and "seed" not in second and second["reasoning"] == {"effort": "low"} and second["max_tokens"] > 4000
    assert second["provider"] == {"require_parameters": True, "data_collection": "deny", "max_price": {"prompt": 4.0, "completion": 20.0}}
    assert (small.label, strong.label) == ("maker/small-1", "maker/strong-1@low")
    assert Model(STRONG, "none").effort == "low"  # the lowest that this model offers


def test_the_form_keeps_its_meaning_for_every_provider():
    schema = {"type": "object", "additionalProperties": False, "required": ["A and B", "number"], "properties": {
        "A and B": {"enum": ["yes", "no"]}, "number": {"type": "integer", "minimum": 1, "maximum": 3}}}
    form, names = wire_schema(schema)
    assert form["properties"] == {"A_and_B": {"enum": ["yes", "no"], "type": "string"}, "number": {"type": "integer", "enum": [1, 2, 3]}}
    assert form["required"] == ["A_and_B", "number"] and names["A_and_B"] == "A and B"
    _, payload = said('{"A_and_B": "yes", "number": 2}')
    assert json.loads(read_answer(payload, schema)[0]) == {"A and B": "yes", "number": 2}


def test_models_that_cannot_work_are_refused(tmp_path):
    with service(None, listed=[SMALL, {**SMALL, "id": "maker/free-form", "supported_parameters": ["temperature"]},
                               {**SMALL, "id": "maker/router", "pricing": {"prompt": "-1", "completion": "-1"}}]) as copy:
        assert find_model("maker/small-1", url=copy.url).label == "maker/small-1"
        with pytest.raises(ValueError, match="fixed form"):
            find_model("maker/free-form", url=copy.url)
        with pytest.raises(ValueError, match="no fixed price"):
            find_model("maker/router", url=copy.url)
        with pytest.raises(ValueError, match="From the same maker: maker/free-form"):
            find_model("maker/smal-1", url=copy.url)
    with pytest.raises(ValueError, match="as OpenRouter does"):
        find_model("qwen2.5:7b-instruct")


# ---------------------------------------------------------------- the readers of the project


def test_every_check_of_a_reader_stays(tmp_path):
    """The model invents a quote. The reply reader refuses it, whoever answered."""
    reply = "Your shipment BKG000123456 has arrived at the port."

    def claims(body):
        quote = "It sank." if "invents" in body["model"] else "has arrived at the port"
        return said(json.dumps({"status_claims": [{"status": "arrived", "subject": "shipment", "quote": quote, "reference": None}],
                                "action_claims": [], "state": "extracted"}))

    with service(claims) as copy:
        good = connect(tmp_path, copy.url)
        assert good.in_rounds(lambda: good.reader(OllamaClaimReader)(reply)).status_claims[0].status == "arrived"
        bad = connect(tmp_path, copy.url, {**SMALL, "id": "maker/invents-1"})
        assert bad.in_rounds(lambda: bad.reader(OllamaClaimReader)(reply)).state == "needs_review"
        assert [one["body"]["model"] for one in copy.asked] == ["maker/small-1", "maker/invents-1"]


def test_all_readers_take_the_connection_and_say_so(tmp_path):
    with service(None) as copy:
        connection = connect(tmp_path, copy.url)
        for reader_class in (OllamaClaimReader, CauseReader, RankingReader):
            reader = connection.reader(reader_class, setup=get_field())
            assert isinstance(reader, reader_class) and reader.check_ready() is None
            record = reader.run_record()
            assert (record["provider"], record["model"], record["answers_used"]) == ("openrouter", "maker/small-1", 0) and "max_reads" not in record
            with pytest.raises(RuntimeError, match="never asks the local model"):
                reader._post("chat", {})
        assert copy.asked == []


def test_a_local_reader_still_refuses_the_name_of_a_hosted_model():
    with pytest.raises(ValueError, match="installed local Ollama model"):
        OllamaClaimReader("maker/small-1")
