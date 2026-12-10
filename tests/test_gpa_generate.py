# ruff: noqa: E501
from __future__ import annotations

import pytest
from lxml import etree

import pygira.gpa.generate as generate_module
from pygira.gpa import GpaProject, check_project
from pygira.gpa.generate import (
    SlotBinding,
    add_function,
    add_knx_datapoint,
    add_logic_node,
    add_logic_page,
    add_room,
    bind_logic_node_datapoint,
    build_logic_sheet,
    connect_logic_nodes,
    function_datapoints,
    remove_function,
    remove_logic_node,
    remove_logic_page,
    remove_room,
    room_functions,
    set_converter_source,
    set_logic_node_param,
    update_function,
    update_room,
)
from pygira.gpa.templates import BLIND_WITH_POS, SWITCH
from tests.test_gpa_reader import _build


def test_add_switch_function_roundtrips_and_links() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    cv = next(e for e in q.channel_views() if e.id == cv_id)
    assert cv.get("ChannelTypeUrn") == "de.gira.schema.channels.Switch"
    (dp,) = [d for d in q.knx_datapoints() if d.name == "Testlicht OnOff"]
    assert (dp.read_ga, dp.write_ga, dp.dpt) == (2048, 2048, "1.001")


def test_blind_with_pos_allows_partial_slots() -> None:
    p = GpaProject(_build())
    add_function(
        p,
        BLIND_WITH_POS,
        name="Sammelbefehl",
        bindings=[
            SlotBinding("Up-Down", 4352, "1.008 DPT_UpDown"),
            SlotBinding("Step-Up-Down", 4608, "1.007 DPT_Step", write_only=True),
        ],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    names = {d.name for d in q.knx_datapoints()}
    assert names == {"Sammelbefehl Up-Down", "Sammelbefehl Step-Up-Down"}
    stop_ga = 4608
    (step,) = [d for d in q.knx_datapoints() if d.name == "Sammelbefehl Step-Up-Down"]
    assert step.read_ga is None  # write-only slot
    assert step.write_ga == stop_ga


def test_added_function_has_no_new_check_findings() -> None:
    p = GpaProject(_build())
    add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2585, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    findings = check_project(GpaProject(p.to_bytes()))
    assert not [f for f in findings if "Testlicht" in (f.node or "")]


def test_datapoint_view_carries_gds_urn() -> None:
    """GPA's UI showed an unlinked field (cv2kd alone was not enough) until the
    DataPointView.DataPointUrn field was also set, confirmed by reading a GPA 6.1.2 export
    where the user linked 'Grün' by hand in the UI on 2026-12-06."""
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    (dpv,) = [
        e
        for e in q.entities.values()
        if e.kind == "datapointviews"
        and e.path.startswith(f"projects/${q.project.id}/channelviews/${cv_id}/")
    ]
    assert dpv.get("DataPointUrn") == "urn:gds:dp:GiraX1.GIGSRVKX02:KNX-GA-Channel:TestlichtOnOff"


def test_knx_datapoint_has_value_type_urn() -> None:
    """A real GPA 6.1.2 project integrity check rejected an empty ValueTypeUrn on every
    generated KnxDataPoint ('must not be empty... remove it or ... create it anew'),
    confirmed on 2026-12-06."""
    p = GpaProject(_build())
    add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    (dp,) = q.knx_datapoints()
    kdp_entity = next(e for e in q.entities.values() if e.kind == "knxdatapoints" and e.id == dp.id)
    assert kdp_entity.get("ValueTypeUrn") == "de.gira.schema.valuetypes.Binary"
    assert kdp_entity.get("ValueSubTypeUrn") == "de.gira.schema.subtypes.Switch"


def test_each_function_gets_its_own_function_timer_channel() -> None:
    """A real GPA 6.1.2 project-open check ('Channelview2FunctionTimerReferenceRule') flags
    any ChannelView with SupportsTimer=True that does not own exactly one FunctionTimer
    channel, confirmed on 2026-12-06."""
    p = GpaProject(_build())
    cv1 = add_function(
        p,
        SWITCH,
        name="A",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    cv2 = add_function(
        p,
        SWITCH,
        name="B",
        bindings=[SlotBinding("OnOff", 2049, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    channels = {
        cv: {
            end.id for a in q.assocs_of(cv, "cv2ftc") for end in a.ends if end.category == "channel"
        }
        for cv in (cv1, cv2)
    }
    assert len(channels[cv1]) == 1
    assert len(channels[cv2]) == 1
    assert channels[cv1] != channels[cv2]


def test_function_is_linked_to_its_device() -> None:
    """A real GPA 6.1.2 import without a cv2pdc link crashed inside
    ChannelMappingCompleterService.CompleteChannelMappings -> FunctionService
    .CreateWhenConditionsMatches with a NullReferenceException, because that service looks
    up the function's device by a cv2pdc association and gets null (confirmed against a live
    GPA install on 2026-12-06)."""
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    device_ids = {
        end.id for a in q.assocs_of(cv_id, "cv2pdc") for end in a.ends if end.category == "device"
    }
    assert device_ids == {"d1"}


def test_association_carries_selfurl_gpa_requires_on_import() -> None:
    """A real GPA 6.1.2 import failed with 'The selfurl property is missing' and then
    'Patch failed' / NullReferenceException for every generated .assoc lacking this
    attribute (confirmed against a live GPA install on 2026-12-06). ``selfurl`` must equal
    the association's own path, without the '.assoc' suffix."""
    p = GpaProject(_build())
    add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    assoc_paths = [p for p in p._replaced if p.endswith(".assoc")]  # noqa: SLF001
    assert assoc_paths
    for path in assoc_paths:
        root = etree.fromstring(p._replaced[path])  # noqa: SLF001
        assert root.get("selfurl") == path.removesuffix(".assoc")


def test_remove_function_drops_channelview_datapoints_and_links() -> None:
    """remove_function must undo everything add_function created: the channelview, its
    datapointviews, their knxdatapoints, and every association touching any of those -
    including the room/trade links, device link and function-timer link - but must leave
    the room, trade and FunctionTimer channel entities themselves untouched so the timer
    slot goes back to the free pool."""
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    remove_function(q, cv_id)
    r = GpaProject(q.to_bytes())

    assert r.by_id(cv_id) is None
    assert not [d for d in r.knx_datapoints() if d.name == "Testlicht OnOff"]
    assert not [
        e
        for e in r.entities.values()
        if e.kind == "datapointviews"
        and e.path.startswith(f"projects/${r.project.id}/channelviews/${cv_id}/")
    ]
    assert not r.assocs_of(cv_id)
    # room and trade typedelements, and the function timer pool, are untouched
    assert r.by_id("room1") is not None
    assert r.by_id("trade1") is not None
    assert {e.id for e in r.of_kind("channels")} == {"c1", "ft1", "ft2"}


def test_removed_function_timer_channel_is_free_again() -> None:
    """After remove_function, a new add_function must be able to reuse the freed
    FunctionTimer channel - the pool has only 2 slots in the test fixture, so this also
    guards against remove_function leaving a stale cv2ftc association behind."""
    p = GpaProject(_build())
    add_function(
        p,
        SWITCH,
        name="A",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    cv_b = add_function(
        p,
        SWITCH,
        name="B",
        bindings=[SlotBinding("OnOff", 2049, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    remove_function(q, cv_b)
    r = GpaProject(q.to_bytes())
    # both pool slots free except the one still used by "A"; this must not raise
    add_function(
        r,
        SWITCH,
        name="C",
        bindings=[SlotBinding("OnOff", 2050, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )


def test_add_room_nests_under_parent_by_path() -> None:
    """GPA's building tree nests purely by ZIP path (Standortbestimmung -> Obergeschoss ->
    Wohnzimmer in a real project, confirmed 2026-12-06); add_room must file the new room
    under its parent's own typedelements folder with no association."""
    p = GpaProject(_build())
    new_room_id = add_room(p, parent_id="loc1", name="Küche")
    q = GpaProject(p.to_bytes())
    room = q.by_id(new_room_id)
    assert room is not None
    assert room.name == "Küche"
    assert room.path.startswith(
        "projects/$11111111-1111-1111-1111-111111111111/typedelements/$loc1/typedelements/$"
    )
    # a function can now be filed under the new room right away
    cv_id = add_function(
        q,
        SWITCH,
        name="Küche Deckenlicht",
        bindings=[SlotBinding("OnOff", 4104, "1.001 DPT_Switch")],
        room_id=new_room_id,
        trade_id="trade1",
    )
    r = GpaProject(q.to_bytes())
    assert len(r.assocs_of(cv_id, "l2cv")) == 1


def test_add_function_enables_its_function_timer_channel() -> None:
    """Every FunctionTimer in the pool starts Enabled='false' (confirmed: all 625 in the
    real base project); GPA's ProjectIntegrityService flags + auto-repairs a channelview
    whose owned timer is still disabled ('had too many associated ChannelviewModels...
    solved automatically (Channel enabled)' in a real GPA 6.1.2 log, 2026-12-06). add_function
    must set it itself rather than relying on that repair pass."""
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    (timer_assoc,) = q.assocs_of(cv_id, "cv2ftc")
    (timer_end,) = [e for e in timer_assoc.ends if e.category == "channel"]
    timer = q.by_id(timer_end.id)
    assert timer is not None
    assert timer.get("Enabled") == "true"


def test_remove_function_disables_its_freed_function_timer_channel() -> None:
    """remove_function must set the freed FunctionTimer's Enabled back to 'false' so the
    pool stays consistent with add_function's own fix - otherwise a removed function would
    leave an enabled-but-unowned timer channel behind."""
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    (timer_assoc,) = q.assocs_of(cv_id, "cv2ftc")
    (timer_end,) = [e for e in timer_assoc.ends if e.category == "channel"]
    timer_id = timer_end.id

    remove_function(q, cv_id)
    r = GpaProject(q.to_bytes())
    timer = r.by_id(timer_id)
    assert timer is not None
    assert timer.get("Enabled") == "false"


def test_knx_datapoint_permits_read_from_bus_unless_write_only() -> None:
    """GPA's 'Initialwert: Vom KNX Bus lesen' maps to KnxDataPoint.PermitReadFromBus; it
    must be set for any slot with a real status/read GA, matching ReadOperation, and left
    'false' for a write-only command slot (e.g. Step-Up-Down) which has nothing to read
    back (2026-12-06, user request: 'für alles wo es einen Status gibt')."""
    p = GpaProject(_build())
    add_function(
        p,
        BLIND_WITH_POS,
        name="Testjalousie",
        bindings=[
            SlotBinding("Up-Down", 2048, "1.008 DPT_UpDown"),
            SlotBinding("Step-Up-Down", 2049, "1.007 DPT_Step", write_only=True),
        ],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    by_name = {d.name: d for d in q.knx_datapoints()}
    up_down = next(
        e
        for e in q.entities.values()
        if e.kind == "knxdatapoints" and e.name == "Testjalousie Up-Down"
    )
    step = next(
        e
        for e in q.entities.values()
        if e.kind == "knxdatapoints" and e.name == "Testjalousie Step-Up-Down"
    )
    assert up_down.get("PermitReadFromBus") == "true"
    assert step.get("PermitReadFromBus") == "false"
    assert by_name  # keep the lookup used, avoids an unused-variable lint


def test_slot_binding_uses_separate_status_ga_for_reading() -> None:
    """A switch often writes to one GA but a real device echoes state on a different one
    (e.g. xknx's 'Wohnen Esstisch' writes 1/1/0, a device reports on 1/4/0 'Wohnen Esstisch
    Status'). SlotBinding.status_ga must become ReadGroupAddress while read_write_ga stays
    the WriteGroupAddress (2026-12-06, user request)."""
    p = GpaProject(_build())
    add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch", status_ga=2304)],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    kdp = next(
        e for e in q.entities.values() if e.kind == "knxdatapoints" and e.name == "Testlicht OnOff"
    )
    assert kdp.get("WriteGroupAddress") == "2048"
    assert kdp.get("ReadGroupAddress") == "2304"
    assert kdp.get("PermitReadFromBus") == "true"


def test_knx_datapoint_sets_default_value_init_for_read_from_bus() -> None:
    """GPA's 'Initialwert' radio (Kein / Vom KNX Bus lesen / ...) is driven by
    DefaultValueInit, not PermitReadFromBus alone - confirmed by exporting a project where
    the user set 'Vom KNX Bus lesen' by hand on 'Grünes Zimmer Deckenlicht Brightness' in
    the GPA UI: the export's GPA change log read 'History key:ChangeLogDefaultValueInit...
    Parameters:"Grünes Zimmer Deckenlicht Brightness,Vom KNX Bus lesen"', and the resulting
    KnxDataPoint had DefaultValueInit='readonstart' (every other, unchanged datapoint in
    the same file had 'none') (2026-12-06)."""
    p = GpaProject(_build())
    add_function(
        p,
        BLIND_WITH_POS,
        name="Testjalousie",
        bindings=[
            SlotBinding("Up-Down", 2048, "1.008 DPT_UpDown"),
            SlotBinding("Step-Up-Down", 2049, "1.007 DPT_Step", write_only=True),
        ],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    up_down = next(
        e
        for e in q.entities.values()
        if e.kind == "knxdatapoints" and e.name == "Testjalousie Up-Down"
    )
    step = next(
        e
        for e in q.entities.values()
        if e.kind == "knxdatapoints" and e.name == "Testjalousie Step-Up-Down"
    )
    assert up_down.get("DefaultValueInit") == "readonstart"
    assert step.get("DefaultValueInit") == "none"


def test_update_function_renames_without_changing_id() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Altname",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    update_function(q, cv_id, SWITCH, name="Neuname")
    r = GpaProject(q.to_bytes())
    cv = r.by_id(cv_id)
    assert cv is not None
    assert cv.name == "Neuname"
    # device/timer/room/trade links untouched
    assert len(r.assocs_of(cv_id, "cv2pdc")) == 1
    assert len(r.assocs_of(cv_id, "cv2ftc")) == 1
    assert len(r.assocs_of(cv_id, "l2cv")) == 1
    assert len(r.assocs_of(cv_id, "tr2cv")) == 1


def test_update_function_replaces_all_bindings() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    new_write_ga = 2049
    new_status_ga = 2305
    update_function(
        q,
        cv_id,
        SWITCH,
        bindings=[SlotBinding("OnOff", new_write_ga, "1.001 DPT_Switch", status_ga=new_status_ga)],
    )
    r = GpaProject(q.to_bytes())
    (dp,) = [d for d in r.knx_datapoints() if d.name == "Testlicht OnOff"]
    assert dp.write_ga == new_write_ga
    assert dp.read_ga == new_status_ga
    # exactly one knxdatapoint for this function -- the old one was removed, not duplicated
    assert len([d for d in r.knx_datapoints() if "Testlicht" in d.name]) == 1


def test_update_function_name_also_renames_new_datapoints() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Altname",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    update_function(
        q,
        cv_id,
        SWITCH,
        name="Neuname",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
    )
    r = GpaProject(q.to_bytes())
    assert any(d.name == "Neuname OnOff" for d in r.knx_datapoints())


def test_update_function_unknown_id_raises() -> None:
    p = GpaProject(_build())
    with pytest.raises(ValueError, match="not found"):
        update_function(p, "does-not-exist", SWITCH, name="X")


def test_update_room_renames_and_changes_icon() -> None:
    p = GpaProject(_build())
    update_room(p, "room1", name="Neuer Name", icon_id="99")
    q = GpaProject(p.to_bytes())
    room = q.by_id("room1")
    assert room is not None
    assert room.name == "Neuer Name"
    assert room.get("IconId") == "99"


def test_room_functions_lists_functions_filed_under_a_room() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    assert room_functions(q, "room1") == [cv_id]


def test_remove_room_refuses_when_not_empty() -> None:
    p = GpaProject(_build())
    add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    with pytest.raises(ValueError, match="force=True"):
        remove_room(q, "room1")


def test_remove_room_force_removes_its_functions_too() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    remove_room(q, "room1", force=True)
    r = GpaProject(q.to_bytes())
    assert r.by_id("room1") is None
    assert r.by_id(cv_id) is None


def test_remove_room_empty_room_succeeds_without_force() -> None:
    p = GpaProject(_build())
    new_room_id = add_room(p, parent_id="loc1", name="Leeres Zimmer")
    q = GpaProject(p.to_bytes())
    remove_room(q, new_room_id)
    r = GpaProject(q.to_bytes())
    assert r.by_id(new_room_id) is None


def test_add_logic_page_roundtrips() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Neues Blatt")
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Neues Blatt"]
    assert page.id == page_id
    assert page.device_id == "d1"
    assert page.is_active


def test_add_logic_node_fills_required_ports_from_params() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt2")
    q = GpaProject(p.to_bytes())
    node_id = add_logic_node(
        q,
        page_id,
        "LogicModule.Nodes.AndGate",
        x=10,
        y=20,
        params={"Input1": "True", "Input2": "False"},
    )
    r = GpaProject(q.to_bytes())
    (page,) = [pg for pg in r.logic_pages() if pg.name == "Blatt2"]
    (node,) = page.nodes
    assert node.id == node_id
    assert node.type == "LogicModule.Nodes.AndGate"
    assert (node.x, node.y) == (10, 20)
    by_name = {p_.name: p_ for p_ in node.inputs}
    assert by_name["Input1"].value == "True" and not by_name["Input1"].is_null
    assert by_name["Input2"].value == "False" and not by_name["Input2"].is_null
    assert by_name["InputCount"].value == "2"


def test_add_logic_node_leaves_unfilled_required_port_null() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt3")
    q = GpaProject(p.to_bytes())
    add_logic_node(q, page_id, "LogicModule.Nodes.NotGate")
    r = GpaProject(q.to_bytes())
    (page,) = [pg for pg in r.logic_pages() if pg.name == "Blatt3"]
    (node,) = page.nodes
    (inp,) = node.inputs
    assert inp.name == "Input"
    assert inp.is_null


def test_add_logic_node_rejects_unknown_type() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt4")
    q = GpaProject(p.to_bytes())
    with pytest.raises(ValueError, match="not in the bundled catalog"):
        add_logic_node(q, page_id, "Not.A.Real.Node")


def test_connect_logic_nodes_wires_and_marks_connected() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt5")
    q = GpaProject(p.to_bytes())
    n1 = add_logic_node(q, page_id, "LogicModule.Nodes.AndGate")
    n2 = add_logic_node(q, page_id, "LogicModule.Nodes.NotGate")
    r = GpaProject(q.to_bytes())
    connect_logic_nodes(r, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Input")
    s = GpaProject(r.to_bytes())
    (page,) = [pg for pg in s.logic_pages() if pg.name == "Blatt5"]
    (conn,) = page.connections
    assert (conn.from_node, conn.from_port, conn.to_node, conn.to_port) == (
        n1,
        "Output",
        n2,
        "Input",
    )
    nodes = {n.id: n for n in page.nodes}
    and_output = next(p_ for p_ in nodes[n1].outputs if p_.name == "Output")
    not_input = next(p_ for p_ in nodes[n2].inputs if p_.name == "Input")
    assert and_output.is_connected
    assert not_input.is_connected


def test_connect_logic_nodes_rejects_unknown_node() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt6")
    q = GpaProject(p.to_bytes())
    n1 = add_logic_node(q, page_id, "LogicModule.Nodes.AndGate")
    r = GpaProject(q.to_bytes())
    with pytest.raises(ValueError, match="not found"):
        connect_logic_nodes(
            r, page_id, from_node=n1, from_port="Output", to_node="missing", to_port="Input"
        )


def test_set_logic_node_param_updates_a_numbered_list_slot() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt7")
    q = GpaProject(p.to_bytes())
    node_id = add_logic_node(q, page_id, "LogicModule.Nodes.AndGate")
    r = GpaProject(q.to_bytes())
    set_logic_node_param(r, node_id, "Input1", "True")
    s = GpaProject(r.to_bytes())
    (page,) = [pg for pg in s.logic_pages() if pg.name == "Blatt7"]
    (node,) = page.nodes
    port = next(p_ for p_ in node.inputs if p_.name == "Input1")
    assert port.value == "True"
    assert not port.is_null
    # A fixed value makes it a parameter field, so GPA does not warn "not connected".
    assert port.is_input is False
    assert not [f for f in check_project(s) if f.rule == "logic.port-unconnected" and "Input1" in f.message]


def test_set_logic_node_param_rejects_datapoint_port() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt8")
    q = GpaProject(p.to_bytes())
    node_id = add_logic_node(q, page_id, "LogicModule.Nodes.DatapointAction")
    r = GpaProject(q.to_bytes())
    with pytest.raises(ValueError, match="DATAPOINT port"):
        set_logic_node_param(r, node_id, "datapoint", "x")


def test_bind_logic_node_datapoint_sets_entity_id() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    (kdp,) = function_datapoints(q, cv_id)
    page_id = add_logic_page(q, device_id="d1", name="Blatt9")
    r = GpaProject(q.to_bytes())
    node_id = add_logic_node(r, page_id, "LogicModule.Nodes.DatapointAction")
    s = GpaProject(r.to_bytes())
    bind_logic_node_datapoint(s, node_id, "datapoint", kdp.id)
    t = GpaProject(s.to_bytes())
    (page,) = [pg for pg in t.logic_pages() if pg.name == "Blatt9"]
    (node,) = page.nodes
    port = next(p_ for p_ in node.inputs if p_.name == "datapoint")
    assert port.entity_id == kdp.id
    # 2048 is 1/0/0; GPA titles the node with this name instead of a bare "Output".
    assert node.name == f"{kdp.get('EntityName')} (1/0/0)"


def test_bind_logic_node_datapoint_keeps_explicit_name() -> None:
    p = GpaProject(_build())
    cv_id = add_function(
        p,
        SWITCH,
        name="Testlicht",
        bindings=[SlotBinding("OnOff", 2048, "1.001 DPT_Switch")],
        room_id="room1",
        trade_id="trade1",
    )
    q = GpaProject(p.to_bytes())
    (kdp,) = function_datapoints(q, cv_id)
    page_id = add_logic_page(q, device_id="d1", name="Blatt11")
    r = GpaProject(q.to_bytes())
    node_id = add_logic_node(r, page_id, "LogicModule.Nodes.DatapointAction")
    s = GpaProject(r.to_bytes())
    bind_logic_node_datapoint(s, node_id, "datapoint", kdp.id, name="Licht & Co")
    (page,) = [pg for pg in GpaProject(s.to_bytes()).logic_pages() if pg.name == "Blatt11"]
    assert page.nodes[0].name == "Licht & Co"


def test_bind_logic_node_datapoint_rejects_unknown_datapoint() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt10")
    q = GpaProject(p.to_bytes())
    node_id = add_logic_node(q, page_id, "LogicModule.Nodes.DatapointAction")
    r = GpaProject(q.to_bytes())
    with pytest.raises(ValueError, match="KnxDataPoint"):
        bind_logic_node_datapoint(r, node_id, "datapoint", "not-a-real-id")


def test_remove_logic_node_drops_touching_connections() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt11")
    q = GpaProject(p.to_bytes())
    n1 = add_logic_node(q, page_id, "LogicModule.Nodes.AndGate")
    n2 = add_logic_node(q, page_id, "LogicModule.Nodes.NotGate")
    r = GpaProject(q.to_bytes())
    connect_logic_nodes(r, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Input")
    s = GpaProject(r.to_bytes())
    remove_logic_node(s, n2)
    t = GpaProject(s.to_bytes())
    (page,) = [pg for pg in t.logic_pages() if pg.name == "Blatt11"]
    assert [n.id for n in page.nodes] == [n1]
    assert page.connections == ()


def test_new_logic_sheet_has_no_findings_beyond_the_unwired_required_ports() -> None:
    """A freshly built, unwired node is expected to fail check_project the same way a real
    unwired reference sheet does (confirmed against "W16 Oben alle logikmodule",
    2026-12-06) -- this only checks that building one adds no *other* kind of finding."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Blatt12")
    q = GpaProject(p.to_bytes())
    add_logic_node(q, page_id, "LogicModule.Nodes.ClockGenerator", params={"HasRestart": "false"})
    r = GpaProject(q.to_bytes())
    findings = check_project(r)
    node_findings = [f for f in findings if f.node and f.page == "Blatt12"]
    rules = {f.rule for f in node_findings}
    assert rules <= {"logic.port-null", "logic.port-unconnected"}


def test_build_logic_sheet_in_one_call_without_reopen() -> None:
    p = GpaProject(_build())
    result = build_logic_sheet(
        p,
        device_id="d1",
        name="Deklarativ",
        nodes={
            "and1": {"type": "LogicModule.Nodes.AndGate", "params": {"Input1": "True"}},
            "not1": {"type": "LogicModule.Nodes.NotGate"},
        },
        connections=[
            {"from": "and1", "from_port": "Output", "to": "not1", "to_port": "Input"},
        ],
    )
    assert set(result["node_ids"]) == {"and1", "not1"}
    assert len(result["connection_ids"]) == 1

    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Deklarativ"]
    assert {n.id for n in page.nodes} == set(result["node_ids"].values())
    (conn,) = page.connections
    assert conn.from_node == result["node_ids"]["and1"]
    assert conn.to_node == result["node_ids"]["not1"]
    and_node = next(n for n in page.nodes if n.id == result["node_ids"]["and1"])
    input1 = next(p_ for p_ in and_node.inputs if p_.name == "Input1")
    assert input1.value == "True"


def test_build_logic_sheet_auto_layout_separates_dependent_columns() -> None:
    p = GpaProject(_build())
    result = build_logic_sheet(
        p,
        device_id="d1",
        name="Layout",
        nodes={
            "gen": {"type": "LogicModule.Nodes.ValueGenerator"},
            "not1": {"type": "LogicModule.Nodes.NotGate"},
            "not2": {"type": "LogicModule.Nodes.NotGate"},
        },
        connections=[
            {"from": "gen", "from_port": "Output", "to": "not1", "to_port": "Input"},
            {"from": "not1", "from_port": "Output", "to": "not2", "to_port": "Input"},
        ],
    )
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Layout"]
    by_key = {k: next(n for n in page.nodes if n.id == v) for k, v in result["node_ids"].items()}
    # gen has no incoming wire in this batch -> column 0; not1 depends on gen -> column 1;
    # not2 depends on not1 -> column 2. Each column strictly to the right of the last.
    assert by_key["gen"].x < by_key["not1"].x < by_key["not2"].x


def test_build_logic_sheet_explicit_xy_overrides_auto_layout() -> None:
    p = GpaProject(_build())
    result = build_logic_sheet(
        p,
        device_id="d1",
        name="Explicit XY",
        nodes={"n1": {"type": "LogicModule.Nodes.NotGate", "x": 999, "y": 111}},
    )
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Explicit XY"]
    (node,) = page.nodes
    assert node.id == result["node_ids"]["n1"]
    assert (node.x, node.y) == (999, 111)


def test_build_logic_sheet_rejects_connection_to_unknown_key() -> None:
    p = GpaProject(_build())
    with pytest.raises(ValueError, match="unknown node key"):
        build_logic_sheet(
            p,
            device_id="d1",
            name="Bad Ref",
            nodes={"n1": {"type": "LogicModule.Nodes.NotGate"}},
            connections=[{"from": "n1", "from_port": "Output", "to": "missing", "to_port": "Input"}],
        )


def test_add_knx_datapoint_roundtrips_without_a_function() -> None:
    p = GpaProject(_build())
    kdp_id = add_knx_datapoint(
        p,
        name="Uhrzeit",
        datapoint_type_urn="de.gira.schema.datapoints.Time",
        read_ga=2306,
        dpt_knx="10.001 DPT_TimeOfDay",
    )
    q = GpaProject(p.to_bytes())
    (dp,) = [d for d in q.knx_datapoints() if d.id == kdp_id]
    uhrzeit_ga = 2306
    assert dp.name == "Uhrzeit"
    assert dp.read_ga == uhrzeit_ga
    assert dp.write_ga is None
    assert dp.dpt == "10.001"
    kdp_entity = next(e for e in q.entities.values() if e.kind == "knxdatapoints" and e.id == kdp_id)
    assert kdp_entity.get("ValueTypeUrn") == "de.gira.schema.valuetypes.Time"
    assert kdp_entity.get("PermitReadFromBus") == "true"
    # No DataPointView/cv2kd exists for it -- it is not attached to any function.
    assert not q.assocs_of(kdp_id, "cv2kd")


def test_add_knx_datapoint_write_only() -> None:
    p = GpaProject(_build())
    kdp_id = add_knx_datapoint(
        p,
        name="Zentral Bewegen",
        datapoint_type_urn="de.gira.schema.datapoints.Switch",
        write_ga=1024,
        dpt_knx="1.008 DPT_UpDown",
    )
    q = GpaProject(p.to_bytes())
    (dp,) = [d for d in q.knx_datapoints() if d.id == kdp_id]
    zentral_bewegen_ga = 1024
    assert dp.write_ga == zentral_bewegen_ga
    assert dp.read_ga is None


def test_add_knx_datapoint_requires_at_least_one_ga() -> None:
    p = GpaProject(_build())
    with pytest.raises(ValueError, match="read_ga/write_ga"):
        add_knx_datapoint(p, name="X", datapoint_type_urn="de.gira.schema.datapoints.Time")


def test_add_knx_datapoint_is_visible_to_bind_logic_node_datapoint_in_the_same_call() -> None:
    """_set_member_and_index means a caller never needs to re-open between creating the
    KnxDataPoint and binding a logic node port to it, matching build_logic_sheet's own
    single-call contract."""
    p = GpaProject(_build())
    kdp_id = add_knx_datapoint(
        p, name="Uhrzeit", datapoint_type_urn="de.gira.schema.datapoints.Time", read_ga=2306
    )
    page_id = add_logic_page(p, device_id="d1", name="Zeit")
    node_id = add_logic_node(p, page_id, "LogicModule.Nodes.DatapointAction")
    bind_logic_node_datapoint(p, node_id, "datapoint", kdp_id)
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Zeit"]
    (node,) = page.nodes
    port = next(p_ for p_ in node.inputs if p_.name == "datapoint")
    assert port.entity_id == kdp_id


def test_set_converter_source_tags_previous_node_and_resolves_type() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Conv")
    src = add_logic_node(p, page_id, "LogicModule.Nodes.DatapointEvent")
    conv = add_logic_node(p, page_id, "LogicModule.Nodes.AnyToAny")
    set_converter_source(p, conv, src, "Output", resolved_type="BINARY")
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Conv"]
    conv_node = next(n for n in page.nodes if n.id == conv)
    assert conv_node.is_converter
    assert conv_node.previous_node == src
    assert conv_node.port_name == "Output"
    (conv_in,) = conv_node.inputs
    (conv_out,) = conv_node.outputs
    assert conv_in.port_type == "BINARY"
    assert conv_out.port_type == "BINARY"


def test_free_standing_converter_type_is_not_flagged_as_converter() -> None:
    """GPA writes IsConverter=False for a free-standing Inverter. With True, its editor
    hides the node and fails to open the sheet ("Ziel-Logikbaustein ... nicht gefunden")."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Inv")
    inv = add_logic_node(p, page_id, "LogicModule.Nodes.NotGate")
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Inv"]
    node = next(n for n in page.nodes if n.id == inv)
    assert not node.is_converter


def test_set_converter_source_rejects_non_converter_type() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Conv2")
    src = add_logic_node(p, page_id, "LogicModule.Nodes.DatapointEvent")
    not_a_converter = add_logic_node(p, page_id, "LogicModule.Nodes.AndGate")
    with pytest.raises(ValueError, match="not a converter"):
        set_converter_source(p, not_a_converter, src, "Output")


def test_any_output_through_converter_feeds_typed_input_without_conn_type_error() -> None:
    """A DatapointEvent's ANY output cannot be wired directly into a typed input (GPA's
    own LogicEditorValidator.CheckConnectionTypes rejects it) -- a converter tagged with
    PreviousNode/PortName and a resolved_type is what GPA inserts for this case
    (LogicEditorValidator.TraverseConverters). The connection itself still runs straight
    from the real source to the real destination; the converter carries no wire at all."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="ConvWire")
    src = add_logic_node(p, page_id, "LogicModule.Nodes.DatapointEvent")
    conv = add_logic_node(p, page_id, "LogicModule.Nodes.AnyToAny")
    dst = add_logic_node(p, page_id, "LogicModule.Nodes.NotGate")
    connect_logic_nodes(p, page_id, from_node=src, from_port="Output", to_node=dst, to_port="Input")
    set_converter_source(p, conv, src, "Output", resolved_type="BINARY")
    q = GpaProject(p.to_bytes())
    findings = check_project(q)
    conn_type_errors = [f for f in findings if f.page == "ConvWire" and f.rule == "logic.conn-type"]
    assert conn_type_errors == []


def test_any_output_without_converter_still_fails_conn_type() -> None:
    """Confirms the fix is specific to a tagged converter, not a blanket ANY exemption:
    wiring DatapointEvent.Output directly into a BINARY input, with no converter at all,
    is still correctly rejected."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="NoConv")
    src = add_logic_node(p, page_id, "LogicModule.Nodes.DatapointEvent")
    dst = add_logic_node(p, page_id, "LogicModule.Nodes.NotGate")
    connect_logic_nodes(p, page_id, from_node=src, from_port="Output", to_node=dst, to_port="Input")
    q = GpaProject(p.to_bytes())
    findings = check_project(q)
    conn_type_errors = [f for f in findings if f.page == "NoConv" and f.rule == "logic.conn-type"]
    assert len(conn_type_errors) == 1


def test_converter_nodes_own_ports_are_exempt_from_port_unconnected() -> None:
    """LogicEditorValidator.ValidatePortsInternal returns immediately for a converter node
    -- its own Input/Output are never wired (resolved via PreviousNode/PortName instead),
    so they must not be flagged as unconnected the way an ordinary node's required port
    would be."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="ConvPorts")
    src = add_logic_node(p, page_id, "LogicModule.Nodes.DatapointEvent")
    conv = add_logic_node(p, page_id, "LogicModule.Nodes.AnyToAny")
    set_converter_source(p, conv, src, "Output", resolved_type="BINARY")
    q = GpaProject(p.to_bytes())
    findings = check_project(q)
    converter_findings = [f for f in findings if f.page == "ConvPorts" and f.node == "Type converter"]
    assert converter_findings == []


def test_remove_logic_page_drops_its_nodes_and_connections() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="ToRemove")
    q = GpaProject(p.to_bytes())
    n1 = add_logic_node(q, page_id, "LogicModule.Nodes.AndGate")
    n2 = add_logic_node(q, page_id, "LogicModule.Nodes.NotGate")
    r = GpaProject(q.to_bytes())
    connect_logic_nodes(r, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Input")
    s = GpaProject(r.to_bytes())
    remove_logic_page(s, page_id)
    t = GpaProject(s.to_bytes())
    assert t.by_id(page_id) is None
    assert t.by_id(n1) is None
    assert t.by_id(n2) is None
    assert not [pg for pg in t.logic_pages() if pg.name == "ToRemove"]


def test_remove_logic_page_rejects_unknown_id() -> None:
    p = GpaProject(_build())
    with pytest.raises(ValueError, match="not found"):
        remove_logic_page(p, "not-a-real-id")


def test_add_logic_node_writes_a_real_file_container_id() -> None:
    """An empty FileContainerId made a real upload load but fail to open its logic editor
    at all ('Unable to find NodeMetaData', then a NullReferenceException), confirmed
    2026-12-09 -- every node type this module can create must write the real id."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="FC")
    node_id = add_logic_node(p, page_id, "LogicModule.Nodes.AndGate")
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "FC"]
    (node,) = page.nodes
    assert node.id == node_id
    assert node.file_container_id == "c5a95153-da76-4e81-a1cf-30c2ce0ff162"


def test_add_logic_node_rejects_type_with_no_known_file_container_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_FILE_CONTAINER_IDS currently covers every catalog type (so this path cannot be
    reached with a real type today) -- guards against a future catalog addition being
    used before its real FileContainerId is known."""
    monkeypatch.delitem(
        generate_module._FILE_CONTAINER_IDS,  # noqa: SLF001 - test-only patch
        "LogicModule.Nodes.AndGate",
    )
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="FC2")
    with pytest.raises(ValueError, match="FileContainerId"):
        add_logic_node(p, page_id, "LogicModule.Nodes.AndGate")


def test_onoffdelay_restart_not_required_when_hasrestart_is_no() -> None:
    """Restart/Reinitialize only exist in GPA's own runtime port list when
    HasRestart/HasReinitialize is 'Yes' (CreateRestartAndReinitializeInputs) -- left at
    the real default 'No', check_project must not demand a wire for either, confirmed by
    a real device opening such a sheet without complaint while the wired version (with
    HasRestart='Yes') hit a PortNotFoundException building the connection, 2026-12-10."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Gated")
    add_logic_node(p, page_id, "LogicModule.Nodes.OnOffDelay")
    q = GpaProject(p.to_bytes())
    findings = check_project(q)
    gated_findings = [
        f for f in findings if f.page == "Gated" and f.node == "On/off delay"
    ]
    assert not [f for f in gated_findings if "Restart" in f.message]
    assert not [f for f in gated_findings if "Reinitialize" in f.message]


def test_onoffdelay_omits_non_applicable_ports_from_xml() -> None:
    """Writing Restart/Reinitialize/DeactivateValue/ActivateValue into the XML while their
    gate does not hold crashed GPA's own parser with 'Configuration has non-applicable
    members', confirmed from a real upload, 2026-12-10 -- they must not appear at all,
    not just be left unwired."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Omit")
    add_logic_node(p, page_id, "LogicModule.Nodes.OnOffDelay")
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Omit"]
    (node,) = page.nodes
    port_names = {p_.name for p_ in node.inputs}
    assert "Restart" not in port_names
    assert "Reinitialize" not in port_names
    assert "DeactivateValue" not in port_names
    assert "ActivateValue" not in port_names
    # HasRestart/HasReinitialize/DeactivateAction/ActivateAction themselves are always
    # present -- they are the gates, never gated themselves.
    assert "HasRestart" in port_names
    assert "DeactivateAction" in port_names


def test_onoffdelay_includes_restart_when_hasrestart_is_yes() -> None:
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="Include")
    add_logic_node(
        p, page_id, "LogicModule.Nodes.OnOffDelay", params={"HasRestart": "Yes"}
    )
    q = GpaProject(p.to_bytes())
    (page,) = [pg for pg in q.logic_pages() if pg.name == "Include"]
    (node,) = page.nodes
    port_names = {p_.name for p_ in node.inputs}
    assert "Restart" in port_names
    assert "Reinitialize" not in port_names  # HasReinitialize left at default "No"


def test_connecting_to_a_gated_absent_port_is_caught_by_check_project() -> None:
    """connect_logic_nodes itself does not validate port existence (documented, matches
    its own type-compatibility stance) -- check_project's existing logic.conn-port rule
    catches it after the fact, since the port is genuinely absent from the written XML."""
    p = GpaProject(_build())
    page_id = add_logic_page(p, device_id="d1", name="GateCheck")
    n1 = add_logic_node(p, page_id, "LogicModule.Nodes.ValueGenerator")
    n2 = add_logic_node(p, page_id, "LogicModule.Nodes.OnOffDelay")
    q = GpaProject(p.to_bytes())
    connect_logic_nodes(q, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Restart")
    r = GpaProject(q.to_bytes())
    findings = check_project(r)
    port_errors = [f for f in findings if f.page == "GateCheck" and f.rule == "logic.conn-port"]
    assert len(port_errors) == 1
    assert "Restart" in port_errors[0].message
