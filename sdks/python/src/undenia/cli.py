# SPDX-License-Identifier: Apache-2.0
"""``undenia-verify-py``: verify an Undenia JSON Lines export offline.

Exit codes: 0 ok, 1 incomplete, 2 tampered, 3 input error.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from ._version import __version__
from .verify import (
    DEFAULT_MAX_LINE_BYTES,
    Finding,
    Report,
    Severity,
    Status,
    describe,
    parse_key_spec,
    verify_file,
    verify_stream,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="undenia-verify-py",
        description="Verify an Undenia evidence export (JSON Lines) without trusting anyone.",
        epilog="Exit codes: 0 ok, 1 incomplete, 2 tampered, 3 input error.",
    )
    parser.add_argument("export", help="path to the .jsonl export, or - for standard input")
    parser.add_argument(
        "--key",
        action="append",
        default=[],
        metavar="SENSOR=KEY",
        help="registered Ed25519 public key (base64url) of a sensor; repeatable",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument(
        "--max-line-bytes",
        type=int,
        default=DEFAULT_MAX_LINE_BYTES,
        help=f"reject lines longer than this (default {DEFAULT_MAX_LINE_BYTES})",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits with 2, which would read as "tampered"
        return int(Status.ERROR) if exc.code not in (0, None) else 0
    trusted: dict[str, set[str]] = {}
    report: Report
    if args.max_line_bytes < 1024:
        report = Report()
        report.findings.append(
            Finding("invalid_argument", Severity.ERROR, "--max-line-bytes must be at least 1024")
        )
        print(describe(report), file=sys.stderr)
        return int(report.status)
    try:
        for spec in args.key:
            sensor, key = parse_key_spec(spec)
            trusted.setdefault(sensor, set()).add(key)
    except ValueError as exc:
        report = Report()
        report.findings.append(Finding("invalid_argument", Severity.ERROR, str(exc)))
    else:
        keys = trusted or None
        limit: int = args.max_line_bytes
        if args.export == "-":
            report = verify_stream(sys.stdin.buffer, trusted_keys=keys, max_line_bytes=limit)
        else:
            report = verify_file(str(args.export), trusted_keys=keys, max_line_bytes=limit)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(describe(report))
    return int(report.status)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
