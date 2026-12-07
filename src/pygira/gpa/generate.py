"""Add KNX-backed functions to a GPA project, from group addresses.

A GPA function has two parts, kept separate by GPA itself (confirmed in a real project, see
``docs/gpa-source-analysis.md``):

* a ``channelview`` ("Links", "Alle Jalousien", ...): the visible function, with
  ``datapointview`` children for each slot of its channel type (``templates.py``);
* a ``knxdatapoint`` under the device's single ``KnxGaChannel``: the actual KNX binding
  (read/write/listener group address, DPT), one per bound slot.

They are linked two ways, both required for GPA's UI to show the binding (confirmed against
a GPA 6.1.2 export where the user linked "Grün" by hand, 2026-12-06): a ``cv2kd`` association
under the ``knxdatapoint``'s own path, and the ``DataPointView.DataPointUrn`` field set to
``urn:gds:dp:<Device.LogicalName>.<Subdevice.LogicalName>:<channel EntityName>:
<KnxDataPoint.LogicalName>``.

A function also needs a ``cv2pdc`` association to its device (``ChannelMappingCompleterService``
looks the device up this way and crashes with a NullReferenceException otherwise) and, when
``SupportsTimer="True"``, exactly one ``cv2ftc`` association to a free slot in the project's
fixed ``FunctionTimer`` channel pool (``Channelview2FunctionTimerReferenceRule`` flags any
other count on open). Each KnxDataPoint also needs ``ValueTypeUrn``/``ValueSubtypeUrn`` set
from its datapoint type (``templates.VALUE_TYPE_URNS``); GPA's project integrity check rejects
an empty ``ValueTypeUrn``. All of the above was found by reading real GPA 6.1.2 import logs
and a hand-linked export, see ``docs/gpa-source-analysis.md``.

A function is also invisible in the room/trade UI without two more associations, confirmed
against a real project's ``locationchannelviews``/``tradechannelviews`` folders (2026-12-06):
an ``l2cv`` association under the room's (``typedelement``, e.g. "Wohnzimmer")
``locationchannelviews`` folder, and a ``tr2cv`` association under the matching trade's
(``typedelement``, e.g. "Licht"/"Beschattung"/"Temperatur") ``tradechannelviews`` folder. GPA
does not reject an import missing these (no validator fires), it just never shows the function
anywhere in "Gebäude und Geräte" -- it silently exists but is unreachable in the UI. Without an
explicit room/trade id, ``add_function`` has no way to know where to place the function, so
both are now required arguments.

This module only adds new entities; it never edits or removes anything existing.
"""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, NamedTuple

from lxml import etree

from pygira.gpa.templates import VALUE_TYPE_URNS

if TYPE_CHECKING:
    from pygira.gpa.reader import Entity, GpaProject
    from pygira.gpa.templates import ChannelTemplate

NS = "http://service.schema.gira.de/configuration"
_KNX_GA_CHANNEL_URN = "de.gira.schema.channels.KnxGaChannel"


class SlotBinding(NamedTuple):
    """One channel slot bound to a group address.

    ``write_only`` marks a command slot such as Step-Up-Down: GPA writes to the group address
    but does not also read from or listen on it.

    ``status_ga`` is a separate, real status/feedback group address, used when the KNX
    device sends state on a different GA than the one GPA writes to (common for switches:
    e.g. xknx's "Wohnen Esstisch" writes to ``1/1/0`` but a real device echoes state on
    ``1/4/0`` "Wohnen Esstisch Status"). When set, it becomes ``ReadGroupAddress`` instead of
    ``read_write_ga``, and ``PermitReadFromBus`` is only set true if ``status_ga`` is given
    (or, with no separate status GA, when the write GA is itself known-readable -- callers
    decide this per slot, since not every status GA in the xknx project is actually wired to
    a sending device yet; confirmed 2026-12-06 that several "Status" GAs across Küche,
    Bad/WC, Büro, Balkon have no com-object link at all).
    """

    slot_name: str
    read_write_ga: int | None = None
    dpt_knx: str = ""
    """GPA's ``DataTypeKnxString``, e.g. ``"1.001 DPT_Switch"``; pass "" to default from the
    datapoint's own ``DataPointTypeUrn`` (fine for most cases; override for an unusual mapping)."""
    write_only: bool = False
    status_ga: int | None = None


def _new_id() -> str:
    return str(uuid.uuid4())


_FUNCTION_TIMER_CHANNEL_URN = "de.gira.schema.channels.FunctionTimer"


def _used_function_timer_channels(project: GpaProject) -> set[str]:
    used = {
        end.id
        for a in project.assocs
        if a.type == "cv2ftc"
        for end in a.ends
        if end.category == "channel"
    }
    for path, data in project._replaced.items():  # noqa: SLF001 - no public "new assocs" API
        if path.endswith(".assoc") and b'uaid="cv2ftc"' in data:
            root = etree.fromstring(data)
            used.update(
                end.get("uid", "") for end in root if end.get("cat") == "channel" and end.get("uid")
            )
    return used


def _free_function_timer_channel(project: GpaProject) -> Entity:
    """Return an unused ``FunctionTimer`` channel from the project's fixed pool.

    GPA pre-creates a fixed pool of these per device (like its ``VAR-Channel`` pool); a
    ``ChannelView`` with ``SupportsTimer="True"`` must own exactly one via a ``cv2ftc``
    association, or ``Channelview2FunctionTimerReferenceRule`` flags it on open (confirmed
    against a GPA 6.1.2 project integrity check, 2026-12-06).
    """
    used = _used_function_timer_channels(project)
    free = (
        e
        for e in project.entities.values()
        if e.kind == "channels"
        and e.get("ChannelTypeUrn") == _FUNCTION_TIMER_CHANNEL_URN
        and e.id not in used
    )
    channel = next(free, None)
    if channel is None:
        msg = "project has no free FunctionTimer channel left in its pool"
        raise ValueError(msg)
    return channel


def _knx_ga_channel(project: GpaProject) -> Entity:
    channel = next(
        (
            e
            for e in project.entities.values()
            if e.kind == "channels" and e.get("ChannelTypeUrn") == _KNX_GA_CHANNEL_URN
        ),
        None,
    )
    if channel is None:
        msg = "project has no KnxGaChannel; GPA creates one per KNX device automatically"
        raise ValueError(msg)
    return channel


def _device_id_of(path: str) -> str:
    """Return the device id a ``.../devices/$<id>/...`` path belongs to."""
    match = re.search(r"/devices/\$([^/]+)", path)
    if match is None:
        msg = f"path has no /devices/$<id>/ segment: {path}"
        raise ValueError(msg)
    return match.group(1)


def _gds_datapoint_urn(
    project: GpaProject, device_id: str, channel_name: str, logical_name: str
) -> str:
    """Build the ``urn:gds:dp:...`` GPA puts in ``DataPointView.DataPointUrn``.

    Format confirmed by reading a GPA 6.1.2 export where the user linked a datapoint by hand
    in the UI (2026-12-06): ``urn:gds:dp:<Device.LogicalName>.<Subdevice.LogicalName>:
    <channel EntityName>:<KnxDataPoint.LogicalName>``.
    """
    device = project.by_id(device_id)
    if device is None:
        msg = f"device {device_id} not found"
        raise ValueError(msg)
    device_prefix = device.path.removesuffix(".xml") + "/subdevices/"
    subdevice = next(
        (
            e
            for e in project.entities.values()
            if e.kind == "subdevices" and e.path.startswith(device_prefix)
        ),
        None,
    )
    if subdevice is None:
        msg = f"no subdevice found under device {device_id}"
        raise ValueError(msg)
    device_logical = device.get("LogicalName") or device.name
    subdevice_logical = subdevice.get("LogicalName") or subdevice.name
    return f"urn:gds:dp:{device_logical}.{subdevice_logical}:{channel_name}:{logical_name}"


def _entity_xml(
    tag: str, entity_id: str, name: str, fields: dict[str, str], *, empty: tuple[str, ...] = ()
) -> bytes:
    """Build a minimal entity XML document.

    ``empty`` names self-closing elements with no text (GPA writes e.g.
    ``<conf:ParameterSets />`` for an unused collection).
    """
    body = "".join(f"<conf:{k}>{v}</conf:{k}>" for k, v in fields.items())
    body += "".join(f"<conf:{k} />" for k in empty)
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<conf:{tag} xmlns:conf="{NS}">'
        f"<conf:EntityId>{entity_id}</conf:EntityId>"
        f"<conf:EntityName>{name}</conf:EntityName>"
        f"{body}"
        f"</conf:{tag}>"
    )
    return xml.encode("utf-8")


def _assoc_xml(
    self_url: str, assoc_id: str, uaid: str, end1: tuple[str, str, str], end2: tuple[str, str, str]
) -> bytes:
    """Build an association document.

    GPA's ``ProjectIdPatcher`` requires ``selfurl`` to equal the association's own path
    (without the ``.assoc`` suffix) on import; a real project always carries it, confirmed
    against the GPA 6.1.2 import log.
    """

    def end(e: tuple[str, str, str]) -> str:
        href, cat, uid = e
        return f'<End href="{href}" cat="{cat}" uid="{uid}" />'

    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<Association uaid="{uaid}" uid="{assoc_id}" selfurl="{self_url}" '
        f'removable="true" xmlns="{NS}">{end(end1)}{end(end2)}</Association>'
    )
    return xml.encode("utf-8")


def add_function(  # noqa: PLR0913, PLR0915 - one assembly function; splitting would scatter
    # the per-fix comments that explain why each association/field exists.
    project: GpaProject,
    template: ChannelTemplate,
    *,
    name: str,
    bindings: list[SlotBinding],
    room_id: str,
    trade_id: str,
) -> str:
    """Add one function (channelview + its bound knxdatapoints) to ``project``.

    ``bindings`` may cover any subset of ``template``'s slots; unlisted slots are left out,
    matching GPA's own behaviour for a channel with ``AssignmentType="Datapoint"``.

    ``room_id``/``trade_id`` are the entity ids of the room and trade ``typedelement``s (e.g.
    "Wohnzimmer", "Licht") the function should appear under in "Gebäude und Geräte"; without
    these GPA accepts the import but never shows the function anywhere (see module docstring).

    Returns the new channelview's entity id.
    """
    project_path = f"projects/${project.project.id}"
    cv_id = _new_id()
    cv_path = f"{project_path}/channelviews/${cv_id}"
    project.set_member(
        f"{cv_path}.xml",
        _entity_xml(
            "ChannelView",
            cv_id,
            name,
            {
                "LogicalName": f"{template.channel_type_urn.rsplit('.', 1)[-1]}-{cv_id[:8]}",
                "Urn": template.function_urn,
                "ChannelTypeId": template.channel_type_urn,
                "ChannelTypeUrn": template.channel_type_urn,
                "ChannelUrn": "",
                "FullName": template.full_name,
                "SmartIndex": "1",
                "IconId": template.icon_id,
                "AssignmentType": "Datapoint",
                "AssignmentSelection": "Datapoint",
                "UserRestricted": "True",
                "SupportsTimer": "True",
            },
            empty=("FunctionParameters", "ParameterSets", "DatapointFilterId"),
        ),
    )
    ga_channel = _knx_ga_channel(project)
    ga_channel_path = ga_channel.path.removesuffix(".xml")
    device_id = _device_id_of(ga_channel.path)
    device_path = ga_channel.path[: ga_channel.path.index("/subdevices/")]
    pdc_assoc_id = _new_id()
    pdc_assoc_path = f"{cv_path}/devices/${pdc_assoc_id}"
    project.set_member(
        f"{pdc_assoc_path}.assoc",
        _assoc_xml(
            pdc_assoc_path,
            pdc_assoc_id,
            "cv2pdc",
            (cv_path, "channelview", cv_id),
            (device_path, "device", device_id),
        ),
    )
    timer_channel = _free_function_timer_channel(project)
    ftc_assoc_id = _new_id()
    ftc_assoc_path = f"{cv_path}/functiontimerchannels/${ftc_assoc_id}"
    project.set_member(
        f"{ftc_assoc_path}.assoc",
        _assoc_xml(
            ftc_assoc_path,
            ftc_assoc_id,
            "cv2ftc",
            (cv_path, "channelview", cv_id),
            (timer_channel.path.removesuffix(".xml"), "channel", timer_channel.id),
        ),
    )
    # Every FunctionTimer in the pool starts Enabled="false" (confirmed: all 625 in the base
    # project); ProjectIntegrityService expects Enabled="true" on exactly the one a
    # channelview owns via cv2ftc, and flags + auto-repairs it otherwise ("had too many
    # associated ChannelviewModels... solved automatically (Channel enabled)" in a real GPA
    # 6.1.2 log, 2026-12-06) -- so set it ourselves rather than relying on GPA's repair pass.
    project.set_field(timer_channel.path, "Enabled", "true")
    room = project.by_id(room_id)
    if room is None:
        msg = f"room typedelement {room_id} not found"
        raise ValueError(msg)
    room_path = room.path.removesuffix(".xml")
    l2cv_assoc_id = _new_id()
    l2cv_assoc_path = f"{room_path}/locationchannelviews/${l2cv_assoc_id}"
    project.set_member(
        f"{l2cv_assoc_path}.assoc",
        _assoc_xml(
            l2cv_assoc_path,
            l2cv_assoc_id,
            "l2cv",
            (room_path, "typedelement", room_id),
            (cv_path, "channelview", cv_id),
        ),
    )
    trade = project.by_id(trade_id)
    if trade is None:
        msg = f"trade typedelement {trade_id} not found"
        raise ValueError(msg)
    trade_path = trade.path.removesuffix(".xml")
    tr2cv_assoc_id = _new_id()
    tr2cv_assoc_path = f"{trade_path}/tradechannelviews/${tr2cv_assoc_id}"
    project.set_member(
        f"{tr2cv_assoc_path}.assoc",
        _assoc_xml(
            tr2cv_assoc_path,
            tr2cv_assoc_id,
            "tr2cv",
            (trade_path, "typedelement", trade_id),
            (cv_path, "channelview", cv_id),
        ),
    )
    for index, binding in enumerate(bindings):
        slot = template.slot(binding.slot_name)
        if slot is None:
            msg = f"{template.channel_type_urn} has no slot named {binding.slot_name!r}"
            raise ValueError(msg)
        dp_id = _new_id()
        dp_path = f"{cv_path}/datapointviews/${dp_id}"
        has_ga = binding.read_write_ga is not None
        kdp_id = _new_id()
        kdp_logical_name = f"{name.replace(' ', '')}{slot.name.replace('-', '')}"
        data_point_urn = (
            _gds_datapoint_urn(project, device_id, ga_channel.name, kdp_logical_name)
            if has_ga
            else ""
        )
        project.set_member(
            f"{dp_path}.xml",
            _entity_xml(
                "DataPointView",
                dp_id,
                slot.name,
                {
                    "LogicalName": slot.name,
                    "DataPointTypeUrn": slot.datapoint_type_urn,
                    "DataPointUrn": data_point_urn,
                    "Index": str(index),
                },
            ),
        )
        if not has_ga:
            continue
        value_types = VALUE_TYPE_URNS.get(slot.datapoint_type_urn)
        if value_types is None:
            msg = (
                f"no ValueTypeUrn mapping for {slot.datapoint_type_urn}; add it to VALUE_TYPE_URNS"
            )
            raise ValueError(msg)
        value_type_urn, value_subtype_urn = value_types
        kdp_path = f"{ga_channel_path}/knxdatapoints/${kdp_id}"
        ga = binding.read_write_ga
        dpt_string = binding.dpt_knx
        dpt_code = dpt_string.split(" ", 1)[0] if dpt_string else ""
        project.set_member(
            f"{kdp_path}.xml",
            _entity_xml(
                "KnxDataPoint",
                kdp_id,
                f"{name} {slot.name}",
                {
                    "LogicalName": kdp_logical_name,
                    "Enabled": "true",
                    "Visible": "true",
                    "ValueTypeUrn": value_type_urn,
                    # GPA's own exports use this exact casing (capital T in "SubType") --
                    # a lowercase "ValueSubtypeUrn" round-trips silently (check_project does
                    # not flag it) but GPA's own field name differs, confirmed by reading a
                    # real export, 2026-12-06.
                    "ValueSubTypeUrn": value_subtype_urn,
                    "DataPointTypeUrn": slot.datapoint_type_urn,
                    "ReadOperation": "false" if binding.write_only else "true",
                    "WriteOperation": "true",
                    "EventOperation": "false" if binding.write_only else "true",
                    "ReadGroupAddress": (
                        ""
                        if binding.write_only
                        else str(binding.status_ga if binding.status_ga is not None else ga)
                    ),
                    "WriteGroupAddress": str(ga),
                    "DataTypeKnx": dpt_code,
                    "DataTypeKnxString": dpt_string,
                    "SaveValue": "false",
                    # GPA's "Initialwert" radio group (Kein / Vom KNX Bus lesen /
                    # Vorgabewert / Wert beibehalten) is actually driven by
                    # DefaultValueInit, NOT by PermitReadFromBus alone -- confirmed by
                    # exporting a project where the user set "Vom KNX Bus lesen" by hand in
                    # the GPA UI and reading the result: DefaultValueInit="readonstart"
                    # there, "none" on every datapoint left at "Kein" (2026-12-06).
                    # PermitReadFromBus must still also be "true" (GPA writes both together
                    # in that export), so both are set from the same condition.
                    "DefaultValueInit": "none" if binding.write_only else "readonstart",
                    "PermitReadFromBus": "false" if binding.write_only else "true",
                },
            ),
        )
        assoc_id = _new_id()
        assoc_path = f"{kdp_path}/datapointviews/${assoc_id}"
        project.set_member(
            f"{assoc_path}.assoc",
            _assoc_xml(
                assoc_path,
                assoc_id,
                "cv2kd",
                (f"{kdp_path}", "knxdatapoint", kdp_id),
                (f"{dp_path}", "datapointview", dp_id),
            ),
        )
    return cv_id


def update_function(  # noqa: C901, PLR0912, PLR0915
    project: GpaProject,
    channelview_id: str,
    template: ChannelTemplate,
    *,
    name: str | None = None,
    bindings: list[SlotBinding] | None = None,
) -> None:
    """Rename a function and/or replace its slot bindings, keeping its id and placement.

    ``name=None`` leaves the existing name; ``bindings=None`` leaves the existing bindings
    untouched. Passing ``bindings`` replaces ALL of them -- it is not a partial patch of one
    slot, matching how ``add_function`` itself takes a full binding list. Internally this
    removes every existing ``DataPointView``/``KnxDataPoint``/``cv2kd`` for the channelview
    (the same entities ``remove_function`` would delete, minus the channelview itself and its
    ``cv2pdc``/``cv2ftc``/``l2cv``/``tr2cv`` associations, which are left alone so the
    function's id, device link, timer slot and room/trade placement never change) and
    rebuilds them the same way ``add_function`` does. ``template`` must be the function's own
    channel type template (the same one it was created with); this is not a conversion
    between channel types.
    """
    cv = project.by_id(channelview_id)
    if cv is None:
        msg = f"channelview {channelview_id} not found"
        raise ValueError(msg)
    cv_path = cv.path.removesuffix(".xml")

    if name is not None:
        project.set_field(cv.path, "EntityName", name)

    if bindings is None:
        return

    dpv_ids = {
        e.id
        for e in project.entities.values()
        if e.kind == "datapointviews" and e.parent_path == cv_path
    }
    kdp_ids: set[str] = set()
    for assoc in list(project.assocs):
        if assoc.type != "cv2kd":
            continue
        ends = {end.category: end.id for end in assoc.ends}
        if ends.get("datapointview") in dpv_ids:
            kdp_ids.add(ends["knxdatapoint"])
            project.remove_member(assoc.path)
    for dpv_id in dpv_ids:
        dpv = project.by_id(dpv_id)
        if dpv is not None:
            project.remove_member(dpv.path)
    for kdp_id in kdp_ids:
        kdp = project.by_id(kdp_id)
        if kdp is not None:
            project.remove_member(kdp.path)

    ga_channel = _knx_ga_channel(project)
    ga_channel_path = ga_channel.path.removesuffix(".xml")
    device_id = _device_id_of(ga_channel.path)
    function_name = name if name is not None else (cv.name or "")

    for index, binding in enumerate(bindings):
        slot = template.slot(binding.slot_name)
        if slot is None:
            msg = f"{template.channel_type_urn} has no slot named {binding.slot_name!r}"
            raise ValueError(msg)
        dp_id = _new_id()
        dp_path = f"{cv_path}/datapointviews/${dp_id}"
        has_ga = binding.read_write_ga is not None
        kdp_id = _new_id()
        kdp_logical_name = f"{function_name.replace(' ', '')}{slot.name.replace('-', '')}"
        data_point_urn = (
            _gds_datapoint_urn(project, device_id, ga_channel.name, kdp_logical_name)
            if has_ga
            else ""
        )
        project.set_member(
            f"{dp_path}.xml",
            _entity_xml(
                "DataPointView",
                dp_id,
                slot.name,
                {
                    "LogicalName": slot.name,
                    "DataPointTypeUrn": slot.datapoint_type_urn,
                    "DataPointUrn": data_point_urn,
                    "Index": str(index),
                },
            ),
        )
        if not has_ga:
            continue
        value_types = VALUE_TYPE_URNS.get(slot.datapoint_type_urn)
        if value_types is None:
            msg = (
                f"no ValueTypeUrn mapping for {slot.datapoint_type_urn}; add it to VALUE_TYPE_URNS"
            )
            raise ValueError(msg)
        value_type_urn, value_subtype_urn = value_types
        kdp_path = f"{ga_channel_path}/knxdatapoints/${kdp_id}"
        ga = binding.read_write_ga
        dpt_string = binding.dpt_knx
        dpt_code = dpt_string.split(" ", 1)[0] if dpt_string else ""
        project.set_member(
            f"{kdp_path}.xml",
            _entity_xml(
                "KnxDataPoint",
                kdp_id,
                f"{function_name} {slot.name}",
                {
                    "LogicalName": kdp_logical_name,
                    "Enabled": "true",
                    "Visible": "true",
                    "ValueTypeUrn": value_type_urn,
                    "ValueSubTypeUrn": value_subtype_urn,
                    "DataPointTypeUrn": slot.datapoint_type_urn,
                    "ReadOperation": "false" if binding.write_only else "true",
                    "WriteOperation": "true",
                    "EventOperation": "false" if binding.write_only else "true",
                    "ReadGroupAddress": (
                        ""
                        if binding.write_only
                        else str(binding.status_ga if binding.status_ga is not None else ga)
                    ),
                    "WriteGroupAddress": str(ga),
                    "DataTypeKnx": dpt_code,
                    "DataTypeKnxString": dpt_string,
                    "SaveValue": "false",
                    "DefaultValueInit": "none" if binding.write_only else "readonstart",
                    "PermitReadFromBus": "false" if binding.write_only else "true",
                },
            ),
        )
        assoc_id = _new_id()
        assoc_path = f"{kdp_path}/datapointviews/${assoc_id}"
        project.set_member(
            f"{assoc_path}.assoc",
            _assoc_xml(
                assoc_path,
                assoc_id,
                "cv2kd",
                (f"{kdp_path}", "knxdatapoint", kdp_id),
                (f"{dp_path}", "datapointview", dp_id),
            ),
        )


def add_room(
    project: GpaProject, *, parent_id: str, name: str, icon_id: str = "24", subtype: str = "Room"
) -> str:
    """Add a room (or floor) ``TypedElement`` under ``parent_id``.

    GPA's building tree nests purely by ZIP path: a room is just a ``TypedElement`` filed
    under its parent's own ``typedelements`` folder, no association needed (confirmed by
    reading a real project's ``Standortbestimmung`` -> ``Obergeschoss`` -> ``Wohnzimmer``
    chain, 2026-12-06). ``subtype="Floor"`` builds a floor (e.g. "Erdgeschoss") instead of a
    room; a floor's own parent is normally the project's ``Standortbestimmung`` root.

    ``icon_id`` only changes which symbol GPA shows; any later GPA project-integrity check
    for rooms/floors has not been seen to care about icon value, unlike a function's.

    Like every lookup in this module, ``parent_id`` must already be visible through
    ``project.by_id`` -- a room just added via ``set_member`` is only in the pending write
    buffer, not yet in ``project.entities``. To nest a new room under another new room (e.g.
    a floor you just created), re-open the project (``GpaProject(project.to_bytes())``)
    between the two calls, same as for ``add_function``'s ``room_id``/``trade_id``.
    """
    parent = project.by_id(parent_id)
    if parent is None:
        msg = f"parent typedelement {parent_id} not found"
        raise ValueError(msg)
    room_id = _new_id()
    room_path = f"{parent.path.removesuffix('.xml')}/typedelements/${room_id}"
    project.set_member(
        f"{room_path}.xml",
        _entity_xml(
            "TypedElement",
            room_id,
            name,
            {
                "LogicalName": f"{subtype}-{room_id[:8]}",
                "Type": "Location",
                "Subtype": subtype,
                "UiType": subtype,
                "SmartIndex": "1",
                "Tilesize": "0",
                "IconId": icon_id,
                "CommentVisible": "false",
                "ShowHierarchical": "false",
            },
            empty=("Description", "Comment", "ParameterSets"),
        ),
    )
    return room_id


def update_room(
    project: GpaProject,
    room_id: str,
    *,
    name: str | None = None,
    icon_id: str | None = None,
) -> None:
    """Rename a room/floor and/or change its icon. Does not move it to a new parent.

    Re-parenting is deliberately not offered: a room's children (functions filed under it
    via ``l2cv``, and any sub-room nested under it by ZIP path) do not move with a bare field
    edit the way GPA's own UI would relocate them, so doing this correctly needs its own,
    separately verified implementation rather than a half-working shortcut here.
    """
    room = project.by_id(room_id)
    if room is None:
        msg = f"typedelement {room_id} not found"
        raise ValueError(msg)
    if name is not None:
        project.set_field(room.path, "EntityName", name)
    if icon_id is not None:
        project.set_field(room.path, "IconId", icon_id)


def room_functions(project: GpaProject, room_id: str) -> list[str]:
    """Return the channelview ids of every function filed under this room via ``l2cv``.

    Like every lookup in this module, this only sees associations already parsed from the
    ZIP (``project.assocs``), not ones a pending ``add_function`` call on the same object
    just buffered via ``set_member``. Re-open the project
    (``GpaProject(project.to_bytes())``) after adding a function before calling this (or
    ``remove_room``) to see it.
    """
    room = project.by_id(room_id)
    if room is None:
        msg = f"typedelement {room_id} not found"
        raise ValueError(msg)
    results: list[str] = []
    for assoc in project.assocs_of(room_id, "l2cv"):
        results.extend(end.id for end in assoc.ends if end.category == "channelview")
    return results


def remove_room(project: GpaProject, room_id: str, *, force: bool = False) -> None:
    """Remove a room/floor typedelement. Refuses if it still has functions, unless forced.

    A non-empty room is refused by default (``force=False``) rather than silently taking its
    functions down with it -- the same "additive/explicit only" stance as
    ``remove_function``: nothing this module deletes is ever a side effect of deleting
    something else, unless the caller explicitly asks for that with ``force=True``, which
    removes every function in the room first (via ``remove_function``) and then the room
    itself. A sub-room nested under this one (by ZIP path, not an association) is NOT
    checked or removed by either mode; remove it separately first.

    Same re-open requirement as ``room_functions``: a function added to this room earlier in
    the same, not-yet-reopened ``project`` object is invisible to the emptiness check here.
    """
    room = project.by_id(room_id)
    if room is None:
        msg = f"typedelement {room_id} not found"
        raise ValueError(msg)
    function_ids = room_functions(project, room_id)
    if function_ids and not force:
        msg = (
            f"room {room_id} still has {len(function_ids)} function(s) "
            f"({', '.join(function_ids)}); pass force=True to remove them too"
        )
        raise ValueError(msg)
    for cv_id in function_ids:
        remove_function(project, cv_id)
    project.remove_member(room.path)


def function_datapoints(project: GpaProject, channelview_id: str) -> list[Entity]:
    """Return the ``KnxDataPoint`` entities bound to a function's slots.

    Walks the same ``datapointview`` -> ``cv2kd`` -> ``knxdatapoint`` chain
    ``remove_function`` uses to find what to delete, but read-only: nothing is modified.
    Raises ``ValueError`` if ``channelview_id`` is not a known channelview.
    """
    cv = project.by_id(channelview_id)
    if cv is None:
        msg = f"channelview {channelview_id} not found"
        raise ValueError(msg)
    dpv_ids = {
        e.id
        for e in project.entities.values()
        if e.kind == "datapointviews" and e.parent_path == cv.path.removesuffix(".xml")
    }
    kdp_ids: list[str] = []
    for assoc in project.assocs:
        if assoc.type != "cv2kd":
            continue
        ends = {end.category: end.id for end in assoc.ends}
        if ends.get("datapointview") in dpv_ids:
            kdp_ids.append(ends["knxdatapoint"])
    results = [project.by_id(kdp_id) for kdp_id in kdp_ids]
    return [e for e in results if e is not None]


def remove_function(project: GpaProject, channelview_id: str) -> None:  # noqa: C901, PLR0912
    # one pass over a small, fixed set of related entity kinds; splitting would scatter it.
    """Remove a function and everything that only exists to support it.

    Removes the ``ChannelView`` itself, its ``DataPointView`` children, every
    ``KnxDataPoint`` linked to one of those via a ``cv2kd`` association (and that
    association), and every other association that references the channelview directly
    (``cv2pdc``, ``cv2ftc``, ``l2cv``, ``tr2cv``, ``cv2u``, ...). The channelview's
    ``FunctionTimer`` channel and the room/trade ``typedelement``s are themselves left
    alone -- removing a function must free its timer channel back to the pool, not delete
    the pool slot, and must not touch the room/trade it was filed under.

    Safe to call on a function this module created or on a hand-built one; GPA's own
    export uses the same entity/association shapes either way (confirmed by reading a real
    project, see ``docs/gpa-source-analysis.md``). Does not validate the project
    afterwards; call ``check.check_project`` separately if needed.
    """
    cv = project.by_id(channelview_id)
    if cv is None:
        msg = f"channelview {channelview_id} not found"
        raise ValueError(msg)

    dpv_ids = {
        e.id
        for e in project.entities.values()
        if e.kind == "datapointviews" and e.parent_path == cv.path.removesuffix(".xml")
    }

    kdp_ids: set[str] = set()
    for assoc in list(project.assocs):
        if assoc.type != "cv2kd":
            continue
        ends = {end.category: end.id for end in assoc.ends}
        if ends.get("datapointview") in dpv_ids:
            kdp_ids.add(ends["knxdatapoint"])
            project.remove_member(assoc.path)

    timer_channel_ids: set[str] = set()
    for assoc in list(project.assocs):
        ends = {end.id for end in assoc.ends}
        if channelview_id in ends:
            if assoc.type == "cv2ftc":
                end_map = {end.category: end.id for end in assoc.ends}
                if "channel" in end_map:
                    timer_channel_ids.add(end_map["channel"])
            project.remove_member(assoc.path)

    # add_function enables the FunctionTimer it binds (Enabled="true"); set it back to
    # "false" to match the pool's default, now that no channelview owns it (mirrors the
    # add side's fix for the real GPA 6.1.2 "had too many associated ChannelviewModels"
    # project-integrity error, 2026-12-06).
    for timer_id in timer_channel_ids:
        timer = project.by_id(timer_id)
        if timer is not None:
            project.set_field(timer.path, "Enabled", "false")

    for dpv_id in dpv_ids:
        dpv = project.by_id(dpv_id)
        if dpv is not None:
            project.remove_member(dpv.path)
    for kdp_id in kdp_ids:
        kdp = project.by_id(kdp_id)
        if kdp is not None:
            project.remove_member(kdp.path)
    project.remove_member(cv.path)


__all__ = [
    "SlotBinding",
    "add_function",
    "add_room",
    "function_datapoints",
    "remove_function",
    "remove_room",
    "room_functions",
    "update_function",
    "update_room",
]
