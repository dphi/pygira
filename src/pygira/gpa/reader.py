"""Read-only reader for Gira Project Assistant (``.gpa``) project files.

A ``.gpa`` file is a ZIP. Entities are XML files below ``projects/$<project-id>/``,
associations are ``.assoc`` files, and some payloads are binary (JSON or nested ZIP).
Layout derived from GPA 6.1.2 (see ``docs/gpa-source-analysis.md``).
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO

from lxml import etree
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pygira.gpa.templates import ChannelTemplate

NS = "http://service.schema.gira.de/configuration"
_ASSOC_ENDS = 2
_MIN_PARTS = 2
_ID = re.compile(r"\$([0-9a-fA-F-]{36})")


class GpaError(Exception):
    """The file is not a readable GPA project."""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def format_group_address(value: int) -> str:
    """Format a 16-bit KNX group address as ``main/middle/sub`` (5/3/8 bits)."""
    return f"{value >> 11}/{(value >> 8) & 7}/{value & 0xFF}"


_GA_MAIN_MAX = 31
_GA_MIDDLE_MAX = 7
_GA_SUB_MAX = 255


def parse_group_address(value: str) -> int:
    """Parse ``"main/middle/sub"`` (the format every KNX tool shows a human) to the 16-bit int.

    Inverse of ``format_group_address``. Exists because every integer GA this module's own
    API has ever taken is easy to get wrong by hand: ``(1 << 11) | (4 << 8) | 0`` is 1/4/0, not
    the 2560 a plausible-looking but incorrect calculation can produce (confirmed as a real
    mistake made while writing this project's own usage docs, 2026-12-06) -- so any caller,
    human or AI, should write and read the 3-part string form, never compute the bit-packed
    integer by hand.
    """
    parts = value.split("/")
    if len(parts) != 3:  # noqa: PLR2004 - KNX's own 3-level group address format
        msg = f"group address must be 'main/middle/sub', got {value!r}"
        raise ValueError(msg)
    try:
        main, middle, sub = (int(p) for p in parts)
    except ValueError as exc:
        msg = f"group address must be 'main/middle/sub' of integers, got {value!r}"
        raise ValueError(msg) from exc
    if not (
        0 <= main <= _GA_MAIN_MAX and 0 <= middle <= _GA_MIDDLE_MAX and 0 <= sub <= _GA_SUB_MAX
    ):
        msg = (
            f"group address {value!r} out of range: main 0-{_GA_MAIN_MAX}, "
            f"middle 0-{_GA_MIDDLE_MAX}, sub 0-{_GA_SUB_MAX}"
        )
        raise ValueError(msg)
    return (main << 11) | (middle << 8) | sub


def _now_iso() -> str:
    """Return the current UTC time in GPA's own ``Created``/``LastModified`` format.

    .NET's ``DateTime`` ISO string carries 7 fractional-second digits (100ns ticks,
    confirmed against a real export: ``2026-12-06T21:48:55.3046539Z``), not Python's own
    6-digit microsecond precision -- padded with one extra ``0``.
    """
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond:06d}0Z"


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


class _Model(BaseModel):
    """Immutable base for parsed GPA records."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)


class Entity(_Model):
    """One XML entity. ``fields`` holds its simple child elements by local name."""

    path: str
    kind: str
    root_tag: str
    id: str
    name: str
    fields: dict[str, str]
    element: Any = Field(repr=False, exclude=True)

    @property
    def parent_path(self) -> str:
        """Path of the owning collection's entity (``''`` at the top)."""
        parts = PurePosixPath(self.path).parts
        return "/".join(parts[:-2])

    def get(self, key: str, default: str | None = None) -> str | None:
        """Return a simple field by local name."""
        return self.fields.get(key, default)


class AssocEnd(_Model):
    """One end of an association."""

    href: str
    category: str
    id: str


class Assoc(_Model):
    """A link between two entities (``uaid`` names the association type)."""

    path: str
    type: str
    id: str
    ends: tuple[AssocEnd, AssocEnd]


class LogicPort(_Model):
    """A node input, parameter or output as stored in the node XML.

    Shared by both the reader and the writer (``generate.py``): a caller builds one of
    these directly (``LogicPort(name=..., value=..., ...)``) instead of hand-writing XML
    attribute strings, then ``to_xml_element()`` serializes it -- the exact inverse of
    ``GpaProject._port``, which parses this same shape. One model, one shape, read and
    write both use it; keeps the attribute spelling (``IsNull``, ``EffectivePortType``,
    ...) in exactly one place instead of duplicated between a parser and a builder.
    """

    name: str
    value: str | None
    is_null: bool
    is_input: bool | None
    is_visible: bool
    is_connected: bool
    port_type: str
    minimal_port_type: str
    param_type: str | None
    entity_id: str | None

    def to_xml_element(self) -> etree._Element:
        """Build the ``<conf:Parameter>`` element this port would parse back into.

        Exact inverse of ``GpaProject._port``: every attribute that parser reads is
        written here, in the same shape, so ``GpaProject._port(port.to_xml_element())``
        round-trips to an equal ``LogicPort``.
        """
        el = etree.Element(f"{{{NS}}}Parameter")
        if self.param_type is not None:
            el.set("Type", self.param_type)
        el.set("Name", self.name)
        if self.entity_id is not None:
            el.set("EntityId", self.entity_id)
        if self.param_type is None:
            el.set("IsNull", "TRUE" if self.is_null else "FALSE")
            if not self.is_null and self.value is not None:
                el.set("Value", self.value)
        el.set("IsVisible", "True" if self.is_visible else "False")
        if self.is_input is not None:
            el.set("IsInput", "True" if self.is_input else "False")
            el.set("IsConnected", "True" if self.is_connected else "False")
        elif self.is_connected:
            # An output port: is_input is None (never set on an output in a real
            # export), but IsConnected is still written when true -- matches a real
            # "AND gate" Output's XML (IsConnected present, no IsInput attribute).
            el.set("IsConnected", "True")
        el.set("EffectivePortType", self.port_type)
        if self.minimal_port_type:
            el.set("MinimalPortType", self.minimal_port_type)
        return el


class LogicNode(_Model):
    """A node on a logic page."""

    id: str
    page_id: str
    type: str
    name: str
    version: str
    file_container_id: str
    x: int
    y: int
    inputs: tuple[LogicPort, ...]
    outputs: tuple[LogicPort, ...]
    is_converter: bool
    previous_node: str
    """A converter's source node id (GPA's own ``PreviousNode`` field). Empty for a
    non-converter. Together with ``port_name``, this is how GPA resolves a converter's
    actual input type -- not via a ``LogicConnection`` wire; see
    ``LogicEditorValidator.TraverseConverters`` in ``docs/gpa-source-analysis.md``."""
    port_name: str
    """The source port name on ``previous_node`` a converter converts. Empty for a
    non-converter."""

    def to_xml(self) -> bytes:
        """Build the ``LogicNode`` entity XML this node would parse back into.

        Exact inverse of ``GpaProject._node``, the exact structure/attributes GPA itself
        writes (confirmed against real exports including a real "Und-Gatter"/"Eingang"/
        "Ausgang" node, see ``docs/gpa-source-analysis.md``). Writes ``Created``/
        ``LastModified``/``Author`` -- a real GPA export always carries these three on
        every entity; this module omitted them until a real device's GPA desktop client
        failed to open a generated logic page in its editor with "Der Ursprungs-
        Logikbaustein der Verbindung konnte nicht gefunden werden" (2026-12-10). GPA's own
        ``EntityModelBase.LastModified`` reads the field as a ``DateTime`` with no
        documented fallback for a missing one, consistent with the node silently never
        making it into the in-memory diagram the connection builder then searches.
        """
        now = _now_iso()
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<conf:LogicNode xmlns:conf="{NS}">'
            f"<conf:EntityId>{self.id}</conf:EntityId>"
            f"<conf:EntityName>{self.name}</conf:EntityName>"
            f"<conf:Created>{now}</conf:Created>"
            f"<conf:LastModified>{now}</conf:LastModified>"
            "<conf:Author></conf:Author>"
            f"<conf:Type>{self.type}</conf:Type>"
            "<conf:Category />"
            f"<conf:NodeName>{self.name}</conf:NodeName>"
            f"<conf:Version>{self.version}</conf:Version>"
            f"<conf:FileContainerId>{self.file_container_id}</conf:FileContainerId>"
            f"<conf:Location><conf:X>{self.x}</conf:X><conf:Y>{self.y}</conf:Y></conf:Location>"
            "<conf:Inputs></conf:Inputs>"
            "<conf:Outputs></conf:Outputs>"
            f"<conf:IsConverter>{'True' if self.is_converter else 'False'}</conf:IsConverter>"
            "<conf:PortName />"
            "<conf:PreviousNode />"
            "<conf:NextNode />"
            "<conf:ParentNode />"
            "<conf:SelectedNodeColor>#FFFFFFFF</conf:SelectedNodeColor>"
            "<conf:Notes />"
            "</conf:LogicNode>"
        )
        root = etree.fromstring(xml.encode("utf-8"))
        # Append each port as a real child of <Inputs>/<Outputs> (not a standalone
        # element serialized to a string and spliced in) so lxml shares this document's
        # one "conf" namespace declaration instead of each port re-declaring its own --
        # confirmed as a real divergence from GPA's own export by rebuilding "Logikblatt"
        # as a copy through this module and diffing byte-for-byte against the original
        # (2026-12-10): our old output had redundant xmlns:ns0="..." on every port.
        inputs_el = next(c for c in root if _local(str(c.tag)) == "Inputs")
        outputs_el = next(c for c in root if _local(str(c.tag)) == "Outputs")
        for p in self.inputs:
            inputs_el.append(p.to_xml_element())
        for p in self.outputs:
            outputs_el.append(p.to_xml_element())
        if self.previous_node:
            prev_el = next(c for c in root if _local(str(c.tag)) == "PreviousNode")
            prev_el.text = self.previous_node
        if self.port_name:
            port_name_el = next(c for c in root if _local(str(c.tag)) == "PortName")
            port_name_el.text = self.port_name
        return (
            b'<?xml version="1.0" encoding="utf-8"?>\n'
            + etree.tostring(root, encoding="utf-8")
        )


class LogicConnection(_Model):
    """A connection between two node ports."""

    id: str
    page_id: str
    from_node: str
    from_port: str
    to_node: str
    to_port: str

    def to_xml(self) -> bytes:
        """Build the ``LogicConnection`` entity XML this connection would parse back into.

        Writes ``Created``/``LastModified`` -- see ``LogicNode.to_xml()``'s own docstring
        for why (the same real-device finding, 2026-12-10).
        """
        now = _now_iso()
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<conf:LogicConnection xmlns:conf="{NS}">'
            f"<conf:EntityId>{self.id}</conf:EntityId>"
            "<conf:EntityName>My connection</conf:EntityName>"
            f"<conf:Created>{now}</conf:Created>"
            f"<conf:LastModified>{now}</conf:LastModified>"
            "<conf:Author></conf:Author>"
            "<conf:LineType>ElbowArrow</conf:LineType>"
            f"<conf:From>{self.from_node}</conf:From>"
            f"<conf:To>{self.to_node}</conf:To>"
            f"<conf:FromName>{self.from_port}</conf:FromName>"
            f"<conf:ToName>{self.to_port}</conf:ToName>"
            "<conf:IsUserModified>False</conf:IsUserModified>"
            "<conf:ZOrder>1</conf:ZOrder>"
            "<conf:IsVirtual>False</conf:IsVirtual>"
            "<conf:Segments></conf:Segments>"
            "</conf:LogicConnection>"
        )
        return xml.encode("utf-8")


class LogicPage(_Model):
    """A logic page with its nodes and connections.

    Shared by reader and writer: ``to_xml()`` serializes the page entity itself (its own
    ``Logicpage`` XML document, not its nodes/connections -- those are each their own
    archive member, written separately via ``LogicNode.to_xml()``/
    ``LogicConnection.to_xml()``). ``LogicPage.new()`` is the one place a fresh empty
    page's fields are assembled, so ``generate.add_logic_page`` never duplicates that
    shape.
    """

    id: str
    name: str
    device_id: str
    is_active: bool
    nodes: tuple[LogicNode, ...]
    connections: tuple[LogicConnection, ...]

    @classmethod
    def new(cls, *, id: str, device_id: str, name: str) -> LogicPage:
        """Build a new, empty logic page for ``device_id``."""
        return cls(id=id, name=name, device_id=device_id, is_active=True, nodes=(), connections=())

    def to_xml(self) -> bytes:
        """Build the ``Logicpage`` entity XML this page would parse back into.

        Exact inverse of the page-level fields ``GpaProject.logic_pages()`` reads
        (confirmed against a real export: GPA's "W16 Oben alle logikmodule" sheet has
        ``DeviceId`` set to the X1's device id). Does not write this page's nodes or
        connections -- those are separate archive members. Writes ``Created``/
        ``LastModified``/``Author`` -- see ``LogicNode.to_xml()``'s own docstring for why
        (the same real-device finding, 2026-12-10).
        """
        now = _now_iso()
        fields = {
            "Created": now,
            "LastModified": now,
            "Author": "",
            "LogicPageName": self.name,
            "SmartIndex": "1",
            "DeviceId": self.device_id,
            "IsActive": "True" if self.is_active else "False",
            "Tags": "",
        }
        body = "".join(f"<conf:{k}>{v}</conf:{k}>" for k, v in fields.items())
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<conf:Logicpage xmlns:conf="{NS}">'
            f"<conf:EntityId>{self.id}</conf:EntityId>"
            f"<conf:EntityName>{self.name}</conf:EntityName>"
            f"{body}"
            "</conf:Logicpage>"
        )
        return xml.encode("utf-8")


class GroupAddress(_Model):
    """A group address entry of the project."""

    id: str
    value: int
    name: str
    dpt: str | None
    description: str

    @property
    def address(self) -> str:
        """Group address as ``main/middle/sub``."""
        return format_group_address(self.value)


class KnxDataPoint(_Model):
    """A KNX datapoint of a device channel.

    Shared by reader and writer (``generate.py``): the write-only fields below (
    ``value_type_urn`` onward) are ``None``/``False`` by default and are not populated by
    ``GpaProject.knx_datapoints()`` (the reader has never needed them so far) -- a caller
    building a new ``KnxDataPoint`` from scratch (``add_function``, ``add_knx_datapoint``)
    sets them explicitly and calls ``to_xml()``, the exact inverse of GPA's own real export
    shape (see ``docs/gpa-source-analysis.md``).
    """

    id: str
    channel_id: str
    name: str
    logical_name: str
    dpt: str | None
    datapoint_type: str | None
    read_ga: int | None
    write_ga: int | None
    listener_gas: tuple[int, ...]
    value_type_urn: str | None = None
    value_sub_type_urn: str | None = None
    enabled: bool = True
    visible: bool = True
    read_operation: bool = True
    write_operation: bool = True
    event_operation: bool = True
    permit_read_from_bus: bool = True
    save_value: bool = False
    default_value_init: str = "readonstart"
    """GPA's "Initialwert" radio: ``"none"``, ``"readonstart"`` ("Vom KNX Bus lesen"), or a
    value this module has not needed to write so far ("Vorgabewert"/"Wert beibehalten")."""

    def to_xml(self) -> bytes:
        """Build the ``KnxDataPoint`` entity XML this datapoint would parse back into.

        Exact inverse of ``GpaProject.knx_datapoints()`` for every field it reads, plus the
        write-only fields above GPA's own export always carries. ``value_type_urn`` must be
        set (GPA's own project-integrity check rejects an empty ``ValueTypeUrn``) unless
        this datapoint has no group address at all (``read_ga is None and write_ga is
        None``), matching a function's unbound slot.
        """
        bool_str = lambda b: "true" if b else "false"  # noqa: E731
        fields = {
            "LogicalName": self.logical_name,
            "Enabled": bool_str(self.enabled),
            "Visible": bool_str(self.visible),
            "ValueTypeUrn": self.value_type_urn or "",
            "ValueSubTypeUrn": self.value_sub_type_urn or "",
            "DataPointTypeUrn": self.datapoint_type or "",
            "ReadOperation": bool_str(self.read_operation),
            "WriteOperation": bool_str(self.write_operation),
            "EventOperation": bool_str(self.event_operation),
            "ReadGroupAddress": "" if self.read_ga is None else str(self.read_ga),
            "WriteGroupAddress": "" if self.write_ga is None else str(self.write_ga),
            "DataTypeKnx": (self.dpt or "").split(" ", 1)[0] if self.dpt else "",
            "DataTypeKnxString": self.dpt or "",
            "SaveValue": bool_str(self.save_value),
            "DefaultValueInit": self.default_value_init,
            "PermitReadFromBus": bool_str(self.permit_read_from_bus),
        }
        body = "".join(f"<conf:{k}>{v}</conf:{k}>" for k, v in fields.items())
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<conf:KnxDataPoint xmlns:conf="{NS}">'
            f"<conf:EntityId>{self.id}</conf:EntityId>"
            f"<conf:EntityName>{self.name}</conf:EntityName>"
            f"{body}"
            "</conf:KnxDataPoint>"
        )
        return xml.encode("utf-8")


class DataPointView(_Model):
    """A function (``ChannelView``)'s bound slot, e.g. "Auf-/Zu" of a blind channel.

    Shared by reader and writer: ``datapoint_urn`` is empty for an unbound slot (no group
    address assigned yet, matching GPA's own ``AssignmentType="Datapoint"`` channel with no
    ``cv2kd`` association for that slot).
    """

    id: str
    channelview_id: str
    name: str
    logical_name: str
    datapoint_type_urn: str
    datapoint_urn: str
    index: int

    def to_xml(self) -> bytes:
        """Build the ``DataPointView`` entity XML this slot would parse back into."""
        fields = {
            "LogicalName": self.logical_name,
            "DataPointTypeUrn": self.datapoint_type_urn,
            "DataPointUrn": self.datapoint_urn,
            "Index": str(self.index),
        }
        body = "".join(f"<conf:{k}>{v}</conf:{k}>" for k, v in fields.items())
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<conf:DataPointView xmlns:conf="{NS}">'
            f"<conf:EntityId>{self.id}</conf:EntityId>"
            f"<conf:EntityName>{self.name}</conf:EntityName>"
            f"{body}"
            "</conf:DataPointView>"
        )
        return xml.encode("utf-8")


class ChannelView(_Model):
    """A GPA function (UI item), e.g. "Wohnen Licht Raumschaltung" (``...channels.Switch``).

    Shared by reader and writer: ``to_xml()`` is the exact inverse of how
    ``GpaProject.channel_views()`` would parse one (every field it reads, plus the
    ``empty`` placeholder elements a real export always carries for an otherwise-unused
    collection, confirmed against a real "W16 Oben - Komplett" export). ``ChannelView.new``
    is the one place a fresh function's fields are assembled, so ``generate.add_function``
    never duplicates that shape.
    """

    id: str
    name: str
    logical_name: str
    function_urn: str
    channel_type_urn: str
    full_name: str
    icon_id: str
    assignment_type: str = "Datapoint"
    assignment_selection: str = "Datapoint"
    user_restricted: bool = True
    supports_timer: bool = True

    @classmethod
    def new(cls, *, id: str, name: str, template: ChannelTemplate) -> ChannelView:
        """Build a new function's ``ChannelView`` from its channel type template.

        ``id`` is the caller's own freshly generated entity id (this module never
        generates ids itself, matching every other model here -- ``generate.py`` owns id
        generation via its own ``_new_id()``).
        """
        return cls(
            id=id,
            name=name,
            logical_name=f"{template.channel_type_urn.rsplit('.', 1)[-1]}-{id[:8]}",
            function_urn=template.function_urn,
            channel_type_urn=template.channel_type_urn,
            full_name=template.full_name,
            icon_id=template.icon_id,
        )

    def to_xml(self) -> bytes:
        """Build the ``ChannelView`` entity XML this function would parse back into."""
        bool_str = "True" if self.user_restricted else "False"
        timer_str = "True" if self.supports_timer else "False"
        fields = {
            "LogicalName": self.logical_name,
            "Urn": self.function_urn,
            "ChannelTypeId": self.channel_type_urn,
            "ChannelTypeUrn": self.channel_type_urn,
            "ChannelUrn": "",
            "FullName": self.full_name,
            "SmartIndex": "1",
            "IconId": self.icon_id,
            "AssignmentType": self.assignment_type,
            "AssignmentSelection": self.assignment_selection,
            "UserRestricted": bool_str,
            "SupportsTimer": timer_str,
        }
        body = "".join(f"<conf:{k}>{v}</conf:{k}>" for k, v in fields.items())
        body += "".join(
            f"<conf:{k} />" for k in ("FunctionParameters", "ParameterSets", "DatapointFilterId")
        )
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<conf:ChannelView xmlns:conf="{NS}">'
            f"<conf:EntityId>{self.id}</conf:EntityId>"
            f"<conf:EntityName>{self.name}</conf:EntityName>"
            f"{body}"
            "</conf:ChannelView>"
        )
        return xml.encode("utf-8")


class TypedElement(_Model):
    """A room, floor or trade node in GPA's building tree (``TypedElement``).

    Shared by reader and writer: ``to_xml()`` is the exact inverse of how
    ``GpaProject.typed_elements()`` would parse one. GPA's building tree nests purely by
    ZIP path (a room is filed under its parent's own ``typedelements`` folder), not by a
    field on this model.
    """

    id: str
    name: str
    logical_name: str
    element_type: str
    """GPA's ``Type`` field, e.g. ``"Location"`` for a room/floor, ``"Trade"`` for a trade."""
    subtype: str
    """e.g. ``"Room"``, ``"Floor"``, or a trade's own subtype."""
    icon_id: str
    tilesize: str = "0"

    @classmethod
    def new_room(
        cls, *, id: str, name: str, icon_id: str = "24", subtype: str = "Room"
    ) -> TypedElement:
        """Build a new room/floor ``TypedElement``.

        ``subtype="Floor"`` builds a floor instead of a room; see
        ``generate.add_room``'s own docstring for the building-tree placement rules this
        model does not itself know about (GPA nests purely by ZIP path, not a field here).
        """
        return cls(
            id=id,
            name=name,
            logical_name=f"{subtype}-{id[:8]}",
            element_type="Location",
            subtype=subtype,
            icon_id=icon_id,
        )

    def renamed(self, name: str) -> TypedElement:
        """Return a copy with a new display name, leaving every other field untouched."""
        return self.model_copy(update={"name": name})

    def with_icon(self, icon_id: str) -> TypedElement:
        """Return a copy with a new icon id, leaving every other field untouched."""
        return self.model_copy(update={"icon_id": icon_id})

    def to_xml(self) -> bytes:
        """Build the ``TypedElement`` entity XML this room/trade would parse back into."""
        fields = {
            "LogicalName": self.logical_name,
            "Type": self.element_type,
            "Subtype": self.subtype,
            "UiType": self.subtype,
            "SmartIndex": "1",
            "Tilesize": self.tilesize,
            "IconId": self.icon_id,
            "CommentVisible": "false",
            "ShowHierarchical": "false",
        }
        body = "".join(f"<conf:{k}>{v}</conf:{k}>" for k, v in fields.items())
        body += "".join(f"<conf:{k} />" for k in ("Description", "Comment", "ParameterSets"))
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<conf:TypedElement xmlns:conf="{NS}">'
            f"<conf:EntityId>{self.id}</conf:EntityId>"
            f"<conf:EntityName>{self.name}</conf:EntityName>"
            f"{body}"
            "</conf:TypedElement>"
        )
        return xml.encode("utf-8")


def _simple_fields(root: etree._Element) -> dict[str, str]:
    out: dict[str, str] = {}
    for child in root:
        if not isinstance(child.tag, str):  # comment
            continue
        if len(child) == 0:
            out[_local(child.tag)] = (child.text or "").strip()
    return out


class GpaProject:
    """An opened ``.gpa`` file (or the nested commissioning snapshot of one)."""

    def __init__(self, data: bytes | BinaryIO | str, *, name: str = "") -> None:
        """Open a project from ZIP bytes or a binary file object."""
        self.name = name
        try:
            if isinstance(data, (bytes, bytearray)):
                self._zip = zipfile.ZipFile(io.BytesIO(bytes(data)))
            else:
                self._zip = zipfile.ZipFile(data)
        except zipfile.BadZipFile as exc:
            msg = f"not a ZIP archive: {exc}"
            raise GpaError(msg) from exc
        self._names = [n for n in self._zip.namelist() if not n.endswith("/")]
        self.entities: dict[str, Entity] = {}
        self.assocs: list[Assoc] = []
        self.blobs: list[str] = []
        self._replaced: dict[str, bytes] = {}
        self._removed: set[str] = set()
        self._dirty: set[str] = set()
        self._parse_all()
        if not self.entities:
            msg = "no project entities found"
            raise GpaError(msg)

    # -- loading -----------------------------------------------------------

    @classmethod
    def open(cls, path: str) -> GpaProject:
        """Open a ``.gpa`` file from disk."""
        return cls(Path(path).read_bytes(), name=path)

    def read_bytes(self, path: str) -> bytes:
        """Return the raw bytes of one archive member."""
        return self._zip.read(path)

    def _parse_all(self) -> None:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True)
        for path in self._names:
            if path.endswith(".xml"):
                try:
                    root = etree.fromstring(self._zip.read(path), parser)
                except etree.XMLSyntaxError as exc:
                    msg = f"invalid XML in {path}: {exc}"
                    raise GpaError(msg) from exc
                self.entities[path] = self._entity(path, root)
            elif path.endswith(".assoc"):
                assoc = self._assoc(path)
                if assoc:
                    self.assocs.append(assoc)
            elif path.endswith(".bin"):
                self.blobs.append(path)

    @staticmethod
    def _entity(path: str, root: etree._Element) -> Entity:
        fields = _simple_fields(root)
        match = _ID.search(PurePosixPath(path).name)
        parts = PurePosixPath(path).parts
        kind = parts[-2] if len(parts) >= _MIN_PARTS else ""
        return Entity(
            path=path,
            kind=kind,
            root_tag=_local(root.tag),
            id=fields.get("EntityId") or (match.group(1) if match else ""),
            name=fields.get("EntityName", ""),
            fields=fields,
            element=root,
        )

    def _assoc(self, path: str) -> Assoc | None:
        root = etree.fromstring(self._zip.read(path))
        ends = [
            AssocEnd(href=e.get("href", ""), category=e.get("cat", ""), id=e.get("uid", ""))
            for e in root
            if isinstance(e.tag, str) and _local(e.tag) == "End"
        ]
        if len(ends) != _ASSOC_ENDS:
            return None
        return Assoc(
            path=path, type=root.get("uaid", ""), id=root.get("uid", ""), ends=(ends[0], ends[1])
        )

    # -- generic queries ---------------------------------------------------

    def of_kind(self, kind: str) -> list[Entity]:
        """Return all entities stored in a collection folder, e.g. ``channelviews``."""
        return [e for e in self.entities.values() if e.kind == kind]

    def by_id(self, entity_id: str) -> Entity | None:
        """Return the entity with this id, if any."""
        for e in self.entities.values():
            if e.id == entity_id:
                return e
        return None

    def assocs_of(self, entity_id: str, type: str | None = None) -> list[Assoc]:
        """Return associations that touch ``entity_id``, optionally of one type."""
        return [
            a
            for a in self.assocs
            if any(end.id == entity_id for end in a.ends) and (type is None or a.type == type)
        ]

    def linked(self, entity_id: str, type: str | None = None) -> list[str]:
        """Ids at the other end of every association of ``entity_id``."""
        return [
            end.id for a in self.assocs_of(entity_id, type) for end in a.ends if end.id != entity_id
        ]

    @property
    def project(self) -> Entity:
        """Return the ``Project`` entity."""
        for e in self.entities.values():
            if e.root_tag == "Project":
                return e
        msg = "no Project entity"
        raise GpaError(msg)

    # -- group addresses and datapoints ------------------------------------

    def group_addresses(self) -> list[GroupAddress]:
        """Return all group addresses, sorted by value."""
        out = []
        for e in self.of_kind("knxgroupaddressinformations"):
            value = _int(e.get("GAValue"))
            if value is None:
                continue
            urn = e.get("TypeUrn") or None
            out.append(
                GroupAddress(
                    id=e.id,
                    value=value,
                    name=e.name,
                    dpt=urn,
                    description=e.get("Description") or "",
                )
            )
        return sorted(out, key=lambda g: g.value)

    def knx_datapoints(self) -> list[KnxDataPoint]:
        """Return all KNX datapoints of all device channels."""
        out = []
        for e in self.of_kind("knxdatapoints"):
            listeners = tuple(
                v
                for v in (
                    _int(c.text)
                    for el in e.element.iter()
                    if isinstance(el.tag, str) and _local(el.tag) == "ListenerGroupAddresses"
                    for c in el.iter()
                    if c is not el
                )
                if v is not None
            )
            channel_match = _ID.search(PurePosixPath(e.path).parts[-3])
            out.append(
                KnxDataPoint(
                    id=e.id,
                    channel_id=channel_match.group(1) if channel_match else "",
                    name=e.name,
                    logical_name=e.get("LogicalName", "") or "",
                    dpt=e.get("DataTypeKnx") or None,
                    datapoint_type=e.get("DataPointTypeUrn") or None,
                    read_ga=_int(e.get("ReadGroupAddress")),
                    write_ga=_int(e.get("WriteGroupAddress")),
                    listener_gas=listeners,
                )
            )
        return out

    def channel_views(self) -> list[Entity]:
        """GPA functions (UI items), e.g. ``de.gira.schema.channels.BlindWithPos``."""
        return [e for e in self.of_kind("channelviews") if e.root_tag == "ChannelView"]

    def typed_channel_views(self) -> list[ChannelView]:
        """Return every function as a typed ``ChannelView`` model."""
        return [self._channel_view(e) for e in self.channel_views()]

    @staticmethod
    def _channel_view(e: Entity) -> ChannelView:
        return ChannelView(
            id=e.id,
            name=e.name,
            logical_name=e.get("LogicalName", "") or "",
            function_urn=e.get("Urn", "") or "",
            channel_type_urn=e.get("ChannelTypeUrn", "") or "",
            full_name=e.get("FullName", "") or "",
            icon_id=e.get("IconId", "") or "",
            assignment_type=e.get("AssignmentType", "Datapoint") or "Datapoint",
            assignment_selection=e.get("AssignmentSelection", "Datapoint") or "Datapoint",
            user_restricted=(e.get("UserRestricted", "") or "").lower() == "true",
            supports_timer=(e.get("SupportsTimer", "") or "").lower() == "true",
        )

    def typed_elements(self) -> list[Entity]:
        """Every room/floor/trade/collection node in the building tree (``TypedElement``)."""
        return [e for e in self.entities.values() if e.root_tag == "TypedElement"]

    def typed_element(self, entity_id: str) -> TypedElement | None:
        """Return one ``TypedElement`` (room/floor/trade) as a typed model, if found."""
        e = self.by_id(entity_id)
        if e is None or e.root_tag != "TypedElement":
            return None
        return self._typed_element(e)

    @staticmethod
    def _typed_element(e: Entity) -> TypedElement:
        return TypedElement(
            id=e.id,
            name=e.name,
            logical_name=e.get("LogicalName", "") or "",
            element_type=e.get("Type", "") or "",
            subtype=e.get("Subtype", "") or "",
            icon_id=e.get("IconId", "") or "",
            tilesize=e.get("Tilesize", "0") or "0",
        )

    # -- logic -------------------------------------------------------------

    def logic_pages(self) -> list[LogicPage]:
        """Return all logic pages with nodes and connections."""
        pages = []
        for e in self.of_kind("logicpages"):
            prefix = e.path[: -len(".xml")] + "/"
            nodes = tuple(
                self._node(n, e.id)
                for n in self.entities.values()
                if n.kind == "logicnodes" and n.path.startswith(prefix)
            )
            conns = tuple(
                LogicConnection(
                    id=c.id,
                    page_id=e.id,
                    from_node=c.get("From", "") or "",
                    from_port=c.get("FromName", "") or "",
                    to_node=c.get("To", "") or "",
                    to_port=c.get("ToName", "") or "",
                )
                for c in self.entities.values()
                if c.kind == "logicconnections" and c.path.startswith(prefix)
            )
            pages.append(
                LogicPage(
                    id=e.id,
                    name=e.get("LogicPageName") or e.name,
                    device_id=e.get("DeviceId", "") or "",
                    is_active=(e.get("IsActive", "") or "").lower() == "true",
                    nodes=nodes,
                    connections=conns,
                )
            )
        return pages

    @staticmethod
    def _port(el: etree._Element) -> LogicPort:
        def flag(key: str) -> bool | None:
            v = el.get(key)
            return None if v is None else v.lower() == "true"

        return LogicPort(
            name=el.get("Name", ""),
            value=el.get("Value"),
            is_null=(el.get("IsNull", "").lower() == "true"),
            is_input=flag("IsInput"),
            is_visible=bool(flag("IsVisible")),
            is_connected=bool(flag("IsConnected")),
            port_type=el.get("EffectivePortType", ""),
            minimal_port_type=el.get("MinimalPortType", ""),
            param_type=el.get("Type"),
            entity_id=el.get("EntityId"),
        )

    def logic_node(self, e: Entity) -> LogicNode:
        """Parse one ``Entity`` of kind ``logicnodes`` into its ``LogicNode`` model.

        Public counterpart to ``logic_pages()`` for a single already-looked-up node (e.g.
        via ``by_id``), used by the writer (``generate.py``) to load-modify-save a node
        through the shared model instead of raw lxml mutation. ``page_id`` is recovered
        from the node's own path (``.../logicpages/$<page_id>/logicnodes/$<node_id>.xml``),
        the same folder convention ``logic_pages()`` relies on.
        """
        match = _ID.search(PurePosixPath(e.path).parent.parent.name)
        page_id = match.group(1) if match else ""
        return self._node(e, page_id)

    def _node(self, e: Entity, page_id: str) -> LogicNode:
        def ports(tag: str) -> tuple[LogicPort, ...]:
            return tuple(
                self._port(p)
                for box in e.element
                if isinstance(box.tag, str) and _local(box.tag) == tag
                for p in box
                if isinstance(p.tag, str)
            )

        return LogicNode(
            id=e.id,
            page_id=page_id,
            type=e.get("Type", "") or "",
            name=e.get("NodeName") or e.name,
            version=e.get("Version", "") or "",
            file_container_id=e.get("FileContainerId", "") or "",
            x=_int(next((c.text for c in e.element.iter() if _local(str(c.tag)) == "X"), None))
            or 0,
            y=_int(next((c.text for c in e.element.iter() if _local(str(c.tag)) == "Y"), None))
            or 0,
            inputs=ports("Inputs"),
            outputs=ports("Outputs"),
            is_converter=(e.get("IsConverter", "") or "").lower() == "true",
            previous_node=e.get("PreviousNode", "") or "",
            port_name=e.get("PortName", "") or "",
        )

    def logic_graphs(self) -> list[Any]:
        """Generated graph JSON (``applications/*/files/*.bin``), as GPA wrote it for the device."""
        out: list[Any] = []
        for b in self.blobs:
            if "/files/" in b:
                out.extend(json.loads(self._zip.read(b).decode("utf-8-sig")))
        return out

    def logic_roots(self) -> list[Any]:
        """Table-of-contents JSON (``applications/*/roots/*.bin``)."""
        return [
            json.loads(self._zip.read(b).decode("utf-8-sig")) for b in self.blobs if "/roots/" in b
        ]

    def node_packages(self) -> dict[str, dict[str, Any]]:
        """Manifest of every embedded node library, by file-container id."""
        out: dict[str, dict[str, Any]] = {}
        for b in self.blobs:
            if "/logicnodecollection/" not in b:
                continue
            container = _ID.search(b)
            with zipfile.ZipFile(io.BytesIO(self._zip.read(b))) as z:
                manifest = next((n for n in z.namelist() if n.endswith("Manifest.json")), None)
                if manifest and container:
                    out[container.group(1)] = json.loads(z.read(manifest).decode("utf-8-sig"))
        return out

    # -- snapshot ----------------------------------------------------------

    def snapshot(self) -> GpaProject | None:
        """The project as last downloaded to the device (nested ZIP), if present."""
        for b in self.blobs:
            if "/projectzips/" in b:
                return GpaProject(self._zip.read(b), name=f"{self.name}!snapshot")
        return None

    # -- writing -----------------------------------------------------------

    def set_field(self, path: str, key: str, value: str) -> None:
        """Set the text of a simple child element of an entity (created if missing)."""
        entity = self.entities[path]
        child = next(
            (c for c in entity.element if isinstance(c.tag, str) and _local(c.tag) == key), None
        )
        if child is None:
            child = etree.SubElement(entity.element, f"{{{NS}}}{key}")
        child.text = value
        self.entities[path] = entity.model_copy(update={"fields": {**entity.fields, key: value}})
        self._dirty.add(path)

    def set_member(self, path: str, data: bytes) -> None:
        """Replace or add a raw archive member (e.g. a ``.bin`` or ``.assoc`` file)."""
        self._replaced[path] = data
        self._removed.discard(path)

    def remove_member(self, path: str) -> None:
        """Drop an archive member from the written file."""
        self._removed.add(path)
        self._replaced.pop(path, None)

    def _entity_bytes(self, path: str) -> bytes:
        body = etree.tostring(self.entities[path].element, encoding="unicode")
        return ('<?xml version="1.0" encoding="utf-8"?>\n' + body).encode("utf-8")

    def to_bytes(self) -> bytes:
        """Serialize to a ``.gpa`` ZIP. Untouched members are copied byte for byte."""
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as dst:
            for info in self._zip.infolist():
                if info.filename in self._removed:
                    continue
                if info.filename in self._replaced:
                    data = self._replaced[info.filename]
                elif info.filename in self._dirty:
                    data = self._entity_bytes(info.filename)
                else:
                    data = self._zip.read(info)
                new = zipfile.ZipInfo(info.filename, info.date_time)
                new.compress_type = info.compress_type
                new.external_attr = info.external_attr
                dst.writestr(new, data)
            existing = {i.filename for i in self._zip.infolist()}
            for path, data in self._replaced.items():
                if path not in existing:
                    new = zipfile.ZipInfo(path)
                    new.compress_type = zipfile.ZIP_DEFLATED
                    # Python's zipfile defaults a brand-new ZipInfo's external_attr to
                    # 0o600 with NO Unix file-type bits set at all (confirmed: differs
                    # from a real GPA-written entry's 0o100400, a regular file).
                    # BusyBox unzip on a real X1 refused to extract a member missing the
                    # S_IFREG bit with "Access to the path ... is denied" (confirmed on a
                    # real device, 2026-12-10, for a filecontainer's logicnodecollection
                    # member copied in via set_member) -- every brand-new member this
                    # module has ever added was written this way, so this was a silent,
                    # generic bug in every write function here, not specific to one.
                    new.external_attr = (0o100644 << 16) | new.external_attr
                    dst.writestr(new, data)
        return out.getvalue()

    def save(self, path: str) -> None:
        """Write the project to ``path``."""
        Path(path).write_bytes(self.to_bytes())

    def __iter__(self) -> Iterator[Entity]:
        """Iterate over all entities."""
        return iter(self.entities.values())

    def summary(self) -> dict[str, Any]:
        """Return counts and names for a quick overview."""
        proj = self.project
        pages = self.logic_pages()
        return {
            "name": proj.name,
            "version": proj.get("Version"),
            "data_model": proj.get("DataModelVersion"),
            "entities": len(self.entities),
            "assocs": len(self.assocs),
            "group_addresses": len(self.group_addresses()),
            "knx_datapoints": len(self.knx_datapoints()),
            "channel_views": len(self.channel_views()),
            "logic_pages": [
                {"name": p.name, "nodes": len(p.nodes), "connections": len(p.connections)}
                for p in pages
            ],
        }
