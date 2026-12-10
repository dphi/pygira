"""Inspect the logic engine's live state on a running X1, over its own web API.

The X1's web UI (``https://<host>/system`` -> "Logik" / "Logikengine") renders this from
one GDS session command, ``getLogicEnginePage`` (found by reading the UI's own bundled
JavaScript, ``main.<hash>.js``: ``e.getLogicEnginePage="getLogicEnginePage"``, called over
the same ``/webservice`` session ``pygira.config_service.download_logs_x1`` already uses).
It answers a different question than everything else in ``pygira.gpa``: not "is this
``.gpa`` file well-formed" (``check_project``) or "would this upload reach the device
correctly" (``commissioning.generate_runtime_data``), but "what is the logic engine
ACTUALLY running right now" -- confirmed as the authoritative real-device signal after a
real upload tonight (2026-12-10): a clean HTTP 200 import response and a silent error log
were NOT enough to prove the sheet had loaded; this page's page/node/port counts were.

The raw response is a nested UI-description tree (``{"type": "panel"|"data-table"|
"table"|"title"|"separator", ...}``) -- readable by a human, awkward to query
programmatically. ``fetch_logic_engine_state`` parses it into the structured models
below: ``LogicEngineStatus`` (the "general status" block), one ``LoadedNodePackage`` per
node-library package actually loaded, and one ``LiveLogicPage``/``LiveLogicNode`` per
page/node with its live input/output values and connection labels, exactly as the device
reports them right now -- not what the uploaded ``.gpa`` file says should be there.

``restart_logic_engine`` is the one write action this module offers (the UI's own
"Logikengine neu starten" button, GDS command ``restartLogicEngine``). It is NOT called by
anything here automatically -- same stance as every other device-state-changing action in
this project (``pygira.gpa.device.import_project``, ``pygira.config_service``'s connection
helpers): the caller decides, with ``clear_app_data`` spelled out explicitly rather than
defaulted, since the UI itself always sends ``clearAppData: true``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from pygira.config_service import TlsConfig, _make_x1_client, _x1_session_request


class LogicEngineStatus(BaseModel):
    """The "general status" block.

    When the engine started, when it last loaded a configuration, and how many
    pages/nodes are currently loaded.
    """

    model_config = ConfigDict(frozen=True)

    started_at: str
    """ISO 8601 UTC timestamp the logic engine process itself started, e.g. after a
    device reboot -- NOT when the current configuration was loaded."""
    config_loaded_at: str
    """ISO 8601 UTC timestamp the currently-running configuration was loaded. Compare
    this against the time of your own upload to tell a stale/failed reload (this
    timestamp predates the upload) from a real one (it is at or after it)."""
    page_count: int
    node_count: int


class LoadedNodePackage(BaseModel):
    """One node-library package the logic engine has actually loaded.

    Not merely referenced by the uploaded project -- confirmed real and usable right
    now.
    """

    model_config = ConfigDict(frozen=True)

    package_id: str
    """e.g. ``"LogicModule.Nodes.Timing-1.2.107"`` -- same ``AssemblyZips[*].Id`` string
    ``pygira.gpa.commissioning.ASSEMBLY_ZIP_IDS`` maps a node type's ``FileContainerId``
    GUID to."""
    developer: str
    email: str
    license: str
    node_types: tuple[str, ...]
    """Each entry is ``"<FullTypeName> (<count>x)"`` as the device reports it, e.g.
    ``"LogicModule.Nodes.AndGate (2x)"`` -- not split into (type, count) since the device
    itself does not separate them structurally."""


class LiveLogicPort(BaseModel):
    """One port's live value and connection label, as the device reports it right now."""

    model_config = ConfigDict(frozen=True)

    name: str
    value: str
    """The port's current live value as a string (``"true"``, ``"00:15:00"``, ...), or
    ``"null"``/``"-"`` for one the engine has not evaluated yet -- the device's own
    string, not reinterpreted here."""
    connections: tuple[str, ...]
    """Each entry like ``"Sonnenstand - Trigger"`` (the other node's display name and
    port). The device's own page sometimes repeats an entry for a port with more than
    one real wire; duplicates are NOT removed here, matching what the device sent."""


class LiveLogicNode(BaseModel):
    """One logic node's live state.

    Its type/version, last execution time, and every input/output port's current value
    and connections.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    """Display name as the device shows it, e.g. "Telegrammgenerator" -- matches
    ``LogicNode.name``/``EntityName`` for the same node in the uploaded project, but this
    module has no entity id to cross-reference by; match on page + name + node type."""
    node_type: str
    version: str
    last_executed: str
    """ISO 8601 UTC timestamp of the node's last execution, or ``"-"`` if it has never
    run (common for an output-only node, or one whose input never changed)."""
    inputs: tuple[LiveLogicPort, ...]
    outputs: tuple[LiveLogicPort, ...]


class LiveLogicPage(BaseModel):
    """One logic page's live state: every node currently loaded for it.

    ``nodes`` may contain the same node (by name/type) more than once -- confirmed
    against a real device: its own page lists every node once in sequence, then repeats
    some of them a second time afterwards (same name, type, ports and values), not a
    parsing artifact here. Use ``status.node_count`` (the sum across every page) for the
    real total count, not ``sum(len(p.nodes) for p in state.pages)``.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    nodes: tuple[LiveLogicNode, ...]


class LogicEngineState(BaseModel):
    """The logic engine's complete live state, as parsed from ``getLogicEnginePage``."""

    model_config = ConfigDict(frozen=True)

    status: LogicEngineStatus
    loaded_packages: tuple[LoadedNodePackage, ...]
    pages: tuple[LiveLogicPage, ...]

    def page(self, name: str) -> LiveLogicPage | None:
        """Return the live page named ``name``, if the engine has it loaded."""
        return next((p for p in self.pages if p.name == name), None)


_STATUS_LABELS = {
    "logic.started-at": "started_at",
    "logic.config-at": "config_loaded_at",
    "logic.num-pages": "page_count",
    "logic.num-nodes": "node_count",
}


def _parse_status(entries: list[dict[str, Any]]) -> LogicEngineStatus:
    values = {
        _STATUS_LABELS[e["label"]]: e["value"] for e in entries if e["label"] in _STATUS_LABELS
    }
    return LogicEngineStatus(
        started_at=values.get("started_at", ""),
        config_loaded_at=values.get("config_loaded_at", ""),
        page_count=int(values.get("page_count", 0) or 0),
        node_count=int(values.get("node_count", 0) or 0),
    )


def _parse_package(title: str, entries: list[dict[str, Any]]) -> LoadedNodePackage:
    by_label = {e["label"]: e["value"] for e in entries}
    node_types = tuple(
        line for line in (by_label.get("logic.nodes", "") or "").split("\n") if line
    )
    return LoadedNodePackage(
        package_id=title,
        developer=by_label.get("logic.developer", ""),
        email=by_label.get("logic.email", ""),
        license=by_label.get("logic.license", ""),
        node_types=node_types,
    )


_NAME_COLUMN = 0
_VALUE_COLUMN = 1
_CONNECTIONS_COLUMN = 2


def _parse_port_table(table: dict[str, Any]) -> tuple[LiveLogicPort, ...]:
    ports = []
    for row in table.get("body", []):
        name = row[_NAME_COLUMN]["value"] if len(row) > _NAME_COLUMN else ""
        value = row[_VALUE_COLUMN]["value"] if len(row) > _VALUE_COLUMN else ""
        conn_raw = row[_CONNECTIONS_COLUMN]["value"] if len(row) > _CONNECTIONS_COLUMN else ""
        connections = tuple(line for line in conn_raw.split("\n") if line)
        ports.append(LiveLogicPort(name=name, value=value, connections=connections))
    return tuple(ports)


def _parse_page(panel: dict[str, Any]) -> LiveLogicPage:
    nodes: list[LiveLogicNode] = []
    children = panel.get("children", [])
    i = 0
    while i < len(children):
        child = children[i]
        if child.get("type") != "title":
            i += 1
            continue
        name = child.get("title", "")
        i += 1
        node_type = version = last_executed = ""
        if i < len(children) and children[i].get("type") == "data-table":
            by_label = {e["label"]: e["value"] for e in children[i].get("entries", [])}
            node_type = by_label.get("logic.node-type", "")
            version = by_label.get("logic.version", "")
            last_executed = by_label.get("logic.executed", "")
            i += 1
        inputs: tuple[LiveLogicPort, ...] = ()
        outputs: tuple[LiveLogicPort, ...] = ()
        if i < len(children) and children[i].get("type") == "table":
            inputs = _parse_port_table(children[i])
            i += 1
        if i < len(children) and children[i].get("type") == "table":
            outputs = _parse_port_table(children[i])
            i += 1
        nodes.append(
            LiveLogicNode(
                name=name,
                node_type=node_type,
                version=version,
                last_executed=last_executed,
                inputs=inputs,
                outputs=outputs,
            )
        )
    return LiveLogicPage(name=panel.get("title", ""), nodes=tuple(nodes))


def parse_logic_engine_page(content: list[dict[str, Any]]) -> LogicEngineState:
    """Parse the raw ``getLogicEnginePage`` response's ``data.content`` list.

    Exposed separately from ``fetch_logic_engine_state`` so a caller who already has the
    raw response (e.g. captured from a browser session, or replayed from a saved file for
    a test) can parse it without a live connection.
    """
    status = LogicEngineStatus(started_at="", config_loaded_at="", page_count=0, node_count=0)
    packages: list[LoadedNodePackage] = []
    pages: list[LiveLogicPage] = []
    in_packages = False
    for item in content:
        item_type = item.get("type")
        if item_type == "data-table" and item.get("title") == "logic.general-status":
            status = _parse_status(item.get("entries", []))
        elif item_type == "title" and item.get("title") == "logic.loaded-packages":
            in_packages = True
        elif item_type == "data-table" and in_packages:
            packages.append(_parse_package(item.get("title", ""), item.get("entries", [])))
        elif item_type == "panel":
            in_packages = False
            pages.append(_parse_page(item))
    return LogicEngineState(
        status=status, loaded_packages=tuple(packages), pages=tuple(pages)
    )


def fetch_logic_engine_state(
    host: str,
    username: str,
    password: str,
    timeout: float = 30.0,
    *,
    tls: TlsConfig | None = None,
) -> LogicEngineState:
    """Fetch and parse the X1's live logic-engine state over its own web session.

    This is the authoritative "did my upload actually take effect" check -- confirmed
    tonight (2026-12-10) that a clean upload response and a silent device error log are
    NOT sufficient: this call's ``status.config_loaded_at``, ``status.page_count``/
    ``node_count``, and each page's actual nodes/ports are what finally proved a rebuilt
    sheet was really running. Compare ``status.config_loaded_at`` against the time of
    your own upload; compare ``state.page(name).nodes`` against what you expected to
    upload.

    Raises the same ``DeviceApiError``/``InvalidInputError`` class of errors as
    ``pygira.config_service.download_logs_x1`` on a rejected login or protocol failure.
    """
    with _make_x1_client(host, timeout, tls) as client:
        resp = _x1_session_request(client, username, password, "getLogicEnginePage")
    content = (resp.get("data") or {}).get("content") or []
    return parse_logic_engine_page(content)


def restart_logic_engine(  # noqa: PLR0913 - explicit connection options, no default to hide behind
    host: str,
    username: str,
    password: str,
    *,
    clear_app_data: bool,
    timeout: float = 30.0,
    tls: TlsConfig | None = None,
) -> None:
    """Restart the X1's logic engine (the UI's own "Logikengine neu starten" button).

    ``clear_app_data`` is required, not defaulted, matching how the real UI always sends
    ``clearAppData: true`` for this one button -- callers must decide explicitly rather
    than this module silently matching that default, since clearing app data is itself a
    separate real effect this module does not otherwise document or control.

    This restarts a live KNX automation device's logic engine, which drops any
    in-progress node state (timers, latches, delayed actions) -- not reversible by this
    library. Confirm with the user before calling this on a real device.
    """
    with _make_x1_client(host, timeout, tls) as client:
        _x1_session_request(
            client,
            username,
            password,
            "restartLogicEngine",
            {"clearAppData": clear_app_data},
        )


__all__ = [
    "LiveLogicNode",
    "LiveLogicPage",
    "LiveLogicPort",
    "LoadedNodePackage",
    "LogicEngineState",
    "LogicEngineStatus",
    "fetch_logic_engine_state",
    "parse_logic_engine_page",
    "restart_logic_engine",
]
