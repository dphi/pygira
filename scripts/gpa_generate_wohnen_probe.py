"""Regenerate the 'W16 Oben - Wohnen Probe.gpa' test file from the clean base project.

Adds the 10 "Wohnen" functions (lights, blinds, heating) with KNX bindings taken from the
xknx-editor project, including the room (Wohnzimmer) and trade (Licht/Beschattung/Temperatur)
links GPA needs to show a function anywhere in "Gebäude und Geräte" (see generate.py's module
docstring for why these are required).

Run: uv run python scripts/gpa_generate_wohnen_probe.py
"""

from __future__ import annotations

from pathlib import Path

from pygira.gpa.generate import SlotBinding, add_function
from pygira.gpa.reader import GpaProject
from pygira.gpa.templates import BLIND_WITH_POS, DIMMER, HEATING_COOLING_SWITCHABLE, SWITCH

FIRMWARE_DIR = Path(__file__).resolve().parent.parent / "firmware"
BASE_FILE = FIRMWARE_DIR / "W16 Oben (06.12.2026 1635) (06.12.2026 1645) - ohne Passwörter.gpa"
OUT_FILE = FIRMWARE_DIR / "W16 Oben - Wohnen Probe.gpa"

ROOM_WOHNZIMMER = "abd9be1c-61f5-474e-b9ff-e8b465d7d844"
TRADE_LICHT = "9ce7efd9-c3fc-439a-9d38-95fbf2db6019"
TRADE_SCHALTEN = "286d86db-fe80-4227-995c-bdbf2a25271e"
TRADE_TEMPERATUR = "ae46d900-ced9-4323-9ed7-30739b27b43d"
TRADE_BESCHATTUNG = "bd668b43-3dba-41c5-b6bb-edbcf35740a1"


def ga(main: int, mid: int, sub: int) -> int:
    """Encode a KNX group address as GPA's 16-bit integer."""
    return (main << 11) | (mid << 8) | sub


def main() -> None:
    """Build and write the Wohnen probe file."""
    project = GpaProject.open(str(BASE_FILE))

    switches = [
        ("Wohnen Licht Raumschaltung", ga(1, 0, 10), TRADE_LICHT),
        ("Wohnen Steckdose", ga(1, 1, 2), TRADE_SCHALTEN),
    ]
    for name, address, trade_id in switches:
        add_function(
            project,
            SWITCH,
            name=name,
            bindings=[SlotBinding("OnOff", address, "1.001 DPT_Switch")],
            room_id=ROOM_WOHNZIMMER,
            trade_id=trade_id,
        )

    # Esstisch and Lichterkette have an unused dim GA each (1/2/0, 1/2/1), so they get the
    # Dimmer channel instead of a plain Switch (per the project's rule: offer dimming where
    # the GA exists, confirmed against a real GPA 6.1.2 'Dimmer' channelview, 2026-12-06 -
    # slots OnOff/Switch, Shift/Percentage (dim step), Brightness/Percent (absolute value)).
    dimmers = [
        ("Wohnen Esstisch", ga(1, 1, 0), ga(1, 2, 0), ga(1, 3, 0)),
        ("Wohnen Lichterkette", ga(1, 1, 1), ga(1, 2, 1), ga(1, 3, 1)),
    ]
    for name, onoff, shift, brightness in dimmers:
        add_function(
            project,
            DIMMER,
            name=name,
            bindings=[
                SlotBinding("OnOff", onoff, "1.001 DPT_Switch"),
                SlotBinding("Shift", shift, "3.007 DPT_Control_Dimming", write_only=True),
                SlotBinding("Brightness", brightness, "5.001 DPT_Scaling"),
            ],
            room_id=ROOM_WOHNZIMMER,
            trade_id=TRADE_LICHT,
        )

    # "Movement" (Antriebsbewegung - Status) is left unbound: the xknx project only has
    # "Status oben"/"Status unten" (end-position reached) and "Status Position" (percent),
    # none of which is a true movement-in-progress flag; binding one of those to Movement
    # would show the wrong state in GPA. Revisit if a real movement GA is added later.
    blinds = [
        ("Wohnen Fenster 1", ga(2, 1, 0), ga(2, 2, 0), ga(2, 5, 0)),
        ("Wohnen Fenster 2", ga(2, 1, 1), ga(2, 2, 1), ga(2, 5, 1)),
        ("Wohnen Fenster 3", ga(2, 1, 2), ga(2, 2, 2), ga(2, 5, 2)),
        ("Wohnen Fenster 4", ga(2, 1, 4), ga(2, 2, 4), ga(2, 5, 4)),
    ]
    for name, up_down, step, position in blinds:
        add_function(
            project,
            BLIND_WITH_POS,
            name=name,
            bindings=[
                SlotBinding("Up-Down", up_down, "1.008 DPT_UpDown"),
                SlotBinding("Step-Up-Down", step, "1.007 DPT_Step", write_only=True),
                SlotBinding("Position", position, "5.001 DPT_Scaling"),
            ],
            room_id=ROOM_WOHNZIMMER,
            trade_id=TRADE_BESCHATTUNG,
        )

    add_function(
        project,
        BLIND_WITH_POS,
        name="Wohnen Gesamt Bewegen",
        bindings=[
            SlotBinding("Up-Down", ga(2, 0, 10), "1.008 DPT_UpDown"),
            SlotBinding("Step-Up-Down", ga(2, 0, 11), "1.007 DPT_Step", write_only=True),
        ],
        room_id=ROOM_WOHNZIMMER,
        trade_id=TRADE_BESCHATTUNG,
    )

    add_function(
        project,
        HEATING_COOLING_SWITCHABLE,
        name="Wohnen Heizung",
        bindings=[
            SlotBinding("Set-Point", ga(3, 2, 0), "9.001 DPT_Value_Temp"),
            SlotBinding("Current", ga(3, 1, 0), "9.001 DPT_Value_Temp"),
            SlotBinding("Mode", ga(3, 4, 0), "20.102 DPT_HVACMode"),
        ],
        room_id=ROOM_WOHNZIMMER,
        trade_id=TRADE_TEMPERATUR,
    )

    OUT_FILE.write_bytes(project.to_bytes())
    print(f"wrote {OUT_FILE} ({OUT_FILE.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
