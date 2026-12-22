# SPDX-License-Identifier: Apache-2.0
"""``undenia-goose-hooks``: install, check or remove the plugin; run the hook."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from ._config import (
    CONFIG_FILE,
    DEFAULT_AGENT_ID,
    DEFAULT_AGENT_NAME,
    DEFAULT_TIMEOUT,
    ConfigError,
    parse_config,
)
from ._hook import main as hook_main
from ._install import (
    InstallError,
    check_plugin,
    default_goose_config,
    default_plugin_dir,
    describe_versions,
    gateway_routed_extensions,
    goose_version,
    install_plugin,
    split_args,
    uninstall_plugin,
)
from ._mapping import MODES
from ._version import __version__

__all__ = ["build_parser", "main"]


def _plugin_dir(args: argparse.Namespace) -> Path:
    if args.plugin_dir:
        return Path(args.plugin_dir).expanduser().resolve()
    project = Path(args.project).expanduser().resolve() if args.project else None
    return default_plugin_dir(os.environ, project)


def _goose_bin(value: str | None) -> str | None:
    if value:
        return value
    return shutil.which("goose")


def cmd_install(args: argparse.Namespace) -> int:
    env = os.environ
    goose_config = Path(args.goose_config) if args.goose_config else default_goose_config(env)
    skip = split_args(args.skip_extension)
    routed: list[str] = []
    if not args.record_routed:
        routed = gateway_routed_extensions(goose_config, args.gateway)
    version = args.goose_version
    goose = None if args.goose_version else _goose_bin(args.goose)
    if goose:
        version = goose_version(goose)
    endpoint = args.endpoint or env.get("UNDENIA_ENDPOINT") or None
    try:
        config = parse_config(
            {
                "endpoint": endpoint,
                "agent_id": args.agent_id,
                "agent_name": args.agent_name,
                "mode": args.mode,
                "skip_extensions": [*dict.fromkeys([*skip, *routed])],
                "goose_version": version,
                "timeout": args.timeout,
                "token_file": str(Path(args.token_file).expanduser().resolve())
                if args.token_file
                else None,
                "log_file": args.log_file,
            }
        )
    except ConfigError as exc:
        raise InstallError(str(exc)) from exc
    plugin_dir = _plugin_dir(args)
    result = install_plugin(plugin_dir, config, force=args.force, dry_run=args.dry_run)
    verb = "would write" if args.dry_run else "wrote"
    for path in result.written:
        print(f"{verb} {path}")
    for note in result.notes:
        print(f"note: {note}")
    if routed:
        print(f"not declared (already recorded by undenia-gateway): {', '.join(routed)}")
    for note in describe_versions(version):
        print(f"note: {note}")
    if not endpoint:
        print("note: no --endpoint: events go to the local sensor's default socket")
    print(f"mode: {config.mode}; agent: {config.agent_id}; hook deadline: {config.timeout:g} s")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    project = Path(args.project).expanduser().resolve() if args.project else None
    problems = check_plugin(
        _plugin_dir(args),
        os.environ,
        goose_config=Path(args.goose_config) if args.goose_config else None,
        goose_bin=_goose_bin(args.goose),
        project=project,
    )
    for problem in problems:
        print(("problem: " if problem.fatal else "note: ") + problem.message)
    if not any(p.fatal for p in problems):
        print(f"Goose tool calls are declared to Undenia by {_plugin_dir(args)}")
        return 0
    return 1


def cmd_uninstall(args: argparse.Namespace) -> int:
    plugin_dir = _plugin_dir(args)
    if uninstall_plugin(plugin_dir, dry_run=args.dry_run):
        print(("would remove " if args.dry_run else "removed ") + str(plugin_dir))
    else:
        print(f"nothing to remove at {plugin_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="undenia-goose-hooks",
        description="Declare Goose's built-in tool calls to Undenia through Goose plugin hooks.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def scope(p: argparse.ArgumentParser) -> None:
        group = p.add_mutually_exclusive_group()
        group.add_argument(
            "--project", help="install in <project>/.agents/plugins/undenia instead of ~"
        )
        group.add_argument("--plugin-dir", help="exact plugin directory")
        p.add_argument("--goose-config", help="Goose's config.yaml (default: Goose's own)")
        p.add_argument("--goose", help="Goose binary (default: `goose` on PATH)")

    install = sub.add_parser("install", help="write the Goose plugin")
    scope(install)
    install.add_argument(
        "--endpoint", help="https://<gateway> or unix:///path (default: $UNDENIA_ENDPOINT)"
    )
    install.add_argument("--agent-id", default=DEFAULT_AGENT_ID)
    install.add_argument("--agent-name", default=DEFAULT_AGENT_NAME)
    install.add_argument("--mode", choices=MODES, default="post")
    install.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="seconds the hook may spend sending (default %(default)s)",
    )
    install.add_argument(
        "--skip-extension",
        action="append",
        default=[],
        help="extension whose tools are not declared (repeatable, comma-separated)",
    )
    install.add_argument("--gateway", help="gateway URL, to recognise extensions routed through it")
    install.add_argument(
        "--record-routed",
        action="store_true",
        help="also declare tools of extensions already routed through undenia-gateway",
    )
    install.add_argument("--token-file", help="file holding the gateway token (mode 600)")
    install.add_argument("--log-file", help="where the hook logs failures (no content)")
    install.add_argument("--goose-version", help="Goose version for via.version (skip detection)")
    install.add_argument("--force", action="store_true", help="replace a foreign plugin dir")
    install.add_argument("--dry-run", action="store_true")
    install.set_defaults(func=cmd_install)

    check = sub.add_parser("check", help="exit 1 if the hook would not record")
    scope(check)
    check.set_defaults(func=cmd_check)

    uninstall = sub.add_parser("uninstall", help="remove the plugin")
    scope(uninstall)
    uninstall.add_argument("--dry-run", action="store_true")
    uninstall.set_defaults(func=cmd_uninstall)

    hook = sub.add_parser("hook", help=f"run by Goose: reads the event on stdin ({CONFIG_FILE})")
    hook.set_defaults(func=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["hook"]:
        # The hot path: no argument parsing, never fails.
        return hook_main(argv[1:])
    args = build_parser().parse_args(argv)
    try:
        code: int = args.func(args)
    except InstallError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return code
