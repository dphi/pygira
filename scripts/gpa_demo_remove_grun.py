"""Show what ``remove_function`` would do to the hand-built "Grün" function (read-only).

Opens the real base project, reports the "Grün" channelview with its associations and
linked KNX datapoints (BEFORE), removes it from an in-memory copy, and reports the result
(AFTER) plus the ``check_project`` findings before and after. Nothing is written to disk.

Run: uv run python scripts/gpa_demo_remove_grun.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from pygira.gpa.check import Finding, check_project
from pygira.gpa.generate import remove_function
from pygira.gpa.reader import GpaProject

FIRMWARE_DIR = Path(__file__).resolve().parent.parent / "firmware"
BASE_FILE = FIRMWARE_DIR / "W16 Oben (06.12.2026 1635) (06.12.2026 1645) - ohne Passwörter.gpa"
FUNCTION_NAME = "Grün"


def linked_datapoint_ids(project: GpaProject, channelview_id: str) -> set[str]:
    """Find knxdatapoint ids reached via the function's datapointviews (cv2kd), read-only."""
    cv = project.by_id(channelview_id)
    if cv is None:
        return set()
    dpv_ids = {
        e.id
        for e in project.entities.values()
        if e.kind == "datapointviews" and e.parent_path == cv.path.removesuffix(".xml")
    }
    found: set[str] = set()
    for assoc in project.assocs:
        if assoc.type != "cv2kd":
            continue
        ends = {end.category: end.id for end in assoc.ends}
        if ends.get("datapointview") in dpv_ids:
            found.add(ends["knxdatapoint"])
    return found


def print_assocs(project: GpaProject, entity_id: str) -> None:
    """Print every association touching ``entity_id``."""
    assocs = project.assocs_of(entity_id)
    print(f"  associations: {len(assocs)}")
    for a in assocs:
        ends = ", ".join(f"{e.category}={e.id}" for e in a.ends)
        print(f"    {a.type}: {ends}")


def print_findings(label: str, findings: list[Finding]) -> None:
    """Print a findings list."""
    print(f"  {label}: {len(findings)} finding(s)")
    for f in findings:
        print(f"    [{f.level}] {f.rule}: {f.message}")


def main() -> int:
    """Print the BEFORE/AFTER report for removing "Grün"."""
    project = GpaProject.open(str(BASE_FILE))
    matches = [cv for cv in project.channel_views() if cv.name == FUNCTION_NAME]
    if not matches:
        print(f"No channelview named {FUNCTION_NAME!r} in {BASE_FILE.name}")
        return 1
    if len(matches) > 1:
        print(f"{len(matches)} channelviews named {FUNCTION_NAME!r}; using the first")
    grun = matches[0]
    grun_id = grun.id

    print(f"== BEFORE ({BASE_FILE.name}) ==")
    print(f"  name: {grun.name}")
    print(f"  id: {grun_id}")
    print(f"  ChannelTypeUrn: {grun.get('ChannelTypeUrn')}")
    print_assocs(project, grun_id)
    kdp_ids = linked_datapoint_ids(project, grun_id)
    by_id = {k.id: k for k in project.knx_datapoints()}
    print(f"  linked knxdatapoints: {len(kdp_ids)}")
    for kid in sorted(kdp_ids):
        k = by_id.get(kid)
        detail = f"{k.name!r} read={k.read_ga} write={k.write_ga}" if k else "(not parsed)"
        print(f"    {kid} {detail}")
    before_findings = check_project(project)
    print_findings("check_project", before_findings)

    copy = GpaProject(project.to_bytes())
    remove_function(copy, grun_id)
    after = GpaProject(copy.to_bytes())

    print("\n== AFTER (in-memory copy, nothing saved) ==")
    print(f"  by_id(grun_id) is None: {after.by_id(grun_id) is None}")
    remaining = {k.id for k in after.knx_datapoints()}
    gone = kdp_ids - remaining
    print(f"  linked knxdatapoints gone: {len(gone)}/{len(kdp_ids)}")
    print(f"  assocs_of(grun_id) empty: {not after.assocs_of(grun_id)}")
    print(
        f"  channel views: {len(project.channel_views())} -> {len(after.channel_views())}; "
        f"knxdatapoints: {len(by_id)} -> {len(remaining)}"
    )
    after_findings = check_project(after)
    print_findings("check_project", after_findings)

    before_set = {(f.level, f.rule, f.message) for f in before_findings}
    after_set = {(f.level, f.rule, f.message) for f in after_findings}
    print("\n== Findings diff ==")
    print(f"  count: {len(before_findings)} -> {len(after_findings)}")
    print(f"  only before: {sorted(before_set - after_set)}")
    print(f"  only after: {sorted(after_set - before_set)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
