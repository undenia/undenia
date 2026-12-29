# SPDX-License-Identifier: Apache-2.0
"""Makes the end-to-end modules importable."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))
