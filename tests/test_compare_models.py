"""The comparison of hosted models with the local one. The service is a small copy on this computer."""

from functools import partial
import json

import pytest

from evaluator import openrouter
from test_openrouter import SECRET, SMALL, STRONG, said, service
from validation import compare_models


def fill(node, kinds, pick):
    """An answer that follows the form. ``pick`` chooses from a list."""
    if "$ref" in node:
        return fill(kinds[node["$ref"].split("/")[-1]], kinds, pick)
    if "enum" in node:
        return pick(node["enum"])
    if node.get("type") == "object":
        return {name: fill(value, kinds, pick) for name, value in node["properties"].items()}
    return {"array": [], "string": "", "integer": 1}.get(node.get("type"))


def first_choice(body):
    form = body["response_format"]["json_schema"]["schema"]
    return said(json.dumps(fill(form, form.get("$defs", {}), lambda listed: listed[0])), cost=0.0001)


@pytest.fixture
def command(monkeypatch, tmp_path):
    def run(copy, *arguments, key=SECRET):
        monkeypatch.setattr(compare_models, "find_model", partial(openrouter.find_model, url=copy.url))
        monkeypatch.setattr(compare_models, "OpenRouter", partial(openrouter.OpenRouter, url=copy.url, wait=lambda seconds: None))
        monkeypatch.setenv(openrouter.KEY, key) if key else monkeypatch.delenv(openrouter.KEY, raising=False)
        return compare_models.main(["--out", str(tmp_path / "out"), "--models", *arguments])
    return run


def test_without_a_limit_only_the_cost_is_shown(command, tmp_path, capsys):
    with service(None) as copy:
        assert command(copy, "maker/small-1", "maker/strong-1", key=None) == 0
        assert copy.asked == [] and not (tmp_path / "out").exists()
    shown = capsys.readouterr().out
    assert "Nothing was sent" in shown and "maker/strong-1@low: " in shown and "maker/small-1: about" in shown


def test_the_short_tests_of_two_models_share_one_limit_and_are_never_paid_twice(command, tmp_path, capsys):
    arguments = ["maker/small-1", "maker/strong-1", "--parts", "causes", "prices", "--spend-up-to", "5"]
    with service(first_choice) as copy:
        assert command(copy, *arguments) == 0
        asked = len(copy.asked)
        assert {one["body"]["model"] for one in copy.asked} == {"maker/small-1", "maker/strong-1"}
        assert command(copy, *arguments) == 0 and len(copy.asked) == asked  # everything was kept
    results = json.loads((tmp_path / "out" / "comparison.json").read_text(encoding="utf-8"))
    assert [one["model"] for one in results] == ["maker/small-1", "maker/strong-1@low"] and sum(results[0]["prices"].values()) == 61
    text = (tmp_path / "out" / "comparison.md").read_text(encoding="utf-8")
    assert "| Reader | causes | prices |" in text and text.count("dollars for") == 2 and SECRET not in text + capsys.readouterr().out


def test_the_limit_ends_the_comparison_and_keeps_the_answers(command, tmp_path, capsys):
    with service(lambda body: (first_choice(body)[0], {**first_choice(body)[1], "usage": {"cost": 0.0005}})) as copy:
        assert command(copy, "maker/small-1", "maker/strong-1", "--parts", "prices", "--spend-up-to", "0.03") == 1
        assert 30 <= len(copy.asked) <= 60
    assert "limit of 0.03 dollars is reached" in capsys.readouterr().out
    assert len((tmp_path / "out" / "answers.jsonl").read_text(encoding="utf-8").splitlines()) == len(copy.asked)


def test_only_a_company_that_our_generator_made_may_be_read(tmp_path):
    class Connection:
        generated = allowed = False

    source, key = tmp_path / compare_models.LEVEL / "crm", tmp_path / "crm" / "ground_truth"
    source.mkdir(parents=True)
    (source / "Case.csv").write_text("Id,ParentId\nC1,\nC2,\nC3,C1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a company that our generator made"):
        compare_models.allow_invented(Connection, tmp_path)
    key.mkdir(parents=True)
    (key / "enquiries.csv").write_text("case_id\nC1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Only the local model may read it"):
        compare_models.allow_invented(Connection, tmp_path)
    assert not Connection.allowed
    (key / "enquiries.csv").write_text("case_id\nC1\nC2\n", encoding="utf-8")
    compare_models.allow_invented(Connection, tmp_path)
    assert Connection.allowed and Connection.generated


def _read(wrong=0, **cases):
    return {"wrong_status": wrong, "wrong_time": 0, "cases": {case: list(both) for case, both in cases.items()}}


def test_the_marks_count_only_what_a_better_reader_can_repair():
    local = _read(2, a=("unknown", "solved"), b=("unknown", "failed"), c=("unknown", "solved"), d=("failed", "solved"), e=("failed", "solved"), f=("solved", "solved"))
    perfect = _read(a=("solved", "solved"), b=("failed", "failed"), c=("unknown", "solved"), d=("solved", "solved"), e=("failed", "solved"), f=("solved", "solved"))
    model = _read(3, a=("solved", "solved"), b=("unknown", "failed"), c=("unknown", "solved"), d=("solved", "solved"), e=("failed", "solved"), f=("unknown", "solved"))
    assert [(number, met) for _, number, met in compare_models.marks(local, perfect, model)] == [("1 of 2", False), ("3 against 2", False), ("1 of 1", True)]
    assert all(met for *_, met in compare_models.marks(local, perfect, {**perfect, "wrong_status": 0}))
