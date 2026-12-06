"""MCP server: open, inspect, edit, check and save a Gira Project Assistant (.gpa) project.

Tool names are prefixed ``gpa_`` so they stand out in a mixed tool list. Every tool that
takes a ``session_id`` operates on a project already opened by ``gpa_open_file`` or
``gpa_export_from_x1`` (see ``sessions.py``): editing tools return the session unchanged in
place (same pattern as the ``gpa_generate_*`` scripts: ``GpaProject`` buffers writes and
only re-parses them on the next ``GpaProject(project.to_bytes())``, which these tools do for
you after every edit so IDs returned from one call are valid in the next).

Security boundaries (see docs/gpa-mcp-design.md for the full rationale):
- No tool accepts a password directly. ``gpa_export_from_x1`` takes a ``password_env_var``
  naming an environment variable the server process already has, never the secret itself.
- There is no "upload to a real device" tool yet. ``device.py`` (which this module reuses
  for export) is deliberately read-only; writing a program to a real X1/G1 is a separate,
  not-yet-built capability that will require an explicit per-call confirmation argument
  before it is added, per the project's own "never program a device without an explicit per
  device yes" rule.
- Every edit is additive or an explicit removal the caller asked for by id; nothing is ever
  silently rewritten. ``gpa_save_file`` only ever writes to the path the caller gave it.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from pydantic import Field

from pygira.exceptions import InvalidInputError
from pygira.gpa.check import check_project
from pygira.gpa.device import export_project
from pygira.gpa.generate import SlotBinding, add_function, add_room, remove_function
from pygira.gpa.reader import GpaProject
from pygira.gpa.templates import TEMPLATES
from pygira.gpa_mcp.sessions import SessionStore

try:
    from mcp.server.mcpserver import MCPServer
except ImportError as exc:  # pragma: no cover - exercised only when mcp<2 is installed
    msg = (
        "pygira.gpa_mcp requires the 'mcp' package (v2 API, MCPServer). "
        "Install it with `pip install 'mcp>=2'`."
    )
    raise ImportError(msg) from exc

server = MCPServer(
    name="pygira-gpa",
    title="Gira Project Assistant editor",
    instructions=(
        "Open a .gpa project file (gpa_open_file) or export one from a Gira X1 "
        "(gpa_export_from_x1), inspect it (gpa_summary, gpa_list_rooms, "
        "gpa_list_functions), edit it (gpa_add_room, gpa_add_function, "
        "gpa_remove_function), validate it (gpa_check - mirrors GPA's own 'Prüfung' "
        "button), then save the result (gpa_save_file). There is no tool to program a "
        "real device yet; gpa_export_from_x1 is read-only."
    ),
)

_sessions = SessionStore()


def _require_template(channel_type_urn: str) -> object:
    template = TEMPLATES.get(channel_type_urn)
    if template is None:
        known = ", ".join(sorted(TEMPLATES))
        msg = f"unknown channel_type_urn {channel_type_urn!r}; known templates: {known}"
        raise InvalidInputError(msg)
    return template


@server.tool()
def gpa_open_file(
    path: Annotated[str, Field(description="Absolute path to a .gpa file to open")],
) -> dict[str, object]:
    """Open a local .gpa file and return a session_id plus a project summary."""
    project = GpaProject.open(path)
    session_id = _sessions.create(project, source_path=path)
    return {"session_id": session_id, "summary": project.summary()}


@server.tool()
def gpa_export_from_x1(
    host: Annotated[str, Field(description="X1 hostname or IP address")],
    username: Annotated[str, Field(description="X1 username, e.g. 'device'")],
    password_env_var: Annotated[
        str, Field(description="Name of an environment variable holding the X1 password")
    ],
) -> dict[str, object]:
    """Export the project currently running on a Gira X1 (read-only) and open it.

    Never pass a password directly; this tool reads it from the named environment variable
    on the server process, so the caller never needs to see or transmit the secret itself.
    """
    password = os.environ.get(password_env_var)
    if password is None:
        msg = f"environment variable {password_env_var!r} is not set"
        raise InvalidInputError(msg)
    data = export_project(host, username, password)
    project = GpaProject(data, name=f"{host} export")
    session_id = _sessions.create(project, source_host=host)
    return {"session_id": session_id, "summary": project.summary()}


@server.tool()
def gpa_summary(session_id: str) -> dict[str, object]:
    """Return counts and names for the open project (entities, functions, logic pages)."""
    return _sessions.get(session_id).project.summary()


@server.tool()
def gpa_list_rooms(session_id: str) -> list[dict[str, str]]:
    """List every room/floor typedelement: id, name, and parent id (empty at the top)."""
    project = _sessions.get(session_id).project
    return [
        {
            "id": e.id,
            "name": e.name,
            "subtype": e.get("Subtype", "") or "",
            "parent_path": e.parent_path,
        }
        for e in project.entities.values()
        if e.kind == "typedelements" and e.get("Type") == "Location"
    ]


@server.tool()
def gpa_list_functions(session_id: str) -> list[dict[str, str]]:
    """List every function (channelview): id, name, and its GPA channel type URN."""
    project = _sessions.get(session_id).project
    results: list[dict[str, str]] = []
    for cv in project.channel_views():
        entity = project.by_id(cv.id)
        channel_type_urn = entity.get("ChannelTypeUrn", "") if entity is not None else None
        results.append(
            {
                "id": cv.id,
                "name": cv.name or "",
                "channel_type_urn": channel_type_urn or "",
            }
        )
    return results


@server.tool()
def gpa_check(session_id: str) -> dict[str, object]:
    """Run GPA's own project checks (mirrors the 'Prüfung' toolbar button)."""
    findings = check_project(_sessions.get(session_id).project)
    return {
        "count": len(findings),
        "findings": [f.model_dump() for f in findings],
    }


@server.tool()
def gpa_add_room(
    session_id: str,
    parent_id: Annotated[str, Field(description="Id of the parent typedelement to nest under")],
    name: str,
    subtype: Annotated[str, Field(description="'Room' (default) or 'Floor'")] = "Room",
    icon_id: str = "24",
) -> dict[str, str]:
    """Add a room or floor under an existing typedelement. Returns its new id."""
    session = _sessions.get(session_id)
    room_id = add_room(
        session.project, parent_id=parent_id, name=name, icon_id=icon_id, subtype=subtype
    )
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"room_id": room_id}


@server.tool()
def gpa_add_function(  # noqa: PLR0913, PLR0917
    session_id: str,
    channel_type_urn: Annotated[
        str,
        Field(
            description=(
                "e.g. 'de.gira.schema.channels.Switch', 'de.gira.schema.channels.BlindWithPos', "
                "'de.gira.schema.channels.KNX.HeatingCoolingSwitchable', "
                "'de.gira.schema.channels.KNX.Dimmer', 'de.gira.schema.channels.Temperature'"
            )
        ),
    ],
    name: str,
    room_id: str,
    trade_id: str,
    bindings: Annotated[
        list[dict[str, object]],
        Field(
            description=(
                "One entry per bound slot: {'slot_name': str, 'read_write_ga': int, "
                "'dpt_knx': str (optional, e.g. '1.001 DPT_Switch'), "
                "'write_only': bool (optional), 'status_ga': int (optional, a separate "
                "status/feedback GA if the device echoes state on a different address)}"
            )
        ),
    ],
) -> dict[str, str]:
    """Add a function (channelview + KNX bindings) to a room. Returns its new channelview id."""
    template = _require_template(channel_type_urn)
    session = _sessions.get(session_id)
    slot_bindings = [
        SlotBinding(
            slot_name=b["slot_name"],  # type: ignore[arg-type]
            read_write_ga=b.get("read_write_ga"),  # type: ignore[arg-type]
            dpt_knx=b.get("dpt_knx", ""),  # type: ignore[arg-type]
            write_only=bool(b.get("write_only", False)),
            status_ga=b.get("status_ga"),  # type: ignore[arg-type]
        )
        for b in bindings
    ]
    cv_id = add_function(
        session.project,
        template,  # type: ignore[arg-type]
        name=name,
        bindings=slot_bindings,
        room_id=room_id,
        trade_id=trade_id,
    )
    session.created_functions.append(cv_id)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"channelview_id": cv_id}


@server.tool()
def gpa_remove_function(session_id: str, channelview_id: str) -> dict[str, bool]:
    """Remove a function and everything that exists only to support it."""
    session = _sessions.get(session_id)
    remove_function(session.project, channelview_id)
    session.removed_functions.append(channelview_id)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"removed": True}


@server.tool()
def gpa_save_file(session_id: str, path: str) -> dict[str, object]:
    """Write the open project to a local .gpa file. Never overwrites the original source."""
    project = _sessions.get(session_id).project
    Path(path).write_bytes(project.to_bytes())
    return {"path": path, "size": Path(path).stat().st_size}


@server.tool()
def gpa_close_session(session_id: str) -> dict[str, bool]:
    """Discard an open session without saving it."""
    _sessions.close(session_id)
    return {"closed": True}


def main() -> None:
    """Run the server over stdio (the default MCP transport for a local tool)."""
    server.run()


if __name__ == "__main__":
    main()
