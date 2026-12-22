# SPDX-License-Identifier: Apache-2.0
"""Checks the export of the CI run: intact, model and MCP calls recorded, no content in clear."""

import json
import os
import sys
import tempfile

from undenia.verify import Status, load_trusted_keys, verify_file

export, identity_file = sys.argv[1], sys.argv[2]
identity = json.load(open(identity_file))
keys = {
    "v": 2,
    "sensors": {
        identity["sensor"]: [{"key": identity["public_key"], "from_seq": 0, "until_seq": None}]
    },
}
with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
    json.dump(keys, f)
report = verify_file(export, trusted_keys=load_trusted_keys(open(f.name, "rb").read()))
assert report.status is Status.INTACT, [(x.code, x.message) for x in report.findings]
raw = open(export, "rb").read()
markers = [b"GUI-PROMPT-MARK-9301", b"GUI-ARGS-MARK-4471", b"MCP-RESULT-MARK-5150"]
markers += [b"GUI-ANSWER-MARK-2208", b"ci-provider-key"]
if os.environ.get("UNDENIA_TOKEN"):
    markers.append(os.environ["UNDENIA_TOKEN"].encode())
for marker in markers:
    assert marker not in raw, f"content in clear: {marker[:12]!r}"
events = [json.loads(line) for line in raw.splitlines()]
events = [e for e in events if "kind" in e]
gui = [e for e in events if e["agent"]["id"] == "openhands-gui"]
kinds = [e["kind"] for e in gui]
# The agent's two model calls (the tool call, then finish), and the GUI's own
# title call: every one recorded by the gateway, request and response.
assert kinds.count("llm.request") >= 2, kinds
assert kinds.count("llm.request") == kinds.count("llm.response"), kinds
calls = [e["data"] for e in gui if e["kind"] == "mcp.call"]
results = [e["data"] for e in gui if e["kind"] == "mcp.result"]
assert [(c["server"], c["tool"]) for c in calls] == [("notes", "echo")], calls
assert [(r["server"], r["tool"], r["status"]) for r in results] == [("notes", "echo", "ok")], (
    results
)
print(
    "compose example: export intact, model and MCP calls of the GUI recorded, no content in clear"
)
