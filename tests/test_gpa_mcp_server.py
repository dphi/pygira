"""Tests for the pygira.gpa_mcp MCP server tools, called directly as plain functions."""

from __future__ import annotations

from pathlib import Path

import pytest

from pygira.exceptions import InvalidInputError
from pygira.gpa_mcp import server
from tests.test_gpa_reader import _build


@pytest.fixture
def gpa_path(tmp_path: Path) -> str:
    path = tmp_path / "test.gpa"
    path.write_bytes(_build())
    return str(path)


def test_open_file_returns_session_and_summary(gpa_path: str) -> None:
    result = server.gpa_open_file(gpa_path)
    assert "session_id" in result
    assert result["summary"]["name"] == "Test"


def test_unknown_session_id_raises_invalid_input() -> None:
    with pytest.raises(InvalidInputError):
        server.gpa_summary("does-not-exist")


def test_add_function_then_check_then_save(gpa_path: str, tmp_path: Path) -> None:
    opened = server.gpa_open_file(gpa_path)
    session_id = opened["session_id"]

    room_id = server.gpa_add_room(session_id, parent_id="loc1", name="Testzimmer")["room_id"]

    added = server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Testlicht",
        room_id=room_id,
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": 2048, "dpt_knx": "1.001 DPT_Switch"}],
    )
    cv_id = added["channelview_id"]

    functions = server.gpa_list_functions(session_id)
    assert any(f["id"] == cv_id and f["name"] == "Testlicht" for f in functions)

    check = server.gpa_check(session_id)
    assert isinstance(check["count"], int)

    out_path = str(tmp_path / "out.gpa")
    saved = server.gpa_save_file(session_id, out_path)
    assert saved["path"] == out_path
    assert Path(out_path).exists()

    removed = server.gpa_remove_function(session_id, cv_id)
    assert removed["removed"] is True
    functions_after = server.gpa_list_functions(session_id)
    assert not any(f["id"] == cv_id for f in functions_after)


def test_unknown_channel_type_urn_raises_invalid_input(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    with pytest.raises(InvalidInputError):
        server.gpa_add_function(
            session_id,
            channel_type_urn="de.gira.schema.channels.DoesNotExist",
            name="X",
            room_id="room1",
            trade_id="trade1",
            bindings=[],
        )


def test_close_session_then_unknown(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    assert server.gpa_close_session(session_id)["closed"] is True
    with pytest.raises(InvalidInputError):
        server.gpa_summary(session_id)
