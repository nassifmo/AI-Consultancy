"""The one-command run with a hosted model: our synthetic data only. The service is a small copy on this computer."""

from functools import partial
import json

import pytest

from evaluator import openrouter
from evaluator.__main__ import main
from evaluator.recommend import recommend
from test_compare_models import first_choice
from test_openrouter import SECRET, connect, service
from test_recommend import CRITERIA, DEMO, TODAY


@pytest.fixture
def command(monkeypatch, tmp_path):
    def run(copy, *arguments):
        monkeypatch.setattr(openrouter, "find_model", partial(openrouter.find_model, url=copy.url))
        monkeypatch.setattr(openrouter, "OpenRouter", partial(openrouter.OpenRouter, url=copy.url))
        monkeypatch.setenv(openrouter.KEY, SECRET)
        monkeypatch.setattr("sys.argv", ["evaluator", "--exports", str(DEMO), "--criteria", str(CRITERIA), "--recommend", "--today", TODAY,
                                         "--output-dir", str(tmp_path / "runs"), "--store", str(tmp_path / "store"), *arguments])
        return main()
    return run


def test_all_six_components_with_a_hosted_model_and_a_second_run_for_nothing(command, tmp_path, capsys):
    arguments = ["--hosted-model", "maker/small-1", "--spend-up-to", "5"]
    with service(first_choice) as copy:
        assert command(copy, *arguments) == 0
        asked, first = len(copy.asked), capsys.readouterr()
        assert command(copy, *arguments) == 0 and len(copy.asked) == asked > 1_000
    folders = list((tmp_path / "runs").glob("recommendation-*"))
    assert len(folders) == 1  # the same answers give the same result, to the byte
    page = (folders[0] / "index.html").read_text(encoding="utf-8")
    assert "The hosted model maker/small-1 read the messages. This is allowed for synthetic data only." in page
    assert f"for {asked:,} requests to maker/small-1 in this run" in first.err and "0.00 dollars for 0 requests" in capsys.readouterr().err
    assert SECRET not in page + first.out + first.err
    run = next((tmp_path / "runs").glob("run-*")) / "analysis.json"
    assert json.loads(run.read_text(encoding="utf-8"))["run_provenance"]["claim_extraction"]["provider"] == "openrouter"


@pytest.mark.parametrize("arguments, message", [
    (["--hosted-model", "maker/small-1"], "nothing is asked without a limit"),
    (["--hosted-model", "maker/small-1", "--spend-up-to", "5", "--ollama-model", "qwen2.5:7b-instruct"], "Choose either"),
    (["--hosted-model", "maker/small-1", "--spend-up-to", "5000"], "at most 150 dollars"),
])
def test_the_command_refuses_unclear_orders(command, capsys, arguments, message):
    with service(None) as copy, pytest.raises(SystemExit):
        command(copy, *arguments)
    assert message in capsys.readouterr().err and copy.asked == []


def test_the_document_of_a_company_is_not_sent(tmp_path):
    """Even beside our own data: its price sentences would leave the computer."""
    document = tmp_path / "criteria.yaml"
    document.write_text(CRITERIA.read_text(encoding="utf-8").replace("delay_hours: 24", "delay_hours: 30"), encoding="utf-8")
    assert document.read_text(encoding="utf-8") != CRITERIA.read_text(encoding="utf-8")
    with service(first_choice) as copy:
        connection = connect(tmp_path, copy.url, allow=False)
        with pytest.raises(ValueError, match="only our example criteria documents"):
            recommend(DEMO, document, today=TODAY, output_dir=tmp_path / "runs", hosted=connection,
                      base_policy=json.loads((DEMO.parents[4] / "evaluator" / "policy.json").read_text(encoding="utf-8")))
        assert copy.asked == []
