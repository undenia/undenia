# SPDX-License-Identifier: Apache-2.0
"""Importing this module turns the connector on, configured from the environment.

For the OpenHands agent server, which imports extra modules at startup::

    python -m openhands.agent_server --import-modules openhands_undenia.auto
"""

from __future__ import annotations

from ._instrument import instrument_from_env

recorder = instrument_from_env()
