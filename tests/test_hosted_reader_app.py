"""Streamlit hosted-reader controls with a mocked transport. No network use."""

import json
import os
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


ROOT = Path(__file__).resolve().parents[1]


def _run(env, post):
    environ = {key: value for key, value in os.environ.items()
               if key not in {"OPENAI_API_KEY", "ANTHROPIC_API_KEY"}}
    environ.update(env)
    with patch.dict(os.environ, environ, clear=True), patch("requests.Session.post", post):
        app = AppTest.from_file(ROOT / "app.py", default_timeout=20).run()
        app.selectbox(key="shipment_source").select("S28 · Vessel status and ETA")
        app.checkbox(key="shipment_hosted_reader").check()
        app.selectbox(key="shipment_hosted_provider").select("anthropic")
        next(button for button in app.button if button.label == "Run evaluation").click().run()
    return app


class _Reply:
    def __init__(self, content):
        self.status_code = 200
        self.body = json.dumps({"type": "message", "role": "assistant", "stop_reason": "end_turn",
                                "content": [{"type": "text", "text": json.dumps(content)}],
                                "usage": {"input_tokens": 900, "output_tokens": 120}}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def iter_content(self, *, chunk_size):
        yield self.body


def test_missing_key_stops_before_any_request():
    calls = []
    app = _run({}, lambda *args, **kwargs: calls.append(args) or (_ for _ in ()).throw(AssertionError))
    assert not app.exception and calls == []
    assert any("ANTHROPIC_API_KEY" in item.value for item in app.error)
    assert "shipment_analysis" not in app.session_state


def test_hosted_reader_runs_on_a_synthetic_demo_and_records_spend():
    calls = []

    def post(session, url, **kwargs):
        calls.append(url)
        text = kwargs["json"]["messages"][0]["content"]
        if "customer_question" in text:
            return _Reply({"state": "classified", "intent": "unknown", "response": "unknown",
                           "request_quote": None, "reply_quote": None})
        return _Reply({"status_claims": [], "action_claims": [], "state": "extracted"})

    app = _run({"ANTHROPIC_API_KEY": "sk-ant-test-secret"}, post)
    assert not app.exception
    assert calls and set(calls) == {"https://api.anthropic.com/v1/messages"}
    result, _, _ = app.session_state["shipment_analysis"]
    extraction = result["run_provenance"]["claim_extraction"]
    assert extraction["provider"] == "anthropic" and extraction["model"] == "claude-haiku-5-5"
    assert extraction["run_record"]["metered_requests"] == len(calls)
    assert any("Hosted calls" in item.value for item in app.caption)
    assert "sk-ant-test-secret" not in json.dumps(result)
