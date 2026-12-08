// SPDX-License-Identifier: Apache-2.0
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import {
  b64urlDecode,
  b64urlEncode,
  canonicalize,
  canonicalizeString,
  EncodingError,
  isUuidV7,
  JcsError,
  type JsonValue,
  MAX_DEPTH,
  numberToString,
  parse,
  sha256B64url,
  uuid7,
} from "../src/index.js";

// RFC 8785 reference vectors (numbers adapted to integers, SPEC.md §3).
const VECTORS: [string, string][] = [
  ['[56, {"d": true, "10": null, "1": [ ]}]', '[56,{"1":[],"10":null,"d":true}]'],
  [
    '{"peach": "This sorting order", "péché": "is wrong according to French", "pêche": "but canonicalization MUST", "sin": "ignore locale"}',
    '{"peach":"This sorting order","péché":"is wrong according to French","pêche":"but canonicalization MUST","sin":"ignore locale"}',
  ],
  [
    '{"1": {"f": {"f": "hi","F": 5} ,"\\n": 56}, "10": { }, "": "empty", "a": { }, "111": [ {"e": "yes","E": "no" } ], "A": { }}',
    '{"":"empty","1":{"\\n":56,"f":{"F":5,"f":"hi"}},"10":{},"111":[{"E":"no","e":"yes"}],"A":{},"a":{}}',
  ],
  ['{"Unnormalized Unicode":"A\\u030a"}', '{"Unnormalized Unicode":"A\u030a"}'],
  [
    '{"\\u20ac": "Euro Sign", "\\r": "Carriage Return", "\\u000a": "Newline", "1": "One", "\\u0080": "Control\\u007f", "\\ud83d\\ude02": "Smiley", "\\u00f6": "Latin Small Letter O With Diaeresis", "\\ufb33": "Hebrew Letter Dalet With Dagesh", "</script>": "Browser Challenge"}',
    '{"\\n":"Newline","\\r":"Carriage Return","1":"One","</script>":"Browser Challenge","\u0080":"Control\u007f","\u00f6":"Latin Small Letter O With Diaeresis","\u20ac":"Euro Sign","\ud83d\ude02":"Smiley","\ufb33":"Hebrew Letter Dalet With Dagesh"}',
  ],
  ['{"literals": [null, true, false]}', '{"literals":[null,true,false]}'],
  [
    '{"string": "\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/"}',
    '{"string":"\u20ac$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}',
  ],
  [
    '{"\\u20ac":0,"\\r":0,"\\ufb33":0,"1":0,"\\ud83d\\ude00":0,"\\u0080":0,"\\u00f6":0}',
    '{"\\r":0,"1":0,"\u0080":0,"\u00f6":0,"\u20ac":0,"\ud83d\ude00":0,"\ufb33":0}',
  ],
  ["[0, 1, -1, 9007199254740991, -9007199254740991]", "[0,1,-1,9007199254740991,-9007199254740991]"],
  ['"\\u0000\\u0001\\b\\t\\n\\u000b\\f\\r\\u001f "', '"\\u0000\\u0001\\b\\t\\n\\u000b\\f\\r\\u001f "'],
];

describe("RFC 8785", () => {
  it.each(VECTORS)("canonicalizes %s", (source, expected) => {
    expect(canonicalizeString(parse(source))).toBe(expected);
    expect(new TextDecoder().decode(canonicalize(parse(source)))).toBe(expected);
    expect(canonicalizeString(parse(expected))).toBe(expected);
  });

  it.each([
    "1.0",
    "-0",
    "[1, -0]",
    "1e3",
    "-0.0",
    "1E+2",
    "9007199254740992",
    "-9007199254740992",
    "1".repeat(400),
    "NaN",
    "Infinity",
    "-Infinity",
    '{"a":1,"a":2}',
    '{"a":1,"\\u0061":2}',
    '"\\ud800"',
    '"\\udc00x"',
    '{"\\udfff":1}',
    "\ufeff{}",
    "[1,]",
    "{'a':1}",
    '"a\nb"',
    "",
    "{} x",
    "tru",
    '"\\x"',
    '"\\u12"',
    '{"a" 1}',
    '{"a":1 "b":2}',
    "[1 2]",
    "{1:2}",
    '"unterminated',
    "[".repeat(MAX_DEPTH + 1) + "]".repeat(MAX_DEPTH + 1),
    "{\"a\":".repeat(MAX_DEPTH + 1) + "1" + "}".repeat(MAX_DEPTH + 1),
  ])("rejects %j", (source) => {
    expect(() => parse(source)).toThrow(JcsError);
  });

  it("rejects invalid UTF-8 and raw lone surrogates", () => {
    expect(() => parse(new Uint8Array([0x22, 0xff, 0x22]))).toThrow(JcsError);
    expect(() => parse(new Uint8Array([0x22, 0xed, 0xa0, 0x80, 0x22]))).toThrow(JcsError);
    expect(() => parse('"\ud800"')).toThrow(JcsError);
  });

  it("accepts bytes, maximum depth and __proto__ keys", () => {
    expect(parse(new TextEncoder().encode('{"a":[1]}'))).toEqual({ a: [1] });
    const nested = "[".repeat(MAX_DEPTH) + "]".repeat(MAX_DEPTH);
    expect(canonicalizeString(parse(nested))).toBe(nested);
    const proto = parse('{"__proto__":{"x":1},"b":2}') as Record<string, JsonValue>;
    expect(Object.getPrototypeOf(proto)).toBe(Object.prototype);
    expect(Object.keys(proto)).toEqual(["__proto__", "b"]);
    expect(canonicalizeString(proto)).toBe('{"__proto__":{"x":1},"b":2}');
  });

  it.each([1.5, Number.NaN, 2 ** 53, -(2 ** 53), undefined, () => 1, new Date(), new Map(), "\ud800", { "\udc00": 1 }, 2n ** 60n, Symbol("x")])(
    "refuses to canonicalize %s",
    (value) => {
      expect(() => canonicalize(value)).toThrow(JcsError);
    },
  );

  it("handles bigint, -0, null prototypes and depth", () => {
    expect(canonicalizeString([5n, -0, true, false])).toBe("[5,0,true,false]");
    const obj = Object.create(null) as Record<string, number>;
    obj.b = 1;
    obj.a = 2;
    expect(canonicalizeString(obj)).toBe('{"a":2,"b":1}');
    let deep: unknown = [];
    for (let i = 0; i < MAX_DEPTH; i++) deep = [deep];
    expect(() => canonicalize(deep)).toThrow(JcsError);
    let deepObj: unknown = {};
    for (let i = 0; i < MAX_DEPTH; i++) deepObj = { a: deepObj };
    expect(() => canonicalize(deepObj)).toThrow(JcsError);
  });

  it("writes numbers like ECMAScript", () => {
    expect(numberToString(1e21)).toBe("1e+21");
    expect(numberToString(1e-7)).toBe("1e-7");
    expect(numberToString(100)).toBe("100");
  });
});

const safeInt = fc.integer({ min: -Number.MAX_SAFE_INTEGER, max: Number.MAX_SAFE_INTEGER });
const text = fc.string({ unit: "grapheme", maxLength: 12 });
const { tree } = fc.letrec((tie) => ({
  tree: fc.oneof({ depthSize: "small" }, fc.constant(null), fc.boolean(), safeInt, text, tie("array"), tie("object")),
  array: fc.array(tie("tree"), { maxLength: 4 }),
  object: fc.dictionary(text, tie("tree"), { maxKeys: 4 }),
}));

describe("properties", () => {
  it("canonical output is a fixed point of parse", () => {
    fc.assert(
      fc.property(tree, (value) => {
        const s = canonicalizeString(value);
        expect(canonicalizeString(parse(s))).toBe(s);
        expect(parse(s)).toEqual(JSON.parse(s));
      }),
    );
  });

  it("matches JSON.stringify with sorted keys", () => {
    const sortDeep = (v: unknown): unknown =>
      Array.isArray(v)
        ? v.map(sortDeep)
        : v !== null && typeof v === "object"
          ? Object.fromEntries(
              Object.keys(v)
                .sort()
                .map((k) => [k, sortDeep((v as Record<string, unknown>)[k])]),
            )
          : v;
    fc.assert(
      fc.property(tree, (value) => {
        const plain = JSON.parse(JSON.stringify(value)) as unknown;
        if (JSON.stringify(plain).includes("__proto__")) return;
        expect(canonicalizeString(plain)).toBe(JSON.stringify(sortDeep(plain)));
      }),
    );
  });

  it("numbers round-trip", () => {
    fc.assert(
      fc.property(fc.double({ noNaN: true, noDefaultInfinity: true }), (x) => {
        expect(Number(numberToString(x))).toBe(Object.is(x, -0) ? 0 : x);
      }),
    );
  });
});

describe("encoding", () => {
  it("base64url", () => {
    expect(b64urlEncode(new Uint8Array(32))).toBe("A".repeat(43));
    expect(b64urlEncode(new Uint8Array([0xfb, 0xff]))).toBe("-_8");
    expect(b64urlDecode("AA")).toEqual(new Uint8Array([0]));
    for (const bad of ["A".repeat(43) + "=", "AAA+", "AAA/", "A", "AB", "AAAAA", "Ä", 5, null]) {
      expect(() => b64urlDecode(bad)).toThrow(EncodingError);
    }
    expect(() => b64urlDecode("AA", 2)).toThrow(EncodingError);
    fc.assert(
      fc.property(fc.uint8Array({ maxLength: 100 }), (data) => {
        const t = b64urlEncode(data);
        expect(t).not.toContain("=");
        expect(b64urlDecode(t)).toEqual(data);
        expect(t).toBe(Buffer.from(data).toString("base64url"));
      }),
    );
  });

  it("uuid7", () => {
    const ids = Array.from({ length: 5000 }, () => uuid7());
    expect(ids.every(isUuidV7)).toBe(true);
    expect([...ids].sort()).toEqual(ids);
    expect(new Set(ids).size).toBe(ids.length);
    expect(isUuidV7("01938A8E-6B5C-7C3A-9F1E-2D4B6A8C0E1F")).toBe(false);
    expect(isUuidV7("01938a8e-6b5c-4c3a-9f1e-2d4b6a8c0e1f")).toBe(false);
    expect(isUuidV7("01938a8e-6b5c-7c3a-cf1e-2d4b6a8c0e1f")).toBe(false);
  });

  it("sha256", () => {
    expect(sha256B64url("abc")).toBe("ungWv48Bz-pBQUDeXa4iI7ADYaOWF3qctBD_YfIAFa0");
    expect(() => sha256B64url("\ud800")).toThrow(EncodingError);
  });
});
