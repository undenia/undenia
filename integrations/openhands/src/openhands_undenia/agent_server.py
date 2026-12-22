# SPDX-License-Identifier: Apache-2.0
"""Run the OpenHands agent server with the connector on.

``python -m openhands_undenia.agent_server [agent server options]`` is
``python -m openhands.agent_server`` after :func:`instrument_from_env`: every
conversation the server runs, and every model call it makes, is declared.
"""

from __future__ import annotations

import runpy

from ._instrument import instrument_from_env


def main() -> None:
    instrument_from_env()
    runpy.run_module("openhands.agent_server", run_name="__main__", alter_sys=True)


if __name__ == "__main__":  # pragma: no cover - entry point
    main()
