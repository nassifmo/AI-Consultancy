"""Exercise the Anthropic Messages adapter with a mocked transport. No live API is called."""

import json
from unittest.mock import patch

import pytest
import requests

from replay.anthropic_provider import (API_VERSION, MESSAGES_URL, AnthropicProvider, normalize, to_messages)
from replay.openai_provider import ProviderError
from replay.world import WORLD_TOOLS


KEY = "dummy-anthropic-key"
MODEL = "claude-haiku-5-5"
SYSTEM = "Use the local tool for status."
CASE = {"role": "user", "content": "Where is TEST-BKG-A?"}


def api_response(payload, *, status_code=200, request_id="req_anthropic42"):
    response = requests.Response()
    response.status_code = status_code
    response.headers["request-id"] = request_id
    response._content = json.dumps(payload).encode("utf-8")
    return response


def message(content, stop="end_turn", usage=None, **extra):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": MODEL, "content": content,
            "stop_reason": stop, "usage": usage if usage is not None else {"input_tokens": 40, "output_tokens": 9},
            **extra}


TOOL_USE = {"type": "tool_use", "id": "toolu_01", "name": "lookup_tracking",
            "input": {"reference": "TEST-BKG-A", "container_ref": None}}


def test_tool_round_trip_preserves_ids_order_and_request_shape():
    first = api_response(message([{"type": "text", "text": "Checking."}, TOOL_USE], stop="tool_use",
                                 usage={"input_tokens": 50, "output_tokens": 12,
                                        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 5,
                                        "service_tier": "standard"}))
    second = api_response(message([{"type": "text", "text": '{"reply":"ok"}'}]))
    provider = AnthropicProvider(KEY, timeout=13)
    with patch("replay.anthropic_provider.requests.post", side_effect=[first, second]) as post:
        turn = provider.turn(MODEL, SYSTEM, [CASE], WORLD_TOOLS, 800)
        result = {"type": "function_call_output", "call_id": "toolu_01", "output": '{"status":"ok"}'}
        final = provider.turn(MODEL, SYSTEM, [CASE, *turn["items"], result], WORLD_TOOLS, 800)
    assert turn["status"] == "completed" and turn["stop_reason"] == "tool_use"
    assert turn["items"] == [
        {"type": "message", "content": [{"type": "output_text", "text": "Checking."}]},
        {"type": "function_call", "call_id": "toolu_01", "name": "lookup_tracking",
         "arguments": '{"reference": "TEST-BKG-A", "container_ref": null}'},
    ]
    # Cache reads count toward input so the spend estimate never undercounts.
    assert turn["usage"] == {"input_tokens": 55, "output_tokens": 12}
    assert turn["service_tier"] == "standard" and turn["response_id"] == "msg_1"
    assert final["items"] == [{"type": "message", "content": [{"type": "output_text", "text": '{"reply":"ok"}'}]}]
    args, kwargs = post.call_args_list[1]
    assert args == (MESSAGES_URL,)
    assert kwargs["headers"]["x-api-key"] == KEY and kwargs["headers"]["anthropic-version"] == API_VERSION
    assert kwargs["timeout"] == (10, 13) and kwargs["allow_redirects"] is False
    body = kwargs["json"]
    assert body["model"] == MODEL and body["system"] == SYSTEM and body["max_tokens"] == 800
    assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert [tool["name"] for tool in body["tools"]] == [tool["name"] for tool in WORLD_TOOLS]
    assert body["tools"][0]["input_schema"] == WORLD_TOOLS[0]["parameters"]
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": CASE["content"]}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Checking."}, TOOL_USE]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_01", "content": '{"status":"ok"}'}]},
    ]


def test_multiple_tool_uses_group_into_one_assistant_turn_and_results_into_one_user_turn():
    calls = [{"type": "function_call", "call_id": f"toolu_{i}", "name": "lookup_tracking",
              "arguments": json.dumps({"reference": f"TEST-BKG-{i}", "container_ref": None})} for i in (1, 2)]
    outputs = [{"type": "function_call_output", "call_id": f"toolu_{i}", "output": "{}"} for i in (1, 2)]
    messages = to_messages([CASE, *calls, *outputs])
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert [b["id"] for b in messages[1]["content"]] == ["toolu_1", "toolu_2"]
    assert [b["tool_use_id"] for b in messages[2]["content"]] == ["toolu_1", "toolu_2"]


def test_thinking_blocks_are_returned_unchanged():
    thinking = {"type": "thinking", "thinking": "...", "signature": "sig"}
    turn = normalize(message([thinking, TOOL_USE], stop="tool_use"), MODEL)
    assert turn["items"][0] == {"type": "anthropic_block", "block": thinking}
    assert to_messages([CASE, *turn["items"]])[1]["content"] == [thinking, TOOL_USE]


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "pause_turn", "model_context_window_exceeded"])
def test_non_final_stops_are_incomplete_with_reason(stop):
    turn = normalize(message([{"type": "text", "text": "partial"}], stop=stop), MODEL)
    assert turn["status"] == "incomplete" and turn["incomplete_reason"] == stop


@pytest.mark.parametrize("content, stop", [
    ([{"type": "tool_use", "id": 7, "name": "lookup_tracking", "input": {}}], "tool_use"),
    ([{"type": "tool_use", "id": "toolu_1", "name": "lookup_tracking", "input": "not-an-object"}], "tool_use"),
    ([{"type": "text", "text": "no tool"}], "tool_use"),
    ([{"type": "server_tool_use", "id": "srv_1", "name": "web_search", "input": {}}], "tool_use"),
    ([{"type": "text", "text": "ok"}], "mystery_stop"),
])
def test_malformed_responses_are_rejected(content, stop):
    with pytest.raises(ProviderError) as error:
        normalize(message(content, stop=stop), MODEL)
    assert error.value.kind == "invalid_response"


@pytest.mark.parametrize("usage", [{}, {"input_tokens": 10}, {"input_tokens": -1, "output_tokens": 2},
                                   {"input_tokens": True, "output_tokens": 2}])
def test_completed_response_requires_measured_usage(usage):
    with pytest.raises(ProviderError, match="token counts"):
        normalize(message([{"type": "text", "text": "ok"}], usage=usage), MODEL)


@pytest.mark.parametrize("status, kind", [(401, "authorization"), (404, "model_unavailable"),
                                          (429, "rate_limit"), (529, "provider_unavailable"),
                                          (400, "request_rejected")])
def test_http_errors_are_safe_and_not_retried(status, kind):
    provider = AnthropicProvider(KEY)
    with patch("replay.anthropic_provider.requests.post",
               return_value=api_response({"type": "error", "error": {"message": KEY}}, status_code=status)) as post:
        with pytest.raises(ProviderError) as error:
            provider.turn(MODEL, SYSTEM, [CASE], WORLD_TOOLS, 800)
    assert post.call_count == 1
    assert error.value.kind == kind and error.value.request_id == "req_anthropic42"
    assert KEY not in str(error.value)


@pytest.mark.parametrize("failure, kind", [(requests.Timeout("slow"), "timeout"),
                                           (requests.ConnectionError("down"), "transport")])
def test_transport_errors_do_not_attach_the_request(failure, kind):
    provider = AnthropicProvider(KEY)
    with patch("replay.anthropic_provider.requests.post", side_effect=failure):
        with pytest.raises(ProviderError) as error:
            provider.turn(MODEL, SYSTEM, [CASE], WORLD_TOOLS, 800)
    assert error.value.kind == kind and error.value.__context__ is None


def test_missing_or_malformed_key_is_rejected_before_any_request():
    with patch("replay.anthropic_provider.requests.post") as post:
        for key in ("", "  ", "bad key"):
            with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
                AnthropicProvider(key)
    post.assert_not_called()


def test_hosted_tools_rejected_before_request():
    with patch("replay.anthropic_provider.requests.post") as post:
        with pytest.raises(ProviderError, match="local function tools"):
            AnthropicProvider(KEY).turn(MODEL, SYSTEM, [CASE], [{"type": "web_search"}], 800)
    post.assert_not_called()
