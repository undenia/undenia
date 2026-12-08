# SPDX-License-Identifier: Apache-2.0
"""``undenia-verify-py``: verify an Undenia export offline.

Same interface and exit codes as the reference ``undenia-verify``:
0 intact, 1 incomplete, 2 tampered, 3 input error.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import NoReturn

from ._version import __version__
from .encoding import EncodingError, b64url_decode, is_uuid_v7
from .verify import (
    DEFAULT_MAX_FINDINGS,
    MAX_LINE_BYTES,
    KeyValidity,
    Report,
    Status,
    describe,
    is_empty,
    load_trusted_keys,
    report_json,
    verify_file,
    verify_stream,
)

PROG = "undenia-verify-py"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(int(Status.ERROR))


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog=PROG,
        description="Verify an Undenia evidence export (JSON Lines) without trusting anyone.",
        epilog="Exit codes: 0 intact, 1 incomplete, 2 tampered, 3 input error.",
    )
    parser.add_argument("export", help="the export (.jsonl), or - for standard input")
    parser.add_argument(
        "--keys",
        metavar="KEYS_JSON",
        help='registered keys: {"sensors": {"<sensor uuid>": ["<base64url key>", ...]}}',
    )
    parser.add_argument(
        "--key",
        action="append",
        default=[],
        metavar="SENSOR=KEY",
        help="one registered key (base64url), in addition to --keys; repeatable",
    )
    parser.add_argument("--json", action="store_true", help="print the JSON report")
    parser.add_argument(
        "--max-findings",
        type=int,
        default=DEFAULT_MAX_FINDINGS,
        help=f"how many findings to list (default {DEFAULT_MAX_FINDINGS}; all are counted)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _keys(args: argparse.Namespace) -> dict[str, list[str | KeyValidity]] | None:
    keys: dict[str, list[str | KeyValidity]] | None = None
    if args.keys is not None:
        with open(args.keys, "rb") as handle:
            data = handle.read(MAX_LINE_BYTES + 1)
        keys = load_trusted_keys(data)
    for spec in args.key:
        sensor, sep, key = str(spec).partition("=")
        if not sep or not is_uuid_v7(sensor):
            raise ValueError("--key expects SENSOR_UUID=BASE64URL_PUBLIC_KEY")
        try:
            b64url_decode(key, length=32)
        except EncodingError as exc:
            raise ValueError("--key: the key is not base64url of 32 bytes") from exc
        keys = keys if keys is not None else {}
        keys.setdefault(sensor, []).append(key)
    return keys


def _fail(message: str) -> int:
    print(f"{PROG}: error: {message}", file=sys.stderr)
    return int(Status.ERROR)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else int(Status.ERROR)
    if args.max_findings < 0:
        return _fail("--max-findings must be >= 0")
    try:
        trusted = _keys(args)
    except OSError as exc:
        return _fail(f"cannot read keys file: {exc.strerror}")
    except ValueError as exc:
        return _fail(f"invalid keys: {exc}")
    report: Report
    if args.export == "-":
        report = verify_stream(
            sys.stdin.buffer, trusted_keys=trusted, max_findings=args.max_findings
        )
    else:
        report = verify_file(str(args.export), trusted_keys=trusted, max_findings=args.max_findings)
    if report.status is Status.ERROR:
        return _fail(str(report.error))
    if is_empty(report):
        return _fail("the export contains no events or checkpoints")
    print(report_json(report) if args.json else describe(report))
    return report.exit_code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
