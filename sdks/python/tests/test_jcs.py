# SPDX-License-Identifier: Apache-2.0
"""RFC 8785 conformance (integer profile) and strict parsing."""

from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from undenia.jcs import (
    MAX_DEPTH,
    MAX_SAFE_INTEGER,
    JcsError,
    canonicalize,
    canonicalize_str,
    number_to_string,
    parse,
)

# Inputs and outputs from RFC 8785 and its reference test data
# (https://github.com/cyberphone/json-canonicalization/tree/master/testdata).
# Number-only vectors are adapted to integers because SPEC.md §3 forbids floats.
RFC8785_VECTORS = [
    # arrays.json
    ('[56, {"d": true, "10": null, "1": [ ]}]', '[56,{"1":[],"10":null,"d":true}]'),
    # french.json
    (
        '{"peach": "This sorting order", "péché": "is wrong according to French", '
        '"pêche": "but canonicalization MUST", "sin": "ignore locale"}',
        '{"peach":"This sorting order","péché":"is wrong according to French",'
        '"pêche":"but canonicalization MUST","sin":"ignore locale"}',
    ),
    # structures.json (56.0 replaced by 56)
    (
        '{"1": {"f": {"f": "hi","F": 5} ,"\\n": 56}, "10": { }, "": "empty", "a": { }, '
        '"111": [ {"e": "yes","E": "no" } ], "A": { }}',
        '{"":"empty","1":{"\\n":56,"f":{"F":5,"f":"hi"}},"10":{},"111":[{"E":"no","e":"yes"}],'
        '"A":{},"a":{}}',
    ),
    # unicode.json: no Unicode normalization
    ('{"Unnormalized Unicode":"A\\u030a"}', '{"Unnormalized Unicode":"A\u030a"}'),
    # weird.json: UTF-16 key ordering, control characters, no escaping of "/" or DEL
    (
        '{"\\u20ac": "Euro Sign", "\\r": "Carriage Return", "\\u000a": "Newline", '
        '"1": "One", "\\u0080": "Control\\u007f", "\\ud83d\\ude02": "Smiley", '
        '"\\u00f6": "Latin Small Letter O With Diaeresis", '
        '"\\ufb33": "Hebrew Letter Dalet With Dagesh", "</script>": "Browser Challenge"}',
        '{"\\n":"Newline","\\r":"Carriage Return","1":"One","</script>":"Browser Challenge",'
        '"\u0080":"Control\u007f","ö":"Latin Small Letter O With Diaeresis","€":"Euro Sign",'
        '"\U0001f602":"Smiley","\ufb33":"Hebrew Letter Dalet With Dagesh"}',
    ),
    # values.json, literals and string parts
    ('{"literals": [null, true, false]}', '{"literals":[null,true,false]}'),
    (
        '{"string": "\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/"}',
        '{"string":"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}',
    ),
    # RFC 8785 §3.2.3 sorting example
    (
        '{"\\u20ac":0,"\\r":0,"\\ufb33":0,"1":0,"\\ud83d\\ude00":0,"\\u0080":0,"\\u00f6":0}',
        '{"\\r":0,"1":0,"\u0080":0,"ö":0,"€":0,"\U0001f600":0,"\ufb33":0}',
    ),
    # integers
    (
        "[0, 1, -1, 9007199254740991, -9007199254740991]",
        "[0,1,-1,9007199254740991,-9007199254740991]",
    ),
    # control characters use the short escapes or lowercase \u00xx
    (
        '"\\u0000\\u0001\\b\\t\\n\\u000b\\f\\r\\u001f "',
        '"\\u0000\\u0001\\b\\t\\n\\u000b\\f\\r\\u001f "',
    ),
]


@pytest.mark.parametrize(("source", "expected"), RFC8785_VECTORS)
def test_rfc8785_vectors(source: str, expected: str) -> None:
    assert canonicalize_str(parse(source)) == expected
    assert canonicalize(parse(source)) == expected.encode("utf-8")
    # Canonical output is a fixed point.
    assert canonicalize_str(parse(expected)) == expected


@pytest.mark.parametrize(
    "source",
    [
        "1.0",
        "-0",
        "[1, -0]",
        "1e3",
        "-0.0",
        "1E+2",
        "9007199254740992",
        "-9007199254740992",
        "1" * 400,
        "NaN",
        "Infinity",
        "-Infinity",
        '{"a":1,"a":2}',
        '"\\ud800"',
        '"\\udc00x"',
        '{"\\udfff":1}',
        "\ufeff{}",
        "[1,]",
        "{'a':1}",
        '"a\nb"',
        "",
        "[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1),
    ],
)
def test_parse_rejects(source: str) -> None:
    with pytest.raises(JcsError):
        parse(source)


def test_parse_rejects_invalid_utf8() -> None:
    with pytest.raises(JcsError):
        parse(b'"\xff"')
    with pytest.raises(JcsError):
        parse(b'"\xed\xa0\x80"')  # UTF-8 encoded surrogate


def test_parse_accepts_bytes_and_max_depth() -> None:
    assert parse(b'{"a":[1]}') == {"a": [1]}
    nested = "[" * MAX_DEPTH + "]" * MAX_DEPTH
    assert canonicalize_str(parse(nested)) == nested
    # brackets inside strings do not count as nesting
    assert parse('"' + "[" * 200 + '"') == "[" * 200


@pytest.mark.parametrize(
    "value",
    [
        1.5,
        float("nan"),
        MAX_SAFE_INTEGER + 1,
        -MAX_SAFE_INTEGER - 1,
        {1: "x"},
        {"a": b"bytes"},
        {"a": object()},
        "\ud800",
        {"\udc00": 1},
    ],
)
def test_canonicalize_rejects(value: object) -> None:
    with pytest.raises(JcsError):
        canonicalize(value)


def test_canonicalize_depth_limit() -> None:
    value: Any = []
    for _ in range(MAX_DEPTH):
        value = [value]
    with pytest.raises(JcsError):
        canonicalize(value)
    obj: Any = {}
    for _ in range(MAX_DEPTH):
        obj = {"a": obj}
    with pytest.raises(JcsError):
        canonicalize(obj)


def test_bool_is_not_number() -> None:
    assert canonicalize_str([True, False, 1, 0]) == "[true,false,1,0]"


def test_tuple_is_array() -> None:
    assert canonicalize_str({"t": (1, "a")}) == '{"t":[1,"a"]}'


# --- properties ---------------------------------------------------------------

safe_ints = st.integers(min_value=-MAX_SAFE_INTEGER, max_value=MAX_SAFE_INTEGER)
scalar_text = st.text(st.characters(exclude_categories=["Cs"]), max_size=20)
json_values = st.recursive(
    st.none() | st.booleans() | safe_ints | scalar_text,
    lambda children: (
        st.lists(children, max_size=5) | st.dictionaries(scalar_text, children, max_size=5)
    ),
    max_leaves=30,
)


@given(json_values)
def test_roundtrip_is_fixed_point(value: Any) -> None:
    text = canonicalize_str(value)
    assert parse(text) == value
    assert canonicalize_str(parse(text)) == text


@given(json_values)
def test_matches_stdlib_for_bmp_keys(value: Any) -> None:
    # For strings without astral characters, UTF-16 order equals code point
    # order, so the stdlib with sort_keys must agree byte for byte.
    text = canonicalize_str(value)
    if any(ord(c) > 0xFFFF for c in text):
        return
    expected = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    assert text == expected


@given(st.dictionaries(scalar_text, safe_ints, max_size=8))
def test_key_order_is_utf16(value: dict[str, int]) -> None:
    keys = list(parse(canonicalize_str(value)).keys())  # type: ignore[union-attr]
    assert keys == sorted(keys, key=lambda k: k.encode("utf-16-be"))


# ECMAScript Number::toString outputs, checked against Node.js.
NUMBER_STRINGS = [
    (0.5, "0.5"),
    (100.0, "100"),
    (1e21, "1e+21"),
    (1e20, "100000000000000000000"),
    (1e-7, "1e-7"),
    (1e-6, "0.000001"),
    (-0.0, "0"),
    (5e-324, "5e-324"),
    (1.7976931348623157e308, "1.7976931348623157e+308"),
    (333333333.33333329, "333333333.3333333"),
    (0.000001234, "0.000001234"),
    (123456789012345680000.0, "123456789012345680000"),
    (-2.5e-10, "-2.5e-10"),
    (float("nan"), "NaN"),
    (float("inf"), "Infinity"),
    (float("-inf"), "-Infinity"),
]


@pytest.mark.parametrize(("value", "expected"), NUMBER_STRINGS)
def test_number_to_string(value: float, expected: str) -> None:
    assert number_to_string(value) == expected


@given(st.floats(allow_nan=False, allow_infinity=False))
def test_number_to_string_roundtrips(value: float) -> None:
    assert float(number_to_string(value)) == value
