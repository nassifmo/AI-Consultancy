"""Small, stateless Anthropic Messages client for the synthetic shipment replay.

The runner's canonical conversation uses the Responses-style items it already records:
``{"role": "user", "content": text}``, ``{"type": "function_call", "call_id", "name", "arguments"}``,
``{"type": "function_call_output", "call_id", "output"}`` and
``{"type": "message", "content": [{"type": "output_text", "text"}]}``. This adapter translates
those items to Messages ``tool_use`` / ``tool_result`` content blocks and back, keeping the
provider's tool-call IDs and block order. Only the wire format lives here; tool execution,
validation, receipts and grading stay in the shared runner.

Wire format (checked against the official documentation, November 2026):
* POST https://api.anthropic.com/v1/messages with ``x-api-key`` and ``anthropic-version``.
* Tools: ``{"name", "description", "input_schema"}``. ``tool_choice`` carries
  ``disable_parallel_tool_use`` (at most one tool call per response with ``auto``).
* A tool request ends with ``stop_reason: "tool_use"`` and one or more ``tool_use`` blocks
  (``id``, ``name``, ``input``). Results go back in the next user message as ``tool_result``
  blocks whose ``tool_use_id`` matches.
* Other stop reasons: ``end_turn``, ``stop_sequence``, ``max_tokens``, ``pause_turn``,
  ``refusal`` (HTTP 200) and ``model_context_window_exceeded``.
https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview
https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from typing import Any

import requests

from .openai_provider import ProviderError


MESSAGES_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
COMPLETED_STOPS = frozenset({"end_turn", "tool_use", "stop_sequence"})
INCOMPLETE_STOPS = frozenset({"max_tokens", "pause_turn", "refusal", "model_context_window_exceeded"})
# Blocks the runner does not interpret but must send back unchanged in the next request.
_OPAQUE_BLOCKS = frozenset({"thinking", "redacted_thinking"})


def to_messages(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group canonical items into alternating Messages turns, preserving order and IDs."""
    messages: list[dict[str, Any]] = []

    def push(role: str, block: dict[str, Any]) -> None:
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].append(block)
        else:
            messages.append({"role": role, "content": [block]})

    for item in items:
        kind = item.get("type")
        if item.get("role") == "user":
            content = item.get("content")
            if not isinstance(content, str):
                raise ProviderError("configuration", "Replay user input must be text.")
            push("user", {"type": "text", "text": content})
        elif kind == "function_call":
            try:
                arguments = json.loads(item["arguments"])
            except (TypeError, ValueError, KeyError) as exc:
                raise ProviderError("configuration", "A recorded tool call has unreadable arguments.") from exc
            push("assistant", {"type": "tool_use", "id": item["call_id"], "name": item["name"],
                               "input": arguments})
        elif kind == "function_call_output":
            push("user", {"type": "tool_result", "tool_use_id": item["call_id"], "content": item["output"]})
        elif kind == "message":
            for chunk in item.get("content") or ():
                if isinstance(chunk, dict) and chunk.get("type") == "output_text":
                    push("assistant", {"type": "text", "text": chunk["text"]})
        elif kind == "anthropic_block":
            push("assistant", item["block"])
        else:
            raise ProviderError("configuration", "The replay transcript contains an unsupported item.")
    return messages


def to_tools(tools: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    if any(not isinstance(tool, dict) or tool.get("type") != "function" for tool in tools):
        raise ProviderError("configuration", "The replay accepts local function tools only.")
    return [{"name": tool["name"], "description": tool.get("description", ""),
             "input_schema": tool["parameters"]} for tool in tools]


class AnthropicProvider:
    """Make one synchronous Messages call per model turn. Failures are never retried here."""

    def __init__(self, api_key: str, timeout: float = 60) -> None:
        key = api_key.strip() if isinstance(api_key, str) else ""
        if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
            raise ProviderError("configuration", "Set ANTHROPIC_API_KEY to a valid API credential.")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 300:
            raise ProviderError("configuration", "Anthropic timeout must be between zero and 300 seconds.")
        self._key = key
        self._timeout = (min(10, timeout), timeout)

    def turn(
        self,
        model: str,
        system: str,
        items: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        max_output_tokens: int,
    ) -> dict[str, Any]:
        if not isinstance(model, str) or not model.strip():
            raise ProviderError("configuration", "An Anthropic model ID is required.")
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ProviderError("configuration", "max_output_tokens must be a positive integer.")
        payload = {
            "model": model,
            "system": system,
            "messages": to_messages(items),
            "tools": to_tools(tools),
            "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
            "max_tokens": max_output_tokens,
        }
        network_error = None
        try:
            response = requests.post(
                MESSAGES_URL,
                headers={"x-api-key": self._key, "anthropic-version": API_VERSION,
                         "content-type": "application/json", "accept": "application/json"},
                json=payload,
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.Timeout:
            network_error = ProviderError("timeout", "Anthropic did not return a response before the timeout.")
        except requests.RequestException:
            network_error = ProviderError("transport", "The Anthropic request could not be completed.")
        if network_error is not None:
            raise network_error  # Raised outside the handler so the request is not attached.
        http_status = response.status_code
        tag = response.headers.get("request-id")
        request_id = (tag if isinstance(tag, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", tag)
                      and self._key not in tag else None)
        if not 200 <= http_status < 300:
            kind, hint = _http_error(http_status)
            raise ProviderError(kind, f"Anthropic returned HTTP {http_status}. {hint}",
                                http_status=http_status, request_id=request_id)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise ProviderError("invalid_response", "Anthropic returned an unreadable response.",
                                http_status=http_status, request_id=request_id)
        return normalize(data, model, http_status, request_id)


def _http_error(status: int) -> tuple[str, str]:
    if status in (401, 403):
        return "authorization", "Check the API key and model access."
    if status == 404:
        return "model_unavailable", "Check that the requested model ID is available to this account."
    if status == 429:
        return "rate_limit", "Check the organization's rate limits and spend limits."
    if status == 529 or status >= 500:
        return "provider_unavailable", "The provider did not complete this request."
    return "request_rejected", "Check the requested model and the Messages API request shape."


def _usage(raw: Any) -> dict[str, int] | None:
    """Total input includes cache reads and writes, so the budget never undercounts."""
    if not isinstance(raw, dict):
        return None
    parts = {}
    for key in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
        value = raw.get(key)
        if value is None and key.startswith("cache"):
            value = 0  # Absent cache fields mean no cache use on this request.
        if type(value) is not int or value < 0:
            return None
        parts[key] = value
    return {"input_tokens": parts["input_tokens"] + parts["cache_creation_input_tokens"]
            + parts["cache_read_input_tokens"], "output_tokens": parts["output_tokens"],
            "cache_creation_input_tokens": parts["cache_creation_input_tokens"]}


def normalize(data: dict[str, Any], model: str, http_status: int = 200,
              request_id: str | None = None) -> dict[str, Any]:
    def invalid(message: str) -> ProviderError:
        return ProviderError("invalid_response", message, http_status=http_status, request_id=request_id)

    stop = data.get("stop_reason")
    if data.get("type") != "message" or data.get("role") != "assistant":
        raise invalid("Anthropic did not return an assistant message.")
    if not isinstance(stop, str) or stop not in COMPLETED_STOPS | INCOMPLETE_STOPS:
        raise invalid("Anthropic returned an unknown stop reason.")
    blocks = data.get("content")
    if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
        raise invalid("Anthropic did not return a usable content block list.")
    items = []
    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            if not isinstance(block.get("text"), str):
                raise invalid("Anthropic returned an unreadable text block.")
            items.append({"type": "message", "content": [{"type": "output_text", "text": block["text"]}]})
        elif kind == "tool_use":
            identifier, name, arguments = block.get("id"), block.get("name"), block.get("input")
            if not isinstance(identifier, str) or not isinstance(name, str) or not isinstance(arguments, dict):
                raise invalid("Anthropic returned an unreadable tool call.")
            items.append({"type": "function_call", "call_id": identifier, "name": name,
                          "arguments": json.dumps(arguments, ensure_ascii=False)})
        elif kind in _OPAQUE_BLOCKS:
            items.append({"type": "anthropic_block", "block": block})
        else:
            raise invalid("Anthropic returned an unsupported content block.")
    if stop == "tool_use" and not any(item["type"] == "function_call" for item in items):
        raise invalid("Anthropic requested a tool without a tool_use block.")
    raw_usage = data.get("usage")
    usage = _usage(raw_usage)
    if stop in COMPLETED_STOPS and usage is None:
        raise invalid("Anthropic did not report valid input and output token counts.")
    resolved, identifier = data.get("model"), data.get("id")
    tier = raw_usage.get("service_tier") if isinstance(raw_usage, dict) else None
    return {
        "items": items,
        "usage": None if usage is None else {"input_tokens": usage["input_tokens"],
                                             "output_tokens": usage["output_tokens"]},
        "cache_creation_input_tokens": None if usage is None else usage["cache_creation_input_tokens"],
        "usage_details": raw_usage if isinstance(raw_usage, dict) else None,
        "model": resolved if isinstance(resolved, str) and resolved else model,
        "response_id": identifier if isinstance(identifier, str) and identifier else None,
        "service_tier": tier if isinstance(tier, str) and tier else None,
        "status": "completed" if stop in COMPLETED_STOPS else "incomplete",
        "stop_reason": stop,
        "incomplete_reason": None if stop in COMPLETED_STOPS else stop,
    }
