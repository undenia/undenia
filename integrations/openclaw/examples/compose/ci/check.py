# SPDX-License-Identifier: Apache-2.0
"""Checks the CI run: the turn answered, the export is intact, declared events present, no content in clear."""

import json
import sys
import tempfile

from undenia.verify import Status, load_trusted_keys, verify_file

export, identity_file, result_file = sys.argv[1], sys.argv[2], sys.argv[3]
result = json.load(open(result_file))
assert result.get("final") == "example answer", result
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
for marker in (b"PROMPT-MARK-9911", b"FILE-MARK-6620", b"example answer"):
    assert marker not in raw, f"content in clear: {marker!r}"
events = [json.loads(line) for line in raw.splitlines()]
declared = [e for e in events if "kind" in e and e["data"].get("via", {}).get("name") == "openclaw"]
kinds = [e["kind"] for e in declared]
assert sorted(kinds) == ["llm.request", "llm.response", "mcp.call", "mcp.result"], kinds
assert all(e["agent"]["id"] == "openclaw-host" for e in declared)
assert all(e["data"].get("declared_agent_id") == "main" for e in declared)
print("compose example: turn answered, export intact, declared events present, no content in clear")
