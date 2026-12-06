"""GPA (Gira Project Assistant) project file commands.

``check`` mirrors GPA's own toolbar "Prüfung" button, which runs the project through
``ProjectIntegrityService``/``LogicEditorValidator`` (and related validators) and shows a
badge with the open issue count (e.g. "Prüfung (2)"); see ``pygira.gpa.check.check_project``
for which rules are ported and their GPA source classes.
"""

from __future__ import annotations

import json
from pathlib import Path

import click

from pygira.context import console
from pygira.gpa.check import check_project
from pygira.gpa.reader import GpaProject


@click.command("check")
@click.argument("gpa_file", type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--json", "as_json", is_flag=True, help="Print findings as a JSON array instead of text"
)
@click.option(
    "--fail-on-warning",
    is_flag=True,
    help="Exit non-zero on a warning too, not only an error (default: errors only)",
)
def check(gpa_file: str, as_json: bool, fail_on_warning: bool) -> None:
    """Run GPA's project checks against a .gpa file ("Prüfung" button equivalent).

    Exits 0 when clean, 1 when at least one error is found (or one warning, with
    --fail-on-warning), matching GPA's own toolbar badge semantics.
    """
    project = GpaProject.open(gpa_file)
    findings = check_project(project)

    if as_json:
        console.print_json(
            json.dumps(
                [f.model_dump() for f in findings],
                ensure_ascii=False,
            )
        )
    else:
        name = Path(gpa_file).name
        if not findings:
            console.print(f"Prüfung: {name} — keine Probleme gefunden")
        else:
            console.print(f"Prüfung ({len(findings)}): {name}")
            for finding in findings:
                location = (
                    f" [{finding.page}/{finding.node}]" if finding.page or finding.node else ""
                )
                console.print(f"  {finding.level.upper()}: {finding.message}{location}")
                if finding.gpa_class:
                    console.print(f"    ({finding.gpa_class}, rule={finding.rule})")

    errors = [f for f in findings if f.level == "error"]
    warnings = [f for f in findings if f.level == "warning"]
    if errors or (fail_on_warning and warnings):
        raise SystemExit(1)


def register(main: click.Group) -> None:
    """Register GPA project file commands under a 'gpa' group."""

    @click.group("gpa")
    def gpa_group() -> None:
        """Work with Gira Project Assistant (.gpa) project files."""

    gpa_group.add_command(check)
    main.add_command(gpa_group)
