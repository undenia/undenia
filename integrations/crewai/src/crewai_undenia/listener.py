# SPDX-License-Identifier: Apache-2.0
"""Importing this module registers one :class:`UndeniaListener` configured from the environment.

::

    import crewai_undenia.listener  # noqa: F401

Python imports a module once, so the listener is registered once per
process however many times the module is imported. It is available as
``crewai_undenia.listener.listener`` (for ``flush()``, ``stats`` ...).
See :func:`crewai_undenia.listener_from_env` for the variables.
"""

from __future__ import annotations

from ._listener import UndeniaListener, listener_from_env

__all__ = ["listener"]

listener: UndeniaListener = listener_from_env()
