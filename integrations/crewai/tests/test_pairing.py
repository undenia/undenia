# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from crewai_undenia._pairing import Pairer


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_start_then_end() -> None:
    p = Pairer()
    assert p.add_start("k", "s") == []
    assert p.pending == 1
    assert p.add_end("k", "e") == [("s", "e")]
    assert p.pending == 0


def test_end_then_start() -> None:
    p = Pairer()
    assert p.add_end("k", "e") == []
    assert p.add_start("k", "s") == [("s", "e")]


def test_duplicates_are_dropped() -> None:
    p = Pairer()
    p.add_start("k", "s")
    p.add_start("k", "s2")
    p.add_end("k", "e")
    assert p.add_end("k", "e2") == []
    assert p.add_start("k", "s3") == []
    p.add_end("j", "e")
    assert p.add_end("j", "e2") == []
    assert p.duplicates == 4


def test_lonely_end_expires() -> None:
    clock = Clock()
    p = Pairer(end_grace=10, clock=clock)
    p.add_end("k", "e")
    clock.now = 5
    assert p.add_start("other", "s") == []
    clock.now = 11
    assert p.add_start("x", "s") == [(None, "e")]
    assert p.add_start("k", "late") == []  # its pair was already declared
    assert p.duplicates == 1


def test_bounded() -> None:
    p = Pairer(max_pending=2)
    p.add_start(1, "a")
    p.add_start(2, "b")
    assert p.add_start(3, "c") == [("a", None)]
    p.add_end(10, "x")
    p.add_end(11, "y")
    assert p.add_end(12, "z") == [(None, "x")]


def test_drain() -> None:
    p = Pairer()
    p.add_start(1, "a")
    p.add_end(2, "b")
    assert p.drain() == [("a", None), (None, "b")]
    assert p.pending == 0
    assert p.add_end(1, "late") == []
