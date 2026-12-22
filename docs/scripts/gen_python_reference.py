# SPDX-License-Identifier: Apache-2.0
"""Writes the Markdown reference of the public API of the undenia package.

Run by gen-reference.mjs with ``python -I``; the package source directory is
given by UNDENIA_SDK_SRC. Only names listed in ``undenia.__all__`` are
documented, with their signature and docstring.
"""

from __future__ import annotations

import inspect
import os
import re
import sys


def _doc(obj: object) -> str:
    text = inspect.cleandoc(inspect.getdoc(obj) or "").strip()
    # reStructuredText roles and literals to Markdown code spans.
    text = re.sub(r":(?:mod|class|func|meth|attr|data|exc|obj):`~?([^`]+)`", r"`\1`", text)
    return re.sub(r"``([^`]+)``", r"`\1`", text)


def _signature(name: str, obj: object) -> str:
    try:
        return f"{name}{inspect.signature(obj)}"  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return name


def _block(code: str) -> str:
    return f"```python\n{code}\n```"


def _member_lines(cls: type) -> list[str]:
    lines: list[str] = []
    for attr, value in cls.__dict__.items():
        if attr.startswith("_"):
            continue
        func = value.__func__ if isinstance(value, (staticmethod, classmethod)) else value
        if isinstance(value, property):
            lines += ["", f"#### `{attr}` (property)", ""]
            doc = _doc(value)
        elif inspect.isfunction(func):
            lines += ["", f"#### `{attr}`", "", _block(_signature(attr, func))]
            doc = _doc(func)
        else:
            continue
        if doc:
            lines += ["", doc]
    return lines


def main() -> None:
    sys.path.insert(0, os.environ["UNDENIA_SDK_SRC"])
    import undenia  # noqa: PLC0415

    out: list[str] = [_doc(undenia), "", f"Version: `{undenia.__version__}`"]
    for name in sorted(n for n in undenia.__all__ if not n.startswith("_")):
        obj = getattr(undenia, name)
        if inspect.isclass(obj):
            out += ["", f"## `{name}`", "", _block(f"class {_signature(name, obj)}")]
            doc = _doc(obj)
            if doc:
                out += ["", doc]
            out += _member_lines(obj)
        elif callable(obj):
            out += ["", f"## `{name}`", "", _block(_signature(name, obj))]
            doc = _doc(obj)
            if doc:
                out += ["", doc]
    print("\n".join(out))


if __name__ == "__main__":
    main()
