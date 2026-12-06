"""In-memory session store for open GPA projects.

One MCP tool call is stateless, but editing a GpaProject needs several calls against the
same object (and, for add_room, a re-open between dependent calls -- see generate.py's own
docstrings). This store holds one GpaProject per session_id so tools can share it across
calls, mirroring the pattern already used by the gpa_generate_* scripts.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pygira.exceptions import InvalidInputError

if TYPE_CHECKING:
    from pygira.gpa.reader import GpaProject


@dataclass
class Session:
    """One open GPA project plus where it came from, for a later diff/save/upload step.

    ``source_snapshot`` is the exact bytes the project was opened from (a local file's bytes
    or the X1 export's bytes), kept so an upload preview can diff the edited project against
    what the target device is actually running right now -- not against a stale earlier
    export, and not against guesswork. ``source_host`` is set only when the project came
    from ``gpa_export_from_x1``, and an upload tool should refuse to target a different host
    unless the caller explicitly overrides that.
    """

    project: GpaProject
    source_path: str | None = None
    source_host: str | None = None
    source_snapshot: bytes | None = None
    created_functions: list[str] = field(default_factory=list)
    removed_functions: list[str] = field(default_factory=list)


class SessionStore:
    """Holds open sessions by id. Not persisted; gone when the server process exits."""

    def __init__(self) -> None:
        """Start with no open sessions."""
        self._sessions: dict[str, Session] = {}

    def create(
        self,
        project: GpaProject,
        *,
        source_path: str | None = None,
        source_host: str | None = None,
        source_snapshot: bytes | None = None,
    ) -> str:
        """Store a newly-opened project and return its session id."""
        session_id = str(uuid.uuid4())
        self._sessions[session_id] = Session(
            project=project,
            source_path=source_path,
            source_host=source_host,
            source_snapshot=source_snapshot,
        )
        return session_id

    def get(self, session_id: str) -> Session:
        """Return the session, or raise InvalidInputError if it is unknown."""
        session = self._sessions.get(session_id)
        if session is None:
            msg = (
                f"unknown session_id {session_id!r}; call gpa_open_file or gpa_export_from_x1 first"
            )
            raise InvalidInputError(msg)
        return session

    def replace_project(self, session_id: str, project: GpaProject) -> None:
        """Swap in a re-opened GpaProject after a write (same session, fresh parse)."""
        self.get(session_id).project = project

    def close(self, session_id: str) -> None:
        """Drop a session. Safe to call on an id that is already gone."""
        self._sessions.pop(session_id, None)

    def list_ids(self) -> list[str]:
        """Return every currently open session id."""
        return list(self._sessions.keys())


__all__ = ["Session", "SessionStore"]
