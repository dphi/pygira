"""Generate the binary logic-engine runtime data GPA builds on every real upload.

**Why this module exists.** A real GPA upload ("commissioning") does not just copy the
editor XML (``logicnodes``/``logicconnections``) to the device -- it also runs
``LogicModuleCommissioningPlugin.GenerateData`` (decompiled GPA 6.1.2 source, see
``docs/gpa-source-analysis.md``), which compiles that XML into the binary data the X1's
own logic engine actually executes: one ``applications/$<app>/files/$<id>.bin`` per
connected group of nodes (a JSON graph), and one ``applications/$<app>/roots/$<id>.bin``
table of contents (also JSON) that a device tile points at by id.

Until this module, ``pygira.gpa.generate`` only ever wrote the editor XML side. A sheet
built that way opened fine in GPA's own export (``check_project`` never looks at this
binary side either) but never actually ran on the device: no ``files``/``roots`` entries
existed for it, so the logic engine had nothing to load. Confirmed on a real X1
(2026-12-10): the device accepted and stored the uploaded project (export showed the
nodes/connections present), but ``logicengine.log`` never logged a single line about it
-- not even an error -- and GPA's own ``/logic`` page viewer reported the page as having
no blocks at all. ``generate_runtime_data`` below closes that gap.

**The algorithm**, read from the real decompiled classes (all in
``Kingfisher.LogicModule.Editor``/``LogicModule.Engine.Core`` unless noted):

1. ``NodeModel.CreateNodeDescriptionForCommissioning`` -- one node's editor XML becomes a
   ``NodeDescription{Id, Type, Version, FileId, Config}``; ``Config`` is every input
   port's name mapped to its value as a plain string, except a ``DATAPOINT``-typed port,
   whose value becomes the nested ``DataPoint`` struct ``DataPointFactory.Create`` builds
   (``{PortType, Address, AccessType, Metadata}``, see ``DataPoint.from_knx_datapoint``).
2. ``GraphController.CreateGraphsForCommissioning`` -- one logic page's nodes/connections
   become a ``PageElements``: node descriptions keyed by id, plus a connection list of
   ``(NodePort, NodePort)`` pairs (``NodePort{NodeId, UniqueId}``). A converter node's
   input connection is synthesized from its own ``PreviousNode``/``PortName`` fields, not
   from a real ``LogicConnection`` -- matching how ``check.py``'s ``_traverse_converters``
   already treats them on the read/validate side.
3. ``LogicGraphSplitter.SplitGraphs`` -- splits one page's nodes into independent
   connected components by a depth-first walk of the connection graph (a page with two
   separate clusters of wired nodes becomes two ``files/*.bin`` entries, not one), and
   raises on a cycle (``"Graph contains a cycle."``) -- a real GPA/device limitation this
   project's ``check_project`` has never checked for either.
4. ``GraphController.SplitGraphs`` (the other overload, confusingly same name in the real
   source) -- serializes one connected component to the exact JSON shape confirmed
   against a real ``files/*.bin`` (``[{"PageName", "PageId", "Nodes": [...], "Connections":
   [...]}]``, UTF-8, SHA-1-hashed for change detection).
5. ``LogicModuleCommissioningPlugin.GenerateData`` -- builds the per-device
   ``TableOfContents{Version, Graphs, AssemblyZips}`` and writes it as that device tile's
   ``roots/*.bin``, replacing its previous one in place (matching GPA's own ``UpdateRoot``,
   which reuses the existing ``TableOfContentsId`` rather than always minting a new one).

**Known limitations**, to date (2026-12-10, verified against the real uploaded
"Jalousien Automatik" sheet and the "W16 Oben alle logikmodule" sample export's real
``files/*.bin``/``roots/*.bin``, 0 mismatches for every node and bound ``DatapointAction``/
``DatapointEvent`` port in both):

* ``DataPoint.Metadata`` only ever writes ``ReadOnStart`` -- real GPA's own
  ``DataPointFactory.Create`` also adds ``MinValue``/``MaxValue``/``MaxLength``/``Unit``/
  ``Resolution``/``Format`` when the source ``KnxDataPoint``/``DataPointView`` carries
  them, none of which this project's own ``KnxDataPoint`` model currently stores. Add the
  missing fields to that model first if a node ever needs one of them (not observed to
  matter for the logic engine's own execution so far; only confirmed to matter for GPA's
  own UI display of a bound datapoint's limits).
* This module does not itself call ``check_project`` or validate the project otherwise --
  callers should still run ``check_project`` (XML-side checks) before calling
  ``generate_runtime_data`` (binary-side generation), and re-verify on the real device
  after upload, same as every other write function in ``pygira.gpa``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from collections.abc import Callable

    from pygira.gpa.catalog import NodeCatalog
    from pygira.gpa.reader import Entity, GpaProject, LogicNode, LogicPage

NS_FILECONTAINER = "filecontainers"


class CommissioningError(Exception):
    """Could not build runtime data for a logic page (e.g. a cycle, or an unknown node)."""


def _normalize_commissioning_value(value: str) -> str:
    """Pascal-case a boolean-looking value, matching real GPA's commissioning output.

    ``TypeConversion.ConvertToString`` (decompiled) renders a .NET ``bool`` as ``"True"``/
    ``"False"`` regardless of how the editor XML itself spelled it (confirmed: a real
    export's editor XML carries ``"TRUE"``, its ``files/*.bin`` carries ``"True"`` for the
    exact same port). Anything else (including an empty string, a number, an enum value
    like ``"AbortAndSend"``) passes through unchanged.
    """
    if value.lower() == "true":
        return "True"
    if value.lower() == "false":
        return "False"
    return value


# KnxDataPoint.DataPointTypeUrn/ValueTypeUrn -> the short "PortType" string GPA's own
# DataPointFactory.GetPortType resolves (decompiled, see module docstring). Only the
# entries actually producible by this project's KnxDataPoint-building code are listed;
# DataPointFactory itself has more (WORD/DWORD/QWORD/...) not yet needed here.
_DATAPOINT_TYPE_PORT_TYPES: dict[str, str] = {
    "de.gira.schema.datapoints.Binary": "BINARY",
    "de.gira.schema.datapoints.Float": "FLOAT",
    "de.gira.schema.datapoints.Integer": "INTEGER",
    "de.gira.schema.datapoints.Byte": "BYTE",
    "de.gira.schema.datapoints.String": "STRING",
    "de.gira.schema.datapoints.Date": "DATE",
    "de.gira.schema.datapoints.Time": "TIME",
    "de.gira.schema.datapoints.DateTime": "DATETIME",
    "de.gira.schema.datapoints.TimeSpan": "TIMESPAN",
    "de.gira.schema.datapoints.Bool": "BOOL",
    "de.gira.schema.datapoints.Switch": "BINARY",
    "de.gira.schema.datapoints.UpDown": "BINARY",
    "de.gira.schema.datapoints.Percent": "FLOAT",
    "de.gira.schema.datapoints.Temperature": "FLOAT",
}
_VALUE_TYPE_PORT_TYPES: dict[str, str] = {
    "de.gira.schema.valuetypes.Binary": "BINARY",
    "de.gira.schema.valuetypes.Float": "FLOAT",
    "de.gira.schema.valuetypes.Integer": "INTEGER",
    "de.gira.schema.valuetypes.Byte": "BYTE",
    "de.gira.schema.valuetypes.String": "STRING",
    "de.gira.schema.valuetypes.Date": "DATE",
    "de.gira.schema.valuetypes.Time": "TIME",
    "de.gira.schema.valuetypes.DateTime": "DATETIME",
    "de.gira.schema.valuetypes.TimeSpan": "TIMESPAN",
}


class DataPoint(BaseModel):
    """A ``DATAPOINT``-typed port's bound value, as written into a ``files/*.bin`` graph.

    Exact shape of ``LogicModule.ObjectModel.TypeSystem.DataPoint`` as GPA serializes it
    (confirmed against a real ``files/*.bin``'s ``DatapointAction`` node, see
    ``DataPointValueObject.Convert`` in the decompiled source): ``PortType`` is GPA's
    short type name (``"BINARY"``, not the GDS datapoint-type URN), ``Address`` is the
    datapoint's own GDS URN (the same string ``DataPointView.DataPointUrn`` carries, NOT
    the raw ``KnxDataPoint`` entity id this project's editor-side ``LogicPort.entity_id``
    holds), and ``AccessType`` is an ``Event=1``/``Read=2``/``Write=4`` bitmask built by
    ``DataPointFactory.GetDataPointAccessType``.
    """

    model_config = ConfigDict(frozen=True)

    port_type: str = Field(alias="PortType")
    address: str = Field(alias="Address")
    access_type: int = Field(alias="AccessType")
    metadata: dict[str, str] = Field(alias="Metadata", default_factory=dict)

    @classmethod
    def from_knx_datapoint(cls, kdp: Entity, *, urn: str) -> DataPoint:
        """Build this port value from a ``KnxDataPoint`` entity and its own GDS URN.

        ``urn`` must be computed by the caller (see ``generate._gds_datapoint_urn``,
        which needs the project to resolve the owning device/subdevice's logical names --
        this module does not duplicate that lookup).
        """
        datapoint_type = kdp.get("DataPointTypeUrn") or ""
        value_type = kdp.get("ValueTypeUrn") or ""
        port_type = _DATAPOINT_TYPE_PORT_TYPES.get(datapoint_type) or _VALUE_TYPE_PORT_TYPES.get(
            value_type
        )
        if port_type is None:
            msg = (
                f"KnxDataPoint {kdp.id} has no known PortType for DataPointTypeUrn "
                f"{datapoint_type!r} / ValueTypeUrn {value_type!r}; add it to "
                "_DATAPOINT_TYPE_PORT_TYPES/_VALUE_TYPE_PORT_TYPES"
            )
            raise CommissioningError(msg)
        access = 0
        if (kdp.get("EventOperation") or "").lower() == "true":
            access |= 1
        if (kdp.get("ReadOperation") or "").lower() == "true":
            access |= 2
        if (kdp.get("WriteOperation") or "").lower() == "true":
            access |= 4
        metadata: dict[str, str] = {"ReadOnStart": "false"}
        return cls(PortType=port_type, Address=urn, AccessType=access, Metadata=metadata)


class NodeDescription(BaseModel):
    """One node's runtime description, as written into a ``files/*.bin`` graph.

    Exact shape of ``LogicModule.Engine.Core.LogicPageModel.NodeDescription`` as GPA
    serializes it (``Id``/``Type``/``Version``/``FileId``/``Config``, confirmed against a
    real ``files/*.bin``), built by ``NodeModel.CreateNodeDescriptionForCommissioning``.
    """

    model_config = ConfigDict(frozen=True)

    id: str = Field(alias="Id")
    type: str = Field(alias="Type")
    version: str = Field(alias="Version")
    file_id: str = Field(alias="FileId")
    config: dict[str, str | dict[str, object] | None] = Field(alias="Config")

    @classmethod
    def from_logic_node(
        cls,
        node: LogicNode,
        *,
        file_id: str,
        resolve_datapoint: Callable[[str], DataPoint | None] | None = None,
    ) -> NodeDescription:
        """Build this node's runtime description from its editor-side ``LogicNode``.

        ``file_id`` is the real ``AssemblyZips[*].Id`` string (e.g.
        ``"LogicModule.Nodes.Timing-1.2.107"``), not the node's own
        ``file_container_id`` GUID -- see ``ASSEMBLY_ZIP_IDS`` for the mapping.

        A value that case-insensitively equals ``"true"``/``"false"`` is Pascal-cased to
        ``"True"``/``"False"`` -- confirmed real GPA always normalizes a boolean value
        this way in ``files/*.bin`` regardless of the port's declared type (``BINARY``,
        ``BOOL``, ...), via ``TypeConversion.ConvertToString`` in the decompiled
        ``NodeModel.SerializeValueForCommissioning``, even though the editor XML itself
        may carry a different casing (``"TRUE"``, confirmed from a real export).

        ``resolve_datapoint(knx_datapoint_id) -> DataPoint | None`` builds the nested
        ``DataPoint`` struct for a ``DATAPOINT``-typed port bound to a real
        ``KnxDataPoint`` (see ``DataPoint.from_knx_datapoint``); omit it to write such a
        port's value as ``None`` instead (an unbound ``DATAPOINT`` port's real-export
        shape, confirmed from a real ``files/*.bin``) -- never the raw entity id, which is
        not a value real GPA ever writes there.

        An unset port (``LogicPort.is_null`` -- the editor XML's own ``IsNull="TRUE"``)
        is written as JSON ``null``, never ``""``. Confirmed on a real device
        (2026-12-10): the logic engine's own ``BoolValueObject.Validate`` rejects ``""``
        for a ``BINARY`` port with ``ValueObjectConversionException`` and the whole
        configuration upload is rejected -- GPA itself never writes ``""`` for a port
        with no real value, only ``null``.
        """
        config: dict[str, str | dict[str, object] | None] = {
            p.name: (
                None
                if p.is_null or p.value is None
                else _normalize_commissioning_value(p.value)
            )
            for p in node.inputs
            if p.param_type != "datapoint"
        }
        for p in node.inputs:
            if p.param_type != "datapoint":
                continue
            resolved = resolve_datapoint(p.entity_id) if resolve_datapoint and p.entity_id else None
            config[p.name] = resolved.model_dump(by_alias=True) if resolved is not None else None
        return cls(
            Id=node.id,
            Type=node.type,
            Version=node.version,
            FileId=file_id,
            Config=config,
        )


class ConnectionDescription(BaseModel):
    """One wire, as written into a ``files/*.bin`` graph -- node refs are list indices.

    Exact shape of ``Kingfisher.LogicModule.Editor.ConnectionDescription``: ``SrcNode``/
    ``TgtNode`` are each the connected node's position (as a string) in that same graph's
    own ``Nodes`` list, not its real entity id -- GPA resolves this per graph, since one
    logic page can split into several independent graphs with their own local node
    numbering (see ``LogicGraph.split_pages``).
    """

    model_config = ConfigDict(frozen=True)

    src_node: str = Field(alias="SrcNode")
    src_port: str = Field(alias="SrcPort")
    tgt_node: str = Field(alias="TgtNode")
    tgt_port: str = Field(alias="TgtPort")


class LogicGraph(BaseModel):
    """One connected component of a logic page -- the unit ``files/*.bin`` stores.

    A page with two clusters of nodes that share no wire between them becomes two of
    these (``LogicGraphSplitter.SplitGraphs``); most real pages have exactly one.
    """

    model_config = ConfigDict(frozen=True)

    page_name: str = Field(alias="PageName")
    page_id: str = Field(alias="PageId")
    nodes: tuple[NodeDescription, ...] = Field(alias="Nodes")
    connections: tuple[ConnectionDescription, ...] = Field(alias="Connections")

    def to_bytes(self) -> bytes:
        """Serialize to the exact JSON shape a real ``files/*.bin`` carries.

        GPA wraps a single graph in a one-element list (confirmed against a real
        export); the field order within each object does not matter for GPA's own
        ``JsonConvert.DeserializeObject``, but this follows the real export's order
        for an exact byte-for-byte match where it does not change anything semantic.
        """
        payload = [
            {
                "PageName": self.page_name,
                "PageId": self.page_id,
                "Nodes": [n.model_dump(by_alias=True) for n in self.nodes],
                "Connections": [c.model_dump(by_alias=True) for c in self.connections],
            }
        ]
        return json.dumps(payload, separators=(",", ":")).encode("utf-8")

    def sha1_base64(self) -> str:
        """The change-detection hash GPA stores in this graph's ``GraphMetadata.Hash``."""
        return base64.b64encode(hashlib.sha1(self.to_bytes()).digest()).decode("ascii")  # noqa: S324


class GraphMetadata(BaseModel):
    """One graph's table-of-contents entry: where to find it and its content hash."""

    model_config = ConfigDict(frozen=True)

    app_domain: int = Field(alias="AppDomain", default=0)
    hash: str = Field(alias="Hash")
    is_active: bool = Field(alias="IsActive")
    uri: str = Field(alias="Uri")


class AssemblyZipMetadata(BaseModel):
    """One node-library package the table of contents references by filecontainer id."""

    model_config = ConfigDict(frozen=True)

    app_domains: tuple[int, ...] = Field(alias="AppDomains", default=(0,))
    id: str = Field(alias="Id")
    uri: str = Field(alias="Uri")


class TableOfContents(BaseModel):
    """A device's ``roots/*.bin``: every graph it should run, and the packages they need.

    Shared by reader and writer: ``to_bytes()`` is the exact inverse of how a real
    ``roots/*.bin`` parses (confirmed against the "W16 Oben alle logikmodule" sample
    export, 0 mismatches).
    """

    model_config = ConfigDict(frozen=True)

    version: str = Field(alias="Version", default="1.0.0")
    graphs: tuple[GraphMetadata, ...] = Field(alias="Graphs", default=())
    assembly_zips: tuple[AssemblyZipMetadata, ...] = Field(alias="AssemblyZips", default=())

    @classmethod
    def from_bytes(cls, data: bytes) -> TableOfContents:
        """Parse an existing ``roots/*.bin``'s JSON.

        Decoded as ``utf-8-sig``, matching GPA's own ``StreamReader`` default, which
        tolerates the BOM a real export sometimes carries.
        """
        return cls.model_validate(json.loads(data.decode("utf-8-sig")))

    def to_bytes(self) -> bytes:
        """Serialize to the exact JSON shape a real ``roots/*.bin`` carries."""
        payload = {
            "AssemblyZips": [a.model_dump(by_alias=True) for a in self.assembly_zips],
            "Graphs": [g.model_dump(by_alias=True) for g in self.graphs],
            "Version": self.version,
        }
        return json.dumps(payload, separators=(",", ":")).encode("utf-8")


# Node type -> the real AssemblyZips[*].Id string ("Package-Version") a real export
# carries for it, keyed by generate.py's own _FILE_CONTAINER_IDS GUIDs so the two tables
# can never drift against each other -- confirmed against a real roots/*.bin from
# "W16 Oben alle logikmodule - ohne Passwörter.gpa" (every GUID in _FILE_CONTAINER_IDS
# has a matching AssemblyZips entry there, checked 2026-12-10).
ASSEMBLY_ZIP_IDS: dict[str, str] = {
    "13238c8a-0be5-4d68-bb4d-021bfcf69855": "Gira.Logic.Consumption-1.0.112",
    "8f62f44b-15de-43fd-8501-9eb8a9fbca54": "Gira.Logic.G1Nodes-1.0.0",
    "59db2edc-9862-4ce2-b671-9624743217dc": "Gira.Logic.MultiNodes-1.0.112",
    "f94050fd-501e-4aa0-8354-ed0dcfc8927e": "Gira.Logic.NoteNodes-1.0.112",
    "119a0491-278c-4aa6-b56b-00eb2842f7d4": "LogicModule.Nodes.Arithmetic-1.2.107",
    "49f94a99-3167-47a3-a7fb-2ac67094c1f6": "LogicModule.Nodes.Comparison-1.2.107",
    "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d": "LogicModule.Nodes.Control-1.2.107",
    "47a91f59-b4c0-49de-ab3c-7f591e3ff428": "LogicModule.Nodes.Controller-1.2.107",
    "d9729da4-9d23-4eb9-8ac5-9bdb7dd693e5": "LogicModule.Nodes.Conversion-1.2.107",
    "7a7ba708-912d-4cd6-8ddf-8a5ba661c2c0": "LogicModule.Nodes.DatapointAction-1.2.107",
    "bd152376-541e-4865-a3e4-ebdbf0d38fca": "LogicModule.Nodes.DatapointEvent-1.2.107",
    "c5a95153-da76-4e81-a1cf-30c2ce0ff162": "LogicModule.Nodes.LogicGates-1.2.107",
    "e8c19705-65d6-47c7-a2d9-7b5ac6313554": "LogicModule.Nodes.Timing-1.2.107",
}


def _split_connected_components(
    node_ids: list[str], edges: list[tuple[str, str]]
) -> list[list[str]]:
    """Group ``node_ids`` into connected components by the undirected ``edges`` between them.

    Plain union-find equivalent of ``LogicGraphSplitter.SplitGraphs``'s DFS -- the real
    algorithm also detects a *directed* cycle via a path-stack DFS
    (``LogicGraphSplitter.DfsVisit``); this function only splits into components. Cycle
    detection is ``_check_no_cycles`` below, kept separate so a caller can run it (or not)
    independently of grouping.
    """
    parent = {n: n for n in node_ids}

    def find(x: str) -> str:
        while parent[x] != x:
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for a, b in edges:
        if a in parent and b in parent:
            union(a, b)

    groups: dict[str, list[str]] = {}
    for n in node_ids:
        groups.setdefault(find(n), []).append(n)
    return list(groups.values())


def _check_no_cycles(node_ids: list[str], edges: list[tuple[str, str]]) -> None:
    """Raise ``CommissioningError`` if ``edges`` (directed, ``(from, to)``) contain a cycle.

    Mirrors ``LogicGraphSplitter``'s own check (``"Graph contains a cycle."``) -- a real
    GPA/device limitation ``check_project`` has never checked for either; a sheet with a
    feedback loop between nodes fails here exactly as it would fail in real GPA's own
    commissioning step, before ever reaching the device.
    """
    adjacency: dict[str, list[str]] = {n: [] for n in node_ids}
    for a, b in edges:
        if a in adjacency and b in adjacency:
            adjacency[a].append(b)

    WHITE, GREY, BLACK = 0, 1, 2  # noqa: N806 - mirrors the real source's own Color enum
    color = dict.fromkeys(node_ids, WHITE)

    def visit(n: str) -> None:
        color[n] = GREY
        for m in adjacency[n]:
            if color[m] == GREY:
                msg = "Graph contains a cycle."
                raise CommissioningError(msg)
            if color[m] == WHITE:
                visit(m)
        color[n] = BLACK

    for n in node_ids:
        if color[n] == WHITE:
            visit(n)


def _node_connections(page: LogicPage) -> list[tuple[str, str, str, str]]:
    """Return every wire plus every converter's synthesized input connection.

    Each item is ``(from_node, from_port, to_node, to_port)``. A converter's own input is
    synthesized from its ``PreviousNode``/``PortName`` fields, not a ``LogicConnection``
    -- see ``check.py``'s ``_traverse_converters`` for the same read-side treatment.
    """
    conns = [(c.from_node, c.from_port, c.to_node, c.to_port) for c in page.connections]
    by_id = {n.id: n for n in page.nodes}
    for node in page.nodes:
        if node.is_converter and node.previous_node:
            source = by_id.get(node.previous_node)
            if source is None:
                continue
            # A converter's own first input/output port name is used, matching
            # GraphController.CreateConnectionsForConverters picking
            # node.NodeRuntime.Inputs.First()/previousNode's matching output.
            source_port = node.port_name or (source.outputs[0].name if source.outputs else "")
            target_port = node.inputs[0].name if node.inputs else ""
            conns.append((node.previous_node, source_port, node.id, target_port))
    return conns


def _graphs_for_page(
    page: LogicPage,
    catalog: NodeCatalog,
    resolve_datapoint: Callable[[str], DataPoint | None] | None,
) -> list[LogicGraph]:
    """Build every connected-component ``LogicGraph`` for one logic page.

    Raises ``CommissioningError`` if a node's type is not in the catalog, not in
    ``ASSEMBLY_ZIP_IDS`` (no known real-export file id to write), or if the page's wiring
    contains a cycle.
    """
    descriptions: dict[str, NodeDescription] = {}
    for node in page.nodes:
        if catalog.get(node.type) is None:
            msg = f"node {node.id} has type {node.type!r}, not in the bundled catalog"
            raise CommissioningError(msg)
        file_id = ASSEMBLY_ZIP_IDS.get(node.file_container_id)
        if file_id is None:
            msg = (
                f"node {node.id} ({node.type}) has FileContainerId {node.file_container_id!r} "
                "with no known AssemblyZips entry; add it to ASSEMBLY_ZIP_IDS"
            )
            raise CommissioningError(msg)
        descriptions[node.id] = NodeDescription.from_logic_node(
            node, file_id=file_id, resolve_datapoint=resolve_datapoint
        )

    node_ids = list(descriptions)
    raw_conns = _node_connections(page)
    edges = [(frm, to) for frm, _frm_port, to, _to_port in raw_conns]
    _check_no_cycles(node_ids, edges)

    components = _split_connected_components(node_ids, edges)

    graphs = []
    for component in components:
        members = set(component)
        local_index = {node_id: str(i) for i, node_id in enumerate(component)}
        nodes = tuple(descriptions[node_id] for node_id in component)
        connections = tuple(
            ConnectionDescription(
                SrcNode=local_index[frm],
                SrcPort=frm_port,
                TgtNode=local_index[to],
                TgtPort=to_port,
            )
            for frm, frm_port, to, to_port in raw_conns
            if frm in members and to in members
        )
        graphs.append(
            LogicGraph(
                PageName=page.name,
                PageId=page.id,
                Nodes=nodes,
                Connections=connections,
            )
        )
    return graphs


def generate_runtime_data(
    project: GpaProject, *, device_id: str, catalog: NodeCatalog | None = None
) -> None:
    """Build and write the binary logic-engine runtime data for one device's logic pages.

    This is the step ``pygira.gpa.generate``'s logic-sheet writers have never performed:
    without it, a page built by ``add_logic_node``/``build_logic_sheet`` has valid editor
    XML but no ``files``/``roots`` entries, so the X1's logic engine never loads it (see
    the module docstring for how this was found on a real device, 2026-12-10).

    Call this once, after all logic-page edits for ``device_id`` are done and before
    ``project.to_bytes()``/upload -- it replaces that device's ENTIRE runtime graph set
    with one freshly built from every currently-known logic page for that device (matching
    GPA's own ``GenerateData``, which always regenerates from scratch rather than patching
    incrementally). A page for a different device is untouched.

    Raises ``ValueError`` if no device tile exists for ``device_id`` (GPA creates one per
    physical device automatically; a project exported from a real device with this device
    commissioned already has it) or ``CommissioningError`` if a page's nodes/wiring cannot
    be turned into runtime data (unknown node file id, or a wiring cycle).
    """
    from pygira.gpa.catalog import load_catalog  # noqa: PLC0415 - avoid a module-load cycle

    catalog = catalog or load_catalog()

    device_tile = next(
        (
            e
            for e in project.entities.values()
            if e.root_tag == "DeviceTile" and e.get("DeviceId") == device_id
        ),
        None,
    )
    if device_tile is None:
        msg = f"no DeviceTile found for device {device_id}; GPA creates one when a device is added"
        raise ValueError(msg)

    app_path = _application_path(device_tile)
    pages = [p for p in project.logic_pages() if p.device_id == device_id]

    resolve_datapoint = _datapoint_resolver(project)

    all_graphs: list[LogicGraph] = []
    for page in pages:
        all_graphs.extend(_graphs_for_page(page, catalog, resolve_datapoint))

    used_zip_ids = {
        node.file_id for graph in all_graphs for node in graph.nodes
    }
    guid_by_zip_id = {v: k for k, v in ASSEMBLY_ZIP_IDS.items()}
    assembly_zips = tuple(
        AssemblyZipMetadata(
            Id=zip_id,
            Uri=f"{NS_FILECONTAINER}/${guid_by_zip_id[zip_id]}",
        )
        for zip_id in sorted(used_zip_ids)
    )

    existing_toc_id = device_tile.get("TableOfContents") or ""
    files_prefix = f"{app_path}/files"
    graph_entries: list[GraphMetadata] = []
    for graph in all_graphs:
        file_id = _new_file_id(project, files_prefix)
        project.set_member(f"{files_prefix}/${file_id}.bin", graph.to_bytes())
        graph_entries.append(
            GraphMetadata(
                Hash=graph.sha1_base64(),
                IsActive=True,
                Uri=f"files/${file_id}",
            )
        )

    toc = TableOfContents(Graphs=tuple(graph_entries), AssemblyZips=assembly_zips)
    roots_prefix = f"{app_path}/roots"
    if existing_toc_id and existing_toc_id != "00000000-0000-0000-0000-000000000000":
        toc_id = existing_toc_id
    else:
        toc_id = _new_file_id(project, roots_prefix)
        project.set_field(device_tile.path, "TableOfContents", toc_id)
    project.set_member(f"{roots_prefix}/${toc_id}.bin", toc.to_bytes())


def _datapoint_resolver(project: GpaProject) -> Callable[[str], DataPoint | None]:
    """Return a function that builds a ``DATAPOINT`` port's ``DataPoint`` by entity id.

    Reuses ``generate._gds_datapoint_urn``'s own GDS-URN-building logic (device/subdevice
    logical names) rather than duplicating it -- commissioning data needs the exact same
    URN a ``DataPointView.DataPointUrn`` would carry, confirmed from a real
    ``files/*.bin``'s ``DatapointAction`` node. Returns ``None`` for an id with no known
    ``KnxDataPoint`` (caller writes the port's value as ``None``, same as an unbound one).
    """
    from pygira.gpa.generate import (  # noqa: PLC0415 - avoid a module-load cycle
        _device_id_of,
        _gds_datapoint_urn,
        _knx_ga_channel,
    )

    def resolve(knx_datapoint_id: str) -> DataPoint | None:
        kdp = project.by_id(knx_datapoint_id)
        if kdp is None or kdp.root_tag != "KnxDataPoint":
            return None
        ga_channel = _knx_ga_channel(project)
        device_id = _device_id_of(ga_channel.path)
        urn = _gds_datapoint_urn(
            project, device_id, ga_channel.name, kdp.get("LogicalName") or kdp.name
        )
        return DataPoint.from_knx_datapoint(kdp, urn=urn)

    return resolve


def _application_path(device_tile: Entity) -> str:
    """Return ``projects/$<id>/applications/$<id>`` from a device tile's own path."""
    parts = device_tile.path.split("/")
    # .../applications/$<app-id>/logic/$<logic-id>/devicetiles/$<tile-id>.xml
    idx = parts.index("applications")
    return "/".join(parts[: idx + 2])


def _new_file_id(project: GpaProject, prefix: str) -> str:
    """Return a fresh id not already used under ``prefix`` in ``project``."""
    while True:
        candidate = str(uuid.uuid4())
        path = f"{prefix}/${candidate}.bin"
        if path not in project.entities and path not in project._replaced:  # noqa: SLF001
            return candidate


__all__ = [
    "ASSEMBLY_ZIP_IDS",
    "AssemblyZipMetadata",
    "CommissioningError",
    "ConnectionDescription",
    "GraphMetadata",
    "LogicGraph",
    "NodeDescription",
    "TableOfContents",
    "generate_runtime_data",
]
