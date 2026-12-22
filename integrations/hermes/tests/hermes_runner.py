# SPDX-License-Identifier: Apache-2.0
"""Run a real Hermes Agent headless against the fake provider (tests, fixtures, e2e).

``hermes chat -Q -q <prompt>`` runs one turn without a terminal. Each runner gets
its own ``HERMES_HOME`` with a ``config.yaml`` that points Hermes at an
OpenAI-compatible endpoint and enables the given plugins. Since Hermes 1.0 the
CLI hands the session to a background gateway process (``--idle-exit``) that
loads the plugins; :meth:`HermesHome.stop` stops it.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path


def hermes_executable() -> str | None:
    """The ``hermes`` command of the running environment, or ``$HERMES_BIN``."""
    explicit = os.environ.get("HERMES_BIN")
    if explicit:
        return explicit
    import sys

    candidate = Path(sys.executable).with_name("hermes")
    if candidate.exists():
        return str(candidate)
    return shutil.which("hermes")


class HermesHome:
    """A throwaway ``HERMES_HOME`` configured for a custom OpenAI-compatible provider."""

    def __init__(
        self,
        root: Path,
        *,
        base_url: str,
        api_key: str = "test-provider-credential",
        plugins: Sequence[str] = ("undenia",),
        model: str = "fake-model",
        hermes: str | None = None,
    ) -> None:
        self.root = root
        self.hermes = hermes or hermes_executable() or "hermes"
        self.tag = f"{root}:{os.getpid()}:{time.monotonic_ns()}"
        root.mkdir(parents=True, exist_ok=True)
        enabled = "".join(f"\n    - {name}" for name in plugins)
        (root / "config.yaml").write_text(
            f"""model:
  provider: custom
  base_url: {base_url}
  default: {model}
  api_key: {api_key}
plugins:
  enabled:{enabled}
security:
  allow_lazy_installs: false
""",
            encoding="utf-8",
        )

    def install_source_plugin(self, plugins_dir: Path | None = None) -> Path:
        """Install the connector from this checkout as a directory plugin named ``undenia``.

        Hermes 1.x runs plugins in the environment its package manager builds, where
        a package installed next to the test runner is not visible; the directory
        plugin puts the checkout's ``src`` and the SDK on ``sys.path`` instead (what
        ``hermes plugins install .../integrations/hermes/plugin`` does with PyPI).
        """
        here = Path(__file__).resolve().parents[1]
        paths = [str(here / "src"), str(here.parents[1] / "sdks" / "python" / "src")]
        target = (plugins_dir or self.root / "plugins") / "undenia"
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(here / "plugin" / "plugin.yaml", target / "plugin.yaml")
        (target / "__init__.py").write_text(
            "import sys\n"
            f"for _p in {paths!r}:\n"
            "    if _p not in sys.path:\n"
            "        sys.path.insert(0, _p)\n"
            "from hermes_undenia import register  # noqa: E402\n",
            encoding="utf-8",
        )
        return target

    def env(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            # PYTEST_*: Hermes 1.x refuses to open a real state.db under pytest.
            if not k.startswith(("UNDENIA_", "HERMES_", "OPENAI_", "OPENROUTER_", "PYTEST_"))
        }
        # The tag lets stop() find the processes started for this home, including a
        # Hermes 1.x gateway, which runs from the default home rather than a profile's.
        env.update({"HERMES_HOME": str(self.root), "NO_COLOR": "1", "UNDENIA_RUNNER_TAG": self.tag})
        # Hermes 1.x also refuses a real state.db when an ancestor process is pytest;
        # these homes are throwaway, so its documented escape hatch is safe here.
        env["HERMES_STATE_DB_GUARD_BYPASS"] = "1"
        if extra:
            env.update(extra)
        return env

    def chat(
        self,
        prompt: str,
        *,
        env: Mapping[str, str] | None = None,
        toolsets: str = "file",
        timeout: float = 170,
    ) -> subprocess.CompletedProcess[str]:
        """One headless turn. Returns the finished process (stdout holds the answer)."""
        return subprocess.run(  # noqa: S603 - the hermes command under test
            [self.hermes, "chat", "-Q", "-q", prompt, "-t", toolsets, "--yolo"],
            env=self.env(env),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def stop(self, env: Mapping[str, str] | None = None) -> None:
        """Stop the background gateway Hermes 1.x may have started for this home.

        A Hermes 1.x gateway keeps the environment it was started with: stop it
        before running with other ``UNDENIA_*`` variables.
        """
        with contextlib.suppress(Exception):
            subprocess.run(  # noqa: S603 - the hermes command under test
                [self.hermes, "gateway", "stop"],
                env=self.env(env),
                capture_output=True,
                timeout=60,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        # Whatever is left that was started for this home (Linux /proc only).
        proc = Path("/proc")
        if not proc.is_dir():
            return
        needle = f"UNDENIA_RUNNER_TAG={self.tag}".encode()
        for entry in proc.iterdir():
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            with contextlib.suppress(OSError):
                if needle in (entry / "environ").read_bytes().split(b"\0"):
                    os.kill(int(entry.name), signal.SIGTERM)
        time.sleep(0.5)
