# SPDX-License-Identifier: Apache-2.0
"""Print the installed versions of the distributions named, as JSON."""

from __future__ import annotations

import json
import sys
from importlib.metadata import PackageNotFoundError, version


def _version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "not installed"


print(json.dumps({n: _version(n) for n in [*sys.argv[1:], "opentelemetry-sdk"]}, sort_keys=True))
