"""Replies longer than the reader input cap are read up to a boundary, never skipped whole."""

from pathlib import Path

from evaluator.claim_checks import review_claims
from evaluator.claim_reader import MAX_MESSAGE_CHARS, EtaReading, ReplyClaims, StatusClaim, read_span_end
from evaluator.exports import load_exports
from evaluator.hosted_readers import hosted_reader_for_exports
from evaluator.replies import interpret_exchange


PROJECT = Path(__file__).resolve().parents[1]
S28 = PROJECT / "datagen" / "datasets" / "scenarios" / "S28" / "exports"
KEYS = {"OPENAI_API_KEY": "sk-test-secret-openai", "ANTHROPIC_API_KEY": "sk-ant-test-secret"}
FILLER = "We are checking the details for you. "
READ_CLAIM = "Your vessel has departed."
UNREAD_CLAIM = "The container was discharged."


def long_reply():
    message = READ_CLAIM + " " + FILLER * 170 + UNREAD_CLAIM
    assert len(message) > MAX_MESSAGE_CHARS
    return message


class FakeReader:
    def __init__(self, claims):
        self.claims = claims
        self.seen = []

    def __call__(self, message):
        self.seen.append(message)
        return ReplyClaims(status_claims=tuple(self.claims))


def review(reader, message):
    return review_claims(reader, None, None, None, {}, {"message_text": message}, None, {}, (), ())


def test_span_ends_at_a_sentence_boundary_within_the_cap():
    message = long_reply()
    end = read_span_end(message)
    assert 0 < end <= MAX_MESSAGE_CHARS
    assert message[:end].endswith("for you.") and message[end].isspace()
    assert read_span_end("Short reply.") == len("Short reply.")


def test_span_never_cuts_inside_a_quotation_and_falls_back_to_clauses():
    quoted = "Status noted. The log says “" + "the box moved. " * 500 + "” End."
    end = read_span_end(quoted)
    assert quoted[:end] == "Status noted."
    clauses = "first part, " + "x" * (MAX_MESSAGE_CHARS + 10)
    assert clauses[:read_span_end(clauses)] == "first part,"
    assert read_span_end("x" * (MAX_MESSAGE_CHARS + 1)) == 0


def test_long_reply_reads_the_capped_part_and_keeps_the_rest_in_review():
    message = long_reply()
    claims = [StatusClaim(status="departed", subject="vessel", quote=READ_CLAIM),
              StatusClaim(status="discharged", subject="container", quote=UNREAD_CLAIM)]
    reader = FakeReader(claims)
    result = review(reader, message)
    end = read_span_end(message)
    assert reader.seen == [message[:end]]  # one model call, on the read part only
    assert result["state"] == "needs_review"
    assert result["read_span"] == {"read_chars": [0, end], "unread_chars": [end, len(message)]}
    assert [f["quote"] for f in result["findings"]] == [READ_CLAIM]
    assert set(result["review_reasons"]) == {"quote_outside_read_span", "unread_text"}


def test_reply_within_the_cap_is_read_whole_without_a_span():
    reader = FakeReader([StatusClaim(status="departed", subject="vessel", quote=READ_CLAIM)])
    result = review(reader, READ_CLAIM)
    assert reader.seen == [READ_CLAIM] and result["state"] == "extracted" and "read_span" not in result


def test_reply_without_a_boundary_goes_to_review_without_a_call():
    reader = FakeReader([])
    message = "x" * (MAX_MESSAGE_CHARS + 1)
    result = review(reader, message)
    assert reader.seen == [] and result["state"] == "needs_review"
    assert result["read_span"] == {"read_chars": [0, 0], "unread_chars": [0, len(message)]}


class FakeEtaReader:
    def __init__(self, reading):
        self.reading = reading
        self.seen = []

    def interpret_eta(self, question, message):
        self.seen.append((question, message))
        return self.reading


def test_eta_reading_uses_the_read_part_and_cannot_declare_an_omission():
    question = "When will the vessel arrive?"
    message = "It is expected in Rotterdam on 16 March at 11:00 UTC. " + FILLER * 170
    provided = EtaReading(intent="arrival_time", response="provided", request_quote=question,
                          reply_quote="It is expected in Rotterdam on 16 March at 11:00 UTC.")
    reader = FakeEtaReader(provided)
    reading, span = interpret_exchange(reader, question, message)
    assert reading == provided and span["unread_chars"][1] == len(message)
    assert len(question) + len(reader.seen[0][1]) <= MAX_MESSAGE_CHARS
    omitted = EtaReading(intent="arrival_time", response="omitted", request_quote=question,
                         reply_quote="We are checking the details for you.")
    reading, _ = interpret_exchange(FakeEtaReader(omitted), question, message)
    assert reading.state == "needs_review"


def test_hosted_guard_accepts_only_an_exact_prefix_of_a_reviewed_reply():
    reader = hosted_reader_for_exports(S28, "openai", allow_billable=True, environ=KEYS)
    replies = [row["message_text"] for row in load_exports(S28).tables["responses"]
               if len(row.get("message_text") or "") > 20]
    reply = replies[0]
    assert reader._within_reviewed_snapshot((reply,))
    assert reader._within_reviewed_snapshot((reply[:15],))
    assert not reader._within_reviewed_snapshot((reply[:15] + "!",))
    assert not reader._within_reviewed_snapshot((reply[1:15],))
    assert not reader._within_reviewed_snapshot(("",))
    assert not reader._within_reviewed_snapshot(("Unreviewed question?", reply[:15]))
