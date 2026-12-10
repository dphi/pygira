from __future__ import annotations

import json

import pytest

from pygira.gpa.commissioning import (
    ASSEMBLY_ZIP_IDS,
    CommissioningError,
    DataPoint,
    LogicGraph,
    NodeDescription,
    TableOfContents,
    _check_no_cycles,
    _normalize_commissioning_value,
    _split_connected_components,
    generate_runtime_data,
)
from pygira.gpa.generate import (
    _FILE_CONTAINER_IDS,
    add_knx_datapoint,
    add_logic_node,
    add_logic_page,
    bind_logic_node_datapoint,
    connect_logic_nodes,
)
from pygira.gpa.reader import GpaProject
from tests.test_gpa_reader import _build

DEVICE_ID = "d1"
_ACCESS_ALL = 7  # Event(1) | Read(2) | Write(4)
_ACCESS_WRITE_ONLY = 4


def _build_with_device_tile() -> GpaProject:
    """``_build()`` plus a real ``DeviceTile`` for device ``d1``, matching a real export's
    shape (confirmed against ``firmware`` exports, see ``commissioning.py``'s own module
    docstring) -- required for ``generate_runtime_data`` to find where to write the
    device's ``roots/*.bin``."""
    p = GpaProject(_build())
    app_prefix = next(
        e for e in p.entities.values() if e.root_tag == "Logic"
    ).path.rsplit("/logic/", 1)[0]
    tile_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<conf:DeviceTile xmlns:conf="http://service.schema.gira.de/configuration">'
        "<conf:EntityId>99999999-9999-9999-9999-999999999999</conf:EntityId>"
        "<conf:EntityName>Gira X1</conf:EntityName>"
        f"<conf:DeviceId>{DEVICE_ID}</conf:DeviceId>"
        "<conf:TableOfContents>00000000-0000-0000-0000-000000000000</conf:TableOfContents>"
        "</conf:DeviceTile>"
    )
    logic_id = "33333333-3333-3333-3333-333333333333"
    tile_id = "99999999-9999-9999-9999-999999999999"
    tile_path = f"{app_prefix}/logic/${logic_id}/devicetiles/${tile_id}.xml"
    p.set_member(tile_path, tile_xml.encode("utf-8"))
    return GpaProject(p.to_bytes())


def test_normalize_commissioning_value_pascal_cases_booleans() -> None:
    assert _normalize_commissioning_value("TRUE") == "True"
    assert _normalize_commissioning_value("false") == "False"
    assert _normalize_commissioning_value("true") == "True"
    assert _normalize_commissioning_value("AbortAndSend") == "AbortAndSend"
    assert _normalize_commissioning_value("") == ""


def test_split_connected_components_groups_by_edges() -> None:
    components = _split_connected_components(
        ["a", "b", "c", "d"], [("a", "b"), ("c", "d")]
    )
    groups = {frozenset(c) for c in components}
    assert groups == {frozenset({"a", "b"}), frozenset({"c", "d"})}


def test_split_connected_components_isolated_node_is_its_own_group() -> None:
    components = _split_connected_components(["a", "b", "c"], [("a", "b")])
    groups = {frozenset(c) for c in components}
    assert groups == {frozenset({"a", "b"}), frozenset({"c"})}


def test_check_no_cycles_passes_on_acyclic_graph() -> None:
    _check_no_cycles(["a", "b", "c"], [("a", "b"), ("b", "c")])


def test_check_no_cycles_raises_on_cycle() -> None:
    with pytest.raises(CommissioningError, match="cycle"):
        _check_no_cycles(["a", "b", "c"], [("a", "b"), ("b", "c"), ("c", "a")])


def test_logic_graph_to_bytes_shape_matches_real_export() -> None:
    """Exact shape confirmed against a real ``files/*.bin`` (see module docstring)."""
    graph = LogicGraph(
        PageName="Blatt",
        PageId="page1",
        Nodes=(
            NodeDescription(
                Id="n1",
                Type="LogicModule.Nodes.AndGate",
                Version="1.2.107",
                FileId="LogicModule.Nodes.LogicGates-1.2.107",
                Config={"Input1": "True", "Input2": "False", "InputCount": "2"},
            ),
        ),
        Connections=(),
    )
    parsed = json.loads(graph.to_bytes())
    assert parsed == [
        {
            "PageName": "Blatt",
            "PageId": "page1",
            "Nodes": [
                {
                    "Id": "n1",
                    "Type": "LogicModule.Nodes.AndGate",
                    "Version": "1.2.107",
                    "FileId": "LogicModule.Nodes.LogicGates-1.2.107",
                    "Config": {"Input1": "True", "Input2": "False", "InputCount": "2"},
                }
            ],
            "Connections": [],
        }
    ]


def test_table_of_contents_round_trips() -> None:
    toc = TableOfContents.from_bytes(
        json.dumps(
            {
                "Version": "1.0.0",
                "Graphs": [
                    {"AppDomain": 0, "Hash": "abc", "IsActive": True, "Uri": "files/$x"}
                ],
                "AssemblyZips": [
                    {"AppDomains": [0], "Id": "Pkg-1.0.0", "Uri": "filecontainers/$y"}
                ],
            }
        ).encode("utf-8")
    )
    assert toc.version == "1.0.0"
    assert toc.graphs[0].hash == "abc"
    assert toc.assembly_zips[0].id == "Pkg-1.0.0"
    reparsed = TableOfContents.from_bytes(toc.to_bytes())
    assert reparsed == toc


def test_assembly_zip_ids_cover_every_file_container_id() -> None:
    """Every GUID generate.py's own _FILE_CONTAINER_IDS carries must resolve here too, or
    generate_runtime_data would reject a node add_logic_node itself happily builds."""
    missing = [
        (node_type, guid)
        for node_type, guid in _FILE_CONTAINER_IDS.items()
        if guid not in ASSEMBLY_ZIP_IDS
    ]
    assert not missing, f"node types with no ASSEMBLY_ZIP_IDS entry: {missing}"


def test_data_point_from_knx_datapoint_resolves_port_type_and_access() -> None:
    p = _build_with_device_tile()
    kdp_id = add_knx_datapoint(
        p,
        name="Testschalter",
        datapoint_type_urn="de.gira.schema.datapoints.Switch",
        read_ga=2048,
        write_ga=2048,
        dpt_knx="1.001 DPT_Switch",
    )
    q = GpaProject(p.to_bytes())
    kdp = q.by_id(kdp_id)
    dp = DataPoint.from_knx_datapoint(kdp, urn="urn:gds:dp:Test.Test:Channel:Testschalter")
    assert dp.port_type == "BINARY"
    assert dp.address == "urn:gds:dp:Test.Test:Channel:Testschalter"
    assert dp.access_type == _ACCESS_ALL  # read_ga + write_ga -> Event|Read|Write
    assert dp.metadata["ReadOnStart"] == "false"


def test_generate_runtime_data_writes_files_and_roots_for_wired_sheet() -> None:
    p = _build_with_device_tile()
    page_id = add_logic_page(p, device_id=DEVICE_ID, name="Automatik")
    q = GpaProject(p.to_bytes())
    n1 = add_logic_node(q, page_id, "LogicModule.Nodes.AndGate")
    n2 = add_logic_node(q, page_id, "LogicModule.Nodes.NotGate")
    connect_logic_nodes(q, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Input")

    generate_runtime_data(q, device_id=DEVICE_ID)
    r = GpaProject(q.to_bytes())

    device_tile = next(e for e in r.entities.values() if e.root_tag == "DeviceTile")
    toc_id = device_tile.get("TableOfContents")
    assert toc_id and toc_id != "00000000-0000-0000-0000-000000000000"

    app_prefix = next(e for e in r.entities.values() if e.root_tag == "Logic").path.rsplit(
        "/logic/", 1
    )[0]
    roots_path = f"{app_prefix}/roots/${toc_id}.bin"
    toc_entity = r.entities.get(roots_path)
    assert toc_entity is None  # .bin members are not parsed as XML entities
    toc_bytes = r.read_bytes(roots_path)
    toc = TableOfContents.from_bytes(toc_bytes)
    assert len(toc.graphs) == 1
    assert {z.id for z in toc.assembly_zips} == {
        "LogicModule.Nodes.LogicGates-1.2.107"
    }

    graph_uri = toc.graphs[0].uri
    graph_path = f"{app_prefix}/{graph_uri.lstrip('/')}.bin"
    graph_bytes = r.read_bytes(graph_path)
    parsed = json.loads(graph_bytes)
    nodes = parsed[0]["Nodes"]
    connections = parsed[0]["Connections"]
    assert parsed[0]["PageName"] == "Automatik"
    assert len(nodes) == 2  # noqa: PLR2004 - the two nodes just added above
    assert len(connections) == 1  # noqa: PLR2004 - the one wire just connected above


def test_generate_runtime_data_resolves_bound_datapoint_port() -> None:
    p = _build_with_device_tile()
    page_id = add_logic_page(p, device_id=DEVICE_ID, name="DP Test")
    q = GpaProject(p.to_bytes())
    kdp_id = add_knx_datapoint(
        q,
        name="Zentral",
        datapoint_type_urn="de.gira.schema.datapoints.Binary",
        write_ga=2048,
    )
    r = GpaProject(q.to_bytes())
    node_id = add_logic_node(r, page_id, "LogicModule.Nodes.DatapointAction")
    s = GpaProject(r.to_bytes())
    bind_logic_node_datapoint(s, node_id, "datapoint", kdp_id)
    t = GpaProject(s.to_bytes())  # reopen: bind_logic_node_datapoint only buffers the edit

    generate_runtime_data(t, device_id=DEVICE_ID)
    out = GpaProject(t.to_bytes())

    app_prefix = next(e for e in out.entities.values() if e.root_tag == "Logic").path.rsplit(
        "/logic/", 1
    )[0]
    device_tile = next(e for e in out.entities.values() if e.root_tag == "DeviceTile")
    toc_path = f"{app_prefix}/roots/${device_tile.get('TableOfContents')}.bin"
    toc = TableOfContents.from_bytes(out.read_bytes(toc_path))
    graph_uri = toc.graphs[0].uri
    graph_bytes = out.read_bytes(f"{app_prefix}/{graph_uri.lstrip('/')}.bin")
    parsed = json.loads(graph_bytes)
    node = next(n for n in parsed[0]["Nodes"] if n["Type"] == "LogicModule.Nodes.DatapointAction")
    dp = node["Config"]["datapoint"]
    assert dp["PortType"] == "BINARY"
    assert dp["AccessType"] == _ACCESS_WRITE_ONLY
    assert "Zentral" in dp["Address"]


def test_generate_runtime_data_rejects_unknown_device() -> None:
    p = _build_with_device_tile()
    with pytest.raises(ValueError, match="DeviceTile"):
        generate_runtime_data(p, device_id="not-a-real-device")


def test_generate_runtime_data_rejects_wiring_cycle() -> None:
    p = _build_with_device_tile()
    page_id = add_logic_page(p, device_id=DEVICE_ID, name="Cyclic")
    q = GpaProject(p.to_bytes())
    n1 = add_logic_node(q, page_id, "LogicModule.Nodes.AndGate")
    n2 = add_logic_node(q, page_id, "LogicModule.Nodes.NotGate")
    connect_logic_nodes(q, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Input")
    connect_logic_nodes(q, page_id, from_node=n2, from_port="Output", to_node=n1, to_port="Input1")
    r = GpaProject(q.to_bytes())
    with pytest.raises(CommissioningError, match="cycle"):
        generate_runtime_data(r, device_id=DEVICE_ID)
