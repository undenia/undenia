# SPDX-License-Identifier: Apache-2.0
"""Checks the export of the CI run: intact, Dify's calls recorded, nothing in clear.

    python check.py <export.jsonl> <identity.json> [--otel]

Environment: the secrets that must not appear (UNDENIA_TOKEN, UNDENIA_APP_TOKEN,
DIFY_PASSWORD).
"""

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "e2e"))

from undenia.verify import Status, load_trusted_keys, verify_file

from checks import Expectations, check_export, count_leaks

export, identity_file = sys.argv[1], sys.argv[2]
otel = "--otel" in sys.argv[3:]
identity = json.loads(Path(identity_file).read_text())
keys = {
    "v": 2,
    "sensors": {
        identity["sensor"]: [{"key": identity["public_key"], "from_seq": 0, "until_seq": None}]
    },
}
with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
    json.dump(keys, f)
report = verify_file(export, trusted_keys=load_trusted_keys(Path(f.name).read_bytes()))
assert report.status is Status.INTACT, [(x.code, x.message) for x in report.findings]
print("undenia-verify-py: intact")
raw = Path(export).read_bytes()
secrets = [
    "DIFY-PROMPT-MARK-9301",
    "DIFY-PROMPT-MARK-7713",
    "DIFY-PROMPT-MARK-5527",
    "DIFY-PROMPT-MARK-8840",
    "DIFY-ARGS-MARK-4471",
    "DIFY-ANSWER-MARK-2208",
    "MCP-RESULT-MARK-5150",
    "MCP-ERROR-MARK-6262",
    "ci-provider-key",
    "direct-provider-key",
    "ci-user",
]
secrets += [os.environ.get(n, "") for n in ("UNDENIA_TOKEN", "UNDENIA_APP_TOKEN", "DIFY_PASSWORD")]
leaks = count_leaks(raw, secrets)
assert leaks == 0, f"{leaks} prompt, answer, tool, key or token values in clear"
print(f"none of the {len(secrets)} prompt, answer, tool, key, user and token values in clear")
expect = Expectations(
    agent="dify",
    min_model_calls=4,
    declared_agent="dify-app-ci" if otel else None,
    declared_services=("dify-ci-agent",) if otel else (),
    declared_tools=("echo",) if otel else (),
)
for line in check_export(raw, expect):
    print(f"ok: {line}")
