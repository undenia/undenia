#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fail when a workflow job that can mint an OIDC token also builds code.

A job with `id-token: write` can publish packages and sign provenance as this
repository. Such a job must only publish what an earlier job built: it must
not check out the repository, install dependencies or run package scripts,
whose code (or a compromised dependency) would then hold the token.

Usage: check-oidc-jobs.py [workflow files...] (default: the package publishing
workflows, release-sdk-*.yml, release-integration-*.yml and ui-publish.yml)
"""
import glob
import re
import sys

import yaml

FORBIDDEN = [
    (re.compile(r"\b(pnpm|yarn)\s+(install|i|add|run|check|build|test)\b"), "installs or runs package scripts"),
    # `npm install -g npm@<version>` (the npm CLI itself) is allowed.
    (re.compile(r"\bnpm\s+(ci|run|test)\b|\bnpm\s+(install|i)\b(?!\s+-g\s+npm@)"), "installs or runs package scripts"),
    (re.compile(r"\bnpm\s+publish\b(?!.*--ignore-scripts)"), "npm publish without --ignore-scripts"),
    (re.compile(r"\buv\s+(sync|run|pip)\b|\bpip\s+install\b"), "installs Python dependencies"),
    (re.compile(r"\bcargo\s+(build|test|run|install)\b"), "builds code"),
]
FORBIDDEN_ACTIONS = ("actions/checkout@",)


def jobs_with_oidc(wf):
    top = (wf.get("permissions") or {}) if isinstance(wf.get("permissions"), dict) else {}
    for name, job in (wf.get("jobs") or {}).items():
        perms = job.get("permissions")
        if perms is None:
            perms = top
        if isinstance(perms, dict) and perms.get("id-token") == "write":
            yield name, job


def check(path):
    with open(path, encoding="utf-8") as f:
        wf = yaml.safe_load(f) or {}
    errors = []
    for name, job in jobs_with_oidc(wf):
        for step in job.get("steps") or []:
            uses = step.get("uses") or ""
            if uses.startswith(FORBIDDEN_ACTIONS):
                errors.append(f"{path}: job {name}: {uses.split('@')[0]} in a job with id-token: write")
            run = step.get("run") or ""
            for rx, why in FORBIDDEN:
                if rx.search(run):
                    errors.append(f"{path}: job {name}: step {step.get('name', run[:40])!r} {why}")
    return errors


def main(argv):
    files = argv[1:] or sorted(
        glob.glob(".github/workflows/release-sdk-*.yml")
        + glob.glob(".github/workflows/release-integration-*.yml")
        + [".github/workflows/ui-publish.yml"]
    )
    errors = [e for f in files for e in check(f)]
    for e in errors:
        print(f"::error::{e}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
