#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Package release binaries into a byte-for-byte reproducible archive.

The archive only depends on the input files and SOURCE_DATE_EPOCH: entries are
sorted, owners and groups are zeroed, timestamps are clamped and the gzip
header carries no name and no time. Standard library only, so it runs the same
way on Linux, macOS and Windows runners.

Usage:
  package.py --name undenia-1.2.3-x86_64-unknown-linux-gnu \
             --out dist --file target/.../undenia --file LICENSE ...
"""

from __future__ import annotations

import argparse
import gzip
import io
import os
import sys
import tarfile
from pathlib import Path


def source_date_epoch() -> int:
    value = os.environ.get("SOURCE_DATE_EPOCH", "")
    if not value.isdigit():
        sys.exit("SOURCE_DATE_EPOCH must be set to a Unix timestamp")
    return int(value)


def build(name: str, out: Path, files: list[Path], mtime: int) -> Path:
    if not files:
        sys.exit("nothing to package")
    seen: set[str] = set()
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{name}.tar.gz"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(files, key=lambda p: p.name):
            if not path.is_file():
                sys.exit(f"not a regular file: {path}")
            arcname = f"{name}/{path.name}"
            if arcname in seen:
                sys.exit(f"duplicate file name in archive: {path.name}")
            seen.add(arcname)
            info = tarfile.TarInfo(arcname)
            info.size = path.stat().st_size
            info.mtime = mtime
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            executable = os.access(path, os.X_OK) or path.suffix == ".exe"
            info.mode = 0o755 if executable else 0o644
            with path.open("rb") as handle:
                tar.addfile(info, handle)
    # filename="" and mtime=0 keep the gzip header deterministic.
    with (
        target.open("wb") as handle,
        gzip.GzipFile(
            filename="", mode="wb", fileobj=handle, mtime=0, compresslevel=9
        ) as gz,
    ):
        gz.write(raw.getvalue())
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--name", required=True, help="archive and top-level directory name"
    )
    parser.add_argument("--out", required=True, type=Path, help="output directory")
    parser.add_argument(
        "--file", action="append", type=Path, default=[], help="file to include"
    )
    args = parser.parse_args()
    if not all(c.isalnum() or c in "._-" for c in args.name):
        sys.exit(f"invalid archive name: {args.name}")
    print(build(args.name, args.out, args.file, source_date_epoch()))


if __name__ == "__main__":
    main()
