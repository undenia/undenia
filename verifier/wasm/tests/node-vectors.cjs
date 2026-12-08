// SPDX-License-Identifier: Apache-2.0
//
// Checks the WebAssembly verifier against spec/vectors/expected.json.
//
//   cargo build -p undenia-verify-wasm --target wasm32-unknown-unknown --profile release-wasm
//   wasm-bindgen --target nodejs --out-dir pkg \
//     target/wasm32-unknown-unknown/release-wasm/undenia_verify_wasm.wasm
//   node verifier/wasm/tests/node-vectors.cjs pkg spec/vectors

"use strict";
const fs = require("fs");
const path = require("path");

const [pkgDir, vectorsDir] = process.argv.slice(2);
if (!pkgDir || !vectorsDir) {
  console.error("usage: node node-vectors.cjs <wasm-bindgen pkg dir> <spec/vectors dir>");
  process.exit(3);
}
const w = require(path.resolve(pkgDir, "undenia_verify_wasm.js"));
const read = (f) => fs.readFileSync(path.join(vectorsDir, f));
const expected = JSON.parse(read("expected.json"));
const keys = read("keys.json").toString("utf8");
const codes = (r) => [...new Set(r.findings.map((f) => f.code))].sort();
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

let failures = 0;
for (const v of expected.vectors) {
  const withoutKeys = JSON.parse(w.verify(read(v.file).toString("utf8"), undefined));
  const withKeys = JSON.parse(w.verifyBytes(read(v.file), keys));
  const ok =
    withoutKeys.status === v.without_keys.status &&
    withKeys.status === v.with_keys.status &&
    same(codes(withoutKeys), v.without_keys.codes) &&
    same(codes(withKeys), v.with_keys.codes);
  if (!ok) {
    failures++;
    console.error(`FAIL ${v.file}: ${withoutKeys.status} / ${withKeys.status}`);
  }
}
if (JSON.parse(w.verify("", "{")).status !== "error") {
  failures++;
  console.error("FAIL invalid keys must return status=error");
}
console.log(`undenia-verify-wasm ${w.version()}: ${expected.vectors.length} vectors, ${failures} failures`);
process.exit(failures === 0 ? 0 : 1);
