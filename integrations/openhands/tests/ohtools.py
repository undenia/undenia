# SPDX-License-Identifier: Apache-2.0
"""A real OpenHands tool for the integration tests: it writes a file in the workspace.

Defined here so the tests need only ``openhands-sdk``; the terminal and file
editor tools of ``openhands-tools`` are tested too when it is installed.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar, Self

from openhands.sdk.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field


class WriteNoteAction(Action):  # type: ignore[misc]
    """Write a note into a file of the workspace."""

    path: str = Field(description="File name, relative to the workspace.")
    note: str = Field(description="Text to write.")


class WriteNoteObservation(Observation):  # type: ignore[misc]
    """Result of writing a note."""


class WriteNoteExecutor(ToolExecutor):  # type: ignore[misc]
    def __init__(self, root: Path) -> None:
        self.root = root

    def __call__(self, action: WriteNoteAction, conversation: Any = None) -> WriteNoteObservation:
        target = (self.root / action.path).resolve()
        if self.root.resolve() not in target.parents:
            refused: WriteNoteObservation = WriteNoteObservation.from_text(
                text="refused: outside", is_error=True
            )
            return refused
        target.write_text(action.note)
        done: WriteNoteObservation = WriteNoteObservation.from_text(
            text=f"wrote {len(action.note)} chars"
        )
        return done


class WriteNoteTool(ToolDefinition[WriteNoteAction, WriteNoteObservation]):  # type: ignore[misc]
    """Writes notes."""

    user_selectable: ClassVar[bool] = False

    @classmethod
    def create(cls, conv_state: Any = None, **params: Any) -> Sequence[Self]:
        root = Path(conv_state.workspace.working_dir) if conv_state is not None else Path.cwd()
        return [
            cls(
                description="Write a note into a file of the workspace.",
                action_type=WriteNoteAction,
                observation_type=WriteNoteObservation,
                executor=WriteNoteExecutor(root),
                annotations=ToolAnnotations(
                    readOnlyHint=False,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=False,
                ),
            )
        ]


register_tool(WriteNoteTool.name, WriteNoteTool)
