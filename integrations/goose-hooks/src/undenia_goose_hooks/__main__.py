# SPDX-License-Identifier: Apache-2.0
"""``python -m undenia_goose_hooks``: the hook (``hook``) or the installer."""

from __future__ import annotations

import sys


def _run() -> int:
    if sys.argv[1:2] == ["hook"]:
        # Hot path, run by Goose for every tool call: import only the hook.
        from ._hook import main  # noqa: PLC0415 - keep the hot path's imports small

        return main(sys.argv[2:])
    from ._cli import main as cli_main  # noqa: PLC0415

    return cli_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(_run())
