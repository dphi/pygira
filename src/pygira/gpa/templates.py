"""Channel templates: the fixed shape of a GPA channel type.

Each template lists the channel's datapoint slots (name, GPA datapoint type URN, KNX DPT and
GPA KNX ``DataTypeKnxString``) in the order GPA itself uses them (confirmed by reading real
``channelviews``/``knxdatapoints`` entries in a GPA 6.1 project, see
``docs/gpa-source-analysis.md``). A slot left unmapped (no group address given) is simply
omitted — ``BlindWithPos``'s ``AssignmentType="Datapoint"`` lets any subset of its slots be set.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

# datapointTypeUrn -> (valueTypeUrn, subtypeUrn), read from GPA 6.1's GPA/definitions.xml
# <dataPoints> section (firmware package shipped inside the .gpa, 2026-12-06). GPA's
# ProjectIntegrityService rejects a KnxDataPoint whose ValueTypeUrn is empty, so every
# datapoint type this module can produce must resolve here.
VALUE_TYPE_URNS: dict[str, tuple[str, str]] = {
    "de.gira.schema.datapoints.Binary": (
        "de.gira.schema.valuetypes.Binary",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Float": (
        "de.gira.schema.valuetypes.Float",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Integer": (
        "de.gira.schema.valuetypes.Integer",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Int64": (
        "de.gira.schema.valuetypes.Int64",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Byte": (
        "de.gira.schema.valuetypes.Byte",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Word": (
        "de.gira.schema.valuetypes.Word",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.DWord": (
        "de.gira.schema.valuetypes.DWord",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.QWord": (
        "de.gira.schema.valuetypes.QWord",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.String": (
        "de.gira.schema.valuetypes.String",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Date": (
        "de.gira.schema.valuetypes.Date",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Time": (
        "de.gira.schema.valuetypes.Time",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.DateTime": (
        "de.gira.schema.valuetypes.DateTime",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.TimeSpan": (
        "de.gira.schema.valuetypes.TimeSpan",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.DayTime": (
        "de.gira.schema.valuetypes.DayTime",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.ObjectId": (
        "de.gira.schema.valuetypes.ObjectId",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Bool": (
        "de.gira.schema.valuetypes.Binary",
        "de.gira.schema.subtypes.Bool",
    ),
    "de.gira.schema.datapoints.Switch": (
        "de.gira.schema.valuetypes.Binary",
        "de.gira.schema.subtypes.Switch",
    ),
    "de.gira.schema.datapoints.UpDown": (
        "de.gira.schema.valuetypes.Binary",
        "de.gira.schema.subtypes.UpDown",
    ),
    "de.gira.schema.datapoints.Trigger": (
        "de.gira.schema.valuetypes.Binary",
        "de.gira.schema.subtypes.Trigger",
    ),
    "de.gira.schema.datapoints.StopStart": (
        "de.gira.schema.valuetypes.Binary",
        "de.gira.schema.subtypes.StopStart",
    ),
    "de.gira.schema.datapoints.OpenClose": (
        "de.gira.schema.valuetypes.Binary",
        "de.gira.schema.subtypes.OpenClose",
    ),
    "de.gira.schema.datapoints.Percent": (
        "de.gira.schema.valuetypes.Float",
        "de.gira.schema.subtypes.Percent",
    ),
    "de.gira.schema.datapoints.Percentage": (
        "de.gira.schema.valuetypes.Float",
        "de.gira.schema.subtypes.Percentage",
    ),
    "de.gira.schema.datapoints.Temperature": (
        "de.gira.schema.valuetypes.Float",
        "de.gira.schema.subtypes.Temperature",
    ),
    "de.gira.schema.datapoints.Degree": (
        "de.gira.schema.valuetypes.Float",
        "de.gira.schema.subtypes.Degree",
    ),
    "de.gira.schema.datapoints.Lux": (
        "de.gira.schema.valuetypes.Float",
        "de.gira.schema.subtypes.Lux",
    ),
    "de.gira.schema.datapoints.Enumeration": (
        "de.gira.schema.valuetypes.Integer",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.BitField": (
        "de.gira.schema.valuetypes.Integer",
        "de.gira.schema.subtypes.Generic",
    ),
    "de.gira.schema.datapoints.Scene": (
        "de.gira.schema.valuetypes.Integer",
        "de.gira.schema.subtypes.Scene",
    ),
    "de.gira.schema.datapoints.Ascii": (
        "de.gira.schema.valuetypes.String",
        "de.gira.schema.subtypes.Ascii",
    ),
    "de.gira.schema.datapoints.Iso88591": (
        "de.gira.schema.valuetypes.String",
        "de.gira.schema.subtypes.Iso88591",
    ),
    "de.gira.schema.datapoints.Utf8": (
        "de.gira.schema.valuetypes.String",
        "de.gira.schema.subtypes.Utf8",
    ),
    "de.gira.schema.datapoints.Uri": (
        "de.gira.schema.valuetypes.String",
        "de.gira.schema.subtypes.Uri",
    ),
    "de.gira.schema.datapoints.Xml": (
        "de.gira.schema.valuetypes.String",
        "de.gira.schema.subtypes.Xml",
    ),
    "de.gira.schema.datapoints.Json": (
        "de.gira.schema.valuetypes.String",
        "de.gira.schema.subtypes.Json",
    ),
}


class SlotSpec(BaseModel):
    """One datapoint slot of a channel type."""

    model_config = ConfigDict(frozen=True)

    name: str
    datapoint_type_urn: str


class ChannelTemplate(BaseModel):
    """A GPA channel type: its URN, function URN, icon and ordered slots.

    ``icon_id`` is GPA's numeric ``ChannelView.IconId`` for this channel type (read from real
    ``channelviews`` in a GPA 6.1 project, 2026-12-06: Switch=1, BlindWithPos=7,
    HeatingCoolingSwitchable=14). A generated function left at the wrong icon still imports and
    links correctly, but shows the wrong symbol (e.g. a light bulb on a blind) in the UI.
    """

    model_config = ConfigDict(frozen=True)

    channel_type_urn: str
    function_urn: str
    full_name: str
    icon_id: str
    slots: tuple[SlotSpec, ...]

    def slot(self, name: str) -> SlotSpec | None:
        """Return the slot called ``name``, if this template has one."""
        return next((s for s in self.slots if s.name == name), None)


SWITCH = ChannelTemplate(
    channel_type_urn="de.gira.schema.channels.Switch",
    function_urn="de.gira.schema.functions.Switch",
    full_name="Switched light",
    icon_id="1",
    slots=(SlotSpec(name="OnOff", datapoint_type_urn="de.gira.schema.datapoints.Switch"),),
)

BLIND_WITH_POS = ChannelTemplate(
    channel_type_urn="de.gira.schema.channels.BlindWithPos",
    function_urn="de.gira.schema.functions.Covering",
    full_name="Shutter and blind",
    icon_id="7",
    slots=(
        SlotSpec(name="Step-Up-Down", datapoint_type_urn="de.gira.schema.datapoints.UpDown"),
        SlotSpec(name="Up-Down", datapoint_type_urn="de.gira.schema.datapoints.UpDown"),
        SlotSpec(name="Movement", datapoint_type_urn="de.gira.schema.datapoints.Binary"),
        SlotSpec(name="Position", datapoint_type_urn="de.gira.schema.datapoints.Percent"),
        SlotSpec(name="Slat-Position", datapoint_type_urn="de.gira.schema.datapoints.Percent"),
    ),
)

HEATING_COOLING_SWITCHABLE = ChannelTemplate(
    channel_type_urn="de.gira.schema.channels.KNX.HeatingCoolingSwitchable",
    function_urn="de.gira.schema.functions.Heating",
    full_name="Heating/cooling, switching",
    icon_id="14",
    slots=(
        SlotSpec(name="Set-Point", datapoint_type_urn="de.gira.schema.datapoints.Temperature"),
        SlotSpec(name="Mode", datapoint_type_urn="de.gira.schema.datapoints.Byte"),
        SlotSpec(name="Status", datapoint_type_urn="de.gira.schema.datapoints.Byte"),
        SlotSpec(name="Presence", datapoint_type_urn="de.gira.schema.datapoints.Binary"),
        SlotSpec(name="Heating", datapoint_type_urn="de.gira.schema.datapoints.Binary"),
        SlotSpec(name="Cooling", datapoint_type_urn="de.gira.schema.datapoints.Binary"),
        SlotSpec(name="Heat-Cool", datapoint_type_urn="de.gira.schema.datapoints.Bool"),
        SlotSpec(name="OnOff", datapoint_type_urn="de.gira.schema.datapoints.Bool"),
        SlotSpec(name="Current", datapoint_type_urn="de.gira.schema.datapoints.Temperature"),
    ),
)

DIMMER = ChannelTemplate(
    channel_type_urn="de.gira.schema.channels.KNX.Dimmer",
    function_urn="de.gira.schema.functions.KNX.Light",
    full_name="Dimmer",
    icon_id="1",
    slots=(
        SlotSpec(name="OnOff", datapoint_type_urn="de.gira.schema.datapoints.Switch"),
        SlotSpec(name="Shift", datapoint_type_urn="de.gira.schema.datapoints.Percentage"),
        SlotSpec(name="Brightness", datapoint_type_urn="de.gira.schema.datapoints.Percent"),
    ),
)

TEMPERATURE = ChannelTemplate(
    channel_type_urn="de.gira.schema.channels.Temperature",
    function_urn="de.gira.schema.functions.Temperature",
    full_name="Temperature sensor",
    icon_id="14",
    slots=(
        SlotSpec(name="Temperature", datapoint_type_urn="de.gira.schema.datapoints.Temperature"),
    ),
)

TEMPLATES = {
    t.channel_type_urn: t
    for t in (SWITCH, BLIND_WITH_POS, HEATING_COOLING_SWITCHABLE, TEMPERATURE, DIMMER)
}

__all__ = [
    "BLIND_WITH_POS",
    "DIMMER",
    "HEATING_COOLING_SWITCHABLE",
    "SWITCH",
    "TEMPERATURE",
    "TEMPLATES",
    "ChannelTemplate",
    "SlotSpec",
]
