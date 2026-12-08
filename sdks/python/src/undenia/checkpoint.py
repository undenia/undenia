# SPDX-License-Identifier: Apache-2.0
"""Signed checkpoints of a chain head (SPEC.md §5), Ed25519 via ``cryptography``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .chain import FORMAT_VERSION, format_time, validate_time
from .encoding import EncodingError, b64url_decode, b64url_encode, is_uuid_v7
from .jcs import MAX_SAFE_INTEGER, canonicalize

__all__ = [
    "CHECKPOINT_MEMBERS",
    "CHECKPOINT_PREFIX",
    "CheckpointError",
    "checkpoint_message",
    "public_key_b64",
    "sign_checkpoint",
    "validate_checkpoint",
    "verify_checkpoint_signature",
]

CHECKPOINT_PREFIX = b"undenia/v1/checkpoint\x00"
CHECKPOINT_MEMBERS = frozenset({"v", "type", "sensor", "seq", "head", "time", "key", "sig"})


class CheckpointError(ValueError):
    """Raised when a checkpoint cannot be built."""


def public_key_b64(key: Ed25519PrivateKey | Ed25519PublicKey) -> str:
    """base64url of the raw 32-byte Ed25519 public key."""
    pub = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    return b64url_encode(pub.public_bytes(Encoding.Raw, PublicFormat.Raw))


def checkpoint_message(checkpoint: Mapping[str, Any]) -> bytes:
    """Bytes signed by the sensor: prefix || 0x00 || JCS(checkpoint without ``sig``)."""
    body = {k: v for k, v in checkpoint.items() if k != "sig"}
    return CHECKPOINT_PREFIX + canonicalize(body)


def sign_checkpoint(
    key: Ed25519PrivateKey,
    *,
    sensor: str,
    seq: int,
    head: bytes,
    time: str | None = None,
) -> dict[str, Any]:
    """Build and sign a checkpoint for the event at ``seq`` whose entry hash is ``head``."""
    if len(head) != 32:
        raise CheckpointError("head must be 32 bytes")
    checkpoint: dict[str, Any] = {
        "v": FORMAT_VERSION,
        "type": "checkpoint",
        "sensor": sensor,
        "seq": seq,
        "head": b64url_encode(head),
        "time": time if time is not None else format_time(),
        "key": public_key_b64(key),
    }
    problems = validate_checkpoint({**checkpoint, "sig": b64url_encode(bytes(64))})
    if problems:
        raise CheckpointError("; ".join(problems))
    checkpoint["sig"] = b64url_encode(key.sign(checkpoint_message(checkpoint)))
    return checkpoint


def validate_checkpoint(checkpoint: object) -> list[str]:
    """Return the structural problems of ``checkpoint`` (empty when well formed)."""
    if not isinstance(checkpoint, Mapping):
        return ["checkpoint is not an object"]
    problems: list[str] = []
    keys = set(checkpoint.keys())
    missing = sorted(CHECKPOINT_MEMBERS - keys)
    extra = sorted(str(k) for k in keys - CHECKPOINT_MEMBERS)
    if missing:
        problems.append("missing members: " + ", ".join(missing))
    if extra:
        problems.append("unexpected members: " + ", ".join(extra))
    v = checkpoint.get("v")
    if "v" in checkpoint and not (type(v) is int and v == FORMAT_VERSION):
        problems.append("v must be the integer 1")
    if checkpoint.get("type") != "checkpoint":
        problems.append('type must be "checkpoint"')
    if "sensor" in checkpoint and not is_uuid_v7(checkpoint["sensor"]):
        problems.append("sensor must be a lowercase UUID v7")
    seq = checkpoint.get("seq")
    if "seq" in checkpoint and not (type(seq) is int and 0 <= seq <= MAX_SAFE_INTEGER):
        problems.append("seq must be an integer in 0 … 2^53-1")
    if "time" in checkpoint and not validate_time(checkpoint["time"]):
        problems.append("time must be RFC 3339 UTC with 9 fractional digits and Z")
    for name, length in (("head", 32), ("key", 32), ("sig", 64)):
        if name in checkpoint:
            try:
                b64url_decode(checkpoint[name], length=length)
            except EncodingError:
                problems.append(f"{name} must be base64url of {length} bytes")
    return problems


def verify_checkpoint_signature(checkpoint: Mapping[str, Any]) -> bool:
    """Verify the Ed25519 signature of a structurally valid checkpoint."""
    try:
        key = Ed25519PublicKey.from_public_bytes(b64url_decode(checkpoint["key"], length=32))
        sig = b64url_decode(checkpoint["sig"], length=64)
        key.verify(sig, checkpoint_message(checkpoint))
    except (InvalidSignature, EncodingError, ValueError, KeyError, TypeError):
        return False
    return True
