# SPDX-License-Identifier: Apache-2.0
"""Model calls made with Dify's real OpenAI-API-compatible provider, through the gateway.

Run by ``e2e/run.py`` in a throw-away environment that holds the plugin's own
dependencies (``dify_plugin``, ``openai``...), with the plugin's source
directory (the Marketplace package, extracted) as first argument. It calls the
plugin's model class exactly as Dify's plugin daemon does, with the
credentials ``configure_dify.py model`` writes:

1. ``validate_credentials`` (what Dify does when the model is saved);
2. a blocking call;
3. a streamed call offering a tool (the model answers with a tool call);
4. a call the provider rejects (HTTP 500);
5. a call with a token the gateway refuses (nothing reaches the provider);
6. a call while the gateway is down (fails fast, does not bypass it).

Prints one JSON line per step (outcomes only, never content).

    python plugin_calls.py <plugin dir> <gateway url> <down url>

Environment: UNDENIA_TOKEN (gateway token), PROMPT, FAIL_PROMPT.
"""

from __future__ import annotations

import json
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, sys.argv[1])

from dify_plugin.entities.model.message import (  # type: ignore[import-not-found]
    PromptMessageTool,
    UserPromptMessage,
)
from models.llm.llm import OpenAILargeLanguageModel  # type: ignore[import-not-found]

GATEWAY, DOWN = sys.argv[2], sys.argv[3]
TOKEN = os.environ["UNDENIA_TOKEN"]
PROMPT = os.environ["PROMPT"]
FAIL_PROMPT = os.environ["FAIL_PROMPT"]
MODEL = "gpt-e2e"


def credentials(gateway: str = GATEWAY, token: str = TOKEN) -> dict[str, str]:
    # Same fields as configure_dify.model_credentials.
    return {
        "display_name": "gpt-e2e (undenia-gateway)",
        "api_key": token,
        "endpoint_url": f"{gateway}/openai/v1",
        "endpoint_model_name": MODEL,
        "mode": "chat",
        "context_size": "4096",
        "max_tokens_to_sample": "512",
        "function_calling_type": "tool_call",
        "stream_function_calling": "supported",
    }


def report(step: str, **fields: object) -> None:
    print(json.dumps({"step": step, **fields}), flush=True)


def main() -> int:
    model = OpenAILargeLanguageModel([])
    model.validate_credentials(MODEL, credentials())
    report("validate", ok=True)

    result = model._invoke(
        MODEL, credentials(), [UserPromptMessage(content=PROMPT)], {}, None, None, False, "e2e-user"
    )
    report("blocking", ok=bool(result.message.content), tokens_in=result.usage.prompt_tokens)

    tool = PromptMessageTool(
        name="echo",
        description="Return the text.",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}},
    )
    chunks = list(
        model._invoke(
            MODEL,
            credentials(),
            [UserPromptMessage(content=PROMPT)],
            {},
            [tool],
            None,
            True,
            "e2e-user",
        )
    )
    calls = [c for chunk in chunks for c in chunk.delta.message.tool_calls or []]
    report(
        "stream", ok=bool(calls), chunks=len(chunks), tool_calls=[c.function.name for c in calls]
    )

    for step, creds, prompt in (
        ("provider-error", credentials(), FAIL_PROMPT),
        ("token-refused", credentials(token="ugw1.not-a-token"), PROMPT),
        ("gateway-down", credentials(gateway=DOWN), PROMPT),
    ):
        started = time.monotonic()
        try:
            model._invoke(
                MODEL, creds, [UserPromptMessage(content=prompt)], {}, None, None, False, None
            )
            report(step, ok=False, raised=None)
        except Exception as error:  # the plugin maps every failure to an InvokeError
            report(
                step,
                ok=True,
                raised=type(error).__name__,
                seconds=round(time.monotonic() - started, 2),
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
