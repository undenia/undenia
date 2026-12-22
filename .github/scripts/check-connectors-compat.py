#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check the connector compatibility manifests against the CI workflows.

Every connector declares the versions of the tool it is tested with in a
`compat.json` manifest (`integrations/<key>/compat.json`, and
`gateway/examples/mcp-clients/ci/compat.json` for the MCP client setups). The
documentation page `reference/connectors` is generated from these manifests
(`docs/scripts/gen-connectors.mjs`), so they must say what CI really tests.

This script fails when:
- a manifest is malformed, or an `integrations-*.yml` workflow has no manifest;
- a version in a manifest is not the one found where its `checks` point (a
  workflow matrix, a workflow `env` variable, a pattern in a job's scripts or
  in a file, a lock file, `package.json`, `pyproject.toml`);
- a workflow matrix tests a version that no manifest declares (so changing a
  version in a workflow without updating the manifest fails CI);
- a connector README lacks the compatibility badges generated from its
  manifest (`--fix` writes them).

Usage:
  check-connectors-compat.py            check (exit 1 on any problem)
  check-connectors-compat.py --fix      also write the README badge lines
  check-connectors-compat.py --self-test
                                        check that mutations are detected
  check-connectors-compat.py --resolved print the versions read from lock files
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import tomllib
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
# The MCP client setups keep theirs in the CI kit: gateway/examples/mcp-clients
# may only hold the client snippets (gateway/tests/mcp_config_snapshots.rs).
MANIFEST_GLOBS = ("integrations/*/compat.json", "gateway/examples/mcp-clients/ci/compat.json")
WORKFLOW_GLOB = ".github/workflows/integrations-*.yml"
REPO = "undenia/undenia"
DOCS_PAGE = "https://docs.undenia.com/latest/en/reference/connectors/"

KINDS = ("connector", "setup", "receiver")
REGISTRIES = ("pypi", "npm", "github")
CANARIES = ("latest", "main", "stable")
VERSION = re.compile(r"^[0-9][0-9A-Za-z.+-]*$")
# A matrix value such as "1.x" (newest release of a line) moves like a canary:
# it is not a concrete version that a manifest must declare.
MOVING = re.compile(r"^[0-9]+(\.[0-9]+)*\.x$")
SOURCES = ("matrix", "env", "regex", "uv_lock", "pnpm_lock", "json", "pyproject", "package_json")
VERSION_FIELDS = ("lowest", "locked")
# `locked` may name the file it is read from instead of repeating a version that
# dependency updates change every week; the docs generator reads it there too.
LOCK_SOURCES = ("uv_lock", "pnpm_lock", "json")
# The supported range is read from the package's own dependency declaration.
RANGE_SOURCES = ("pyproject", "package_json")
BADGE_MARK = "reference/connectors/#"

Reader = Callable[[str], str]


class Problems(list):
    def add(self, where: str, message: str) -> None:
        self.append(f"{where}: {message}")


def disk_reader(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def manifest_paths() -> list[str]:
    paths: list[str] = []
    for pattern in MANIFEST_GLOBS:
        paths += [str(Path(p).relative_to(ROOT)) for p in glob.glob(str(ROOT / pattern))]
    return sorted(paths)


def workflow_paths() -> list[str]:
    return sorted(str(Path(p).relative_to(ROOT)) for p in glob.glob(str(ROOT / WORKFLOW_GLOB)))


# --- manifest shape ---------------------------------------------------------


def _str(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _i18n(value: Any) -> bool:
    return isinstance(value, dict) and all(_str(value.get(lang)) for lang in ("en", "fr", "es"))


def validate_shape(path: str, m: Any, p: Problems) -> bool:
    before = len(p)
    if not isinstance(m, dict):
        p.add(path, "the manifest is not a JSON object")
        return False
    allowed = {"key", "title", "kind", "guide", "workflow", "readme", "packages", "tools", "note"}
    for extra in sorted(set(m) - allowed):
        p.add(path, f"unknown field {extra!r}")
    folder = Path(path).parent.name
    if path.startswith("integrations/") and m.get("key") != folder:
        p.add(path, f"key must be the folder name {folder!r}")
    if not (_str(m.get("key")) and re.fullmatch(r"[a-z0-9-]+", m["key"])):
        p.add(path, "key must be lowercase letters, digits and dashes")
    for field in ("title", "guide", "workflow"):
        if not _str(m.get(field)):
            p.add(path, f"{field} must be a non-empty string")
    if m.get("kind") not in KINDS:
        p.add(path, f"kind must be one of {', '.join(KINDS)}")
    if "note" in m and not _i18n(m["note"]):
        p.add(path, "note must have en, fr and es texts")
    packages = m.get("packages")
    if not isinstance(packages, list):
        p.add(path, "packages must be a list (empty when nothing is published)")
        packages = []
    if not packages and not _str(m.get("readme")):
        p.add(path, "readme is required when there is no package")
    names = set()
    for i, pkg in enumerate(packages):
        where = f"{path}: packages[{i}]"
        if not isinstance(pkg, dict):
            p.add(where, "must be an object")
            continue
        for extra in sorted(set(pkg) - {"name", "registry", "release_tag", "readme", "runtimes", "checks"}):
            p.add(where, f"unknown field {extra!r}")
        if not _str(pkg.get("name")):
            p.add(where, "name must be a non-empty string")
        names.add(pkg.get("name"))
        if pkg.get("registry") not in ("pypi", "npm"):
            p.add(where, "registry must be pypi or npm")
        if pkg.get("release_tag") is not None and not (_str(pkg["release_tag"]) and pkg["release_tag"].endswith("-v")):
            p.add(where, "release_tag must be a tag prefix ending in -v, or null")
        if not _str(pkg.get("readme")):
            p.add(where, "readme must be a path")
        runtimes = pkg.get("runtimes")
        if (
            not isinstance(runtimes, dict)
            or not runtimes
            or not all(
                k in ("python", "node") and isinstance(v, list) and v and all(_str(x) for x in v)
                for k, v in runtimes.items()
            )
        ):
            p.add(where, "runtimes must map python and/or node to non-empty lists of versions")
        _validate_checks(where, pkg.get("checks", []), p, runtime=True)
    tools = m.get("tools")
    if not isinstance(tools, list) or not tools:
        p.add(path, "tools must be a non-empty list")
        tools = []
    for i, tool in enumerate(tools):
        where = f"{path}: tools[{i}]"
        if not isinstance(tool, dict):
            p.add(where, "must be an object")
            continue
        allowed_tool = {
            "name",
            "package",
            "registry",
            "for",
            "supported",
            "lowest",
            "locked",
            "canary",
            "note",
            "checks",
        }
        for extra in sorted(set(tool) - allowed_tool):
            p.add(where, f"unknown field {extra!r}")
        for field in ("name", "package"):
            if not _str(tool.get(field)):
                p.add(where, f"{field} must be a non-empty string")
        if tool.get("registry") not in REGISTRIES:
            p.add(where, f"registry must be one of {', '.join(REGISTRIES)}")
        if "for" in tool and tool["for"] not in names:
            p.add(where, "for must name one of the manifest's packages")
        low = tool.get("lowest")
        if low is not None and not (_str(low) and VERSION.match(low)):
            p.add(where, "lowest must be a version or null")
        locked = tool.get("locked")
        if isinstance(locked, dict):
            if len(locked) != 1 or next(iter(locked)) not in LOCK_SOURCES:
                p.add(where, f"locked, as an object, must have one key among {', '.join(LOCK_SOURCES)}")
        elif locked is not None and not (_str(locked) and VERSION.match(locked)):
            p.add(where, "locked must be a version, a lock file source or null")
        if tool.get("canary") is not None and tool.get("canary") not in CANARIES:
            p.add(where, f"canary must be one of {', '.join(CANARIES)}, or null")
        sup = tool.get("supported")
        if sup is not None and not (isinstance(sup, dict) and len(sup) == 1 and next(iter(sup)) in RANGE_SOURCES):
            p.add(where, f"supported must be null or an object with one key among {', '.join(RANGE_SOURCES)}")
        if tool.get("lowest") is None and tool.get("locked") is None and tool.get("canary") is None:
            p.add(where, "at least one of lowest, locked and canary must be set")
        if "note" in tool and not _i18n(tool["note"]):
            p.add(where, "note must have en, fr and es texts")
        _validate_checks(where, tool.get("checks"), p, runtime=False)
        checked = {c.get("field") for c in tool.get("checks") or [] if isinstance(c, dict)}
        for field in ("lowest", "locked", "canary"):
            if field == "locked" and isinstance(tool.get("locked"), dict):
                if "locked" in checked:
                    p.add(where, "locked is read from a lock file: it needs no check")
            elif tool.get(field) is not None and field not in checked:
                p.add(where, f"{field} is set but no check verifies it")
    return len(p) == before


def _validate_checks(where: str, checks: Any, p: Problems, runtime: bool) -> None:
    if not isinstance(checks, list) or (not runtime and not checks):
        p.add(where, "checks must be a non-empty list" if not runtime else "checks must be a list")
        return
    for j, check in enumerate(checks):
        here = f"{where}.checks[{j}]"
        if not isinstance(check, dict):
            p.add(here, "must be an object")
            continue
        field = check.get("field")
        if runtime:
            if not (isinstance(field, str) and field in ("runtimes.python", "runtimes.node")):
                p.add(here, "field must be runtimes.python or runtimes.node")
        elif field not in ("lowest", "locked", "canary"):
            p.add(here, "field must be lowest, locked or canary")
        sources = [s for s in SOURCES if s in check]
        if len(sources) != 1:
            p.add(here, f"exactly one source among {', '.join(SOURCES)} is required")
        for extra in sorted(set(check) - {"field", "workflow", *SOURCES}):
            p.add(here, f"unknown field {extra!r}")


# --- sources ----------------------------------------------------------------


class Context:
    def __init__(self, read: Reader):
        self.read = read
        self._yaml: dict[str, Any] = {}

    def workflow(self, path: str) -> dict[str, Any]:
        if path not in self._yaml:
            self._yaml[path] = yaml.safe_load(self.read(path))
        return self._yaml[path]

    def job(self, workflow: str, name: str) -> dict[str, Any]:
        jobs = self.workflow(workflow).get("jobs") or {}
        if name not in jobs:
            raise LookupError(f"job {name!r} not found in {workflow}")
        return jobs[name]


def matrix_values(job: dict[str, Any], key: str) -> list[str]:
    matrix = (job.get("strategy") or {}).get("matrix") or {}
    values: list[str] = []
    if isinstance(matrix.get(key), list):
        values += [str(v) for v in matrix[key]]
    for entry in matrix.get("include") or []:
        if isinstance(entry, dict) and key in entry:
            values.append(str(entry[key]))
    return values


def job_scripts(job: dict[str, Any]) -> str:
    parts = []
    for step in job.get("steps") or []:
        if isinstance(step, dict):
            parts.append(str(step.get("run") or ""))
            parts.append(yaml.safe_dump(step.get("with") or {}))
    return "\n".join(parts)


def find(ctx: Context, check: dict[str, Any], tool: dict[str, Any], workflow: str) -> list[str]:
    """Values found at the check's source (list; empty when none)."""
    wf = check.get("workflow", workflow)
    if "matrix" in check:
        src = check["matrix"]
        return matrix_values(ctx.job(wf, src["job"]), src["key"])
    if "env" in check:
        name = check["env"]
        doc = ctx.workflow(wf)
        found = []
        for env in [doc.get("env") or {}] + [(j or {}).get("env") or {} for j in (doc.get("jobs") or {}).values()]:
            if name in env:
                found.append(str(env[name]))
        return found
    if "regex" in check:
        src = check["regex"]
        text = job_scripts(ctx.job(wf, src["job"])) if "job" in src else ctx.read(src["file"])
        return [m.group(1) for m in re.finditer(src["pattern"], text, re.MULTILINE)]
    if "uv_lock" in check:
        lock = tomllib.loads(ctx.read(check["uv_lock"]))
        name = _norm(tool["package"])
        return [str(pk["version"]) for pk in lock.get("package", []) if _norm(pk.get("name", "")) == name]
    if "pnpm_lock" in check:
        lock = yaml.safe_load(ctx.read(check["pnpm_lock"]))
        importer = (lock.get("importers") or {}).get(".") or {}
        found = []
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            entry = (importer.get(section) or {}).get(tool["package"])
            if entry:
                found.append(str(entry["version"]).split("(")[0])
        return found
    if "json" in check:
        src = check["json"]
        value: Any = json.loads(ctx.read(src["file"]))
        for part in src["pointer"].strip("/").split("/"):
            value = value.get(part) if isinstance(value, dict) else None
        return [] if value is None else [str(value)]
    if "pyproject" in check:
        project = tomllib.loads(ctx.read(check["pyproject"])).get("project") or {}
        name = _norm(tool["package"])
        found = []
        for req in project.get("dependencies") or []:
            m = re.match(r"^\s*([A-Za-z0-9._-]+)(.*)$", req)
            if m and _norm(m.group(1)) == name:
                found.append(re.sub(r"\s+", "", m.group(2)))
        return found
    if "package_json" in check:
        src = check["package_json"]
        section = json.loads(ctx.read(src["file"])).get(src["field"]) or {}
        return [str(section[tool["package"]])] if tool["package"] in section else []
    raise ValueError("no source")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def check_manifest(path: str, m: dict[str, Any], ctx: Context, p: Problems, claims: dict) -> None:
    workflow = f".github/workflows/{m['workflow']}"
    try:
        doc = ctx.workflow(workflow)
    except FileNotFoundError:
        p.add(path, f"workflow {m['workflow']} not found")
        return
    triggers = doc.get("on") or doc.get(True) or {}
    if not (isinstance(triggers, dict) and "schedule" in triggers):
        p.add(path, f"{m['workflow']} has no weekly schedule (canary)")
    for i, pkg in enumerate(m.get("packages") or []):
        for check in pkg.get("checks") or []:
            kind = check["field"].split(".", 1)[1]
            expected = pkg["runtimes"].get(kind)
            where = f"{path}: packages[{i}] {check['field']}"
            if expected is None:
                p.add(where, "checked but not declared")
                continue
            found = _safe_find(ctx, check, {}, workflow, where, p)
            if found is not None and sorted(set(found)) != sorted(set(expected)):
                p.add(where, f"manifest says {expected}, {_src(check)} has {sorted(set(found))}")
    for i, tool in enumerate(m["tools"]):
        if isinstance(tool.get("locked"), dict):
            where = f"{path}: tools[{i}] ({tool['name']}) locked"
            found = _safe_find(ctx, tool["locked"], tool, workflow, where, p)
            if found is not None and len(set(found)) != 1:
                p.add(where, f"expected one version of {tool['package']} at {_src(tool['locked'])}, found {found}")
        if isinstance(tool.get("supported"), dict):
            where = f"{path}: tools[{i}] ({tool['name']}) supported"
            found = _safe_find(ctx, tool["supported"], tool, workflow, where, p)
            if found is not None and len(found) != 1:
                p.add(
                    where, f"expected one requirement on {tool['package']} at {_src(tool['supported'])}, found {found}"
                )
        for check in tool["checks"]:
            field = check["field"]
            expected = tool.get(field)
            where = f"{path}: tools[{i}] ({tool['name']}) {field}"
            if expected is None:
                p.add(where, "checked but null in the manifest")
                continue
            found = _safe_find(ctx, check, tool, workflow, where, p)
            if found is None:
                continue
            if "matrix" in check:
                if expected not in found:
                    p.add(where, f"manifest says {expected!r}, {_src(check)} has {found}")
                if field in VERSION_FIELDS:
                    key = (check.get("workflow", workflow), check["matrix"]["job"], check["matrix"]["key"])
                    claims.setdefault(key, set()).add(expected)
            elif not found:
                p.add(where, f"nothing found at {_src(check)}")
            elif any(f != expected for f in found):
                p.add(where, f"manifest says {expected!r}, {_src(check)} has {sorted(set(found))}")


def _safe_find(ctx, check, tool, workflow, where, p) -> list[str] | None:
    try:
        return find(ctx, check, tool, workflow)
    except (LookupError, OSError, ValueError, KeyError, TypeError, re.error, yaml.YAMLError) as e:
        p.add(where, f"cannot read {_src(check)}: {e}")
        return None


def _src(check: dict[str, Any]) -> str:
    for s in SOURCES:
        if s in check:
            value = check[s]
            return f"{s} {json.dumps(value, ensure_ascii=False)}"
    return "?"


def check_closure(ctx: Context, claims: dict, p: Problems) -> None:
    """Every concrete version in a checked matrix key is declared by a manifest
    (a release line such as "1.x" is not concrete)."""
    for (workflow, job, key), declared in sorted(claims.items()):
        for value in matrix_values(ctx.job(workflow, job), key):
            if VERSION.match(value) and not MOVING.match(value) and value not in declared:
                p.add(
                    workflow,
                    f"job {job} tests {key} {value}, which no compat.json declares "
                    "(update the manifest, then run check-connectors-compat.py --fix)",
                )


# --- badges -----------------------------------------------------------------


def _shield(text: str) -> str:
    return urllib.parse.quote(text.replace("-", "--").replace("_", "__"), safe="")


def tested_range(tool: dict[str, Any]) -> str:
    """Short range for the badge. A version read from a lock file is left out,
    so that weekly dependency updates do not change the READMEs."""
    low, canary = tool.get("lowest"), tool.get("canary")
    locked = tool.get("locked") if isinstance(tool.get("locked"), str) else None
    if low and canary == "latest":
        return f"{low} to latest"
    parts = []
    if low and locked and low != locked:
        parts.append(f"{low} to {locked}")
    elif low or locked:
        parts.append(str(low or locked) + ("+" if low and not locked and not canary else ""))
    if canary:
        parts.append(canary)
    return ", ".join(parts)


def anchor(title: str) -> str:
    """Id of the connector's heading on the page (as github-slugger makes it)."""
    return re.sub(r"[^a-z0-9 _-]", "", title.lower()).replace(" ", "-")


def badge_line(m: dict[str, Any], package: str | None) -> str:
    tools = m["tools"]
    tool = next((t for t in tools if package and t.get("for") == package), None)
    tool = tool or next((t for t in tools if "for" not in t), tools[0])
    rng = tested_range(tool)
    label = f"tested with {tool['name']}"
    shield = f"https://img.shields.io/badge/{_shield(label)}-{_shield(rng)}-informational"
    runs = f"https://github.com/{REPO}/actions/workflows/{m['workflow']}"
    return (
        f"[![Tested with {tool['name']} {rng}]({shield})]({DOCS_PAGE}#{anchor(m['title'])}) "
        f"[![Weekly canary]({runs}/badge.svg?event=schedule)]({runs}?query=event%3Aschedule)"
    )


def readmes(m: dict[str, Any]) -> list[tuple[str, str | None]]:
    out = [(pkg["readme"], pkg["name"]) for pkg in m.get("packages") or []]
    if m.get("readme"):
        out.append((m["readme"], None))
    return out


def with_badge(text: str, line: str) -> str:
    lines = text.split("\n")
    for i, existing in enumerate(lines):
        if BADGE_MARK in existing and existing.startswith("[![Tested with "):
            lines[i] = line
            return "\n".join(lines)
    for i, existing in enumerate(lines):
        if existing.startswith("# "):
            return "\n".join(lines[: i + 1] + ["", line] + lines[i + 1 :])
    return "\n".join([line, ""] + lines)


def check_badges(m: dict[str, Any], ctx: Context, p: Problems, fix: bool) -> None:
    for readme, package in readmes(m):
        line = badge_line(m, package)
        try:
            text = ctx.read(readme)
        except OSError:
            p.add(readme, "README not found")
            continue
        if line in text.split("\n"):
            continue
        if fix:
            (ROOT / readme).write_text(with_badge(text, line), encoding="utf-8")
            print(f"fixed: {readme}")
        else:
            p.add(readme, f"compatibility badges missing or out of date; expected the line:\n    {line}")


# --- main -------------------------------------------------------------------


def load_manifests(read: Reader, paths: list[str], p: Problems) -> dict[str, dict[str, Any]]:
    out = {}
    for path in paths:
        try:
            m = json.loads(read(path))
        except (OSError, json.JSONDecodeError) as e:
            p.add(path, f"cannot read: {e}")
            continue
        if validate_shape(path, m, p):
            out[path] = m
    return out


def run(
    read: Reader = disk_reader,
    fix: bool = False,
    manifests: list[str] | None = None,
    workflows: list[str] | None = None,
) -> Problems:
    p = Problems()
    ctx = Context(read)
    found = load_manifests(read, manifest_paths() if manifests is None else manifests, p)
    by_workflow: dict[str, list[str]] = {}
    for path, m in found.items():
        by_workflow.setdefault(m["workflow"], []).append(path)
    for wf in workflow_paths() if workflows is None else workflows:
        name = Path(wf).name
        owners = by_workflow.get(name, [])
        if len(owners) != 1:
            p.add(wf, f"must be described by exactly one compat.json (found {len(owners)})")
    titles: dict[str, str] = {}
    for path, m in found.items():
        if not re.fullmatch(r"[A-Za-z0-9 ._-]+", m["title"]):
            p.add(path, "title must be plain ASCII (letters, digits, spaces, . _ -): the badges link to its anchor")
        if anchor(m["title"]) in titles:
            p.add(path, f"title has the same anchor as {titles[anchor(m['title'])]}")
        titles[anchor(m["title"])] = path
    claims: dict = {}
    for path, m in found.items():
        check_manifest(path, m, ctx, p, claims)
        check_badges(m, ctx, p, fix)
    check_closure(ctx, claims, p)
    return p


def self_test() -> int:
    """Mutate the real files in memory and check that each mutation is caught."""
    base = run()
    if base:
        print("the repository itself does not pass:", *base, sep="\n  ")
        return 1
    manifests = manifest_paths()
    workflows = workflow_paths()

    def overlay(changes: dict[str, str]) -> Reader:
        return lambda path: changes[path] if path in changes else disk_reader(path)

    def replaced(path: str, pattern: str, new: str) -> dict[str, str]:
        """Replace the first match of a regex (built from the manifests' own
        values, so that the self-test follows version updates)."""
        text = disk_reader(path)
        changed, count = re.subn(pattern, new, text, count=1, flags=re.MULTILINE)
        if not count:
            raise SystemExit(f"self-test: {pattern!r} not found in {path}; update the self-test")
        return {path: changed}

    def manifest_edit(path: str, edit: Callable[[dict], None]) -> dict[str, str]:
        m = json.loads(disk_reader(path))
        edit(m)
        return {path: json.dumps(m)}

    def load(key: str) -> dict[str, Any]:
        return json.loads(disk_reader(f"integrations/{key}/compat.json"))

    lit = "integrations/litellm/compat.json"
    lit_wf = ".github/workflows/integrations-litellm.yml"
    lit_m = load("litellm")
    low = re.escape(lit_m["tools"][0]["lowest"])
    newest_python = re.escape(lit_m["packages"][0]["runtimes"]["python"][-1])
    opencode_low = re.escape(load("opencode")["tools"][0]["lowest"])
    openclaw_low = re.escape(load("openclaw")["tools"][0]["lowest"])
    readme = lit_m["packages"][0]["readme"]
    cases: dict[str, dict[str, str]] = {
        "lowest version bumped in the workflow only": replaced(lit_wf, rf'litellm: "{low}"', 'litellm: "0.0.1"'),
        "extra version added to a matrix": replaced(
            lit_wf, r"^( +)litellm: locked$", r'\1litellm: locked\n          - litellm: "0.0.2"'
        ),
        "canary row removed": replaced(lit_wf, r"litellm: latest", "litellm: locked"),
        "python version changed in the matrix": replaced(lit_wf, rf'python: "{newest_python}"', 'python: "3.99"'),
        "manifest lowest changed only": manifest_edit(lit, lambda m: m["tools"][0].update(lowest="0.0.1")),
        "lock file without the tool": manifest_edit(
            lit, lambda m: m["tools"][0].update(locked={"uv_lock": "integrations/otel/uv.lock"})
        ),
        "locked version not the one pinned in the workflow": manifest_edit(
            "integrations/openhands/compat.json", lambda m: m["tools"][0].update(locked="0.0.1")
        ),
        "supported range source without the tool": manifest_edit(
            lit, lambda m: m["tools"][0].update(supported={"pyproject": "integrations/goose/pyproject.toml"})
        ),
        "unchecked version": manifest_edit(
            lit, lambda m: m["tools"][0].update(checks=[c for c in m["tools"][0]["checks"] if c["field"] != "lowest"])
        ),
        "unknown field": manifest_edit(lit, lambda m: m.update(extra=1)),
        "env variable changed": replaced(
            ".github/workflows/integrations-opencode.yml",
            rf'OPENCODE_LOWEST: "{opencode_low}"',
            'OPENCODE_LOWEST: "0.0.1"',
        ),
        "version in a script changed": replaced(
            ".github/workflows/integrations-openclaw.yml", rf'version="{openclaw_low}"', 'version="0.0.1"'
        ),
        "version in a pinned file changed": replaced(
            "integrations/goose/e2e/goose-versions.txt", r"^lowest(\s+)\S+", r"lowest\g<1>0.0.1"
        ),
        "README badge out of date": replaced(readme, re.escape(badge_line(lit_m, lit_m["packages"][0]["name"])), "-"),
    }
    failed = 0
    for name, changes in cases.items():
        problems = run(overlay(changes), manifests=manifests, workflows=workflows)
        status = "detected" if problems else "NOT DETECTED"
        failed += not problems
        print(f"{status:>12}: {name}" + (f"  ({problems[0].splitlines()[0]})" if problems else ""))
    missing = run(manifests=[m for m in manifests if m != lit], workflows=workflows)
    print(f"{'detected' if missing else 'NOT DETECTED':>12}: workflow without a manifest")
    failed += not missing
    return 1 if failed else 0


def resolved(read: Reader = disk_reader) -> dict[str, dict[str, dict[str, str | None]]]:
    """Versions and ranges read from lock files and package metadata (compared,
    in CI, with what the docs generator reads: `gen-connectors.mjs --resolved`)."""
    ctx = Context(read)
    out: dict[str, dict[str, dict[str, str | None]]] = {}
    for path in manifest_paths():
        m = json.loads(read(path))
        tools = out.setdefault(m["key"], {})
        for tool in m["tools"]:
            entry: dict[str, str | None] = {}
            for field in ("locked", "supported"):
                value = tool.get(field)
                if isinstance(value, dict):
                    found = find(ctx, value, tool, "")
                    value = found[0] if found else None
                entry[field] = value
            tools[tool["package"]] = entry
    return out


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    if "--resolved" in argv:
        print(json.dumps(resolved(), indent=2, sort_keys=True))
        return 0
    problems = run(fix="--fix" in argv)
    if "--fix" in argv:
        problems = run()
    for problem in problems:
        print(f"::error::{problem}" if os.environ.get("GITHUB_ACTIONS") else problem)
    if problems:
        print(f"{len(problems)} problem(s) in the connector compatibility manifests.", file=sys.stderr)
        return 1
    print(f"{len(manifest_paths())} compatibility manifests match the workflows, lock files and READMEs.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
