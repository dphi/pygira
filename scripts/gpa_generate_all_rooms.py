"""Build the 'W16 Oben - Alle Räume.gpa' file: every room except Wohnzimmer.

Starts from the clean base project and adds the "Erdgeschoss" floor with the rooms Küche, Flur
and Grünes Zimmer, then the lights, blinds and heating functions of Küche, Schlafzimmer,
Badezimmer, Arbeitszimmer, Balkon, Flur and Grünes Zimmer, with KNX bindings taken from the
xknx-editor project. The Wohnzimmer ("Wohnen") functions are NOT generated here; see
scripts/gpa_generate_wohnen_probe.py.

Room-creation gotcha: ``GpaProject.by_id`` only sees entities parsed from the ZIP, so a room
added via ``add_room`` is invisible until the project is re-opened with
``GpaProject(project.to_bytes())``. All new floors/rooms are therefore created first (floor,
re-open, rooms), the project is re-opened once more, and only then are functions added.

Run: uv run python scripts/gpa_generate_all_rooms.py
"""

from __future__ import annotations

from pathlib import Path

from pygira.gpa.generate import SlotBinding, add_function, add_room
from pygira.gpa.reader import GpaProject
from pygira.gpa.templates import BLIND_WITH_POS, DIMMER, HEATING_COOLING_SWITCHABLE, SWITCH

FIRMWARE_DIR = Path(__file__).resolve().parent.parent / "firmware"
BASE_FILE = FIRMWARE_DIR / "W16 Oben (06.12.2026 1635) (06.12.2026 1645) - ohne Passwörter.gpa"
OUT_FILE = FIRMWARE_DIR / "W16 Oben - Alle Räume.gpa"

STANDORTBESTIMMUNG = "f11bf1a6-c323-4fa1-b233-47df3f153bee"
ROOM_SCHLAFZIMMER = "e85bbf4d-e6a8-477b-a7c2-c67bd75167ac"
ROOM_BADEZIMMER = "54fcbb67-bc64-426b-917c-8da8883de7f4"
ROOM_ARBEITSZIMMER = "4d5ad4db-4558-46d0-bb8c-180387f9019c"
ROOM_BALKON = "fafca7e1-4236-4786-9244-f8d785ada13a"
TRADE_LICHT = "9ce7efd9-c3fc-439a-9d38-95fbf2db6019"
TRADE_TEMPERATUR = "ae46d900-ced9-4323-9ed7-30739b27b43d"
TRADE_BESCHATTUNG = "bd668b43-3dba-41c5-b6bb-edbcf35740a1"

DPT_SWITCH = "1.001 DPT_Switch"
DPT_UPDOWN = "1.008 DPT_UpDown"
DPT_STEP = "1.007 DPT_Step"
DPT_DIM = "3.007 DPT_Control_Dimming"
DPT_SCALING = "5.001 DPT_Scaling"
DPT_TEMP = "9.001 DPT_Value_Temp"
DPT_HVAC = "20.102 DPT_HVACMode"


def ga(main: int, mid: int, sub: int) -> int:
    """Encode a KNX group address as GPA's 16-bit integer."""
    return (main << 11) | (mid << 8) | sub


def _switch(project: GpaProject, room: str, name: str, address: int) -> None:
    add_function(
        project,
        SWITCH,
        name=name,
        bindings=[SlotBinding("OnOff", address, DPT_SWITCH)],
        room_id=room,
        trade_id=TRADE_LICHT,
    )


def _dimmer(project: GpaProject, room: str, name: str, onoff: int, shift: int, level: int) -> None:  # noqa: PLR0913, PLR0917
    add_function(
        project,
        DIMMER,
        name=name,
        bindings=[
            SlotBinding("OnOff", onoff, DPT_SWITCH),
            SlotBinding("Shift", shift, DPT_DIM, write_only=True),
            SlotBinding("Brightness", level, DPT_SCALING),
        ],
        room_id=room,
        trade_id=TRADE_LICHT,
    )


def _blind(  # noqa: PLR0913, PLR0917
    project: GpaProject,
    room: str,
    name: str,
    up_down: int,
    step: int,
    position: int | None = None,
) -> None:
    # "Movement" and "Slat-Position" stay unbound (no matching real GA, same as Wohnen).
    bindings = [
        SlotBinding("Up-Down", up_down, DPT_UPDOWN),
        SlotBinding("Step-Up-Down", step, DPT_STEP, write_only=True),
    ]
    if position is not None:
        bindings.append(SlotBinding("Position", position, DPT_SCALING))
    add_function(
        project,
        BLIND_WITH_POS,
        name=name,
        bindings=bindings,
        room_id=room,
        trade_id=TRADE_BESCHATTUNG,
    )


def _heating(project: GpaProject, room: str, name: str, n: int) -> None:
    add_function(
        project,
        HEATING_COOLING_SWITCHABLE,
        name=name,
        bindings=[
            SlotBinding("Set-Point", ga(3, 2, n), DPT_TEMP),
            SlotBinding("Current", ga(3, 1, n), DPT_TEMP),
            SlotBinding("Mode", ga(3, 4, n), DPT_HVAC),
        ],
        room_id=room,
        trade_id=TRADE_TEMPERATUR,
    )


def _create_rooms(project: GpaProject) -> tuple[GpaProject, dict[str, str]]:
    """Create Erdgeschoss + its rooms; return the re-opened project and the new room ids."""
    floor_id = add_room(
        project, parent_id=STANDORTBESTIMMUNG, name="Erdgeschoss", icon_id="137", subtype="Floor"
    )
    project = GpaProject(project.to_bytes())
    rooms = {
        "Küche": add_room(project, parent_id=floor_id, name="Küche", icon_id="22"),
        "Flur": add_room(project, parent_id=floor_id, name="Flur", icon_id="25"),
        "Grünes Zimmer": add_room(project, parent_id=floor_id, name="Grünes Zimmer", icon_id="24"),
    }
    return GpaProject(project.to_bytes()), rooms


def main() -> None:
    """Build and write the all-rooms file."""
    project, rooms = _create_rooms(GpaProject.open(str(BASE_FILE)))

    # Küche
    k = rooms["Küche"]
    _dimmer(project, k, "Küche Deckenlicht", ga(1, 1, 8), ga(1, 2, 7), ga(1, 3, 7))
    _switch(project, k, "Küche Arbeitslicht", ga(1, 1, 9))
    _switch(project, k, "Küche Essplatz", ga(1, 1, 10))
    # No Position GA confirmed for the Küche windows: only Up-Down and Step.
    _blind(project, k, "Küche Fenster 1", ga(2, 1, 7), ga(2, 2, 7))
    _blind(project, k, "Küche Fenster 2", ga(2, 1, 8), ga(2, 2, 8))
    _blind(project, k, "Küche gesamt Bewegen", ga(2, 0, 12), ga(2, 0, 13))
    _heating(project, k, "Küche Heizung", 1)

    # Schlafzimmer
    s = ROOM_SCHLAFZIMMER
    _dimmer(project, s, "Schlafzimmer Deckenlicht", ga(1, 1, 16), ga(1, 2, 13), ga(1, 3, 13))
    _blind(project, s, "Schlafzimmer Fenster 1", ga(2, 1, 14), ga(2, 2, 14), ga(4, 0, 14))
    _heating(project, s, "Schlafzimmer Heizung", 2)

    # Badezimmer
    b = ROOM_BADEZIMMER
    _switch(project, b, "Bad/WC Spiegel", ga(1, 1, 25))
    _switch(project, b, "Bad/WC Deckenlicht", ga(1, 1, 26))
    _blind(project, b, "Bad/WC Fenster", ga(2, 1, 16), ga(2, 2, 16), ga(4, 0, 16))
    _heating(project, b, "Bad/WC Heizung", 4)

    # Arbeitszimmer ("Büro" in xknx)
    a = ROOM_ARBEITSZIMMER
    _dimmer(project, a, "Büro Deckenlicht", ga(1, 1, 34), ga(1, 2, 25), ga(1, 3, 25))
    _switch(project, a, "Büro Arbeitslicht", ga(1, 1, 35))
    _blind(project, a, "Büro Fenster", ga(2, 1, 18), ga(2, 2, 18), ga(4, 0, 18))
    _heating(project, a, "Büro Heizung", 6)

    # Balkon: the Markise has no position/status GA.
    _switch(project, ROOM_BALKON, "Balkon Wandleuchte", ga(1, 1, 33))
    _blind(project, ROOM_BALKON, "Balkon Markise", ga(2, 1, 17), ga(2, 2, 17))

    # Flur: two lights, two blinds
    f = rooms["Flur"]
    _switch(project, f, "Flur Eingang Licht", ga(1, 1, 31))
    _switch(project, f, "Flur Deckenlicht", ga(1, 1, 32))
    _blind(project, f, "Flur Balkontür Jalousie", ga(2, 1, 19), ga(2, 2, 19), ga(4, 0, 19))
    _blind(project, f, "Flur Jalousie 1.1.31", ga(2, 1, 20), ga(2, 2, 20), ga(4, 0, 20))
    _heating(project, f, "Flur Heizung", 5)

    # Grünes Zimmer
    g = rooms["Grünes Zimmer"]
    _switch(project, g, "Grünes Zimmer Strahler", ga(1, 1, 3))
    _dimmer(project, g, "Grünes Zimmer Deckenlicht", ga(1, 1, 17), ga(1, 2, 14), ga(1, 3, 14))
    _switch(project, g, "Grünes Zimmer Bett", ga(1, 1, 18))
    _switch(project, g, "Grünes Zimmer Schreibtisch", ga(1, 1, 19))
    _blind(project, g, "Grünes Zimmer Fenster", ga(2, 1, 3), ga(2, 2, 3), ga(4, 0, 3))
    _heating(project, g, "Grünes Zimmer Heizung", 3)

    OUT_FILE.write_bytes(project.to_bytes())
    print(f"wrote {OUT_FILE} ({OUT_FILE.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
