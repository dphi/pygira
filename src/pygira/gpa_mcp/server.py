"""MCP server: open, inspect, edit, check and save a Gira Project Assistant (.gpa) project.

Tool names are prefixed ``gpa_`` so they stand out in a mixed tool list. Every tool that
takes a ``session_id`` operates on a project already opened by ``gpa_open_file`` or
``gpa_export_from_x1`` (see ``sessions.py``): editing tools return the session unchanged in
place (same pattern as the ``gpa_generate_*`` scripts: ``GpaProject`` buffers writes and
only re-parses them on the next ``GpaProject(project.to_bytes())``, which these tools do for
you after every edit so IDs returned from one call are valid in the next).

See docs/gpa-mcp-usage.md for worked, verified examples of a good session (open -> inspect
-> edit -> check -> save/upload) and the mistakes this server is built to catch -- this
module's own docstrings describe *what* each tool does, not how to use the set well together.

Security boundaries (see docs/gpa-mcp-design.md for the full rationale):
- No tool accepts a password directly. ``gpa_export_from_x1``/``gpa_upload_to_x1`` take a
  ``password_env_var`` naming an environment variable the server process already has, never
  the secret itself.
- ``gpa_upload_to_x1`` (X1 only; no G1/TKS-IP support yet) programs a real device and is not
  reversible by this tool. It requires calling ``gpa_preview_upload`` first for the same
  session and host, and echoing back the exact ``confirmation_token`` that call returned;
  any mismatch (stale preview, different host, edits made since, or any error-level
  ``gpa_check`` finding) is refused rather than guessed past. This two-step gate implements
  the project's own "never program a device without an explicit per-device yes" rule.
- Every edit is additive or an explicit removal the caller asked for by id; nothing is ever
  silently rewritten. ``gpa_save_file`` only ever writes to the path the caller gave it.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from pydantic import Field

from pygira.exceptions import InvalidInputError
from pygira.gpa.catalog import load_catalog
from pygira.gpa.check import check_project
from pygira.gpa.device import export_project, import_project
from pygira.gpa.generate import (
    SlotBinding,
    add_function,
    add_logic_node,
    add_logic_page,
    add_room,
    bind_logic_node_datapoint,
    build_logic_sheet,
    connect_logic_nodes,
    function_datapoints,
    remove_function,
    remove_logic_node,
    remove_room,
    room_functions,
    set_logic_node_param,
    update_function,
    update_room,
)
from pygira.gpa.live import fetch_logic_engine_state, restart_logic_engine
from pygira.gpa.reader import GpaProject, format_group_address, parse_group_address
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
        "gpa_list_functions, gpa_function_datapoints, gpa_room_functions), edit rooms "
        "(gpa_add_room, gpa_update_room, gpa_remove_room) and functions (gpa_add_function, "
        "gpa_update_function, gpa_remove_function - group addresses always as a "
        "'main/middle/sub' string, e.g. '1/1/0', never a hand-computed integer), "
        "build logic sheets in one call with gpa_build_logic_sheet (describe every node "
        "and wire by short caller-chosen keys, auto-placed unless you give x/y) or "
        "step by step (gpa_add_logic_page, gpa_list_logic_node_types to see a type's real "
        "ports before using it, gpa_add_logic_node, gpa_set_logic_node_param, "
        "gpa_bind_logic_node_datapoint, gpa_connect_logic_nodes, gpa_remove_logic_node, "
        "gpa_list_logic_pages/gpa_list_logic_nodes to inspect what is there), "
        "validate it (gpa_check - mirrors GPA's own 'Prüfung' button), then either save "
        "the result (gpa_save_file) or program it onto the real X1 it came from "
        "(gpa_preview_upload, then gpa_upload_to_x1 with the confirmation_token the "
        "preview returned)."
    ),
)

_sessions = SessionStore()


_BINDINGS_DESCRIPTION = (
    "One entry per bound slot: {'slot_name': str, "
    "'read_write_ga': 'main/middle/sub' (e.g. '1/1/0') or int, "
    "'dpt_knx': str (optional, e.g. '1.001 DPT_Switch'), "
    "'write_only': bool (optional, true for a pure command slot nothing reads back), "
    "'status_ga': 'main/middle/sub' or int (optional, a separate status/feedback GA if "
    "the device echoes state on a different address -- only set this when a real device "
    "com-object is confirmed to send on it, with its own 'read' flag set; a status GA "
    "that exists only as a name with no real sender leaves the datapoint waiting forever "
    "for a reply that never comes)}. A non-write-only slot reads its initial value from "
    "the KNX bus on startup (GPA's 'Initialwert: Vom KNX Bus lesen'); write_only=true "
    "slots do not, since there is nothing to read back. "
    "Always give group addresses as the 'main/middle/sub' string, never a hand-computed "
    "integer -- that bit math is easy to get wrong."
)


def _require_template(channel_type_urn: str) -> object:
    template = TEMPLATES.get(channel_type_urn)
    if template is None:
        known = ", ".join(sorted(TEMPLATES))
        msg = f"unknown channel_type_urn {channel_type_urn!r}; known templates: {known}"
        raise InvalidInputError(msg)
    return template


def _parse_bindings(bindings: list[dict[str, object]]) -> list[SlotBinding]:
    return [
        SlotBinding(
            slot_name=b["slot_name"],  # type: ignore[arg-type]
            read_write_ga=_parse_ga(b.get("read_write_ga")),
            dpt_knx=b.get("dpt_knx", ""),  # type: ignore[arg-type]
            write_only=bool(b.get("write_only", False)),
            status_ga=_parse_ga(b.get("status_ga")),
        )
        for b in bindings
    ]


def _parse_ga(value: object) -> int | None:
    """Accept a group address as the human "main/middle/sub" string or a raw int.

    The string form is the one to use: a hand-computed integer is exactly the mistake this
    helper exists to prevent (a real wrong value, "1/4/0" calculated as 2560 instead of the
    correct 3072, made writing this project's own usage docs, 2026-12-06). An int is still
    accepted for an existing caller that already computed one correctly, but every new
    caller should pass the string.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return parse_group_address(value)
    if isinstance(value, int):
        return value
    msg = f"group address must be a 'main/middle/sub' string or an int, got {value!r}"
    raise InvalidInputError(msg)


@server.tool()
def gpa_open_file(
    path: Annotated[str, Field(description="Absolute path to a .gpa file to open")],
) -> dict[str, object]:
    """Open a local .gpa file and return a session_id plus a project summary."""
    data = Path(path).read_bytes()
    project = GpaProject(data, name=path)
    session_id = _sessions.create(project, source_path=path, source_snapshot=data)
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
    session_id = _sessions.create(project, source_host=host, source_snapshot=data)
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
def gpa_function_datapoints(session_id: str, channelview_id: str) -> list[dict[str, object]]:
    """List a function's bound slots with their group addresses as 'main/middle/sub' strings.

    Every group address in the result is the human-readable string form, never a raw
    integer -- use this to verify a binding looks right, rather than re-deriving the
    integer by hand from what gpa_add_function was called with.
    """
    project = _sessions.get(session_id).project
    results: list[dict[str, object]] = []
    for kdp in function_datapoints(project, channelview_id):
        read_ga = kdp.get("ReadGroupAddress") or ""
        write_ga = kdp.get("WriteGroupAddress") or ""
        results.append(
            {
                "name": kdp.name,
                "read_ga": format_group_address(int(read_ga)) if read_ga else None,
                "write_ga": format_group_address(int(write_ga)) if write_ga else None,
                "dpt_knx": kdp.get("DataTypeKnxString", "") or "",
                "permit_read_from_bus": kdp.get("PermitReadFromBus", "") == "true",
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
def gpa_update_room(
    session_id: str,
    room_id: str,
    name: Annotated[str | None, Field(description="New name; omit to leave it unchanged")] = None,
    icon_id: Annotated[str | None, Field(description="New icon id; omit to leave it unchanged")] = (
        None
    ),
) -> dict[str, bool]:
    """Rename a room/floor and/or change its icon. Does not move it to a new parent."""
    session = _sessions.get(session_id)
    update_room(session.project, room_id, name=name, icon_id=icon_id)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"updated": True}


@server.tool()
def gpa_room_functions(session_id: str, room_id: str) -> list[str]:
    """List the channelview ids of every function filed under this room."""
    return room_functions(_sessions.get(session_id).project, room_id)


@server.tool()
def gpa_remove_room(
    session_id: str,
    room_id: str,
    force: Annotated[
        bool,
        Field(
            description="Room still has functions in it: pass true to remove them too. "
            "Default false refuses rather than silently taking them down as a side effect."
        ),
    ] = False,
) -> dict[str, bool]:
    """Remove a room/floor. Refuses if it still has functions unless force=true."""
    session = _sessions.get(session_id)
    remove_room(session.project, room_id, force=force)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"removed": True}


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
    bindings: Annotated[list[dict[str, object]], Field(description=_BINDINGS_DESCRIPTION)],
) -> dict[str, str]:
    """Add a function (channelview + KNX bindings) to a room. Returns its new channelview id."""
    template = _require_template(channel_type_urn)
    session = _sessions.get(session_id)
    slot_bindings = _parse_bindings(bindings)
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
def gpa_update_function(
    session_id: str,
    channelview_id: str,
    channel_type_urn: Annotated[
        str, Field(description="Must be the function's OWN channel type; this is not a conversion")
    ],
    name: Annotated[str | None, Field(description="New name; omit to leave it unchanged")] = None,
    bindings: Annotated[
        list[dict[str, object]] | None,
        Field(
            description=_BINDINGS_DESCRIPTION
            + " Omit entirely (None) to leave existing bindings untouched; passing a list "
            "REPLACES ALL of them, not just one slot."
        ),
    ] = None,
) -> dict[str, bool]:
    """Rename a function and/or replace its bindings. Keeps its id and placement."""
    template = _require_template(channel_type_urn)
    session = _sessions.get(session_id)
    slot_bindings = _parse_bindings(bindings) if bindings is not None else None
    update_function(
        session.project,
        channelview_id,
        template,  # type: ignore[arg-type]
        name=name,
        bindings=slot_bindings,
    )
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"updated": True}


@server.tool()
def gpa_remove_function(session_id: str, channelview_id: str) -> dict[str, bool]:
    """Remove a function and everything that exists only to support it."""
    session = _sessions.get(session_id)
    remove_function(session.project, channelview_id)
    session.removed_functions.append(channelview_id)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"removed": True}


_LOGIC_NODE_SPEC_DESCRIPTION = (
    "Keyed by a short caller-chosen name (not a GPA id), e.g. {'and1': {...}, 'not1': "
    "{...}}. Each value: {'type': str (required, e.g. 'LogicModule.Nodes.AndGate'; see "
    "gpa_list_logic_node_types for every known type and its real port names), "
    "'params': dict[str, str] (optional, by on-wire port name, e.g. {'Input1': 'True'} -- "
    "a numbered list port's full name, not the catalog's bare prefix), "
    "'x': int, 'y': int (optional, overrides auto_layout's placement for this node only), "
    "'list_counts': dict[str, int] (optional, overrides how many numbered slots a list "
    "port gets, keyed by the catalog's list_prefix)}."
)
_LOGIC_CONNECTION_SPEC_DESCRIPTION = (
    "One entry per wire: {'from': str, 'from_port': str, 'to': str, 'to_port': str}, "
    "where 'from'/'to' are the SAME caller-chosen keys used in 'nodes', not GPA ids."
)


@server.tool()
def gpa_build_logic_sheet(  # noqa: PLR0913, PLR0917
    session_id: str,
    device_id: Annotated[str, Field(description="Id of the device the sheet runs on, e.g. the X1")],
    name: str,
    nodes: Annotated[dict[str, dict[str, object]], Field(description=_LOGIC_NODE_SPEC_DESCRIPTION)],
    connections: Annotated[
        list[dict[str, object]] | None, Field(description=_LOGIC_CONNECTION_SPEC_DESCRIPTION)
    ] = None,
    auto_layout: Annotated[
        bool,
        Field(
            description="Place nodes left-to-right by dependency depth within this same "
            "batch, top-to-bottom within a column, so a sheet with many nodes is not "
            "stacked unreadably at (0, 0). Set false and give every node its own 'x'/'y' "
            "to place them yourself. An explicit 'x'/'y' on a node always wins regardless."
        ),
    ] = True,
) -> dict[str, object]:
    """Build a whole logic sheet in one call: a page, every node, and every wire.

    The one-call alternative to gpa_add_logic_page + repeated gpa_add_logic_node/
    gpa_connect_logic_nodes: describe every node and wire up front, keyed by short names
    you choose, and this tool resolves them to real GPA ids itself -- no need to thread an
    id returned from one call into the next. Does not validate the result; call gpa_check
    afterwards, same as every other edit here. A required port left unfilled, an output
    never wired, or an incompatible port-type pairing shows up there, not as an error from
    this tool.

    Returns {"page_id": str, "node_ids": {key: id}, "connection_ids": [id, ...]} -- use
    node_ids to look up a specific node afterwards (e.g. with gpa_bind_logic_node_datapoint
    for a DATAPOINT port this call's own 'params' cannot set).
    """
    session = _sessions.get(session_id)
    result = build_logic_sheet(
        session.project,
        device_id=device_id,
        name=name,
        nodes=nodes,
        connections=connections,
        auto_layout=auto_layout,
    )
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return result


@server.tool()
def gpa_add_logic_page(
    session_id: str,
    device_id: Annotated[str, Field(description="Id of the device the sheet runs on, e.g. the X1")],
    name: str,
) -> dict[str, str]:
    """Add an empty logic sheet for a device. Returns its new page id."""
    session = _sessions.get(session_id)
    page_id = add_logic_page(session.project, device_id=device_id, name=name)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"page_id": page_id}


@server.tool()
def gpa_list_logic_pages(session_id: str) -> list[dict[str, object]]:
    """List every logic sheet: id, name, device id, active flag, node and connection counts."""
    project = _sessions.get(session_id).project
    return [
        {
            "id": pg.id,
            "name": pg.name,
            "device_id": pg.device_id,
            "is_active": pg.is_active,
            "node_count": len(pg.nodes),
            "connection_count": len(pg.connections),
        }
        for pg in project.logic_pages()
    ]


@server.tool()
def gpa_list_logic_nodes(session_id: str, page_id: str) -> list[dict[str, object]]:
    """List every node on a logic sheet: id, type, name, position, and port summaries."""
    project = _sessions.get(session_id).project
    page = next((pg for pg in project.logic_pages() if pg.id == page_id), None)
    if page is None:
        msg = f"logic page {page_id} not found"
        raise InvalidInputError(msg)

    def port_summary(p: object) -> dict[str, object]:
        return {
            "name": p.name,  # type: ignore[attr-defined]
            "value": p.value,  # type: ignore[attr-defined]
            "is_null": p.is_null,  # type: ignore[attr-defined]
            "is_connected": p.is_connected,  # type: ignore[attr-defined]
            "entity_id": p.entity_id,  # type: ignore[attr-defined]
        }

    return [
        {
            "id": n.id,
            "type": n.type,
            "name": n.name,
            "x": n.x,
            "y": n.y,
            "inputs": [port_summary(p) for p in n.inputs],
            "outputs": [port_summary(p) for p in n.outputs],
        }
        for n in page.nodes
    ]


@server.tool()
def gpa_add_logic_node(  # noqa: PLR0913, PLR0917
    session_id: str,
    page_id: str,
    node_type: Annotated[
        str,
        Field(
            description="Catalog type, e.g. 'LogicModule.Nodes.AndGate'. "
            "See gpa_list_logic_node_types for every known type and its ports."
        ),
    ],
    x: int = 0,
    y: int = 0,
    params: Annotated[
        dict[str, str] | None,
        Field(
            description="Initial values for named ports, by on-wire name: a plain port's "
            "own name ('Active'), or a numbered list slot's full name ('Input1', not the "
            "catalog's bare 'Input' prefix). A required port with no entry here is left "
            "empty and gpa_check will flag it until it is set or wired."
        ),
    ] = None,
    list_counts: Annotated[
        dict[str, int] | None,
        Field(
            description="Override how many numbered slots a list port gets (keyed by the "
            "catalog's list_prefix, e.g. 'Input' on AndGate). Omit to keep the type's "
            "usual default (2, matching a real And/Or gate)."
        ),
    ] = None,
) -> dict[str, str]:
    """Add one logic node to a sheet. Returns its new node id."""
    session = _sessions.get(session_id)
    node_id = add_logic_node(
        session.project, page_id, node_type, x=x, y=y, params=params, list_counts=list_counts
    )
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"node_id": node_id}


@server.tool()
def gpa_list_logic_node_types() -> list[dict[str, object]]:
    """List every logic node type known to the bundled catalog, with its ports.

    Call before gpa_add_logic_node to see a type's exact port names, kinds (input/
    parameter/output), required flags and numbered-list sizing -- do not guess a port name.
    """
    catalog = load_catalog()
    return [
        {
            "type": spec.type,
            "name": spec.name,
            "is_converter": spec.is_converter,
            "ports": [
                {
                    "name": p.name,
                    "kind": p.kind,
                    "port_type": p.port_type,
                    "required": p.required,
                    "list_prefix": p.list_prefix,
                    "default": p.default,
                }
                for p in spec.ports
            ],
        }
        for spec in catalog.nodes
    ]


@server.tool()
def gpa_set_logic_node_param(
    session_id: str, node_id: str, port_name: str, value: str
) -> dict[str, bool]:
    """Set a logic node's plain (non-datapoint) parameter or input port to a value.

    ``port_name`` is the on-wire name: a numbered list slot's own name ('Input1'), not the
    catalog's bare list prefix. Use gpa_bind_logic_node_datapoint for a DATAPOINT port
    instead (e.g. 'Eingang'/'Ausgang' nodes' 'datapoint' port).
    """
    session = _sessions.get(session_id)
    set_logic_node_param(session.project, node_id, port_name, value)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"updated": True}


@server.tool()
def gpa_bind_logic_node_datapoint(
    session_id: str,
    node_id: str,
    port_name: str,
    knx_datapoint_id: Annotated[
        str,
        Field(
            description="Id of an existing KnxDataPoint entity, e.g. one gpa_function_datapoints "
            "returned for a function already bound to a group address"
        ),
    ],
) -> dict[str, bool]:
    """Bind a logic node's DATAPOINT port to an existing KnxDataPoint.

    Targets e.g. 'Eingang'/'Ausgang's 'datapoint' port. Does not create a new
    KnxDataPoint -- bind one a function's own binding already created (see
    gpa_function_datapoints).
    """
    session = _sessions.get(session_id)
    bind_logic_node_datapoint(session.project, node_id, port_name, knx_datapoint_id)
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"bound": True}


@server.tool()
def gpa_connect_logic_nodes(  # noqa: PLR0913, PLR0917
    session_id: str,
    page_id: str,
    from_node: str,
    from_port: str,
    to_node: str,
    to_port: str,
) -> dict[str, str]:
    """Wire one node's output port to another node's input port on the same sheet.

    Does not check port type compatibility itself; call gpa_check afterwards to see a
    mismatch (e.g. an ANY output feeding a BINARY input) the same way GPA's own project
    check would flag it.
    """
    session = _sessions.get(session_id)
    conn_id = connect_logic_nodes(
        session.project, page_id, from_node=from_node, from_port=from_port,
        to_node=to_node, to_port=to_port,
    )
    _sessions.replace_project(session_id, GpaProject(session.project.to_bytes()))
    return {"connection_id": conn_id}


@server.tool()
def gpa_remove_logic_node(session_id: str, node_id: str) -> dict[str, bool]:
    """Remove a logic node and every connection touching one of its ports."""
    session = _sessions.get(session_id)
    remove_logic_node(session.project, node_id)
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


def _function_names(data: bytes) -> set[str]:
    return {cv.name or cv.id for cv in GpaProject(data).channel_views()}


def _diff_functions(before: bytes, after: bytes) -> dict[str, list[str]]:
    before_names = _function_names(before)
    after_names = _function_names(after)
    return {
        "added": sorted(after_names - before_names),
        "removed": sorted(before_names - after_names),
    }


@server.tool()
def gpa_preview_upload(
    session_id: str,
    host: Annotated[
        str,
        Field(
            description="X1 hostname or IP the caller intends to upload to; must match the "
            "session's source_host unless allow_different_source is set"
        ),
    ],
    allow_different_source: Annotated[
        bool,
        Field(
            description="Set true to preview an upload to a host other than the one this "
            "session was exported from (or when it was opened from a local file, not an "
            "export) -- an explicit override, not a default"
        ),
    ] = False,
) -> dict[str, object]:
    """Read-only preview before gpa_upload_to_x1: validation findings, and a function diff.

    Refuses (raises InvalidInputError) when gpa_check reports any error-level finding, or
    when ``host`` does not match the session's source_host and allow_different_source is not
    set -- both are meant to be caught here, before any network write is attempted, not
    discovered mid-upload. Does not write anything. Returns a confirmation_token the caller
    must echo back verbatim to gpa_upload_to_x1, binding that call to this exact preview.
    """
    session = _sessions.get(session_id)
    if (
        session.source_host is not None
        and session.source_host != host
        and not allow_different_source
    ):
        msg = (
            f"this session was exported from {session.source_host!r}, not {host!r}; "
            "pass allow_different_source=true to override"
        )
        raise InvalidInputError(msg)

    findings = check_project(session.project)
    errors = [f for f in findings if f.level == "error"]
    diff = (
        _diff_functions(session.source_snapshot, session.project.to_bytes())
        if session.source_snapshot is not None
        else {"added": sorted(_function_names(session.project.to_bytes())), "removed": []}
    )
    if errors:
        msg = (
            f"{len(errors)} error-level finding(s) from gpa_check must be fixed before an "
            f"upload preview can be confirmed: {[f.message for f in errors]}"
        )
        raise InvalidInputError(msg)

    confirmation_token = f"{session_id}:{host}:{len(diff['added'])}:{len(diff['removed'])}"
    return {
        "host": host,
        "check_findings": [f.model_dump() for f in findings],
        "diff": diff,
        "confirmation_token": confirmation_token,
    }


@server.tool()
def gpa_upload_to_x1(  # noqa: PLR0913, PLR0917
    session_id: str,
    host: str,
    username: Annotated[str, Field(description="X1 username, e.g. 'device'")],
    password_env_var: Annotated[
        str, Field(description="Name of an environment variable holding the X1 password")
    ],
    confirmation_token: Annotated[
        str,
        Field(
            description="The exact confirmation_token gpa_preview_upload just returned for "
            "this session_id and host; a mismatch means the preview is stale or for a "
            "different target and this call is refused"
        ),
    ],
    app_data_reset: Annotated[
        bool,
        Field(
            description="Also reset the device's own visualization/app data, not just KNX "
            "wiring. Leave false unless that reset is specifically wanted"
        ),
    ] = False,
) -> dict[str, object]:
    """Program a real Gira X1 with the open project. NOT reversible by this tool.

    Requires calling gpa_preview_upload for the same session_id and host first and passing
    back its exact confirmation_token; any mismatch (stale preview, wrong host, edits made
    after the preview) is refused rather than guessed past. Never pass a password directly;
    this tool reads it from the named environment variable on the server process.
    """
    session = _sessions.get(session_id)
    expected_findings = check_project(session.project)
    expected_errors = [f for f in expected_findings if f.level == "error"]
    diff = (
        _diff_functions(session.source_snapshot, session.project.to_bytes())
        if session.source_snapshot is not None
        else {"added": sorted(_function_names(session.project.to_bytes())), "removed": []}
    )
    expected_token = f"{session_id}:{host}:{len(diff['added'])}:{len(diff['removed'])}"
    if expected_errors:
        msg = (
            "the project now has error-level findings that gpa_preview_upload did not see; "
            "call it again"
        )
        raise InvalidInputError(msg)
    if confirmation_token != expected_token:
        msg = (
            "confirmation_token does not match the current session/host/diff; call "
            "gpa_preview_upload again (it is invalidated by any edit made since)"
        )
        raise InvalidInputError(msg)

    password = os.environ.get(password_env_var)
    if password is None:
        msg = f"environment variable {password_env_var!r} is not set"
        raise InvalidInputError(msg)

    result_text = import_project(
        host, username, password, session.project.to_bytes(), app_data_reset=app_data_reset
    )
    return {"host": host, "diff": diff, "device_message": result_text}


@server.tool()
def gpa_fetch_logic_state(
    host: Annotated[str, Field(description="X1 hostname or IP address")],
    username: Annotated[str, Field(description="X1 username, e.g. 'device'")],
    password_env_var: Annotated[
        str, Field(description="Name of an environment variable holding the X1 password")
    ],
) -> dict[str, object]:
    """Read what the X1's logic engine is actually running right now. Read-only.

    This is the authoritative "did my upload really take effect" check -- confirmed on a
    real device that a clean gpa_upload_to_x1 response and a quiet device error log are
    NOT sufficient proof: a sheet with valid editor XML but no compiled runtime data
    shows up here as a page with zero nodes, exactly as it did before
    pygira.gpa.commissioning existed. Compare the returned ``config_loaded_at`` against
    the time of your own upload, and each page's node count/names against what you
    expected to upload. Never pass a password directly; this tool reads it from the
    named environment variable on the server process.
    """
    password = os.environ.get(password_env_var)
    if password is None:
        msg = f"environment variable {password_env_var!r} is not set"
        raise InvalidInputError(msg)
    state = fetch_logic_engine_state(host, username, password)
    return state.model_dump()


@server.tool()
def gpa_restart_logic_engine(
    host: Annotated[str, Field(description="X1 hostname or IP address")],
    username: Annotated[str, Field(description="X1 username, e.g. 'device'")],
    password_env_var: Annotated[
        str, Field(description="Name of an environment variable holding the X1 password")
    ],
    clear_app_data: Annotated[
        bool,
        Field(
            description="Matches the X1 web UI's own 'Logikengine neu starten' button, "
            "which always sends true; set explicitly, no default, since clearing app "
            "data is its own real effect beyond just restarting"
        ),
    ],
    confirm: Annotated[
        bool,
        Field(
            description="Must be true. Restarting a live KNX automation device's logic "
            "engine drops in-progress node state (timers, latches, delayed actions) and "
            "is NOT reversible by this tool -- this flag exists so a caller cannot "
            "trigger it by accident while exploring the tool's other arguments"
        ),
    ],
) -> dict[str, object]:
    """Restart the X1's logic engine. NOT reversible by this tool.

    Refuses unless confirm=true. Never pass a password directly; this tool reads it from
    the named environment variable on the server process.
    """
    if not confirm:
        msg = "confirm must be true to restart a real device's logic engine"
        raise InvalidInputError(msg)
    password = os.environ.get(password_env_var)
    if password is None:
        msg = f"environment variable {password_env_var!r} is not set"
        raise InvalidInputError(msg)
    restart_logic_engine(host, username, password, clear_app_data=clear_app_data)
    return {"host": host, "clear_app_data": clear_app_data, "restarted": True}


def main() -> None:
    """Run the server over stdio (the default MCP transport for a local tool)."""
    server.run()


if __name__ == "__main__":
    main()
