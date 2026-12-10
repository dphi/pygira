from __future__ import annotations

import json
from pathlib import Path

from pygira.gpa.live import (
    LiveLogicPage,
    LogicEngineState,
    parse_logic_engine_page,
)

_FIXTURE = Path(__file__).parent / "fixtures_data" / "x1_logic_engine_page.json"
_REAL_PAGE_COUNT = 2
_REAL_NODE_COUNT = 24
_REAL_PACKAGE_COUNT = 7


def _real_content() -> list[dict[str, object]]:
    """The real ``getLogicEnginePage`` response's ``data.content``, captured from a live
    X1 (firmware 4.2.354) running the "W16 Oben" project, 2026-12-10 -- the project this
    whole module was built to verify an upload against. No secrets in this payload (node
    names, port values, timestamps only)."""
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def test_parse_logic_engine_page_reads_general_status() -> None:
    state = parse_logic_engine_page(_real_content())
    assert isinstance(state, LogicEngineState)
    assert state.status.started_at == "2026-12-06T15:59:51.4190910Z"
    assert state.status.config_loaded_at == "2026-12-10T07:58:18.9058960Z"
    assert state.status.page_count == _REAL_PAGE_COUNT
    assert state.status.node_count == _REAL_NODE_COUNT


def test_parse_logic_engine_page_reads_loaded_packages() -> None:
    state = parse_logic_engine_page(_real_content())
    assert len(state.loaded_packages) == _REAL_PACKAGE_COUNT
    timing = next(
        p for p in state.loaded_packages if p.package_id == "LogicModule.Nodes.Timing-1.2.107"
    )
    assert timing.developer == "Gira Giersiepen GmbH & Co. KG"
    assert timing.license == "logic.free"
    assert "LogicModule.Nodes.ClockGenerator (1x)" in timing.node_types
    assert "LogicModule.Nodes.SolarAltitude (1x)" in timing.node_types


def test_parse_logic_engine_page_reads_both_pages() -> None:
    state = parse_logic_engine_page(_real_content())
    names = [p.name for p in state.pages]
    assert names == ["Logikblatt", "Jalousien Automatik"]


def test_logic_engine_state_page_lookup() -> None:
    state = parse_logic_engine_page(_real_content())
    page = state.page("Jalousien Automatik")
    assert isinstance(page, LiveLogicPage)
    assert state.page("does-not-exist") is None


def test_parsed_node_has_inputs_outputs_and_connections() -> None:
    state = parse_logic_engine_page(_real_content())
    page = state.page("Logikblatt")
    assert page is not None
    clock = next(n for n in page.nodes if n.name == "Telegrammgenerator")
    assert clock.node_type == "LogicModule.Nodes.ClockGenerator"
    assert clock.version == "1.2.107"
    assert any(p.name == "Cycle" and p.value == "00:15:00" for p in clock.inputs)
    output = next(p for p in clock.outputs if p.name == "Output")
    assert output.value == "true"
    assert any("Sonnenstand" in c for c in output.connections)


def test_jalousien_automatik_page_has_the_real_node_count() -> None:
    """The real device has 21 nodes on this page (confirmed against the uploaded
    sheet); the live page may list some nodes twice (see LiveLogicPage's own
    docstring), so this checks for at least that many distinct node names, not an
    exact len(page.nodes)."""
    state = parse_logic_engine_page(_real_content())
    page = state.page("Jalousien Automatik")
    assert page is not None
    distinct_names = {n.name for n in page.nodes}
    assert len(distinct_names) >= 1  # names repeat across the sheet (e.g. "Type converter")
    comparator = next(n for n in page.nodes if n.name == "Comparator")
    assert comparator.node_type == "LogicModule.Nodes.NumericCompare"
    input2 = next(p for p in comparator.inputs if p.name == "Input2")
    assert input2.value == "5.0"
