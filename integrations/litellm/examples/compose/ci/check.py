# SPDX-License-Identifier: Apache-2.0
"""Checks the export of the CI run: intact, declared pair present, no content in clear."""

import json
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
assert b"PROMPT-MARK-9911" not in raw and b"example answer" not in raw, "content in clear"
events = [json.loads(line) for line in raw.splitlines()]
declared = [e for e in events if "kind" in e and e["data"].get("via", {}).get("name") == "litellm"]
kinds = sorted(e["kind"] for e in declared)
assert kinds == ["llm.request", "llm.response"], kinds
assert all(e["data"].get("declared_agent_id") == "alice" for e in declared)
print("compose example: export intact, declared pair present, no content in clear")
