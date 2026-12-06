"""Tests for the 'pygira gpa check' command."""

from __future__ import annotations

from typing import TYPE_CHECKING

from click.testing import CliRunner

from pygira.cli import main
from tests.test_gpa_reader import _build

if TYPE_CHECKING:
    from pathlib import Path


def test_gpa_check_clean_file_exits_zero(tmp_path: Path) -> None:
    gpa_path = tmp_path / "clean.gpa"
    gpa_path.write_bytes(_build())
    result = CliRunner().invoke(main, ["gpa", "check", str(gpa_path)])
    assert result.exit_code == 0
    assert "keine Probleme gefunden" in result.output


def test_gpa_check_json_output_is_a_list(tmp_path: Path) -> None:
    gpa_path = tmp_path / "clean.gpa"
    gpa_path.write_bytes(_build())
    result = CliRunner().invoke(main, ["gpa", "check", str(gpa_path), "--json"])
    assert result.exit_code == 0
    assert result.output.strip().startswith("[")
