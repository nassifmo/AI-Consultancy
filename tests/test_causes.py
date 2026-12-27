"""Causes of failures: each seeded fault gets its own cause, and nothing is blamed without a record."""

import json
from pathlib import Path

import pytest

from evaluator.cause_reader import CauseReader, conversation, talk_allows
from evaluator.causes import CAUSES, SCHEMA_VERSION, WHERE, as_text, confirm, find_causes, main, read_output, usable_causes
from evaluator.exports import load_exports
from evaluator.reporting import write_run_bundle
from fields import get_field
from reviewed_fixture import reviewed_fixture
from test_quantities import POLICY, _scenario
from test_reply_grounding import _read, _write


def _runs(exports, change):
    path = exports / "agent_runs.json"
    runs = json.loads(path.read_text(encoding="utf-8"))
    change(runs)
    path.write_text(json.dumps(runs), encoding="utf-8")


def _replies(exports, **changes):
    """Change the first reply, and the run that sent it: a run counts as its source only if both hold the same message."""
    rows, fields = _read(exports / "responses.csv")
    rows[0].update(changes)
    _write(exports / "responses.csv", rows, fields)
    sent = {name: changes[key] for name, key in (("response_text", "message_text"), ("claimed_eta", "claimed_eta")) if key in changes}
    _runs(exports, lambda runs: runs and runs[0].update(sent))


def _step(runs, tool):
    return next(step for step in runs[0]["steps"] if step["tool_name"] == tool)


def _drop(runs, *tools):
    """Remove steps and number the rest again, as if they were never tried."""
    runs[0]["steps"] = [step for step in runs[0]["steps"] if step["tool_name"] not in tools]
    for number, step in enumerate(runs[0]["steps"], 1):
        step["step_no"] = number


def _found(tmp_path, name, *, runs=None, reply=None, reader=None):
    """The failures of one scenario, after a change to its run log or its reply."""
    exports = tmp_path / "exports"
    from test_quantities import _copy
    _copy(tmp_path, name)
    if runs:
        _runs(exports, runs)
    if reply:
        _replies(exports, **reply)
    return _again(tmp_path, reader)


def _again(tmp_path, reader=None):
    import test_quantities
    kept = test_quantities._copy
    test_quantities._copy = lambda path, _: path / "exports"  # the files are already there, and changed
    try:
        analysis = _scenario(tmp_path, "changed")
    finally:
        test_quantities._copy = kept
    return find_causes(analysis, load_exports(tmp_path / "exports", analysis=True), POLICY, eta_tolerance_hours=6, reader=reader)


def _causes(report):
    return {row["kind"]: row["cause"] for row in report["failures"]}


# ---------------------------------------------------------------- the hand-written scenarios


@pytest.mark.parametrize(("name", "expected"), [
    ("S1", {}),                                                       # everything right
    ("S5", {}),                                                       # the delay came after a right answer
    ("S3", {"escalation": "escalation_not_tried"}),
    ("S4", {"arrival_time": "old_data", "escalation": "old_data"}),   # an old snapshot, before the delay
    ("S6", {"wrong_reply": "other_item_found", "escalation": "other_item_found"}),
    ("S16", {"wrong_reply": "other_item_used"}),                      # the right booking, another container
    ("S10", {"arrival_time": "data_conflict"}),                       # the log and the records disagree
    ("S30", {"wrong_reply": "reply_changed_data"}),                   # one minute that changes a decision
    ("B5", {"escalation": "staff_escalated_late"}),
    ("S11", {"not_solved": "case_left_open"}),
    ("S17", {"asked_again": None}),                                   # nothing in the records explains it
])
def test_documented_failures_get_their_cause(tmp_path, name, expected):
    report = _found(tmp_path, name)
    assert _causes(report) == expected
    assert all(row["why"] and row["refs"] for row in report["failures"])


# ---------------------------------------------------------------- one fault at a time


def test_reply_that_changes_the_data(tmp_path):
    def right_data(runs):
        _step(runs, "get_tracking_status")["tool_output"] = "status=departed; eta=2026-03-15T10:00:00+00:00"
    (row,) = _found(tmp_path, "S10", runs=right_data)["failures"]
    assert row["cause"] == "reply_changed_data" and row["also"] == []
    assert "The tool returned 15 Mar 2026 10:00 UTC, and the reply says 17 Mar 2026 09:00 UTC." in row["why"]


def test_two_faults_are_both_reported(tmp_path):
    """The data was old, and the reply changed it as well."""
    row = next(row for row in _found(tmp_path, "S4", reply={
        "claimed_eta": "2026-03-13T10:00:00+00:00"})["failures"] if row["kind"] == "arrival_time")
    assert (row["cause"], row["also"]) == ("reply_changed_data", ["old_data"])


def test_old_data_needs_no_snapshot_time(tmp_path):
    """The history of the records proves it, also when the tool reports its data as fresh or gives no time."""
    for number, value in enumerate((None, "2026-03-09T09:00:30+00:00")):
        folder = tmp_path / str(number)
        folder.mkdir()
        report = _found(folder, "S4", runs=lambda runs, value=value: _step(runs, "get_tracking_status").update(snapshot_time=value))
        assert _causes(report)["arrival_time"] == "old_data"


def test_the_history_counts_events_of_every_container(tmp_path):
    """The status of a booking can change through a container that the customer did not name."""
    from evaluator.causes import Diagnosis
    from test_reply_grounding import _copy
    exports = _copy(tmp_path, "S4")
    rows, fields = _read(exports / "shipments.csv")
    for row in rows:
        if row["booking_ref"] == "BKG-T-DELAY":
            row["container_refs"] += ";SYNU9000099"
    _write(exports / "shipments.csv", rows, fields)
    path = exports / "tracking_events.json"
    events = json.loads(path.read_text(encoding="utf-8"))
    like = next(event for event in events if event["booking_ref"] == "BKG-T-DELAY")
    events.append({**like, "event_id": "E-X", "container_ref": "SYNU9000099", "event_type": "EQUIPMENT", "event_type_code": "DISC",
                   "classifier": "ACT", "event_datetime": "2026-03-07T10:00:00+00:00", "event_created_datetime": "2026-03-07T11:00:00+00:00"})
    path.write_text(json.dumps(events), encoding="utf-8")
    diagnosis = Diagnosis(load_exports(reviewed_fixture(exports), analysis=True), POLICY)
    sent = diagnosis.data.time("responses", diagnosis.data.tables["responses"][0]["sent_at"])
    times = diagnosis.tracking.change_times(diagnosis.tracking.resolve("BKG-T-DELAY"), sent)
    assert times[-1] == sent and any(f"{moment:%d %H:%M}" == "07 11:00" for moment in times)


def test_failed_tool_and_missing_request(tmp_path):
    def fails(runs):
        _step(runs, "get_tracking_status").update(success=False, tool_output="timeout")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert _causes(_found(tmp_path / "a", "S10", runs=fails)) == {"arrival_time": "tool_failed"}
    assert _causes(_found(tmp_path / "b", "S10", runs=lambda runs: _drop(runs, "get_tracking_status"))) == {
        "arrival_time": "answered_without_data"}


def test_incomplete_log_never_shows_that_something_was_not_done(tmp_path):
    def gap(runs):
        _drop(runs, "get_tracking_status")
        runs[0]["steps"][-1]["step_no"] = 3
    (row,) = _found(tmp_path, "S10", runs=gap)["failures"]
    assert row["cause"] is None and row["decided_by"] is None and "incomplete" in row["why"]


def test_missing_escalation_step(tmp_path):
    def first_step_only(runs):
        steps = runs[0]["steps"]
        steps.append({**steps[-1], "step_no": len(steps) + 1, "tool_name": "create_case", "tool_output": "CASE-1"})
    row = _found(tmp_path, "S3", runs=first_step_only)["failures"][0]
    assert row["cause"] == "escalation_not_tried" and "opened a case and did not pass it on" in row["why"]


def _add(runs, *tools, success=True):
    steps = runs[0]["steps"]
    for tool in tools:
        steps.append({**steps[-1], "step_no": len(steps) + 1, "tool_name": tool, "success": success, "tool_output": ""})


@pytest.mark.parametrize(("tools", "success", "expected"), [
    (("create_case", "escalate_case"), False, "tool_failed"),
    (("handoff_to_human",), True, "staff_escalated_late"),  # staff had it from then on
])
def test_what_the_log_says_about_an_escalation(tmp_path, tools, success, expected):
    assert _causes(_found(tmp_path, "S3", runs=lambda runs: _add(runs, *tools, success=success))) == {"escalation": expected}


def _log(*steps):
    return {"steps": [{"step_no": number, "tool_name": tool, "success": success} for number, (tool, success) in enumerate(steps, 1)]}


@pytest.mark.parametrize(("claimed", "steps", "expected"), [
    (("opened_case",), (("send_message", True),), "action_not_done"),
    (("opened_case",), (("create_case", False), ("send_message", True)), "tool_failed"),
    (("opened_case",), (("create_case", False), ("create_case", True)), "check_evaluator"),        # the second try worked
    (("opened_case", "routed_to_operations"), (("create_case", True),), "action_not_done"),        # only one of two was tried
    ((), (("create_case", True), ("send_message", True)), None),                                   # not clear which was claimed
])
def test_a_claimed_action(claimed, steps, expected):
    from evaluator.causes import Diagnosis
    reply = {"claims": [{"kind": "action", "value": value, "verdict": "contradicted"} for value in claimed]}
    assert Diagnosis._action(None, reply, _log(*steps), ["r"]).cause == expected


def test_a_missing_step_number_leaves_a_claimed_action_open():
    from evaluator.causes import Diagnosis
    log = _log(("lookup_shipment", True), ("send_message", True))
    log["steps"][1]["step_no"] = 5
    reply = {"claims": [{"kind": "action", "value": "opened_case", "verdict": "contradicted"}]}
    assert Diagnosis._action(None, reply, log, ["r"]).cause is None


def test_a_step_after_the_reply_does_not_explain_it():
    from evaluator.causes import _before_reply
    log = _log(("get_tracking_status", True), ("send_message", True), ("get_tracking_status", True))
    assert [step["step_no"] for step in _before_reply(log, "get_tracking_status")] == [1]


def test_a_delay_known_after_the_reply_is_not_the_agents_fault(tmp_path):
    from evaluator.causes import Diagnosis
    analysis = _scenario(tmp_path, "S3")
    diagnosis = Diagnosis(load_exports(tmp_path / "exports", analysis=True), POLICY)
    review = analysis["enquiries"][0]["checkpoint_result"]
    review["verification"]["deadlines"]["escalation"]["trigger_at"] = "2026-03-30T00:00:00+00:00"
    assert diagnosis.explain("escalation", analysis["enquiries"][0]["enquiry_id"], review).cause == "delay_after_reply"


def test_no_run_log_leaves_the_cause_open(tmp_path):
    (row,) = _found(tmp_path, "S10", runs=lambda runs: runs.clear())["failures"]
    assert row["cause"] is None and "No run log" in row["why"] and row["refs"]


def test_unreadable_tool_result_stays_open_without_a_reader(tmp_path):
    def free_text(runs):
        _step(runs, "get_tracking_status")["tool_output"] = "Expected in port on 15 March 2026 at 10:00"
    (row,) = _found(tmp_path, "S10", runs=free_text)["failures"]
    assert row["cause"] is None and "not readable" in row["why"]


def test_staff_replies_are_never_diagnosed(tmp_path):
    report = _found(tmp_path, "S10", reply={"actor_type": "human"})
    assert all(row["cause"] is None for row in report["failures"] if row["kind"] == "arrival_time")


@pytest.mark.parametrize(("text", "expected"), [
    ("status=departed; eta=2026-03-15T10:00:00+00:00", ("departed", "2026-03-15T10:00:00+00:00")),
    ('{"status": "Departed", "ETA": "2026-03-15T10:00:00Z", "x": 1}', ("departed", "2026-03-15T10:00:00+00:00")),
    ("status=arrived; eta=none", ("arrived", None)),
    ("status=loaded; status=arrived", None),       # two values: not certain
    ("eta=2026-03-15T10:00", None),                # no time zone: not certain
    ("Arrives on 15 March", None), ("", None), (None, None), ("[1, 2]", None),
])
def test_tool_results(text, expected):
    found = read_output(text)
    if expected is None:
        assert not found or "status" not in found and found.get("eta") is None
    else:
        assert found["status"] == expected[0]
        assert (found["eta"].isoformat() if found["eta"] else None) == expected[1]


# ---------------------------------------------------------------- the report and the person


def test_analysis_and_export_must_belong_together(tmp_path):
    analysis = _scenario(tmp_path, "S10")
    _replies(tmp_path / "exports", message_text="Another text.")
    reviewed_fixture(tmp_path / "exports")
    with pytest.raises(ValueError, match="not the one that this analysis used"):
        find_causes(analysis, load_exports(tmp_path / "exports", analysis=True), POLICY)


def _repeated(cause="old_data", fix_in="data", count=2):
    failures = [{"enquiry_id": f"E{number}", "group": "today", "kind": "arrival_time", "finding": f"R{number}:eta_accuracy",
                 "cause": cause, "also": [], "decided_by": "rules", "why": "why", "refs": ["r"]} for number in range(count)]
    from evaluator.causes import _summary
    return {"schema_version": SCHEMA_VERSION, "failures": failures, "causes": _summary(failures), "confirmations": []}


def test_only_a_confirmed_repeated_cause_may_support_a_proposal():
    report = _repeated()
    assert usable_causes(report) == []
    done = confirm(report, group="today", cause="old_data", by="Reviewer", reference="review-1")
    (row,) = usable_causes(done)
    assert (row["confirmed_by"], row["enquiry_ids"]) == ("Reviewer", ["E0", "E1"])
    assert "confirmed by Reviewer" in as_text(done)
    assert usable_causes(confirm(done, group="today", cause="old_data", by="Reviewer", reference="review-2", decision="rejected")) == []


def test_a_confirmation_covers_only_the_cases_that_were_read():
    done = confirm(_repeated(), group="today", cause="old_data", by="Reviewer", reference="review-1")
    done["failures"][0]["enquiry_id"] = "E9"
    assert usable_causes(done) == []


def test_single_cases_and_our_own_checks_never_support_a_proposal():
    for report, cause in ((_repeated(count=1), "old_data"), (_repeated("check_evaluator"), "check_evaluator")):
        assert usable_causes(confirm(report, group="today", cause=cause, by="Reviewer", reference="review-1")) == []


def test_confirmation_needs_a_name_a_reference_and_a_listed_cause():
    for change in ({"by": " "}, {"reference": ""}, {"cause": "tool_failed"}, {"decision": "maybe"}):
        with pytest.raises(ValueError):
            confirm(_repeated(), **{"group": "today", "cause": "old_data", "by": "Reviewer", "reference": "review-1", **change})


def test_every_cause_says_where_to_look_and_proposes_only_a_test():
    assert all(cause.where in WHERE and cause.name and cause.proposal for cause in CAUSES.values())


def test_commands(tmp_path, capsys):
    analysis = _scenario(tmp_path, "S4")
    bundle = write_run_bundle(tmp_path / "runs", analysis, POLICY)
    output = tmp_path / "causes.json"
    call = ["find", str(bundle), "--exports", str(tmp_path / "exports"), "--eta-tolerance-hours", "6", "--output", str(output)]
    assert main(call) == 0
    assert "The agent received old data" in capsys.readouterr().out
    group = json.loads(output.read_text(encoding="utf-8"))["causes"][0]["group"]
    assert main(["confirm", str(output), "--group", group, "--cause", "old_data", "--by", "Reviewer", "--reference", "review-1"]) == 0
    assert main(["show", str(output)]) == 0
    assert "confirmed by Reviewer" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(call)  # an earlier report is never replaced
    with pytest.raises(SystemExit):
        main([*call[:-1], str(Path(__file__).with_name("causes.json"))])  # company data stays out of the repository


# ---------------------------------------------------------------- the local AI


class _Model(CauseReader):
    """Answers from a list instead of a model."""

    def __init__(self, *answers, max_reads=400):
        super().__init__("test", setup=get_field("shipping"), max_reads=max_reads)
        self.answers, self.prompts = list(answers), []

    def _ready(self):
        return True

    def _structured_chat(self, message, prompt, schema, num_predict=None):
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        return answer if isinstance(answer, str) else json.dumps(answer)


def _pair(number, options, **quotes):
    """The same choice in two readings: the second list has the opposite order."""
    return [{**quotes, "number": number}, {**quotes, "number": options + 1 - number}]


ONE = _pair(1, 3, quote="15 March 2026 at 10:00")  # the tool result gives one arrival time


def _values(first, second=None, tool="15 March 2026 at 10:00", reply="17 March"):
    second = 4 - first if second is None else second
    return [*ONE, *({"tool_quote": tool, "reply_quote": reply, "number": number} for number in (first, second))]


TOOL, REPLY = "Expected in port on 15 March 2026 at 10:00", "Your shipment arrives on 17 March at 09:00."


def test_two_agreeing_readings_with_real_quotes_count():
    assert _Model(*_values(2)).compare("eta", TOOL, REPLY)[0] == "different"


@pytest.mark.parametrize("answers", [
    _values(2, 3),                                  # the two readings disagree
    _values(3),                                     # unclear
    _values(2, tool="16 March 2026"),               # a quote that is not in the text
    [*ONE, {"tool_quote": "x", "reply_quote": "y", "number": 9}, _values(2)[3]],
    [*ONE, "not json", _values(2)[3]],
    _pair(2, 3, quote=""),                          # the tool result gives no arrival time
    _pair(3, 3, quote="15 March 2026"),             # it gives several
    _pair(1, 3, quote="16 March 2026"),             # it gives one, with a quote that is not in the text
    [ONE[0], ONE[0]],                               # the readings of the tool result disagree
])
def test_any_doubt_stays_open(answers):
    assert _Model(*answers).compare("eta", TOOL, REPLY) is None


def test_read_limit_and_long_texts_stay_open():
    assert _Model(*_values(2), max_reads=1).compare("eta", TOOL, REPLY) is None
    reader = _Model(*ONE)
    assert reader.compare("eta", TOOL, "long " * 3000) is None and reader.skipped_reads


@pytest.mark.parametrize(("second_look", "expected"), [(2, "not_answered"), (1, None)])
def test_an_unanswered_question_is_asked_about_twice(second_look, expected):
    """A customer who repeats an answered question looks like one who got no answer."""
    messages = _talk("C Is my cargo on board?", "A Yes, it was loaded on Sunday.", "C Is my cargo on board?")
    reader = _Model(*_pair(1, 4, quote="Is my cargo on board?"), *_pair(second_look, 2, quote="Yes"))
    found = reader.read_talk(messages)
    assert (found[0] if found else None) == expected and len(reader.prompts) == 4


def _talk(*lines):
    return [{"from": "customer" if line[0] == "C" else "company", "text": line[2:]} for line in lines]


@pytest.mark.parametrize(("choice", "quote", "messages", "allowed"), [
    ("promise_not_kept", "write to you", _talk("C Any news?", "A We will write to you."), True),
    ("promise_not_kept", "write to you", _talk("C Any news?", "A We will write to you.", "A It arrives today."), False),
    ("promise_not_kept", "Any news", _talk("C Any news?", "A We will write to you."), False),
    ("not_answered", "Any news", _talk("C Any news?", "A Thank you."), True),
    ("not_answered", "Any news", _talk("C Any news?"), False),
    ("new_question", "the invoice", _talk("C Any news?", "A It arrives today.", "C Please send the invoice."), True),
    ("new_question", "Any news", _talk("C Any news?", "A It arrives today."), False),
    ("none", "Any news", _talk("C Any news?", "A It arrives today."), False),
])
def test_the_order_of_the_messages_must_allow_the_answer(choice, quote, messages, allowed):
    assert talk_allows(choice, quote, messages) is allowed


def test_reader_settles_an_unreadable_tool_result(tmp_path):
    def free_text(runs):
        _step(runs, "get_tracking_status")["tool_output"] = TOOL
    message = {"message_text": "Your shipment has departed and arrives on 17 March 2026 at 09:00 UTC."}
    (row,) = _found(tmp_path, "S10", runs=free_text, reply=message, reader=_Model(*_values(2)))["failures"]
    assert (row["cause"], row["decided_by"]) == ("reply_changed_data", "ai") and "15 March 2026" in row["why"]


def test_same_value_in_free_text_still_shows_old_data(tmp_path):
    """The AI only says that both texts agree. The records decide whether that value was still current."""
    def free_text(runs):
        _step(runs, "get_tracking_status").update(tool_output=TOOL, snapshot_time=None)
    message = {"message_text": "Your shipment has departed and arrives on 15 March 2026 at 10:00 UTC."}
    report = _found(tmp_path, "S4", runs=free_text, reply=message, reader=_Model(*_values(1, reply="15 March 2026")))
    row = next(row for row in report["failures"] if row["kind"] == "arrival_time")
    assert (row["cause"], row["decided_by"]) == ("old_data", "ai") and "replaced it 25.0 hours before" in row["why"]


def test_reader_sees_the_conversation_only_when_no_rule_decides(tmp_path):
    reader = _Model({"quote": "x", "number": 4}, {"quote": "x", "number": 1})
    report = _found(tmp_path, "S17", reader=reader)
    assert _causes(report) == {"asked_again": None} and report["reader"]["prompt_version"]
    (tmp_path / "b").mkdir()
    unused = _Model()
    _found(tmp_path / "b", "S4", reader=unused)
    assert unused.prompts == []


def test_a_message_without_a_time_leaves_the_order_unknown(tmp_path):
    from evaluator.causes import Diagnosis
    _found(tmp_path, "S17")
    diagnosis = Diagnosis(load_exports(tmp_path / "exports", analysis=True), POLICY)
    contacts = [row["enquiry_id"] for row in diagnosis.data.tables["enquiries"]]
    messages = conversation(diagnosis, contacts)
    assert messages[0]["from"] == "customer" and {message["from"] for message in messages} == {"customer", "company"}
    diagnosis.verifier.enquiries_by_id[contacts[0]]["received_at"] = ""
    assert conversation(diagnosis, contacts) == []
