# SPDX-License-Identifier: Apache-2.0
"""Property: no argument, result, error text or path ever leaves the process."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from undenia_goose_hooks import run_hook

from .conftest import MemoryTransport, make_factory

# Arbitrary text behind a marker that appears in no label, id or hash, so any
# occurrence in the output is a leak (Hypothesis also tries the module's own
# string constants, such as member names, which would otherwise match).
secrets = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters='"\\'),
    min_size=1,
    max_size=60,
).map(lambda s: f"SECRET~{s}")


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.too_slow])  # type: ignore[untyped-decorator]
@given(  # type: ignore[untyped-decorator]
    command=secrets,
    output=secrets,
    error=secrets,
    directory=secrets,
    failed=st.booleans(),
    mode=st.sampled_from(["post", "pre-and-post"]),
    nested=st.booleans(),
)
def test_no_content_leaks(
    tmp_path_factory: Any,
    command: str,
    output: str,
    error: str,
    directory: str,
    failed: bool,
    mode: str,
    nested: bool,
) -> None:
    tmp: Path = tmp_path_factory.mktemp("prop")
    root = tmp / "plugin"
    root.mkdir()
    (root / "undenia.json").write_text(json.dumps({"v": 1, "mode": mode}))
    env = {"XDG_STATE_HOME": str(tmp / "state"), "PLUGIN_ROOT": str(root)}
    transport = MemoryTransport()
    tool_input: Any = {"command": command, "path": f"/w/{directory}"}
    if nested:
        for _ in range(40):
            tool_input = {"n": tool_input}
    base = {
        "session_id": "20261222_1",
        "tool_call_id": "call_0",
        "tool_name": "shell",
        "tool_input": tool_input,
        "working_dir": f"/home/{directory}",
    }
    post: dict[str, Any] = {
        **base,
        "event": "PostToolUseFailure" if failed else "PostToolUse",
        "tool_output": {
            "content": [{"type": "text", "text": output}],
            "structuredContent": {"stdout": output, "stderr": error, "exit_code": 1},
            "isError": failed,
        },
    }
    if failed:
        post["error"] = error
    for payload in ({**base, "event": "PreToolUse"}, post):
        run_hook(
            io.BytesIO(json.dumps(payload).encode()),
            env,
            client_factory=make_factory(transport),
        )
    raw = b"".join(transport.lines).decode("utf-8")
    assert transport.lines
    for value in (command, output, error, directory):
        assert value not in raw
        assert json.dumps(value)[1:-1] not in raw
