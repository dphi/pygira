# ruff: noqa: E501
from __future__ import annotations

import pytest
from lxml import etree

from pygira.gpa import GpaProject, check_project
from pygira.gpa.generate import (
    SlotBinding,
    add_function,
    add_room,
    remove_function,
    remove_room,
    room_functions,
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
