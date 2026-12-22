# SPDX-License-Identifier: Apache-2.0
"""Standard Logging Payloads shaped like the ones LiteLLM 1.114 builds."""

from __future__ import annotations

import hashlib
from typing import Any

# Computed, not written out: a literal 64-hex value looks like a key to secret scanners.
KEY_HASH = hashlib.sha256(b"test virtual key").hexdigest()


def completion(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "chatcmpl-7f1d2c",
        "litellm_call_id": "call-chatcmpl-7f1d2c",
        "trace_id": "trace-1",
        "call_type": "acompletion",
        "stream": False,
        "custom_llm_provider": "openai",
        "model": "gpt-5-mini",
        "model_group": "fast",
        "api_base": "https://api.openai.com/v1/chat/completions?key=SECRET-IN-URL",
        "prompt_tokens": 12,
        "completion_tokens": 34,
        "startTime": 1798000000.25,
        "endTime": 1798000001.5,
        "cache_hit": False,
        "end_user": "customer-42",
        "requester_ip_address": "203.0.113.7",
        "user_agent": "curl/8",
        "messages": [{"role": "user", "content": "the payroll file is in /srv/hr"}],
        "response": {"choices": [{"message": {"content": "found 3 salaries"}}]},
        "model_parameters": {"temperature": 0.2},
        "metadata": {
            "user_api_key_alias": "billing-bot",
            "user_api_key_hash": KEY_HASH,
            "user_api_key_team_alias": "finance",
            "user_api_key_team_id": "team-9",
            "user_api_key_user_id": "u-1",
            "user_api_key_user_email": "alice@example.com",
            "requester_metadata": {"undenia_agent_id": "caller-chosen"},
            "mcp_tool_call_metadata": None,
        },
        "error_information": None,
        "status": "success",
    }
    payload.update(overrides)
    if "id" in overrides and "litellm_call_id" not in overrides:
        payload["litellm_call_id"] = f"call-{overrides['id']}" if overrides["id"] else None
    return payload


def mcp(**overrides: Any) -> dict[str, Any]:
    payload = completion(
        id="mcp-call-1",
        call_type="call_mcp_tool",
        custom_llm_provider=None,
        model="",
        prompt_tokens=0,
        completion_tokens=0,
        messages=None,
        response=None,
    )
    payload["metadata"] = {
        **payload["metadata"],
        "mcp_tool_call_metadata": {
            "name": "read_file",
            "arguments": {"path": "/srv/hr/payroll.csv"},
            "result": {"content": [{"type": "text", "text": "alice;5000"}]},
            "mcp_server_name": "filesystem",
            "namespaced_tool_name": "filesystem-read_file",
        },
    }
    payload.update(overrides)
    return payload
