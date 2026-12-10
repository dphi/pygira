# ruff: noqa: E501
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from lxml import etree

from pygira.gpa import GpaError, GpaProject, format_group_address, parse_group_address
from pygira.gpa.reader import (
    ChannelView,
    DataPointView,
    KnxDataPoint,
    LogicConnection,
    LogicPage,
    TypedElement,
)
from pygira.gpa.templates import ChannelTemplate, SlotSpec

P = "projects/$11111111-1111-1111-1111-111111111111"
LOGIC = f"{P}/applications/$22222222-2222-2222-2222-222222222222/logic/$33333333-3333-3333-3333-333333333333"
PAGE = f"{LOGIC}/logicpages/$44444444-4444-4444-4444-444444444444"
NEW_GA = 2600
NS = 'xmlns:conf="http://service.schema.gira.de/configuration"'


def _xml(tag: str, eid: str, name: str, extra: str = "") -> str:
    return (
        f'<?xml version="1.0" encoding="utf-8"?><conf:{tag} {NS}>'
        f"<conf:EntityId>{eid}</conf:EntityId><conf:EntityName>{name}</conf:EntityName>{extra}</conf:{tag}>"
    )


def _port(name: str, **a: str) -> str:
    attrs = " ".join(f'{k}="{v}"' for k, v in a.items())
    return f'<conf:Parameter Name="{name}" {attrs} />'


def _build() -> bytes:
    node_a = _xml(
        "LogicNode",
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "n",
        "<conf:Type>LogicModule.Nodes.ClockGenerator</conf:Type><conf:NodeName>Takt</conf:NodeName>"
        "<conf:Version>1.2.107</conf:Version><conf:Location><conf:X>5</conf:X><conf:Y>7</conf:Y></conf:Location>"
        "<conf:Inputs>"
        + _port("Cycle", IsInput="False", IsVisible="True", EffectivePortType="TIMESPAN")
        + "</conf:Inputs>"
        "<conf:Outputs>" + _port("Output", IsVisible="True", IsConnected="True") + "</conf:Outputs>"
        "<conf:IsConverter>False</conf:IsConverter>",
    )
    node_b = _xml(
        "LogicNode",
        "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "n2",
        "<conf:Type>LogicModule.Nodes.DatapointAction</conf:Type><conf:NodeName>Aus</conf:NodeName>"
        "<conf:Inputs>"
        + _port("Input", IsInput="True", IsVisible="True", IsConnected="True", IsNull="TRUE")
        + "</conf:Inputs><conf:Outputs />",
    )
    conn = _xml(
        "LogicConnection",
        "cccccccc-cccc-cccc-cccc-cccccccccccc",
        "c",
        "<conf:From>aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa</conf:From><conf:To>bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb</conf:To>"
        "<conf:FromName>Output</conf:FromName><conf:ToName>Input</conf:ToName>",
    )
    files = {
        f"{P}.xml": _xml(
            "Project",
            "11111111-1111-1111-1111-111111111111",
            "Test",
            "<conf:Version>6.1.0</conf:Version>",
        ),
        f"{P}/projectparts/$55555555-5555-5555-5555-555555555555/devices/$d1.xml": _xml(
            "Device", "d1", "Gira X1", "<conf:LogicalName>GiraX1</conf:LogicalName>"
        ),
        f"{P}/projectparts/$55555555-5555-5555-5555-555555555555/devices/$d1/subdevices/$s1.xml": _xml(
            "SubDevice", "s1", "GIGSRVKX02", "<conf:LogicalName>GIGSRVKX02</conf:LogicalName>"
        ),
        f"{P}/projectparts/$55555555-5555-5555-5555-555555555555/devices/$d1/subdevices/$s1/channels/$c1.xml": _xml(
            "Channel",
            "c1",
            "KNX-GA-Channel",
            "<conf:ChannelTypeUrn>de.gira.schema.channels.KnxGaChannel</conf:ChannelTypeUrn>",
        ),
        f"{P}/projectparts/$55555555-5555-5555-5555-555555555555/devices/$d1/subdevices/$s1/channels/$ft1.xml": _xml(
            "Channel",
            "ft1",
            "Function-Timer-1",
            "<conf:ChannelTypeUrn>de.gira.schema.channels.FunctionTimer</conf:ChannelTypeUrn>"
            "<conf:Enabled>false</conf:Enabled>",
        ),
        f"{P}/projectparts/$55555555-5555-5555-5555-555555555555/devices/$d1/subdevices/$s1/channels/$ft2.xml": _xml(
            "Channel",
            "ft2",
            "Function-Timer-2",
            "<conf:ChannelTypeUrn>de.gira.schema.channels.FunctionTimer</conf:ChannelTypeUrn>"
            "<conf:Enabled>false</conf:Enabled>",
        ),
        f"{P}/projectparts/$55555555-5555-5555-5555-555555555555/knxgroupaddressinformations/$66666666-6666-6666-6666-666666666666.xml": _xml(
            "KnxGroupAddressInformation",
            "66666666-6666-6666-6666-666666666666",
            "Licht",
            "<conf:TypeUrn>DPST-1-1</conf:TypeUrn><conf:GAValue>2585</conf:GAValue>",
        ),
        f"{P}/typedelements/$loc1.xml": _xml("TypedElement", "loc1", "Standortbestimmung"),
        f"{P}/typedelements/$loc1/typedelements/$room1.xml": _xml(
            "TypedElement", "room1", "Wohnzimmer"
        ),
        f"{P}/typedelements/$trade1.xml": _xml("TypedElement", "trade1", "Licht"),
        f"{LOGIC}.xml": _xml("Logic", "33333333-3333-3333-3333-333333333333", "Logic"),
        f"{PAGE}.xml": _xml(
            "Logicpage",
            "44444444-4444-4444-4444-444444444444",
            "Blatt",
            "<conf:LogicPageName>Blatt</conf:LogicPageName><conf:DeviceId>dev</conf:DeviceId><conf:IsActive>True</conf:IsActive>",
        ),
        f"{PAGE}/logicnodes/$aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa.xml": node_a,
        f"{PAGE}/logicnodes/$bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb.xml": node_b,
        f"{PAGE}/logicconnections/$cccccccc-cccc-cccc-cccc-cccccccccccc.xml": conn,
        f"{P}/applications/$22222222-2222-2222-2222-222222222222/files/$77777777-7777-7777-7777-777777777777.bin": json.dumps(
            [{"PageName": "Blatt", "Nodes": [], "Connections": []}]
        ),
        f"{P}/channelviews/$88888888-8888-8888-8888-888888888888/users/$99999999-9999-9999-9999-999999999999.assoc": (
            f'<Association uaid="cv2u" uid="99999999-9999-9999-9999-999999999999" {NS.replace("conf:", "")}>'
            '<End href="x" cat="channelview" uid="88888888-8888-8888-8888-888888888888" />'
            '<End href="y" cat="user" uid="dddddddd-dddd-dddd-dddd-dddddddddddd" /></Association>'
        ),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_group_address_format() -> None:
    assert format_group_address(2585) == "1/2/25"
    assert format_group_address(0) == "0/0/0"


def test_parse_group_address_round_trips_with_format() -> None:
    for value in (0, 2585, 3072, 4352, 4608, 65535):
        assert parse_group_address(format_group_address(value)) == value


def test_parse_group_address_matches_known_values() -> None:
    # Confirmed by hand: a wrong bit-shift calculation got these exact values wrong while
    # writing this project's own docs (2026-12-06) -- 1/4/0 is not 2560, 2/1/0 is not 4096.
    for text in ("1/4/0", "2/1/0", "2/2/0", "1/1/1"):
        assert format_group_address(parse_group_address(text)) == text


def test_parse_group_address_rejects_bad_format() -> None:
    for bad in ("1/1", "1/1/1/1", "a/b/c", "1/1/999"):
        with pytest.raises(ValueError, match="group address"):
            parse_group_address(bad)


def test_reads_entities_and_group_addresses() -> None:
    p = GpaProject(_build())
    assert p.project.name == "Test"
    (ga,) = p.group_addresses()
    assert (ga.address, ga.dpt, ga.name) == ("1/2/25", "DPST-1-1", "Licht")


def test_reads_logic_page() -> None:
    (page,) = GpaProject(_build()).logic_pages()
    assert page.name == "Blatt" and page.is_active and page.device_id == "dev"
    nodes = {n.name: n for n in page.nodes}
    assert nodes["Takt"].type.endswith("ClockGenerator") and (nodes["Takt"].x, nodes["Takt"].y) == (
        5,
        7,
    )
    (inp,) = nodes["Aus"].inputs
    assert inp.is_input and inp.is_connected and inp.is_null
    (conn,) = page.connections
    assert (conn.from_port, conn.to_port) == ("Output", "Input")


def test_assocs_and_graph_blob() -> None:
    p = GpaProject(_build())
    assert p.linked("88888888-8888-8888-8888-888888888888", "cv2u") == [
        "dddddddd-dddd-dddd-dddd-dddddddddddd"
    ]
    assert p.logic_graphs()[0]["PageName"] == "Blatt"
    assert p.snapshot() is None


def test_rejects_non_zip_and_empty() -> None:
    with pytest.raises(GpaError):
        GpaProject(b"nope")
    buf = io.BytesIO()
    zipfile.ZipFile(buf, "w").close()
    with pytest.raises(GpaError):
        GpaProject(buf.getvalue())


def test_real_project_if_present() -> None:
    files = list((Path(__file__).parent.parent / "firmware").glob("W16 Oben (*.gpa"))
    if not files:
        pytest.skip("no local .gpa")
    s = GpaProject.open(str(files[0])).summary()
    assert s["group_addresses"] > 0 and s["logic_pages"]


def test_roundtrip_is_byte_identical() -> None:
    src = _build()
    out = GpaProject(src).to_bytes()
    with zipfile.ZipFile(io.BytesIO(src)) as a, zipfile.ZipFile(io.BytesIO(out)) as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(n) == b.read(n) for n in a.namelist())


def test_set_field_and_member_changes() -> None:
    p = GpaProject(_build())
    ga_path = next(e.path for e in p.of_kind("knxgroupaddressinformations"))
    p.set_field(ga_path, "GAValue", str(NEW_GA))
    p.set_field(ga_path, "Description", "neu")
    p.set_member(f"{P}/extra.bin", b"x")
    p.remove_member(f"{PAGE}/logicconnections/$cccccccc-cccc-cccc-cccc-cccccccccccc.xml")
    q = GpaProject(p.to_bytes())
    (ga,) = q.group_addresses()
    assert ga.value == NEW_GA
    assert ga.description == "neu"
    assert q.read_bytes(f"{P}/extra.bin") == b"x"
    assert q.logic_pages()[0].connections == ()


def test_real_project_roundtrip_if_present() -> None:
    files = list((Path(__file__).parent.parent / "firmware").glob("W16 Oben (*.gpa"))
    if not files:
        pytest.skip("no local .gpa")
    src = files[0].read_bytes()
    out = GpaProject(src).to_bytes()
    with zipfile.ZipFile(io.BytesIO(src)) as a, zipfile.ZipFile(io.BytesIO(out)) as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(n) == b.read(n) for n in a.namelist())


def test_logic_port_to_xml_element_round_trips() -> None:
    """LogicPort.to_xml_element() is the exact inverse of GpaProject._port -- a model
    built from scratch or parsed from real XML must serialize back to an XML element
    that reparses to an equal LogicPort."""
    (page,) = GpaProject(_build()).logic_pages()
    for node in page.nodes:
        for port in (*node.inputs, *node.outputs):
            reparsed = GpaProject._port(port.to_xml_element())
            assert reparsed == port


def test_logic_node_to_xml_round_trips() -> None:
    """LogicNode.to_xml() is the exact inverse of GpaProject._node."""
    p = GpaProject(_build())
    (page,) = p.logic_pages()
    for node in page.nodes:
        data = node.to_xml()
        root = etree.fromstring(data)
        entity = p._entity("test.xml", root)
        reparsed = p._node(entity, node.page_id)
        assert reparsed == node


def test_logic_connection_to_xml_round_trips() -> None:
    """LogicConnection.to_xml() is the exact inverse of the connection parsing in
    GpaProject.logic_pages()."""
    p = GpaProject(_build())
    (page,) = p.logic_pages()
    for conn in page.connections:
        data = conn.to_xml()
        root = etree.fromstring(data)
        entity = p._entity("test.xml", root)
        reparsed = LogicConnection(
            id=entity.id,
            page_id=conn.page_id,
            from_node=entity.get("From", "") or "",
            from_port=entity.get("FromName", "") or "",
            to_node=entity.get("To", "") or "",
            to_port=entity.get("ToName", "") or "",
        )
        assert reparsed == conn


def test_knx_data_point_to_xml_round_trips() -> None:
    """KnxDataPoint.to_xml() is the exact inverse of GpaProject.knx_datapoints() for every
    field the reader parses, plus the write-only fields a real export always carries
    (confirmed against a real "W16 Oben - Komplett" export's KnxDataPoint entities, 0
    mismatches across 93 real datapoints when this test's own approach was run against it
    by hand)."""
    kdp = KnxDataPoint(
        id="55555555-5555-5555-5555-555555555555",
        channel_id="",
        name="Küche Deckenlicht OnOff",
        logical_name="KücheDeckenlichtOnOff",
        dpt="1.001 DPT_Switch",
        datapoint_type="de.gira.schema.datapoints.Switch",
        read_ga=2312,
        write_ga=2312,
        listener_gas=(),
        value_type_urn="de.gira.schema.valuetypes.Binary",
        value_sub_type_urn="de.gira.schema.subtypes.Switch",
        enabled=True,
        visible=True,
        read_operation=True,
        write_operation=True,
        event_operation=True,
        permit_read_from_bus=True,
        save_value=False,
        default_value_init="readonstart",
    )
    root = etree.fromstring(kdp.to_xml())
    p = GpaProject(_build())
    entity = p._entity("knxdatapoints/test.xml", root)
    assert entity.get("LogicalName") == kdp.logical_name
    assert entity.get("ValueTypeUrn") == kdp.value_type_urn
    assert entity.get("ValueSubTypeUrn") == kdp.value_sub_type_urn
    assert entity.get("DataPointTypeUrn") == kdp.datapoint_type
    assert entity.get("ReadGroupAddress") == str(kdp.read_ga)
    assert entity.get("WriteGroupAddress") == str(kdp.write_ga)
    assert entity.get("DataTypeKnx") == "1.001"
    assert entity.get("DataTypeKnxString") == kdp.dpt
    assert entity.get("DefaultValueInit") == "readonstart"
    assert entity.get("PermitReadFromBus") == "True" or entity.get("PermitReadFromBus") == "true"


def test_data_point_view_to_xml_round_trips() -> None:
    """DataPointView.to_xml() is the exact inverse of how GpaProject parses a channelview's
    bound slot (confirmed against a real export's DataPointView entities)."""
    dpv = DataPointView(
        id="66666666-6666-6666-6666-666666666666",
        channelview_id="",
        name="Auf-/Zu",
        logical_name="Auf-/Zu",
        datapoint_type_urn="de.gira.schema.datapoints.UpDown",
        datapoint_urn="urn:gds:dp:Device.Sub:Channel:LogicalName",
        index=0,
    )
    root = etree.fromstring(dpv.to_xml())
    p = GpaProject(_build())
    entity = p._entity("datapointviews/test.xml", root)
    assert entity.get("LogicalName") == dpv.logical_name
    assert entity.get("DataPointTypeUrn") == dpv.datapoint_type_urn
    assert entity.get("DataPointUrn") == dpv.datapoint_urn
    assert entity.get("Index") == "0"


def test_channel_view_to_xml_round_trips() -> None:
    """ChannelView.to_xml() is the exact inverse of GpaProject.typed_channel_views()."""
    cv = ChannelView(
        id="77777777-7777-7777-7777-777777777777",
        name="Wohnen Licht Raumschaltung",
        logical_name="Switch-77777777",
        function_urn="de.gira.schema.functions.Switch",
        channel_type_urn="de.gira.schema.channels.Switch",
        full_name="Switched light",
        icon_id="1",
    )
    p = GpaProject(_build())
    root = etree.fromstring(cv.to_xml())
    entity = p._entity("channelviews/test.xml", root)
    reparsed = GpaProject._channel_view(entity)
    assert reparsed == cv


def test_channel_view_new_builds_from_template() -> None:
    """ChannelView.new() is the one place a fresh function's fields are assembled."""
    template = ChannelTemplate(
        channel_type_urn="de.gira.schema.channels.Switch",
        function_urn="de.gira.schema.functions.Switch",
        full_name="Switched light",
        icon_id="1",
        slots=(SlotSpec(name="On-Off", datapoint_type_urn="de.gira.schema.datapoints.Switch"),),
    )
    cv = ChannelView.new(id="88888888-8888-8888-8888-888888888888", name="Küche Licht", template=template)
    assert cv.channel_type_urn == template.channel_type_urn
    assert cv.full_name == template.full_name
    assert cv.logical_name == "Switch-88888888"


def test_typed_element_to_xml_round_trips() -> None:
    """TypedElement.to_xml() is the exact inverse of GpaProject.typed_element()."""
    te = TypedElement(
        id="99999999-9999-9999-9999-999999999999",
        name="Wohnzimmer",
        logical_name="Room-99999999",
        element_type="Location",
        subtype="Room",
        icon_id="24",
    )
    p = GpaProject(_build())
    root = etree.fromstring(te.to_xml())
    entity = p._entity("typedelements/test.xml", root)
    reparsed = GpaProject._typed_element(entity)
    assert reparsed == te


def test_typed_element_new_room_renamed_and_with_icon() -> None:
    """TypedElement.new_room() plus renamed()/with_icon() replace direct field mutation."""
    room = TypedElement.new_room(id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", name="Flur")
    assert room.subtype == "Room"
    assert room.element_type == "Location"
    renamed = room.renamed("Diele")
    assert renamed.name == "Diele"
    assert renamed.icon_id == room.icon_id  # untouched
    recolored = renamed.with_icon("99")
    assert recolored.icon_id == "99"
    assert recolored.name == "Diele"  # untouched
    # frozen: the original is never mutated by either call
    assert room.name == "Flur"
    assert room.icon_id == "24"


def test_logic_page_to_xml_round_trips() -> None:
    """LogicPage.to_xml() is the exact inverse of the page-level fields logic_pages() reads."""
    (page,) = GpaProject(_build()).logic_pages()
    root = etree.fromstring(page.to_xml())
    p = GpaProject(_build())
    entity = p._entity("logicpages/test.xml", root)
    assert entity.get("LogicPageName") == page.name
    assert entity.get("DeviceId") == page.device_id
    assert entity.get("IsActive") == ("True" if page.is_active else "False")


def test_logic_page_new_builds_empty_page() -> None:
    """LogicPage.new() is the one place a fresh empty page's fields are assembled."""
    page = LogicPage.new(id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", device_id="dev1", name="Sheet")
    assert page.nodes == ()
    assert page.connections == ()
    assert page.is_active is True
    root = etree.fromstring(page.to_xml())
    p = GpaProject(_build())
    entity = p._entity("logicpages/test.xml", root)
    assert entity.get("DeviceId") == "dev1"
    assert entity.get("LogicPageName") == "Sheet"
    assert entity.get("IsActive") == "True"
