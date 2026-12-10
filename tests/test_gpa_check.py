# ruff: noqa: E501
from __future__ import annotations

import re
from pathlib import Path

import pytest

from pygira.gpa import GpaProject, check_project, load_catalog
from pygira.gpa.check import is_assignable
from tests.test_gpa_reader import PAGE, _build, _xml


def _rules(project: GpaProject) -> set[str]:
    return {f.rule for f in check_project(project)}


def test_catalog_contains_known_nodes() -> None:
    cat = load_catalog()
    clock = cat.get("LogicModule.Nodes.ClockGenerator")
    assert clock is not None
    names = {p.name: p for p in clock.ports}
    assert names["Output"].kind == "output"
    assert names["Cycle"].kind == "parameter"
    solar = cat.get("LogicModule.Nodes.SolarAltitude")
    assert solar is not None
    assert solar.port("Elevation") is not None  # property is Height, XML name is Elevation
    gate = cat.get("LogicModule.Nodes.AndGate")
    assert gate is not None
    assert gate.port("Input3") is not None  # numbered list port


def test_assignable_follows_gpa_hierarchy() -> None:
    assert is_assignable("TEMPERATURE", "FLOAT") is True
    assert is_assignable("FLOAT", "TEMPERATURE") is False
    assert is_assignable("BINARY", "ANY") is True
    assert is_assignable("MyEnum", "ANY") is None


def test_clean_fixture_has_no_errors() -> None:
    findings = check_project(GpaProject(_build()))
    assert not [f for f in findings if f.level == "error"]


def test_cycle_is_error() -> None:
    p = GpaProject(_build())
    p.set_member(
        f"{PAGE}/logicconnections/$dddddddd-dddd-dddd-dddd-dddddddddddd.xml",
        _xml(
            "LogicConnection",
            "dddddddd-dddd-dddd-dddd-dddddddddddd",
            "c2",
            "<conf:From>bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb</conf:From><conf:To>aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa</conf:To>"
            "<conf:FromName>Output</conf:FromName><conf:ToName>Output</conf:ToName>",
        ).encode(),
    )
    assert "logic.cycle" in _rules(GpaProject(p.to_bytes()))


def test_wired_converter_without_previous_node_is_error() -> None:
    """GPA hides converter nodes, so a wire to an unattached one blocks the sheet."""
    p = GpaProject(_build())
    path = f"{PAGE}/logicnodes/$aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa.xml"
    xml = p.read_bytes(path).decode()
    xml = re.sub(r"<conf:IsConverter>\w*", "<conf:IsConverter>True", xml)
    assert "<conf:IsConverter>True" in xml
    p.set_member(path, xml.encode())
    assert "logic.converter-unattached" in _rules(GpaProject(p.to_bytes()))


def test_missing_connection_makes_required_input_an_error() -> None:
    p = GpaProject(_build())
    p.remove_member(f"{PAGE}/logicconnections/$cccccccc-cccc-cccc-cccc-cccccccccccc.xml")
    findings = check_project(GpaProject(p.to_bytes()))
    assert any(f.rule == "logic.port-unconnected" and f.level == "error" for f in findings)


def test_unknown_group_address_in_datapoint() -> None:
    p = GpaProject(_build())
    dp = (
        "projects/$11111111-1111-1111-1111-111111111111/projectparts/$55555555-5555-5555-5555-555555555555"
        "/devices/$d1/subdevices/$s1/channels/$c1/knxdatapoints/$eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee.xml"
    )
    p.set_member(
        dp,
        _xml(
            "KnxDataPoint",
            "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
            "Test",
            "<conf:ReadGroupAddress>9999</conf:ReadGroupAddress><conf:WriteGroupAddress>9999</conf:WriteGroupAddress>",
        ).encode(),
    )
    findings = check_project(GpaProject(p.to_bytes()))
    assert [f.rule for f in findings if f.rule == "knx.ga-unknown"] == ["knx.ga-unknown"]


def test_real_project_reports_open_output_datapoint() -> None:
    files = list((Path(__file__).parent.parent / "firmware").glob("W16 Oben (*.gpa"))
    if not files:
        pytest.skip("no local .gpa")
    findings = check_project(GpaProject.open(str(files[0])))
    assert any(f.rule == "logic.port-null" and f.node == "Ausgang" for f in findings)
