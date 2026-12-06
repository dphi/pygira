"""Merge 'Wohnen Probe.gpa' and 'Alle Räume.gpa' into one importable project file.

Both files were generated from the same clean base project (same project id) and only add
new archive members on top of it (confirmed: zero overlap between the two added-member
sets, 2026-12-06). Merging is therefore just: start from the base file, then copy in every
member either derived file added or changed relative to the base.

Run: uv run python scripts/gpa_merge_probe_and_all_rooms.py
"""

from __future__ import annotations

import zipfile
from pathlib import Path

FIRMWARE_DIR = Path(__file__).resolve().parent.parent / "firmware"
BASE_FILE = FIRMWARE_DIR / "W16 Oben (06.12.2026 1635) (06.12.2026 1645) - ohne Passwörter.gpa"
WOHNEN_FILE = FIRMWARE_DIR / "W16 Oben - Wohnen Probe.gpa"
ALL_ROOMS_FILE = FIRMWARE_DIR / "W16 Oben - Alle Räume.gpa"
OUT_FILE = FIRMWARE_DIR / "W16 Oben - Komplett.gpa"


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def main() -> None:
    """Merge the base file with both derived files' added/changed members."""
    base = _members(BASE_FILE)
    wohnen = _members(WOHNEN_FILE)
    all_rooms = _members(ALL_ROOMS_FILE)

    merged = dict(base)
    overlap_changed: list[str] = []
    for name, data in wohnen.items():
        if name in base and base[name] != data:
            overlap_changed.append(f"wohnen:{name}")
        merged[name] = data
    for name, data in all_rooms.items():
        if name in base and base[name] != data:
            overlap_changed.append(f"all_rooms:{name}")
        if name in wohnen and wohnen[name] != data:
            msg = f"conflicting member between the two derived files: {name}"
            raise ValueError(msg)
        merged[name] = data

    if overlap_changed:
        print("changed (not just added) relative to base:", overlap_changed)

    with zipfile.ZipFile(OUT_FILE, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in merged.items():
            out.writestr(name, data)

    print(f"wrote {OUT_FILE} ({OUT_FILE.stat().st_size} bytes, {len(merged)} members)")


if __name__ == "__main__":
    main()
