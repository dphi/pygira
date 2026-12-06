"""Fix the pre-existing 'Ausgang' logic node that blocks commissioning.

Not related to the generated functions: this 'Ausgang' (DatapointAction) node existed in the
original project (Author "Bernd") before any of our work, on the 'Logikblatt' page, wired
Telegrammgenerator -> Sonnenstand -> Ausgang. Its 'datapoint' input parameter has an empty
EntityId ('---' in the GPA UI), which ProjectIntegrityService flags
('logic.port-null', "Parameter 'datapoint' of 'Ausgang' has no value") and which blocks
actual commissioning outright (confirmed from a real GPA 6.1.2 log, 2026-12-06):
"quitting commissioning because of error: ... Parameter 'Datenpunkt' vom Baustein 'Ausgang'
ist nicht initialisiert."

Fix: create a KnxDataPoint for "Tag-Nacht" (group address 9/0/6, DPST-1-24) under the
project's KnxGaChannel, and set the Ausgang node's 'datapoint' parameter EntityId to point
at it. This GA was chosen by reading the logic graph itself (Sonnenstand's output port is
literally named "Nacht", feeding straight into Ausgang), not guessed from the node's name
alone - confirmed via xknx-editor that 9/0/6 "Tag-Nacht" (DPST-1-24, binary) has five real
device com-objects already sending on it ("Day/Night toggle"), 2026-12-06.

Run: uv run python scripts/gpa_fix_ausgang_node.py <path-to-gpa-file>
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

from lxml import etree

from pygira.gpa.generate import _entity_xml  # noqa: PLC2701 - reusing the module's own helper
from pygira.gpa.reader import GpaProject
from pygira.gpa.templates import VALUE_TYPE_URNS

AUSGANG_NODE_ID = "89842352-e2b1-4f5b-b302-a79cdb374b3a"
TAG_NACHT_GA = 18438  # 9/0/6: (9 << 11) | (0 << 8) | 6


def main() -> None:
    """Create the Dämmerungsschalter datapoint and wire it into the Ausgang node."""
    if len(sys.argv) != 2:  # noqa: PLR2004
        print(f"usage: {sys.argv[0]} <path-to-gpa-file>")
        raise SystemExit(1)
    path = Path(sys.argv[1])
    project = GpaProject.open(str(path))

    ga_channel = next(
        e
        for e in project.entities.values()
        if e.kind == "channels"
        and e.get("ChannelTypeUrn") == "de.gira.schema.channels.KnxGaChannel"
    )
    ga_channel_path = ga_channel.path.removesuffix(".xml")

    # DPST-1-24 ("Day/Night") has no specific GPA datapoint type in VALUE_TYPE_URNS; GPA
    # models an arbitrary 1-bit value generically as Binary, so that is used here rather
    # than guessing a more specific type that may not exist.
    value_type_urn, value_subtype_urn = VALUE_TYPE_URNS["de.gira.schema.datapoints.Binary"]
    kdp_id = str(uuid.uuid4())
    kdp_path = f"{ga_channel_path}/knxdatapoints/${kdp_id}"
    project.set_member(
        f"{kdp_path}.xml",
        _entity_xml(
            "KnxDataPoint",
            kdp_id,
            "Tag-Nacht",
            {
                "LogicalName": "TagNacht",
                "Enabled": "true",
                "Visible": "true",
                "ValueTypeUrn": value_type_urn,
                "ValueSubTypeUrn": value_subtype_urn,
                "DataPointTypeUrn": "de.gira.schema.datapoints.Binary",
                # The GPA 'Ausgang' (DatapointAction) block's own description says it
                # "sends a value to a datapoint" -- it writes, it does not consume an
                # existing bus value, so this is write-only like a command slot.
                "ReadOperation": "false",
                "WriteOperation": "true",
                "EventOperation": "false",
                "ReadGroupAddress": "",
                "WriteGroupAddress": str(TAG_NACHT_GA),
                "DataTypeKnx": "1.024",
                "DataTypeKnxString": "1.024 DPT_DayNight",
                "SaveValue": "false",
                "DefaultValueInit": "none",
                "PermitReadFromBus": "false",
            },
        ),
    )

    node = project.by_id(AUSGANG_NODE_ID)
    if node is None:
        msg = f"Ausgang node {AUSGANG_NODE_ID} not found in {path}"
        raise ValueError(msg)
    param = next(
        p
        for p in node.element.iter()
        if isinstance(p.tag, str) and p.tag.endswith("}Parameter") and p.get("Name") == "datapoint"
    )
    param.set("EntityId", kdp_id)
    body = etree.tostring(node.element, encoding="unicode")
    project.set_member(
        node.path, ('<?xml version="1.0" encoding="utf-8"?>\n' + body).encode("utf-8")
    )

    project.save(str(path))
    print(f"created KnxDataPoint {kdp_id} (Tag-Nacht, 9/0/6) and wired it into Ausgang")
    print(f"saved {path}")


if __name__ == "__main__":
    main()
