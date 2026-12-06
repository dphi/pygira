"""Build 'W16 Oben - Komplett.gpa': every room (Wohnzimmer + the other 7) in one pass.

Supersedes the separate gpa_generate_wohnen_probe.py / gpa_generate_all_rooms.py +
gpa_merge_probe_and_all_rooms.py pipeline. That pipeline generated Wohnzimmer and the other
rooms as two independent runs, each starting its own scan of the project's fixed
FunctionTimer pool from the same position - so both runs picked the SAME first N free timer
channels and set their ``Enabled`` field to conflicting values when merged (confirmed
2026-12-06: merging raised a byte-for-byte conflict on 10 FunctionTimer channel files, all
``Enabled=false`` on one side and ``Enabled=true`` on the other). Generating everything
against one shared ``GpaProject`` object avoids this: each ``add_function`` call sees every
``cv2ftc`` link the same object already created, so the pool is allocated without collisions.

Adds all 41 functions (lights, blinds, heating) across Wohnzimmer, Küche, Schlafzimmer,
Badezimmer, Arbeitszimmer, Balkon, Flur and Grünes Zimmer, with KNX bindings taken from the
xknx-editor project. Creates Küche, Flur and Grünes Zimmer directly under the existing
"Obergeschoss" floor (the only rooms that did not already exist as GPA locations); the
other 5 rooms already existed there. All rooms stay on one floor per the user's request
(2026-12-06) -- no separate "Erdgeschoss".

Room-creation gotcha: ``GpaProject.by_id`` only sees entities parsed from the ZIP, so a room
added via ``add_room`` is invisible until the project is re-opened with
``GpaProject(project.to_bytes())``. New rooms are therefore created first, the project is
re-opened, and only then are functions added.

Run: uv run python scripts/gpa_generate_complete.py
"""

from __future__ import annotations

from pathlib import Path

from pygira.gpa.generate import SlotBinding, add_function, add_room
from pygira.gpa.reader import GpaProject
from pygira.gpa.templates import BLIND_WITH_POS, DIMMER, HEATING_COOLING_SWITCHABLE, SWITCH

FIRMWARE_DIR = Path(__file__).resolve().parent.parent / "firmware"
BASE_FILE = FIRMWARE_DIR / "W16 Oben (06.12.2026 1635) (06.12.2026 1645) - ohne Passwörter.gpa"
OUT_FILE = FIRMWARE_DIR / "W16 Oben - Komplett.gpa"

OBERGESCHOSS = "6587bef7-3519-4aba-a2e9-6ef57af85d21"
ROOM_WOHNZIMMER = "abd9be1c-61f5-474e-b9ff-e8b465d7d844"
ROOM_SCHLAFZIMMER = "e85bbf4d-e6a8-477b-a7c2-c67bd75167ac"
ROOM_BADEZIMMER = "54fcbb67-bc64-426b-917c-8da8883de7f4"
ROOM_ARBEITSZIMMER = "4d5ad4db-4558-46d0-bb8c-180387f9019c"
ROOM_BALKON = "fafca7e1-4236-4786-9244-f8d785ada13a"
TRADE_LICHT = "9ce7efd9-c3fc-439a-9d38-95fbf2db6019"
TRADE_SCHALTEN = "286d86db-fe80-4227-995c-bdbf2a25271e"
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


def _switch(  # noqa: PLR0913, PLR0917
    project: GpaProject,
    room: str,
    name: str,
    address: int,
    trade: str = TRADE_LICHT,
    status_ga: int | None = None,
) -> None:
    add_function(
        project,
        SWITCH,
        name=name,
        bindings=[SlotBinding("OnOff", address, DPT_SWITCH, status_ga=status_ga)],
        room_id=room,
        trade_id=trade,
    )


def _dimmer(  # noqa: PLR0913, PLR0917
    project: GpaProject,
    room: str,
    name: str,
    onoff: int,
    shift: int,
    level: int,
    *,
    onoff_status: int | None = None,
    level_status: int | None = None,
) -> None:
    add_function(
        project,
        DIMMER,
        name=name,
        bindings=[
            SlotBinding("OnOff", onoff, DPT_SWITCH, status_ga=onoff_status),
            SlotBinding("Shift", shift, DPT_DIM, write_only=True),
            SlotBinding("Brightness", level, DPT_SCALING, status_ga=level_status),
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
    # "Movement" and "Slat-Position" stay unbound everywhere: the xknx project only has
    # "Status oben"/"Status unten" (end-position reached) and "Status Position" (percent),
    # none of which is a true movement-in-progress flag.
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
    """Create Küche/Flur/Grünes Zimmer under the existing Obergeschoss floor.

    All rooms live under one floor ("Obergeschoss") per the user's request (2026-12-06):
    no separate "Erdgeschoss" floor, Küche/Flur/Grünes Zimmer are filed next to Wohnzimmer,
    Schlafzimmer, Badezimmer, Arbeitszimmer and Balkon, which already exist there.
    """
    rooms = {
        "Küche": add_room(project, parent_id=OBERGESCHOSS, name="Küche", icon_id="22"),
        "Flur": add_room(project, parent_id=OBERGESCHOSS, name="Flur", icon_id="25"),
        "Grünes Zimmer": add_room(
            project, parent_id=OBERGESCHOSS, name="Grünes Zimmer", icon_id="24"
        ),
    }
    return GpaProject(project.to_bytes()), rooms


def _add_wohnzimmer(project: GpaProject) -> None:
    w = ROOM_WOHNZIMMER
    _switch(project, w, "Wohnen Licht Raumschaltung", ga(1, 0, 10))
    # Status GAs confirmed real and linked via project_get_ga_assignments (2026-12-06):
    # Wohnen Steckdose has a status GA (1/4/2) but it was not checked for a device link in
    # this pass, so it stays unbound; Esstisch/Lichterkette's OnOff+Brightness status GAs
    # (1/4/0, 1/3/0, 1/4/1) are confirmed linked with Read already enabled on the device.
    _switch(project, w, "Wohnen Steckdose", ga(1, 1, 2), trade=TRADE_SCHALTEN)
    # Esstisch/Lichterkette have an unused dim GA each, so they get Dimmer instead of Switch.
    _dimmer(
        project,
        w,
        "Wohnen Esstisch",
        ga(1, 1, 0),
        ga(1, 2, 0),
        ga(1, 3, 0),
        onoff_status=ga(1, 4, 0),
    )
    _dimmer(
        project,
        w,
        "Wohnen Lichterkette",
        ga(1, 1, 1),
        ga(1, 2, 1),
        ga(1, 3, 1),
        onoff_status=ga(1, 4, 1),
    )
    _blind(project, w, "Wohnen Fenster 1", ga(2, 1, 0), ga(2, 2, 0), ga(2, 5, 0))
    _blind(project, w, "Wohnen Fenster 2", ga(2, 1, 1), ga(2, 2, 1), ga(2, 5, 1))
    _blind(project, w, "Wohnen Fenster 3", ga(2, 1, 2), ga(2, 2, 2), ga(2, 5, 2))
    _blind(project, w, "Wohnen Fenster 4", ga(2, 1, 4), ga(2, 2, 4), ga(2, 5, 4))
    _blind(project, w, "Wohnen Gesamt Bewegen", ga(2, 0, 10), ga(2, 0, 11))
    _heating(project, w, "Wohnen Heizung", 0)


def _add_other_rooms(project: GpaProject, rooms: dict[str, str]) -> None:
    k = rooms["Küche"]
    # Küche Deckenlicht's OnOff (1/1/8) and its own Status (1/4/8) have no device link yet
    # (confirmed 2026-12-06), so no onoff_status; Brightness (1/3/7) is confirmed linked.
    _dimmer(project, k, "Küche Deckenlicht", ga(1, 1, 8), ga(1, 2, 7), ga(1, 3, 7))
    _switch(project, k, "Küche Arbeitslicht", ga(1, 1, 9))
    _switch(project, k, "Küche Essplatz", ga(1, 1, 10))
    _blind(project, k, "Küche Fenster 1", ga(2, 1, 7), ga(2, 2, 7))
    _blind(project, k, "Küche Fenster 2", ga(2, 1, 8), ga(2, 2, 8))
    _blind(project, k, "Küche gesamt Bewegen", ga(2, 0, 12), ga(2, 0, 13))
    _heating(project, k, "Küche Heizung", 1)

    s = ROOM_SCHLAFZIMMER
    # Brightness itself (1/3/13) is confirmed linked and readable, same GA for read+write
    # (the default ReadGroupAddress), so no separate level_status is needed here.
    _dimmer(
        project,
        s,
        "Schlafzimmer Deckenlicht",
        ga(1, 1, 16),
        ga(1, 2, 13),
        ga(1, 3, 13),
        onoff_status=ga(1, 4, 16),
    )
    _blind(project, s, "Schlafzimmer Fenster 1", ga(2, 1, 14), ga(2, 2, 14), ga(4, 0, 14))
    _heating(project, s, "Schlafzimmer Heizung", 2)

    b = ROOM_BADEZIMMER
    _switch(project, b, "Bad/WC Spiegel", ga(1, 1, 25))
    _switch(project, b, "Bad/WC Deckenlicht", ga(1, 1, 26))
    _blind(project, b, "Bad/WC Fenster", ga(2, 1, 16), ga(2, 2, 16), ga(4, 0, 16))
    _heating(project, b, "Bad/WC Heizung", 4)

    a = ROOM_ARBEITSZIMMER
    # Büro Deckenlicht's OnOff status (1/4/34) is confirmed linked; its Brightness (1/3/25)
    # has no device link, so it stays at the default (no separate status, no read enabled
    # beyond the write GA itself since that GA is also unconfirmed as readable).
    _dimmer(
        project,
        a,
        "Büro Deckenlicht",
        ga(1, 1, 34),
        ga(1, 2, 25),
        ga(1, 3, 25),
        onoff_status=ga(1, 4, 34),
    )
    _switch(project, a, "Büro Arbeitslicht", ga(1, 1, 35))
    _blind(project, a, "Büro Fenster", ga(2, 1, 18), ga(2, 2, 18), ga(4, 0, 18))
    _heating(project, a, "Büro Heizung", 6)

    _switch(project, ROOM_BALKON, "Balkon Wandleuchte", ga(1, 1, 33))
    _blind(project, ROOM_BALKON, "Balkon Markise", ga(2, 1, 17), ga(2, 2, 17))

    # Flur Eingang Licht (1/4/31) and Flur Deckenlicht (1/4/32) status GAs confirmed linked.
    f = rooms["Flur"]
    _switch(project, f, "Flur Eingang Licht", ga(1, 1, 31), status_ga=ga(1, 4, 31))
    _switch(project, f, "Flur Deckenlicht", ga(1, 1, 32), status_ga=ga(1, 4, 32))
    _blind(project, f, "Flur Balkontür Jalousie", ga(2, 1, 19), ga(2, 2, 19), ga(4, 0, 19))
    _blind(project, f, "Flur Jalousie 1.1.31", ga(2, 1, 20), ga(2, 2, 20), ga(4, 0, 20))
    _heating(project, f, "Flur Heizung", 5)

    # Grünes Zimmer Strahler status (1/4/3) and Deckenlicht OnOff+Brightness status
    # (1/4/17, 1/3/14) confirmed linked; Bett/Schreibtisch have no status GA link.
    g = rooms["Grünes Zimmer"]
    _switch(project, g, "Grünes Zimmer Strahler", ga(1, 1, 3), status_ga=ga(1, 4, 3))
    _dimmer(
        project,
        g,
        "Grünes Zimmer Deckenlicht",
        ga(1, 1, 17),
        ga(1, 2, 14),
        ga(1, 3, 14),
        onoff_status=ga(1, 4, 17),
    )
    _switch(project, g, "Grünes Zimmer Bett", ga(1, 1, 18))
    _switch(project, g, "Grünes Zimmer Schreibtisch", ga(1, 1, 19))
    _blind(project, g, "Grünes Zimmer Fenster", ga(2, 1, 3), ga(2, 2, 3), ga(4, 0, 3))
    _heating(project, g, "Grünes Zimmer Heizung", 3)


def main() -> None:
    """Build and write the complete file in one pass."""
    project, rooms = _create_rooms(GpaProject.open(str(BASE_FILE)))
    _add_wohnzimmer(project)
    _add_other_rooms(project, rooms)
    OUT_FILE.write_bytes(project.to_bytes())
    print(f"wrote {OUT_FILE} ({OUT_FILE.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
