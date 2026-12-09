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

Logic sheets (``add_logic_page``, ``add_logic_node``, ``connect_logic_nodes``,
``bind_logic_node_datapoint``, ``set_converter_source``, ``build_logic_sheet``) are the
exception to "only adds": ``set_logic_node_param``/``set_converter_source`` edit an
existing node's own XML in place, and ``remove_logic_node``/``remove_function``/
``remove_room`` remove entities the caller named by id. Before writing a sheet with a
``DatapointEvent``/``DatapointAction`` node (``ANY``-typed ports) feeding anything
strictly-typed, read ``docs/gpa-mcp-design.md``'s "Logic sheets and the converter problem"
section first -- a direct wire there is rejected by both GPA and ``check_project``; the fix
needs a tagged ``AnyToAny`` converter via ``set_converter_source``, not a connection.
"""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, NamedTuple

from lxml import etree

from pygira.gpa.catalog import load_catalog
from pygira.gpa.templates import VALUE_TYPE_URNS

if TYPE_CHECKING:
    from pygira.gpa.catalog import NodeCatalog, NodeSpec, PortSpec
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


def add_knx_datapoint(  # noqa: PLR0913 - one function covers both read and write shapes
    project: GpaProject,
    *,
    name: str,
    datapoint_type_urn: str,
    read_ga: int | None = None,
    write_ga: int | None = None,
    dpt_knx: str = "",
) -> str:
    """Add a standalone ``KnxDataPoint`` with no function/``DataPointView`` attached.

    For binding a group address into a logic sheet (via ``bind_logic_node_datapoint``)
    when no existing function already created a ``KnxDataPoint`` for it -- e.g. a KNX
    system object like "Uhrzeit" (``de.gira.schema.datapoints.Time``, DPST-10-1) that
    nothing in the project reads from yet. Unlike ``add_function``'s own KnxDataPoints,
    this one has no ``DataPointView``/``cv2kd`` association, so it will not show up
    anywhere in GPA's "Gebäude und Geräte" room/trade UI -- it exists purely to be read by
    logic nodes, the same way a function's own slot KnxDataPoints are, just without a
    visible function wrapped around it.

    At least one of ``read_ga``/``write_ga`` must be given. Returns the new KnxDataPoint's
    entity id.
    """
    if read_ga is None and write_ga is None:
        msg = "add_knx_datapoint needs at least one of read_ga/write_ga"
        raise ValueError(msg)
    value_types = VALUE_TYPE_URNS.get(datapoint_type_urn)
    if value_types is None:
        msg = f"no ValueTypeUrn mapping for {datapoint_type_urn}; add it to VALUE_TYPE_URNS"
        raise ValueError(msg)
    value_type_urn, value_subtype_urn = value_types
    ga_channel = _knx_ga_channel(project)
    kdp_id = _new_id()
    kdp_path = f"{ga_channel.path.removesuffix('.xml')}/knxdatapoints/${kdp_id}"
    dpt_code = dpt_knx.split(" ", 1)[0] if dpt_knx else ""
    _set_member_and_index(
        project,
        f"{kdp_path}.xml",
        _entity_xml(
            "KnxDataPoint",
            kdp_id,
            name,
            {
                "LogicalName": name.replace(" ", ""),
                "Enabled": "true",
                "Visible": "true",
                "ValueTypeUrn": value_type_urn,
                "ValueSubTypeUrn": value_subtype_urn,
                "DataPointTypeUrn": datapoint_type_urn,
                "ReadOperation": "true" if read_ga is not None else "false",
                "WriteOperation": "true" if write_ga is not None else "false",
                "EventOperation": "true" if read_ga is not None else "false",
                "ReadGroupAddress": str(read_ga) if read_ga is not None else "",
                "WriteGroupAddress": str(write_ga) if write_ga is not None else "",
                "DataTypeKnx": dpt_code,
                "DataTypeKnxString": dpt_knx,
                "SaveValue": "false",
                "DefaultValueInit": "readonstart" if read_ga is not None else "none",
                "PermitReadFromBus": "true" if read_ga is not None else "false",
            },
        ),
    )
    return kdp_id


# -- logic pages, nodes and connections -------------------------------------------------
#
# A logic sheet is a ``Logicpage`` entity holding ``LogicNode`` children (one XML file
# each) and ``LogicConnection`` children that wire a node's output port to another node's
# input port by id+name (confirmed against a real GPA 6.1.2 export listing every logic
# module, see docs/gpa-source-analysis.md and the "W16 Oben alle logikmodule" sheet).
#
# Unlike a function's KNX binding (a separate KnxDataPoint entity linked via a cv2kd
# association), a logic node's own DATAPOINT-typed port carries the bound KnxDataPoint's
# id directly as an XML attribute (``Type="datapoint" EntityId="<id>"``) -- no association
# entity involved. The bound KnxDataPoint itself must already exist (e.g. one a function's
# binding created); this module does not create new KnxDataPoints for logic node ports.
#
# Every project has exactly one ``Logic`` singleton per application (folder
# ``applications/$<app-id>/logic/$<logic-id>``, entity tag ``Logic``), found once and
# reused for every page -- GPA does not create a new one per device or per page.

_LOGIC_FOLDER_KIND = "logic"


def _logic_folder(project: GpaProject) -> Entity:
    """Return the project's one ``Logic`` singleton (parent folder of all logic pages)."""
    folder = next(
        (e for e in project.entities.values() if e.root_tag == "Logic"),
        None,
    )
    if folder is None:
        msg = "project has no Logic folder; GPA creates one per application automatically"
        raise ValueError(msg)
    return folder


# A LogicNode's own FileContainerId names the node package's filecontainer entity in
# THIS project -- not the package's own GUID (catalog's package_id is a different value).
# Confirmed stable across different real exports of the same GPA/device version (same id
# for the same node type in two independently-exported .gpa files, 2026-12-09), so this is
# safe to hardcode rather than re-derive per project. Left empty by add_logic_node before
# this was found, a real upload loaded but could not open its logic editor at all
# ("Unable to find NodeMetaData", NullReferenceException in LogicNodeViewModelFactory.Create)
# -- confirmed the cause by comparing against a real export's own FileContainerId values,
# which were never empty for any node. Collected from
# "W16 Oben alle logikmodule - ohne Passwörter.gpa" (every node type in one sheet).
_FILE_CONTAINER_IDS: dict[str, str] = {
    "Gira.Logic.Consumption.Consumption": "13238c8a-0be5-4d68-bb4d-021bfcf69855",
    "Gira.Logic.G1Nodes.DoorcomStateNode": "8f62f44b-15de-43fd-8501-9eb8a9fbca54",
    "Gira.Logic.G1Nodes.NotificationNode": "8f62f44b-15de-43fd-8501-9eb8a9fbca54",
    "Gira.Logic.MultiNodes.MultiCategories": "59db2edc-9862-4ce2-b671-9624743217dc",
    "Gira.Logic.MultiNodes.MultiGroups": "59db2edc-9862-4ce2-b671-9624743217dc",
    "Gira.Logic.MultiNodes.MultiInputs": "59db2edc-9862-4ce2-b671-9624743217dc",
    "Gira.Logic.MultiNodes.MultiOutput": "59db2edc-9862-4ce2-b671-9624743217dc",
    "Gira.Logic.MultiNodes.MultiValues": "59db2edc-9862-4ce2-b671-9624743217dc",
    "Gira.Logic.NoteNodes.NoteNode": "f94050fd-501e-4aa0-8354-ed0dcfc8927e",
    "LogicModule.Nodes.AlarmIndicator": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.AndGate": "c5a95153-da76-4e81-a1cf-30c2ce0ff162",
    "LogicModule.Nodes.AnyToAny": "d9729da4-9d23-4eb9-8ac5-9bdb7dd693e5",
    "LogicModule.Nodes.BasicArithmetic": "119a0491-278c-4aa6-b56b-00eb2842f7d4",
    "LogicModule.Nodes.Blocker": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.ClockGenerator": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.Counter": "119a0491-278c-4aa6-b56b-00eb2842f7d4",
    "LogicModule.Nodes.DatapointAction": "7a7ba708-912d-4cd6-8ddf-8a5ba661c2c0",
    "LogicModule.Nodes.DatapointEvent": "bd152376-541e-4865-a3e4-ebdbf0d38fca",
    "LogicModule.Nodes.DateTimeConverter": "d9729da4-9d23-4eb9-8ac5-9bdb7dd693e5",
    "LogicModule.Nodes.Delay": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.Demultiplexer": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.EdgeDetector": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.Filter": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.HeaterCoolerController": "47a91f59-b4c0-49de-ab3c-7f591e3ff428",
    "LogicModule.Nodes.HourMeter": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.Hysteresis": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.Multiplexer": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.NotGate": "c5a95153-da76-4e81-a1cf-30c2ce0ff162",
    "LogicModule.Nodes.NumericCompare": "49f94a99-3167-47a3-a7fb-2ac67094c1f6",
    "LogicModule.Nodes.OnOffDelay": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.OrGate": "c5a95153-da76-4e81-a1cf-30c2ce0ff162",
    "LogicModule.Nodes.Oscillator": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.PIController": "47a91f59-b4c0-49de-ab3c-7f591e3ff428",
    "LogicModule.Nodes.PIDController": "47a91f59-b4c0-49de-ab3c-7f591e3ff428",
    "LogicModule.Nodes.RandomGenerator": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.RoomDividerController": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.SendByChange": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.SetResetNorLatch": "c5a95153-da76-4e81-a1cf-30c2ce0ff162",
    "LogicModule.Nodes.Shading": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.ShadingBlinds": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.ShadingRollerShutters": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.ShortLongPressRecognizer": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.SolarAltitude": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.StairwayLighting": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.ValueGenerator": "57e4eeb4-87ed-41b5-a8b5-9a97b2046a8d",
    "LogicModule.Nodes.Watchdog": "e8c19705-65d6-47c7-a2d9-7b5ac6313554",
    "LogicModule.Nodes.XorGate": "c5a95153-da76-4e81-a1cf-30c2ce0ff162",
}


def _set_member_and_index(project: GpaProject, path: str, data: bytes) -> Entity:
    """``set_member`` plus an immediate in-memory parse.

    Makes the new entity visible to ``project.by_id``/``project.entities`` within the same
    call -- without this, every other write function in this module requires the caller to
    re-open the project (``GpaProject(project.to_bytes())``) before referencing an id it
    just created, which ``build_logic_sheet`` cannot ask of its own internal, single-call
    node-by-node loop.
    """
    project.set_member(path, data)
    entity = project._entity(path, etree.fromstring(data))  # noqa: SLF001 - same package, no public API for this
    project.entities[path] = entity
    return entity


def add_logic_page(project: GpaProject, *, device_id: str, name: str) -> str:
    """Add an empty logic sheet for ``device_id`` (e.g. the X1) and return its entity id.

    ``device_id`` is the device the sheet runs on, written to the page's own ``DeviceId``
    field (confirmed against a real export: GPA's "W16 Oben alle logikmodule" sheet has
    ``DeviceId`` set to the X1's device id). It is not validated against the project's
    device list here; pass ``GpaProject.by_id`` on a known device entity's id.
    """
    folder = _logic_folder(project)
    page_id = _new_id()
    page_path = f"{folder.path.removesuffix('.xml')}/logicpages/${page_id}"
    _set_member_and_index(
        project,
        f"{page_path}.xml",
        _entity_xml(
            "Logicpage",
            page_id,
            name,
            {
                "LogicPageName": name,
                "SmartIndex": "1",
                "DeviceId": device_id,
                "IsActive": "True",
                "Tags": "",
            },
        ),
    )
    return page_id


def _node_spec(catalog: NodeCatalog, node_type: str) -> NodeSpec:
    spec = catalog.get(node_type)
    if spec is None:
        msg = f"unknown logic node type {node_type!r}; not in the bundled catalog"
        raise ValueError(msg)
    return spec


def _port_xml(port: PortSpec, *, value: str | None, is_null: bool, entity_id: str | None) -> str:
    """Build one ``<conf:Parameter>`` element for a node's ``Inputs``/``Outputs`` list.

    Matches the attribute shapes a real GPA export uses for each port kind (confirmed
    against the "Und-Gatter"/"Ausgang" nodes in the "W16 Oben alle logikmodule" sheet):
    a wired input carries ``IsInput="True" IsConnected="..."``; a plain parameter carries
    only ``IsNull``/``Value``; a ``DATAPOINT`` port carries ``Type="datapoint"`` plus
    ``EntityId`` instead of ``Value``.
    """
    attrs = [f'Name="{port.name}"']
    if port.port_type == "DATAPOINT":
        attrs.insert(0, 'Type="datapoint"')
        if entity_id:
            attrs.append(f'EntityId="{entity_id}"')
    else:
        attrs.insert(0, f'IsNull="{"TRUE" if is_null else "FALSE"}"')
        if not is_null and value is not None:
            attrs.append(f'Value="{value}"')
    attrs.append(f'IsVisible="{"True" if port.default_shown else "False"}"')
    if port.kind == "input":
        attrs.append('IsInput="True"')
        attrs.append('IsConnected="False"')
    elif port.kind == "output":
        attrs.append('IsConnected="False"')
    attrs.append(f'EffectivePortType="{port.port_type}"')
    attrs.append(f'MinimalPortType="{port.port_type}"')
    return f"<conf:Parameter {' '.join(attrs)} />"


_DEFAULT_LIST_COUNT = 2

# A port that only exists in GPA's own runtime port list once a sibling gate port has a
# particular value -- writing it into the saved XML when the gate does not hold crashes
# GPA's own parser with "Configuration has non-applicable members", confirmed from a real
# upload, 2026-12-10 (LogicNodeParser.ApplyNodeConfiguration/NodeReflectionData.
# ApplyConfiguration in the decompiled source). Each entry: gated port name -> (gate port
# name, set of gate values that make the gated port exist).
_GATED_INPUT_PORTS: dict[str, tuple[str, frozenset[str]]] = {
    "Restart": ("HasRestart", frozenset({"Yes"})),
    "Reinitialize": ("HasReinitialize", frozenset({"Yes"})),
    "DeactivateValue": ("DeactivateAction", frozenset({"AbortAndSend", "PauseAndSend"})),
    "ActivateValue": ("ActivateAction", frozenset({"True", "true"})),
}


def _count_param_name(spec: NodeSpec, list_prefix: str) -> str | None:
    """Return the ``...Count`` parameter name that sizes a list port, if any.

    Confirmed against real nodes: ``AndGate``'s ``Input`` list is sized by ``InputCount``,
    ``MultiNodes.MultiGroups``'s ``Group`` list by ``GroupCount``, etc -- always a separate
    ``parameter`` port whose own name is not the list port's name.
    """
    for p in spec.ports:
        if p.kind == "parameter" and p.name.lower().startswith(list_prefix.lower()):
            return p.name
    return None


def add_logic_node(  # noqa: C901, PLR0913 - one assembly function for one node; see add_function
    project: GpaProject,
    page_id: str,
    node_type: str,
    *,
    x: int = 0,
    y: int = 0,
    params: dict[str, str] | None = None,
    list_counts: dict[str, int] | None = None,
    catalog: NodeCatalog | None = None,
) -> str:
    """Add one logic node of ``node_type`` (e.g. ``LogicModule.Nodes.AndGate``) to a page.

    ``params`` sets initial values for named ports, by their real on-wire name: a plain
    port's own name (``"Active"``), or a numbered list slot's expanded name (``"Input1"``,
    not the catalog's bare ``list_prefix="Input"``) -- matching what ``set_logic_node_param``
    and a real GPA export both use. ``list_counts`` overrides how many numbered slots a
    list port (e.g. ``Input`` on ``AndGate``, sized by its own ``InputCount`` parameter) is
    given; omit to keep the node type's catalog default count (2, matching a real
    "Und-Gatter"/"Oder-Gatter" node) or the project's own existing ``...Count`` value found
    in ``params``. Required ports with no matching ``params`` entry are left
    ``IsNull="True"`` -- GPA itself places a node this way before you fill it in, and
    ``check_project`` will flag any still-empty required port, matching a real unwired
    reference sheet (confirmed against "W16 Oben alle logikmodule", 2026-12-06).

    Returns the new node's entity id. Raises ``ValueError`` if ``node_type`` is not in the
    bundled catalog (``pygira.gpa.catalog.load_catalog``) or ``page_id`` is not a known
    logic page.
    """
    page = project.by_id(page_id)
    if page is None or page.root_tag != "Logicpage":
        msg = f"logic page {page_id} not found"
        raise ValueError(msg)
    spec = _node_spec(catalog or load_catalog(), node_type)
    if node_type not in _FILE_CONTAINER_IDS:
        msg = (
            f"{node_type!r} has no known FileContainerId; a node with an empty one failed "
            "to open on a real device ('Unable to find NodeMetaData', then a "
            "NullReferenceException in the logic editor, 2026-12-09) -- add it to "
            "_FILE_CONTAINER_IDS from a real export before using this type"
        )
        raise ValueError(msg)
    params = params or {}
    list_counts = list_counts or {}

    node_id = _new_id()
    node_path = f"{page.path.removesuffix('.xml')}/logicnodes/${node_id}"

    def expand(port: PortSpec) -> list[tuple[PortSpec, str]]:
        """Return ``(port, wire_name)`` pairs: one for a plain port, N for a list port."""
        if not port.list_prefix:
            return [(port, port.name)]
        count_name = _count_param_name(spec, port.list_prefix)
        count = list_counts.get(port.list_prefix)
        if count is None and count_name is not None and count_name in params:
            count = int(params[count_name])
        if count is None:
            count = int(port.default) if port.default and port.default.isdigit() else (
                _DEFAULT_LIST_COUNT
            )
        return [(port, f"{port.list_prefix}{i}") for i in range(1, count + 1)]

    def is_gate_satisfied(port_name: str) -> bool:
        gate = _GATED_INPUT_PORTS.get(port_name)
        if gate is None:
            return True
        gate_port_name, allowed = gate
        gate_value = params.get(gate_port_name)
        if gate_value is None:
            gate_spec = spec.port(gate_port_name)
            gate_value = gate_spec.default if gate_spec else None
        return gate_value in allowed

    def render(ports: list[PortSpec]) -> str:
        out = []
        for port in ports:
            if not is_gate_satisfied(port.name):
                # Not applicable with the current gate value -- omitting it entirely
                # matches GPA's own runtime port list, which never creates it either.
                continue
            for base, wire_name in expand(port):
                raw = params.get(wire_name)
                value = raw if raw is not None else base.default
                is_null = raw is None and base.default is None and base.kind != "output"
                el = _port_xml(base, value=value, is_null=is_null, entity_id=None)
                if wire_name != base.name:
                    el = el.replace(f'Name="{base.name}"', f'Name="{wire_name}"', 1)
                out.append(el)
        return "".join(out)

    inputs = [p for p in spec.ports if p.kind in ("input", "parameter")]
    outputs = [p for p in spec.ports if p.kind == "output"]
    body = (
        f"<conf:EntityId>{node_id}</conf:EntityId>"
        f"<conf:EntityName>{spec.name}</conf:EntityName>"
        f"<conf:Type>{spec.type}</conf:Type>"
        "<conf:Category />"
        f"<conf:NodeName>{spec.name}</conf:NodeName>"
        f"<conf:Version>{spec.version}</conf:Version>"
        f"<conf:FileContainerId>{_FILE_CONTAINER_IDS.get(node_type, '')}</conf:FileContainerId>"
        f"<conf:Location><conf:X>{x}</conf:X><conf:Y>{y}</conf:Y></conf:Location>"
        f"<conf:Inputs>{render(inputs)}</conf:Inputs>"
        f"<conf:Outputs>{render(outputs)}</conf:Outputs>"
        f"<conf:IsConverter>{'True' if spec.is_converter else 'False'}</conf:IsConverter>"
        "<conf:PortName />"
        "<conf:PreviousNode />"
        "<conf:NextNode />"
        "<conf:ParentNode />"
        "<conf:SelectedNodeColor>#FFFFFFFF</conf:SelectedNodeColor>"
        "<conf:Notes />"
    )
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<conf:LogicNode xmlns:conf="{NS}">{body}</conf:LogicNode>'
    )
    _set_member_and_index(project, f"{node_path}.xml", xml.encode("utf-8"))
    return node_id


def _save_node(project: GpaProject, node: Entity) -> None:
    """Write a logic node entity back after an in-place XML edit.

    The edit mutates ``node.element`` directly, so the existing ``Entity`` already in
    ``project.entities`` already reflects it; this only needs to persist the bytes.
    """
    project.set_member(
        node.path, etree.tostring(node.element, xml_declaration=True, encoding="utf-8")
    )


def _logic_node_entity(project: GpaProject, node_id: str) -> Entity:
    node = project.by_id(node_id)
    if node is None or node.root_tag != "LogicNode":
        msg = f"logic node {node_id} not found"
        raise ValueError(msg)
    return node


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _rewrite_ports(node: Entity, tag: str, port_name: str, new_xml: str) -> None:
    """Replace the ``<conf:Parameter>`` for ``port_name`` inside ``<conf:Inputs>``/``Outputs``."""
    for box in node.element:
        if not isinstance(box.tag, str) or _local(box.tag) != tag:
            continue
        for p in list(box):
            if p.get("Name") == port_name:
                new_el = etree.fromstring(f'<root xmlns:conf="{NS}">{new_xml}</root>')[0]
                box.replace(p, new_el)
                return
        msg = f"port {port_name!r} not found in <{tag}> of node {node.id}"
        raise ValueError(msg)
    msg = f"node {node.id} has no <{tag}> element"
    raise ValueError(msg)


def set_logic_node_param(
    project: GpaProject,
    node_id: str,
    port_name: str,
    value: str,
    *,
    catalog: NodeCatalog | None = None,
) -> None:
    """Set a logic node's parameter or input port to a plain (non-datapoint) value.

    ``port_name`` matches a numbered list port's own name (e.g. ``Input1``, not the
    catalog's ``list_prefix``). Raises ``ValueError`` if the node, its type's catalog spec,
    or the named port is not found, or the port is a ``DATAPOINT`` port (use
    ``bind_logic_node_datapoint`` for those).
    """
    node = _logic_node_entity(project, node_id)
    spec = _node_spec(catalog or load_catalog(), node.get("Type") or "")
    port = spec.port(port_name)
    if port is None:
        msg = f"{spec.type} has no port named {port_name!r}"
        raise ValueError(msg)
    if port.port_type == "DATAPOINT":
        msg = f"port {port_name!r} is a DATAPOINT port; use bind_logic_node_datapoint"
        raise ValueError(msg)
    tag = "Outputs" if port.kind == "output" else "Inputs"
    xml = _port_xml(port, value=value, is_null=False, entity_id=None).replace(
        f'Name="{port.name}"', f'Name="{port_name}"'
    )
    _rewrite_ports(node, tag, port_name, xml)
    _save_node(project, node)


def bind_logic_node_datapoint(
    project: GpaProject, node_id: str, port_name: str, knx_datapoint_id: str
) -> None:
    """Bind a logic node's ``DATAPOINT`` port to an existing ``KnxDataPoint`` entity's id.

    Targets e.g. ``Eingang``/``Ausgang``'s ``datapoint`` port. The KnxDataPoint must
    already exist -- typically one a function's binding created (``function_datapoints``
    finds a function's own) -- this does not create a new one. Confirmed against a real
    "Ausgang" node pointing at a KnxDataPoint by ``EntityId`` attribute, not an
    association (see module docstring and ``docs/gpa-source-analysis.md``).
    """
    node = _logic_node_entity(project, node_id)
    kdp = project.by_id(knx_datapoint_id)
    if kdp is None or kdp.root_tag != "KnxDataPoint":
        msg = f"KnxDataPoint {knx_datapoint_id} not found"
        raise ValueError(msg)
    found = False
    for box in node.element:
        if not isinstance(box.tag, str) or _local(box.tag) not in ("Inputs", "Outputs"):
            continue
        for p in box:
            if p.get("Name") == port_name:
                p.set("Type", "datapoint")
                p.set("EntityId", knx_datapoint_id)
                p.attrib.pop("IsNull", None)
                p.attrib.pop("Value", None)
                found = True
    if not found:
        msg = f"port {port_name!r} not found on logic node {node_id}"
        raise ValueError(msg)
    _save_node(project, node)


def _mark_connected(node: Entity, port_name: str) -> None:
    """Set ``IsConnected="True"`` on a port.

    Matches what GPA itself does when a wire is drawn to or from it: a real export's
    wired ports all carry it, an unwired port of the same node does not, and
    ``check_project`` flags the mismatch otherwise.
    """
    for box in node.element:
        if not isinstance(box.tag, str) or _local(box.tag) not in ("Inputs", "Outputs"):
            continue
        for p in box:
            if p.get("Name") == port_name:
                p.set("IsConnected", "True")
                return


def connect_logic_nodes(  # noqa: PLR0913 - one wire needs both ends' node+port; see add_function
    project: GpaProject,
    page_id: str,
    *,
    from_node: str,
    from_port: str,
    to_node: str,
    to_port: str,
) -> str:
    """Wire ``from_node``'s output port to ``to_node``'s input port on the same page.

    Creates one ``LogicConnection`` entity (schema confirmed against a real export's
    "IsTwilight" -> "Input" wire) and sets ``IsConnected="True"`` on both ports, matching
    what GPA itself does when a wire is drawn (an export's wired ports always carry it;
    ``check_project`` flags the mismatch if it is missing). Does not check port type
    compatibility or whether either port already has a different wire -- ``check_project``
    flags both after the fact. Returns the new connection's entity id.
    """
    page = project.by_id(page_id)
    if page is None or page.root_tag != "Logicpage":
        msg = f"logic page {page_id} not found"
        raise ValueError(msg)
    from_entity = project.by_id(from_node)
    to_entity = project.by_id(to_node)
    if from_entity is None:
        msg = f"logic node {from_node} not found"
        raise ValueError(msg)
    if to_entity is None:
        msg = f"logic node {to_node} not found"
        raise ValueError(msg)
    _mark_connected(from_entity, from_port)
    _mark_connected(to_entity, to_port)
    _save_node(project, from_entity)
    _save_node(project, to_entity)
    conn_id = _new_id()
    conn_path = f"{page.path.removesuffix('.xml')}/logicconnections/${conn_id}"
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<conf:LogicConnection xmlns:conf="{NS}">'
        f"<conf:EntityId>{conn_id}</conf:EntityId>"
        "<conf:EntityName>My connection</conf:EntityName>"
        "<conf:Author></conf:Author>"
        "<conf:LineType>ElbowArrow</conf:LineType>"
        f"<conf:From>{from_node}</conf:From>"
        f"<conf:To>{to_node}</conf:To>"
        f"<conf:FromName>{from_port}</conf:FromName>"
        f"<conf:ToName>{to_port}</conf:ToName>"
        "<conf:IsUserModified>False</conf:IsUserModified>"
        "<conf:ZOrder>1</conf:ZOrder>"
        "<conf:IsVirtual>False</conf:IsVirtual>"
        "<conf:Segments></conf:Segments>"
        "</conf:LogicConnection>"
    )
    _set_member_and_index(project, f"{conn_path}.xml", xml.encode("utf-8"))
    return conn_id


_LAYOUT_COLUMN_WIDTH = 280
_LAYOUT_ROW_HEIGHT = 160


def _auto_layout(
    node_keys: list[str], connections: list[dict[str, object]]
) -> dict[str, tuple[int, int]]:
    """Place nodes left-to-right by dependency depth, top-to-bottom within a column.

    A node with no incoming wire (within this same batch) starts column 0; each other
    node's column is one more than the deepest input it depends on. This is a plain
    longest-path layering, not GPA's own layout algorithm (GPA does not expose one to
    import) -- good enough to avoid an unreadable stack of nodes at (0, 0), not a claim of
    matching what a human would draw by hand.
    """
    deps: dict[str, set[str]] = {k: set() for k in node_keys}
    for conn in connections:
        frm, to = str(conn["from"]), str(conn["to"])
        if frm in deps and to in deps:
            deps[to].add(frm)

    column: dict[str, int] = {}

    def depth(key: str, seen: frozenset[str] = frozenset()) -> int:
        if key in column:
            return column[key]
        if key in seen:  # a cycle in the batch's own wiring; stop recursing into it
            return 0
        ups = deps.get(key, set())
        result = 0 if not ups else 1 + max(depth(d, seen | {key}) for d in ups)
        column[key] = result
        return result

    for key in node_keys:
        depth(key)

    row_in_column: dict[int, int] = {}
    positions: dict[str, tuple[int, int]] = {}
    for key in node_keys:
        col = column[key]
        row = row_in_column.get(col, 0)
        row_in_column[col] = row + 1
        positions[key] = (col * _LAYOUT_COLUMN_WIDTH, row * _LAYOUT_ROW_HEIGHT)
    return positions


def build_logic_sheet(  # noqa: C901, PLR0912, PLR0913 - one assembly function; see add_function
    project: GpaProject,
    *,
    device_id: str,
    name: str,
    nodes: dict[str, dict[str, object]],
    connections: list[dict[str, object]] | None = None,
    catalog: NodeCatalog | None = None,
    auto_layout: bool = True,
) -> dict[str, object]:
    """Build a whole logic sheet in one call: a page, every node, and every wire.

    ``nodes`` maps a caller-chosen key (not a GPA id -- pick any short name, e.g.
    ``"and1"``) to ``{"type": "LogicModule.Nodes.AndGate", "params": {...}, "x": int,
    "y": int, "list_counts": {...}}``; only ``"type"`` is required, the rest match
    ``add_logic_node``'s own keyword meanings. ``connections`` is a list of
    ``{"from": key, "from_port": name, "to": key, "to_port": name}``, referencing the same
    keys used in ``nodes`` -- not GPA ids, so a caller never has to thread a UUID returned
    from one call into the next the way the individual ``add_logic_node``/
    ``connect_logic_nodes`` calls require (those do need the real id, since they are built
    to be called one at a time, possibly across a re-open; this function instead keeps the
    project's own id-index up to date internally as it goes, so one call can build an
    entire sheet including its wiring without a round trip in between).

    ``auto_layout=True`` (default) places nodes left-to-right by how many wires separate
    them from a node with no incoming connection in this same batch, top-to-bottom within a
    column (see ``_auto_layout``) -- not GPA's own layout, just enough spacing that a
    sheet with many nodes does not stack them unreadably at (0, 0). Pass
    ``auto_layout=False`` and set ``x``/``y`` per node to place them yourself; an explicit
    ``x``/``y`` in a node's own dict always wins over the auto-placed position.

    Returns ``{"page_id": str, "node_ids": {key: id}, "connection_ids": [id, ...]}``. Does
    not validate the result; call ``check_project`` separately, same as every other write
    function here -- a required port left unfilled or an output never wired is a real
    finding, not a bug in this function, matching how a hand-built unwired reference sheet
    behaves in GPA itself.
    """
    page_id = add_logic_page(project, device_id=device_id, name=name)
    page = project.by_id(page_id)
    if page is None:  # pragma: no cover - add_logic_page always creates it; defensive only
        msg = f"logic page {page_id} unexpectedly not found right after creation"
        raise ValueError(msg)

    positions = _auto_layout(list(nodes), connections or []) if auto_layout else {}

    node_ids: dict[str, str] = {}
    for key, spec in nodes.items():
        default_x, default_y = positions.get(key, (0, 0))
        raw_x = spec.get("x", default_x)
        raw_y = spec.get("y", default_y)
        params = spec.get("params")
        list_counts = spec.get("list_counts")
        node_id = add_logic_node(
            project,
            page_id,
            str(spec["type"]),
            x=int(raw_x) if isinstance(raw_x, (int, str)) else default_x,
            y=int(raw_y) if isinstance(raw_y, (int, str)) else default_y,
            params=params if isinstance(params, dict) else None,
            list_counts=list_counts if isinstance(list_counts, dict) else None,
            catalog=catalog,
        )
        node_ids[key] = node_id

    connection_ids: list[str] = []
    for conn in connections or []:
        from_key, to_key = str(conn["from"]), str(conn["to"])
        if from_key not in node_ids:
            msg = f"connection refers to unknown node key {from_key!r}"
            raise ValueError(msg)
        if to_key not in node_ids:
            msg = f"connection refers to unknown node key {to_key!r}"
            raise ValueError(msg)
        conn_id = connect_logic_nodes(
            project,
            page_id,
            from_node=node_ids[from_key],
            from_port=str(conn["from_port"]),
            to_node=node_ids[to_key],
            to_port=str(conn["to_port"]),
        )
        connection_ids.append(conn_id)

    return {"page_id": page_id, "node_ids": node_ids, "connection_ids": connection_ids}


def set_converter_source(  # noqa: PLR0913 - one function's full keyword surface; see add_function
    project: GpaProject,
    converter_node_id: str,
    source_node_id: str,
    source_port: str,
    *,
    resolved_type: str | None = None,
    catalog: NodeCatalog | None = None,
) -> None:
    """Tag a converter node (e.g. ``AnyToAny``/"Typ-Konverter") with the port it converts.

    GPA resolves a converter's actual input type by its ``PreviousNode``/``PortName``
    fields, not by a normal ``LogicConnection`` wire -- confirmed from
    ``LogicEditorValidator.TraverseConverters`` in GPA's own decompiled source (builds a
    ``(PreviousNode, PortName) -> converter`` map straight from these two fields, not from
    the connection list; see ``docs/gpa-source-analysis.md``). This is the one place in
    this module where a node's input is NOT set via ``connect_logic_nodes``.

    Needed because an ``ANY``-typed output (every ``DatapointEvent``/``DatapointAction``
    port, since the real datapoint type is only known once bound) cannot be wired directly
    into a strictly-typed input (e.g. ``DateTimeConverter.Input``, type ``DATE``) --
    ``check_project``'s ``logic.conn-type`` rule (and GPA's own validator) rejects that.
    A converter node placed between them, tagged this way, is what GPA itself inserts for
    this case.

    The real GPA editor also runs live type inference across the whole graph on every
    edit (``TypeInferenceHelper.CalculateEffectivePortType`` in the decompiled source) and
    bakes the result into each port's own ``EffectivePortType``/``MinimalPortType``
    attributes -- a converter's ports are NOT left as the catalog's literal ``ANY`` once
    GPA has resolved them against their real neighbours. This module has no equivalent
    inference pass, so pass ``resolved_type`` (e.g. ``"BINARY"``, matching the type of the
    destination this converter is actually feeding) to write both attributes on the
    converter's own ``Input``/``Output`` ports directly; omit it to leave them ``ANY``,
    which will still fail ``check_project``'s ``logic.conn-type`` rule exactly as an
    unresolved ``ANY`` would in real GPA.

    Still wire the converter's own ``Output`` to the real destination with
    ``connect_logic_nodes`` as usual -- only the converter's *input* side is set by this
    function, not its output.

    Raises ``ValueError`` if ``converter_node_id`` is not a known node, or its catalog
    type is not marked ``is_converter``.
    """
    node = _logic_node_entity(project, converter_node_id)
    spec = _node_spec(catalog or load_catalog(), node.get("Type") or "")
    if not spec.is_converter:
        msg = f"{spec.type} is not a converter node (is_converter=False in the catalog)"
        raise ValueError(msg)
    for child in node.element:
        if isinstance(child.tag, str) and _local(child.tag) == "PreviousNode":
            child.text = source_node_id
        elif isinstance(child.tag, str) and _local(child.tag) == "PortName":
            child.text = source_port
    if resolved_type is not None:
        for box in node.element:
            if not isinstance(box.tag, str) or _local(box.tag) not in ("Inputs", "Outputs"):
                continue
            for p in box:
                p.set("EffectivePortType", resolved_type)
                p.set("MinimalPortType", resolved_type)
    _save_node(project, node)


def remove_logic_node(project: GpaProject, node_id: str) -> None:
    """Remove a logic node and every connection touching one of its ports.

    Leaves the page and every other node untouched. Does not validate afterwards; call
    ``check_project`` separately if needed.
    """
    node = _logic_node_entity(project, node_id)
    for conn in [
        e for e in project.entities.values() if e.kind == "logicconnections"
    ]:
        if conn.get("From") == node_id or conn.get("To") == node_id:
            project.remove_member(conn.path)
    project.remove_member(node.path)


def remove_logic_page(project: GpaProject, page_id: str) -> None:
    """Remove a whole logic page: every node on it, every connection, then the page itself.

    For replacing a sheet that was uploaded with a mistake in it -- removing the page and
    adding a corrected one back avoids leaving two pages with the same name on the device
    (confirmed needed in practice: a real upload with a bad enum value crashed GPA's own
    logic editor on open, and the fix was a fresh export + remove this page + rebuild it
    correctly, not a second page alongside the broken one, 2026-12-09).
    """
    page = project.by_id(page_id)
    if page is None or page.root_tag != "Logicpage":
        msg = f"logic page {page_id} not found"
        raise ValueError(msg)
    page_prefix = page.path.removesuffix(".xml") + "/"
    for e in list(project.entities.values()):
        if e.kind in ("logicnodes", "logicconnections") and e.path.startswith(page_prefix):
            project.remove_member(e.path)
    project.remove_member(page.path)


__all__ = [
    "SlotBinding",
    "add_function",
    "add_knx_datapoint",
    "add_logic_node",
    "add_logic_page",
    "add_room",
    "bind_logic_node_datapoint",
    "build_logic_sheet",
    "connect_logic_nodes",
    "function_datapoints",
    "remove_function",
    "remove_logic_node",
    "remove_logic_page",
    "remove_room",
    "room_functions",
    "set_converter_source",
    "set_logic_node_param",
    "update_function",
    "update_room",
]
