"""Offline checks for a ``.gpa`` project, modelled on GPA 6.1.2's validators.

Each rule names the GPA class it copies. Results are advisory: GPA stays the reference
(see ``docs/gpa-source-analysis.md``). Rules marked ``own`` have no GPA counterpart.

A converter node (``is_converter=True``, e.g. ``LogicModule.Nodes.AnyToAny``) is exempt from
the usual port-required checks and resolved specially in ``logic.conn-type`` via
``_traverse_converters`` -- see ``docs/gpa-mcp-design.md``'s "Logic sheets and the converter
problem" section for why, and ``pygira.gpa.generate.set_converter_source`` for how to build
one a project with a ``DatapointEvent``/``DatapointAction`` node needs.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from pygira.gpa.catalog import load_catalog
from pygira.gpa.reader import format_group_address

if TYPE_CHECKING:
    from pygira.gpa.catalog import NodeCatalog, NodeSpec
    from pygira.gpa.reader import GpaProject, LogicConnection, LogicNode, LogicPage, LogicPort

Level = Literal["error", "warning"]

# Port type hierarchy from LogicModule.ObjectModel.TypeSystem.PortTypeManager: type -> base type.
PORT_TYPE_BASE: dict[str, str | None] = {
    "ANY": None,
    "BINARY": "ANY",
    "BOOL": "BINARY",
    "SWITCH": "BINARY",
    "UPDOWN": "BINARY",
    "NUMBER": "ANY",
    "FLOAT": "NUMBER",
    "TEMPERATURE": "FLOAT",
    "PERCENT": "FLOAT",
    "DEGREE": "FLOAT",
    "INTEGER": "NUMBER",
    "BYTE": "INTEGER",
    "WORD": "INTEGER",
    "DWORD": "INTEGER",
    "INT64": "INTEGER",
    "QWORD": "INTEGER",
    "TIMESPAN": "NUMBER",
    "TIME": "TIMESPAN",
    "DATE": "ANY",
    "DATETIME": "DATE",
    "STRING": "ANY",
    "DATAPOINT": "ANY",
}
_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
_LEGACY_IO = {"LogicModule.Nodes.DatapointEvent", "LogicModule.Nodes.DatapointAction"}

# A port whose real existence depends on a sibling "HasXxx" parameter: GPA's decompiled
# CreateRestartAndReinitializeInputs only creates Restart/Reinitialize at all when
# HasRestart/HasReinitialize is "Yes" -- the catalog's own [Input(IsRequired = true)]
# attribute on Restart/Reinitialize is static (always true in the decompiled source),
# but the port does not exist in GPA's own runtime port list when the gate is "No", so
# ValidatePortsInternal never iterates it and never flags it missing. Confirmed from a
# real upload: with HasRestart/HasReinitialize left at "No" and Restart/Reinitialize
# unwired, GPA opened the sheet without complaint; wiring them while HasRestart="Yes"
# instead hit a PortNotFoundException building the connection (2026-12-10) -- that shape
# is not reproduced here since no real export confirms what XML it actually needs.
_GATED_PORTS: dict[str, str] = {
    "Restart": "HasRestart",
    "Reinitialize": "HasReinitialize",
}


class Finding(BaseModel):
    """One problem found in a project."""

    model_config = ConfigDict(frozen=True)

    level: Level
    rule: str
    message: str
    gpa_class: str = ""
    page: str = ""
    node: str = ""


def is_assignable(src: str, dst: str) -> bool | None:
    """Return whether ``src`` derives from ``dst``; ``None`` if either type is unknown."""
    if src not in PORT_TYPE_BASE or dst not in PORT_TYPE_BASE:
        return None
    cur: str | None = src
    while cur is not None:
        if cur == dst:
            return True
        cur = PORT_TYPE_BASE[cur]
    return False


def _connection_types_ok(inp: LogicPort, out: LogicPort) -> bool | None:
    """Copy of ``LogicEditorValidator.CheckConnectionTypes``."""
    in_min = inp.minimal_port_type
    if out.minimal_port_type:
        return is_assignable(out.minimal_port_type, in_min)
    a = is_assignable(in_min, out.port_type)
    if a is None:
        return None
    return a or bool(is_assignable(out.port_type, in_min))


def _find_cycle(page: LogicPage) -> bool:
    edges: dict[str, list[str]] = {}
    for c in page.connections:
        edges.setdefault(c.from_node, []).append(c.to_node)
    state: dict[str, int] = {}
    for start in list(edges):
        stack = [(start, iter(edges.get(start, ())))]
        state[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
            elif state.get(nxt) == 1:
                return True
            elif nxt not in state:
                state[nxt] = 1
                stack.append((nxt, iter(edges.get(nxt, ()))))
    return False


class _Checker:
    def __init__(self, project: GpaProject, catalog: NodeCatalog) -> None:
        self.project = project
        self.catalog = catalog
        self.findings: list[Finding] = []

    def add(self, level: Level, rule: str, message: str, gpa_class: str = "", **where: str) -> None:
        self.findings.append(
            Finding(level=level, rule=rule, message=message, gpa_class=gpa_class, **where)
        )

    # -- logic -------------------------------------------------------------

    def logic(self) -> None:
        for page in self.project.logic_pages():
            if _find_cycle(page):
                self.add(
                    "error",
                    "logic.cycle",
                    "The logic page contains a cycle.",
                    "LogicEditorValidator.ValidatePage",
                    page=page.name,
                )
            nodes = {n.id: n for n in page.nodes}
            for node in page.nodes:
                self._node(page, node)
            for c in page.connections:
                self._connection(page, nodes, c)

    def _spec(self, page: LogicPage, node: LogicNode) -> NodeSpec | None:
        spec = self.catalog.get(node.type)
        if spec is None:
            self.add(
                "warning",
                "logic.node-unknown",
                f"Node '{node.name}' has unknown type {node.type}; ports not checked.",
                page=page.name,
                node=node.name,
            )
        return spec

    def _node(self, page: LogicPage, node: LogicNode) -> None:  # noqa: C901 - one pass per
        # node over a small, fixed set of checks; splitting would scatter related logic.
        if node.is_converter:
            # LogicEditorValidator.ValidatePortsInternal returns immediately for a
            # converter node -- its Input/Output are resolved via PreviousNode/PortName,
            # never via a normal wire, so checking them the usual way would always flag a
            # "not connected" that is not a real finding.
            return
        spec = self._spec(page, node)
        legacy = node.type in _LEGACY_IO
        wired_in = {c.to_port for c in page.connections if c.to_node == node.id}
        wired_out = {c.from_port for c in page.connections if c.from_node == node.id}
        gate_values = {
            p.name: (p.value or "") for p in node.inputs if p.name in _GATED_PORTS.values()
        }
        for p in node.inputs:
            ps = spec.port(p.name) if spec else None
            required = bool(ps and ps.required) or legacy
            gate = _GATED_PORTS.get(p.name)
            if gate is not None and gate_values.get(gate) != "Yes":
                # The port does not exist in GPA's own runtime port list when its gate is
                # not "Yes" -- skip it entirely, matching ValidatePortsInternal never
                # seeing it.
                continue
            if p.is_input and p.name not in wired_in and p.is_visible:
                if required:
                    self.add(
                        "error",
                        "logic.port-unconnected",
                        f"Input '{p.name}' of '{node.name}' is not connected.",
                        "LogicEditorValidator.ValidatePortsInternal",
                        page=page.name,
                        node=node.name,
                    )
                elif ps is not None and ps.kind == "input":
                    self.add(
                        "warning",
                        "logic.port-unconnected",
                        f"Input '{p.name}' of '{node.name}' is not connected.",
                        "LogicEditorValidator.ValidatePortsInternal",
                        page=page.name,
                        node=node.name,
                    )
            if not p.is_input and required and self._is_unset(p):
                self.add(
                    "error",
                    "logic.port-null",
                    f"Parameter '{p.name}' of '{node.name}' has no value.",
                    "LogicEditorValidator.ValidatePortsInternal",
                    page=page.name,
                    node=node.name,
                )
            if p.is_input and p.is_connected != (p.name in wired_in):
                self.add(
                    "warning",
                    "logic.connected-flag",
                    f"IsConnected of '{p.name}' on '{node.name}' disagrees with the connections.",
                    "own",
                    page=page.name,
                    node=node.name,
                )
            if p.param_type == "datapoint":
                self._datapoint_ref(page, node, p)
        for p in node.outputs:
            ps = spec.port(p.name) if spec else None
            if ((ps and ps.required) or legacy) and p.name not in wired_out:
                self.add(
                    "error",
                    "logic.port-unconnected",
                    f"Output '{p.name}' of '{node.name}' is not connected.",
                    "LogicEditorValidator.ValidatePortsInternal",
                    page=page.name,
                    node=node.name,
                )

    @staticmethod
    def _is_unset(p: LogicPort) -> bool:
        if p.param_type == "datapoint":
            return not p.entity_id
        return p.is_null or p.value is None

    def _datapoint_ref(self, page: LogicPage, node: LogicNode, p: LogicPort) -> None:
        if not p.entity_id:
            return
        ref = _UUID.search(p.entity_id.rsplit("$", 1)[-1])
        if ref is None or self.project.by_id(ref.group(0)) is None:
            self.add(
                "error",
                "logic.datapoint-missing",
                f"Datapoint of '{node.name}' points to unknown entity {p.entity_id}.",
                "own",
                page=page.name,
                node=node.name,
            )

    def _traverse_converters(
        self, nodes: dict[str, LogicNode], src: LogicNode, sp: LogicPort
    ) -> tuple[LogicNode, LogicPort] | None:
        """Walk through any chain of converter nodes tagged onto ``src``'s port ``sp``.

        Copy of ``LogicEditorValidator.TraverseConverters``: a converter is found by its
        own ``PreviousNode``/``PortName`` fields, not by a ``LogicConnection`` wire -- GPA
        builds a ``(PreviousNode, PortName) -> converter`` map once per page and chases it
        forward from the real source port until it reaches a node that is not a converter.
        Returns ``None`` (meaning: skip the type check, matching the real validator, which
        silently stops rather than raising a port-missing error here) if a converter's own
        input or output port cannot be found.
        """
        cur_node, cur_port = src, sp
        seen: set[str] = set()
        while True:
            conv = next(
                (
                    n
                    for n in nodes.values()
                    if n.is_converter
                    and n.previous_node == cur_node.id
                    and n.port_name == cur_port.name
                ),
                None,
            )
            if conv is None:
                return cur_node, cur_port
            if conv.id in seen:  # defend against a cycle of converters tagging each other
                return None
            seen.add(conv.id)
            conv_in = next(iter(conv.inputs), None)
            if conv_in is None or not _connection_types_ok(conv_in, cur_port):
                return None
            conv_out = next(iter(conv.outputs), None)
            if conv_out is None:
                return None
            cur_node, cur_port = conv, conv_out

    def _connection(
        self,
        page: LogicPage,
        nodes: dict[str, LogicNode],
        conn: LogicConnection,
    ) -> None:
        from_id, from_port, to_id, to_port = (
            conn.from_node,
            conn.from_port,
            conn.to_node,
            conn.to_port,
        )
        cls = "LogicEditorValidator.ValidateConnections"
        src, dst = nodes.get(from_id), nodes.get(to_id)
        if src is None:
            self.add(
                "error", "logic.conn-node", f"Source node {from_id} not found.", cls, page=page.name
            )
        if dst is None:
            self.add(
                "error", "logic.conn-node", f"Target node {to_id} not found.", cls, page=page.name
            )
        if src is None or dst is None:
            return
        sp = next((p for p in (*src.inputs, *src.outputs) if p.name == from_port), None)
        dp = next((p for p in (*dst.inputs, *dst.outputs) if p.name == to_port), None)
        for node, port, found in ((src, from_port, sp), (dst, to_port, dp)):
            if found is None or not found.is_visible:
                self.add(
                    "error",
                    "logic.conn-port",
                    f"Port '{port}' of '{node.name}' does not exist or is hidden.",
                    cls,
                    page=page.name,
                    node=node.name,
                )
        if sp is None or dp is None or not sp.is_visible or not dp.is_visible:
            return
        traversed = self._traverse_converters(nodes, src, sp)
        if traversed is None:
            return
        effective_src, effective_sp = traversed
        ok = _connection_types_ok(dp, effective_sp)
        if ok is False:
            self.add(
                "error",
                "logic.conn-type",
                f"'{from_port}' ({sp.port_type}) of '{src.name}' cannot feed '{to_port}' "
                f"({dp.minimal_port_type}) of '{dst.name}'"
                + (
                    f" (via converter '{effective_src.name}')"
                    if effective_src.id != src.id
                    else ""
                )
                + ".",
                cls,
                page=page.name,
            )

    # -- KNX datapoints and group addresses ---------------------------------

    def knx(self) -> None:
        gas = self.project.group_addresses()
        known = {g.value for g in gas}
        seen: dict[int, str] = {}
        for g in gas:
            if g.value in seen:
                self.add(
                    "warning",
                    "ga.duplicate",
                    f"Group address {g.address} is used by '{seen[g.value]}' and '{g.name}'.",
                    "own",
                )
            seen[g.value] = g.name
        for dp in self.project.knx_datapoints():
            gas_used = sorted({v for v in (dp.read_ga, dp.write_ga, *dp.listener_gas) if v})
            if not gas_used:
                self.add(
                    "warning",
                    "knx.no-address",
                    f"Datapoint '{dp.name}' has no group address.",
                    "KnxDataPointValidator",
                )
            for v in gas_used:
                if v not in known:
                    self.add(
                        "warning",
                        "knx.ga-unknown",
                        f"Datapoint '{dp.name}' uses group address {format_group_address(v)}"
                        " that is not in the project's group address list.",
                        "own",
                    )


def check_project(project: GpaProject, catalog: NodeCatalog | None = None) -> list[Finding]:
    """Run all rules on ``project`` and return the findings, errors first."""
    checker = _Checker(project, catalog or load_catalog())
    checker.logic()
    checker.knx()
    return sorted(checker.findings, key=lambda f: (f.level != "error", f.rule, f.page, f.node))
