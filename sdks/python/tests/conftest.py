# SPDX-License-Identifier: Apache-2.0
"""Shared helpers: build exports with keys generated on the fly."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from undenia.chain import ChainWriter, entry_hash
from undenia.checkpoint import public_key_b64, sign_checkpoint
from undenia.jcs import canonicalize_str


@dataclass
class Export:
    sensor: str
    key: Ed25519PrivateKey
    records: list[dict[str, Any]] = field(default_factory=list)

    @property
    def public_key(self) -> str:
        return public_key_b64(self.key)

    def lines(self) -> list[str]:
        return [canonicalize_str(r) for r in self.records]

    def events(self) -> list[dict[str, Any]]:
        return [r for r in self.records if "type" not in r]


def build_export(
    n: int,
    *,
    checkpoints_at: Iterable[int] = (),
    key: Ed25519PrivateKey | None = None,
    kinds: dict[int, tuple[str, dict[str, Any]]] | None = None,
) -> Export:
    key = key or Ed25519PrivateKey.generate()
    writer = ChainWriter()
    export = Export(writer.sensor, key)
    cps = set(checkpoints_at)
    for i in range(n):
        kind, data = (kinds or {}).get(i, ("process.exit", {"pid": 100 + i, "code": 0}))
        event = writer.append(
            kind,
            data,
            agent_id="agent-1",
            agent_name="test agent",
            time=f"2026-12-08T16:21:{i % 60:02d}.000000000Z",
        )
        export.records.append(event)
        if i in cps:
            export.records.append(
                sign_checkpoint(
                    key,
                    sensor=writer.sensor,
                    seq=i,
                    head=entry_hash(event),
                    time="2026-12-08T16:22:00.000000000Z",
                )
            )
    return export


def dumps(records: Iterable[dict[str, Any]]) -> list[str]:
    return [json.dumps(r, ensure_ascii=False) for r in records]


@pytest.fixture
def export10() -> Export:
    return build_export(10, checkpoints_at=[4, 9])
