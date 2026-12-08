# SPDX-License-Identifier: Apache-2.0
"""JSON Canonicalization Scheme (RFC 8785) restricted to the Undenia number model.

The Undenia evidence format (SPEC.md §3) only allows integers within
±(2^53 - 1); floating-point values must be carried as strings. This module
therefore implements RFC 8785 for the I-JSON subset that Undenia uses and
rejects everything else instead of silently normalising it:

* numbers must be integers in [-(2^53 - 1), 2^53 - 1]; ``bool`` is not a number;
* strings must be valid Unicode scalar sequences (no lone surrogates);
* object keys must be strings and unique;
* nesting depth is bounded (``MAX_DEPTH``).

:func:`parse` is the matching strict parser for untrusted input: it rejects
duplicate keys, non-integer number tokens, ``NaN``/``Infinity``, lone
surrogates, invalid UTF-8 and excessive nesting.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any, TypeAlias

__all__ = [
    "MAX_DEPTH",
    "MAX_SAFE_INTEGER",
    "JcsError",
    "JsonValue",
    "canonicalize",
    "canonicalize_str",
    "number_to_string",
    "parse",
]

JsonValue: TypeAlias = "bool | int | str | list[JsonValue] | dict[str, JsonValue] | None"

MAX_SAFE_INTEGER = 2**53 - 1
"""Largest integer magnitude allowed by SPEC.md §3."""

MAX_DEPTH = 64
"""Maximum nesting depth of arrays and objects accepted by this module."""

# Longest decimal representation of an allowed integer, sign included.
_MAX_INT_TOKEN = len(str(-MAX_SAFE_INTEGER))

_ESCAPES = {
    0x08: "\\b",
    0x09: "\\t",
    0x0A: "\\n",
    0x0C: "\\f",
    0x0D: "\\r",
    0x22: '\\"',
    0x5C: "\\\\",
}


class JcsError(ValueError):
    """Raised when a value cannot be canonicalized or parsed under the Undenia rules."""


def _check_str(value: str) -> None:
    for ch in value:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise JcsError("string contains a lone surrogate")


def _serialize_string(value: str, out: list[str]) -> None:
    _check_str(value)
    out.append('"')
    start = 0
    for i, ch in enumerate(value):
        code = ord(ch)
        if code < 0x20 or code in (0x22, 0x5C):
            if start < i:
                out.append(value[start:i])
            esc = _ESCAPES.get(code)
            out.append(esc if esc is not None else f"\\u{code:04x}")
            start = i + 1
    if start < len(value):
        out.append(value[start:])
    out.append('"')


def _utf16_key(key: str) -> bytes:
    # RFC 8785 §3.2.3: sort by UTF-16 code units. Big-endian UTF-16 bytes
    # compare exactly like the sequence of code units.
    return key.encode("utf-16-be")


def _serialize(value: object, out: list[str], depth: int, floats: bool = False) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, int):
        if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
            raise JcsError("integer outside ±(2^53-1)")
        out.append(str(int(value)))
    elif isinstance(value, float):
        if not floats:
            raise JcsError("floating-point numbers are not allowed; encode them as strings")
        if not math.isfinite(value):
            raise JcsError("NaN and infinities are not JSON")
        out.append(number_to_string(value))
    elif isinstance(value, str):
        _serialize_string(value, out)
    elif isinstance(value, Mapping):
        if depth >= MAX_DEPTH:
            raise JcsError("maximum nesting depth exceeded")
        keys = list(value.keys())
        for key in keys:
            if not isinstance(key, str):
                raise JcsError("object keys must be strings")
            _check_str(key)
        keys.sort(key=_utf16_key)
        out.append("{")
        for n, key in enumerate(keys):
            if n:
                out.append(",")
            _serialize_string(key, out)
            out.append(":")
            _serialize(value[key], out, depth + 1, floats)
        out.append("}")
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        if depth >= MAX_DEPTH:
            raise JcsError("maximum nesting depth exceeded")
        out.append("[")
        for n, item in enumerate(value):
            if n:
                out.append(",")
            _serialize(item, out, depth + 1, floats)
        out.append("]")
    else:
        raise JcsError(f"value of type {type(value).__name__} is not JSON")


def number_to_string(value: float) -> str:
    """ECMAScript ``Number.prototype.toString`` of a double (RFC 8785 §3.2.2.3).

    Undenia never puts floats in hashed JSON (SPEC.md §3), but producers must
    carry them as strings. Using the RFC 8785 number form for that string keeps
    every SDK byte-identical. ``NaN`` and infinities give ``"NaN"``,
    ``"Infinity"`` and ``"-Infinity"``.
    """
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    text = repr(abs(value))  # shortest round-trip digits, like ECMAScript
    mantissa, _, exp_text = text.partition("e")
    exponent = int(exp_text) if exp_text else 0
    int_part, _, frac_part = mantissa.partition(".")
    all_digits = int_part + frac_part
    stripped = all_digits.lstrip("0")
    # value = 0.<digits> * 10**n
    n = len(int_part) + exponent - (len(all_digits) - len(stripped))
    digits = stripped.rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        out = digits + "0" * (n - k)
    elif 0 < n <= 21:
        out = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        out = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        exp = ("+" if e >= 0 else "-") + str(abs(e))
        out = (digits if k == 1 else digits[0] + "." + digits[1:]) + "e" + exp
    return sign + out


def canonicalize_str(value: object, *, allow_floats: bool = False) -> str:
    """Return the RFC 8785 canonical form of ``value`` as a ``str``.

    ``allow_floats=True`` enables full RFC 8785 number serialization; evidence
    (events, checkpoints) never needs it and must not use it.
    """
    out: list[str] = []
    _serialize(value, out, 0, allow_floats)
    return "".join(out)


def canonicalize(value: object, *, allow_floats: bool = False) -> bytes:
    """Return the RFC 8785 canonical form of ``value`` as UTF-8 bytes."""
    return canonicalize_str(value, allow_floats=allow_floats).encode("utf-8")


def _parse_int(literal: str) -> int:
    if literal == "-0":
        # Not an integer literal in the Undenia profile (same as the reference
        # implementation): "-0" and "0" must not both be accepted.
        raise JcsError("-0 is not allowed")
    if len(literal) > _MAX_INT_TOKEN:
        raise JcsError("integer outside ±(2^53-1)")
    number = int(literal)
    if not -MAX_SAFE_INTEGER <= number <= MAX_SAFE_INTEGER:
        raise JcsError("integer outside ±(2^53-1)")
    return number


def _parse_float(token: str) -> Any:
    raise JcsError(f"non-integer number {token[:32]!r} is not allowed")


def _parse_constant(token: str) -> Any:
    raise JcsError(f"{token} is not valid JSON")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, val in pairs:
        if key in result:
            raise JcsError("duplicate object key")
        result[key] = val
    return result


def _check_tree(value: object, depth: int) -> None:
    if isinstance(value, str):
        _check_str(value)
    elif isinstance(value, dict):
        if depth >= MAX_DEPTH:
            raise JcsError("maximum nesting depth exceeded")
        for key, item in value.items():
            _check_str(key)
            _check_tree(item, depth + 1)
    elif isinstance(value, list):
        if depth >= MAX_DEPTH:
            raise JcsError("maximum nesting depth exceeded")
        for item in value:
            _check_tree(item, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):  # pragma: no cover
        raise JcsError("non-finite number")


def parse(text: str | bytes) -> JsonValue:
    """Strictly parse one JSON text from untrusted input.

    Raises :class:`JcsError` for anything outside the Undenia JSON model.
    """
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise JcsError("input is not valid UTF-8") from exc
    if text.startswith("﻿"):
        raise JcsError("byte order mark is not allowed")
    # Reject excessive nesting before handing the text to the recursive decoder.
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise JcsError("maximum nesting depth exceeded")
        elif ch in "]}":
            depth -= 1
    try:
        value = json.loads(
            text,
            parse_int=_parse_int,
            parse_float=_parse_float,
            parse_constant=_parse_constant,
            object_pairs_hook=_pairs,
        )
    except JcsError:
        raise
    except (ValueError, RecursionError) as exc:
        raise JcsError(f"invalid JSON: {exc}") from exc
    _check_tree(value, 0)
    result: JsonValue = value
    return result
