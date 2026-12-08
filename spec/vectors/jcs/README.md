# JCS test data

- `rfc8785/` — the upstream RFC 8785 test suite (`input/` → `output/`), copied
  unchanged from <https://github.com/cyberphone/json-canonicalization>
  (`testdata/`), Copyright 2018 Anders Rundgren, Apache License 2.0. These
  inputs contain non-integer numbers, which the evidence format forbids: parse
  them with a plain JSON parser, not the strict evidence parser.
- `numbers.json` — number serialization samples from RFC 8785 Appendix B.
