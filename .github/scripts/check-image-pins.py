#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fail when a Dockerfile base image is not pinned by digest.

Every `FROM` must name `image@sha256:<64 hex>`, a previous build stage, or an
`ARG` whose default is pinned that way. Tags alone can be moved by whoever
controls the registry.

Usage: check-image-pins.py [Dockerfiles...] (default: every tracked Dockerfile)
"""
import re
import subprocess
import sys

PINNED = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")


def check(path):
    errors, stages, args = [], set(), {}
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            m = re.match(r"(?i)^ARG\s+([A-Za-z_][A-Za-z0-9_]*)=(\S+)$", line)
            if m:
                args[m.group(1)] = m.group(2)
                continue
            m = re.match(r"(?i)^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?$", line)
            if not m:
                continue
            image, stage = m.group(1), m.group(2)
            ref = re.fullmatch(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", image)
            if ref:
                image = args.get(ref.group(1), image)
            if image not in stages and image != "scratch" and not PINNED.match(image):
                errors.append(f"{path}:{n}: base image {image} is not pinned by digest")
            if stage:
                stages.add(stage)
    return errors


def main(argv):
    files = argv[1:]
    if not files:
        out = subprocess.run(["git", "ls-files", "*Dockerfile*"], capture_output=True, text=True, check=True)
        files = [f for f in out.stdout.split() if f]
    errors = [e for f in files for e in check(f)]
    for e in errors:
        print(f"::error::{e}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
