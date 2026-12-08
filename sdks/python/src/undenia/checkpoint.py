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
    "is_small_order_encoding",
    "key_rotation_message",
    "public_key_b64",
    "sign_checkpoint",
    "sign_key_rotation",
    "validate_checkpoint",
    "verify_checkpoint_signature",
    "verify_key_rotation",
]

CHECKPOINT_PREFIX = b"undenia/v1/checkpoint\x00"
KEY_ROTATION_PREFIX = b"undenia/v1/key-rotation\x00"

_P = 2**255 - 19
# y-coordinates (mod p) of the eight small-order points of edwards25519: the
# identity (1), the point of order 2 (p-1), the two of order 4 (0) and the
# four of order 8 (two y values, each with both signs of x).
_SMALL_ORDER_Y = frozenset(
    {
        0,
        1,
        _P - 1,
        int.from_bytes(
            bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"),
            "little",
        ),
        int.from_bytes(
            bytes.fromhex("c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"),
            "little",
        ),
    }
)
CHECKPOINT_MEMBERS = frozenset({"v", "type", "sensor", "seq", "head", "time", "key", "sig"})


def is_small_order_encoding(point: bytes) -> bool:
    """True when a 32-byte point encoding decodes to a small-order point.

    Covers non-canonical encodings (``y >= p``) and both sign bits. Such public
    keys, or signature ``R`` values, allow trivial forgeries; they are rejected
    like ``ed25519-dalek``'s ``verify_strict`` does.
    """
    y = int.from_bytes(point, "little") & ((1 << 255) - 1)
    return y % _P in _SMALL_ORDER_Y


def _verify(public_key: bytes, signature: bytes, message: bytes) -> bool:
    if is_small_order_encoding(public_key) or is_small_order_encoding(signature[:32]):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
    except (InvalidSignature, ValueError):
        return False
    return True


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
        key = b64url_decode(checkpoint["key"], length=32)
        sig = b64url_decode(checkpoint["sig"], length=64)
        message = checkpoint_message(checkpoint)
    except (EncodingError, ValueError, KeyError, TypeError):
        return False
    return _verify(key, sig, message)


def key_rotation_message(sensor: str, old_key: str, new_key: str) -> bytes:
    """Bytes signed by the old key in a ``sensor.key_rotated`` event.

    ``"undenia/v1/key-rotation" || 0x00 || JCS({"sensor", "old_key", "new_key"})``
    (not yet written in SPEC.md; taken from the reference implementation).
    """
    body = {"sensor": sensor, "old_key": old_key, "new_key": new_key}
    return KEY_ROTATION_PREFIX + canonicalize(body)


def sign_key_rotation(
    old: Ed25519PrivateKey, *, sensor: str, new_key: Ed25519PublicKey | str
) -> dict[str, Any]:
    """Build the ``data`` of a ``sensor.key_rotated`` event."""
    new_b64 = new_key if isinstance(new_key, str) else public_key_b64(new_key)
    old_b64 = public_key_b64(old)
    if old_b64 == new_b64:
        raise CheckpointError("new_key must differ from old_key")
    sig = old.sign(key_rotation_message(sensor, old_b64, new_b64))
    return {"old_key": old_b64, "new_key": new_b64, "sig_by_old": b64url_encode(sig)}


def verify_key_rotation(sensor: str, data: Mapping[str, Any]) -> bool:
    """Verify ``sig_by_old`` of a ``sensor.key_rotated`` event's ``data``."""
    old, new, sig = data.get("old_key"), data.get("new_key"), data.get("sig_by_old")
    if not (isinstance(old, str) and isinstance(new, str) and isinstance(sig, str)) or old == new:
        return False
    try:
        old_raw = b64url_decode(old, length=32)
        new_raw = b64url_decode(new, length=32)
        sig_raw = b64url_decode(sig, length=64)
    except EncodingError:
        return False
    if is_small_order_encoding(new_raw):
        return False
    return _verify(old_raw, sig_raw, key_rotation_message(sensor, old, new))
