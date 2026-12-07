"""Tests for the pygira.gpa_mcp MCP server tools, called directly as plain functions."""

from __future__ import annotations

from pathlib import Path

import pytest

from pygira.exceptions import InvalidInputError
from pygira.gpa.generate import function_datapoints
from pygira.gpa_mcp import server
from tests import _httpmock as respx
from tests._httpmock import Response
from tests.test_gpa_reader import _build

HOST = "192.168.1.100"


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


def test_add_function_accepts_human_group_address_strings(gpa_path: str) -> None:
    """A hand-computed integer is exactly the mistake this interface exists to prevent;
    every binding should be given and read back as 'main/middle/sub'."""
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    added = server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Testlicht",
        room_id="room1",
        trade_id="trade1",
        bindings=[
            {
                "slot_name": "OnOff",
                "read_write_ga": "1/1/0",
                "status_ga": "1/4/0",
                "dpt_knx": "1.001 DPT_Switch",
            }
        ],
    )
    datapoints = server.gpa_function_datapoints(session_id, added["channelview_id"])
    (dp,) = datapoints
    assert dp["write_ga"] == "1/1/0"
    assert dp["read_ga"] == "1/4/0"
    assert dp["permit_read_from_bus"] is True


def test_add_function_rejects_bad_group_address_string(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    with pytest.raises(ValueError, match="group address"):
        server.gpa_add_function(
            session_id,
            channel_type_urn="de.gira.schema.channels.Switch",
            name="Testlicht",
            room_id="room1",
            trade_id="trade1",
            bindings=[{"slot_name": "OnOff", "read_write_ga": "not-a-ga"}],
        )


def test_add_function_still_accepts_integer_group_address(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    added = server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Testlicht",
        room_id="room1",
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": 2048, "dpt_knx": "1.001 DPT_Switch"}],
    )
    (dp,) = server.gpa_function_datapoints(session_id, added["channelview_id"])
    assert dp["write_ga"] == "1/0/0"


def test_update_function_renames_and_rebinds(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    added = server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Altname",
        room_id="room1",
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": "1/1/0"}],
    )
    cv_id = added["channelview_id"]

    result = server.gpa_update_function(
        session_id,
        cv_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Neuname",
        bindings=[{"slot_name": "OnOff", "read_write_ga": "1/1/1", "status_ga": "1/4/0"}],
    )
    assert result["updated"] is True

    functions = server.gpa_list_functions(session_id)
    assert any(f["id"] == cv_id and f["name"] == "Neuname" for f in functions)

    (dp,) = server.gpa_function_datapoints(session_id, cv_id)
    assert dp["write_ga"] == "1/1/1"
    assert dp["read_ga"] == "1/4/0"


def test_update_function_name_only_leaves_bindings(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    added = server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Altname",
        room_id="room1",
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": "1/1/0"}],
    )
    cv_id = added["channelview_id"]
    server.gpa_update_function(
        session_id, cv_id, channel_type_urn="de.gira.schema.channels.Switch", name="Neuname"
    )
    (dp,) = server.gpa_function_datapoints(session_id, cv_id)
    assert dp["write_ga"] == "1/1/0"


def test_room_crud_rename_list_remove(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    new_room = server.gpa_add_room(session_id, parent_id="loc1", name="Testzimmer")
    room_id = new_room["room_id"]

    server.gpa_update_room(session_id, room_id, name="Umbenannt")
    rooms = server.gpa_list_rooms(session_id)
    assert any(r["id"] == room_id and r["name"] == "Umbenannt" for r in rooms)

    assert server.gpa_room_functions(session_id, room_id) == []

    removed = server.gpa_remove_room(session_id, room_id)
    assert removed["removed"] is True
    rooms_after = server.gpa_list_rooms(session_id)
    assert not any(r["id"] == room_id for r in rooms_after)


def test_remove_room_refuses_when_not_empty_then_force(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    added = server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Testlicht",
        room_id="room1",
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": "1/1/0"}],
    )
    cv_id = added["channelview_id"]

    with pytest.raises(ValueError, match="force"):
        server.gpa_remove_room(session_id, "room1")

    removed = server.gpa_remove_room(session_id, "room1", force=True)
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


def test_preview_upload_without_source_host_allows_any_host(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    preview = server.gpa_preview_upload(session_id, host=HOST)
    assert preview["host"] == HOST
    assert preview["check_findings"] == []
    assert preview["diff"] == {"added": [], "removed": []}
    assert preview["confirmation_token"]


def test_preview_upload_reflects_added_function_in_diff(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Testlicht",
        room_id="room1",
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": 2048, "dpt_knx": "1.001 DPT_Switch"}],
    )
    preview = server.gpa_preview_upload(session_id, host=HOST)
    assert preview["diff"] == {"added": ["Testlicht"], "removed": []}


def test_upload_requires_a_matching_preview_first(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    with pytest.raises(InvalidInputError):
        server.gpa_upload_to_x1(
            session_id,
            host=HOST,
            username="device",
            password_env_var="PYGIRA_TEST_PASSWORD",
            confirmation_token="not-a-real-token",
        )


def test_upload_rejects_a_stale_token_after_further_edits(
    gpa_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYGIRA_TEST_PASSWORD", "secret")
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    preview = server.gpa_preview_upload(session_id, host=HOST)
    server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="NeuNachher",
        room_id="room1",
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": 2049, "dpt_knx": "1.001 DPT_Switch"}],
    )
    with pytest.raises(InvalidInputError):
        server.gpa_upload_to_x1(
            session_id,
            host=HOST,
            username="device",
            password_env_var="PYGIRA_TEST_PASSWORD",
            confirmation_token=preview["confirmation_token"],
        )


def test_upload_rejects_host_mismatch_from_export_source(
    gpa_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYGIRA_TEST_PASSWORD", "secret")
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    # Simulate having come from an export by setting source_host directly.
    server._sessions.get(session_id).source_host = HOST
    with pytest.raises(InvalidInputError):
        server.gpa_preview_upload(session_id, host="10.0.0.9")


@respx.mock
def test_upload_calls_import_project_with_confirmed_token(
    gpa_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYGIRA_TEST_PASSWORD", "secret")
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    preview = server.gpa_preview_upload(session_id, host=HOST)

    route = respx.post(f"https://{HOST}:4433/service/configuration/operations/import").mock(
        return_value=Response(200, text="OK")
    )
    result = server.gpa_upload_to_x1(
        session_id,
        host=HOST,
        username="device",
        password_env_var="PYGIRA_TEST_PASSWORD",
        confirmation_token=preview["confirmation_token"],
    )
    assert route.called
    assert result["device_message"] == "OK"
    assert result["diff"] == {"added": [], "removed": []}


def test_upload_missing_password_env_var_raises(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    preview = server.gpa_preview_upload(session_id, host=HOST)
    with pytest.raises(InvalidInputError):
        server.gpa_upload_to_x1(
            session_id,
            host=HOST,
            username="device",
            password_env_var="PYGIRA_DOES_NOT_EXIST_VAR",
            confirmation_token=preview["confirmation_token"],
        )


def test_add_logic_page_and_list(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    added = server.gpa_add_logic_page(session_id, device_id="d1", name="Neues Blatt")
    page_id = added["page_id"]

    pages = server.gpa_list_logic_pages(session_id)
    (page,) = [p for p in pages if p["id"] == page_id]
    assert page["name"] == "Neues Blatt"
    assert page["device_id"] == "d1"
    assert page["node_count"] == 0


def test_list_logic_node_types_has_a_known_type_with_ports(gpa_path: str) -> None:
    types = server.gpa_list_logic_node_types()
    (and_gate,) = [t for t in types if t["type"] == "LogicModule.Nodes.AndGate"]
    port_names = {p["name"] for p in and_gate["ports"]}
    assert "Input" in port_names
    assert "Output" in port_names


def test_add_logic_node_then_set_param_then_connect(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    page_id = server.gpa_add_logic_page(session_id, device_id="d1", name="Blatt")["page_id"]

    n1 = server.gpa_add_logic_node(
        session_id, page_id, "LogicModule.Nodes.AndGate", params={"Input1": "True"}
    )["node_id"]
    n2 = server.gpa_add_logic_node(session_id, page_id, "LogicModule.Nodes.NotGate")["node_id"]

    server.gpa_set_logic_node_param(session_id, n1, "Input2", "False")
    conn = server.gpa_connect_logic_nodes(
        session_id, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Input"
    )
    assert conn["connection_id"]

    nodes = server.gpa_list_logic_nodes(session_id, page_id)
    and_node = next(n for n in nodes if n["id"] == n1)
    inputs_by_name = {p["name"]: p for p in and_node["inputs"]}
    assert inputs_by_name["Input1"]["value"] == "True"
    assert inputs_by_name["Input2"]["value"] == "False"
    output = next(p for p in and_node["outputs"] if p["name"] == "Output")
    assert output["is_connected"] is True


def test_bind_logic_node_datapoint_uses_a_functions_own_datapoint(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    added = server.gpa_add_function(
        session_id,
        channel_type_urn="de.gira.schema.channels.Switch",
        name="Testlicht",
        room_id="room1",
        trade_id="trade1",
        bindings=[{"slot_name": "OnOff", "read_write_ga": "1/1/0", "dpt_knx": "1.001 DPT_Switch"}],
    )
    cv_id = added["channelview_id"]
    (dp,) = server.gpa_function_datapoints(session_id, cv_id)

    # Find the real KnxDataPoint id from the underlying project (the MCP layer's own
    # gpa_function_datapoints result does not expose it, only the human GA strings).
    project = server._sessions.get(session_id).project
    (kdp,) = function_datapoints(project, cv_id)

    page_id = server.gpa_add_logic_page(session_id, device_id="d1", name="Bind Test")["page_id"]
    node_id = server.gpa_add_logic_node(
        session_id, page_id, "LogicModule.Nodes.DatapointAction"
    )["node_id"]
    bound = server.gpa_bind_logic_node_datapoint(session_id, node_id, "datapoint", kdp.id)
    assert bound["bound"] is True

    nodes = server.gpa_list_logic_nodes(session_id, page_id)
    (node,) = [n for n in nodes if n["id"] == node_id]
    port = next(p for p in node["inputs"] if p["name"] == "datapoint")
    assert port["entity_id"] == kdp.id
    assert dp["write_ga"] == "1/1/0"  # sanity: the GA string form the MCP layer does expose


def test_remove_logic_node_drops_it_and_its_connections(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    page_id = server.gpa_add_logic_page(session_id, device_id="d1", name="Blatt")["page_id"]
    n1 = server.gpa_add_logic_node(session_id, page_id, "LogicModule.Nodes.AndGate")["node_id"]
    n2 = server.gpa_add_logic_node(session_id, page_id, "LogicModule.Nodes.NotGate")["node_id"]
    server.gpa_connect_logic_nodes(
        session_id, page_id, from_node=n1, from_port="Output", to_node=n2, to_port="Input"
    )
    removed = server.gpa_remove_logic_node(session_id, n2)
    assert removed["removed"] is True

    nodes = server.gpa_list_logic_nodes(session_id, page_id)
    assert [n["id"] for n in nodes] == [n1]


def test_add_logic_node_unknown_type_raises(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    page_id = server.gpa_add_logic_page(session_id, device_id="d1", name="Blatt")["page_id"]
    with pytest.raises(ValueError, match="not in the bundled catalog"):
        server.gpa_add_logic_node(session_id, page_id, "Not.A.Real.Type")


def test_build_logic_sheet_in_one_call(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    result = server.gpa_build_logic_sheet(
        session_id,
        device_id="d1",
        name="Deklarativ",
        nodes={
            "and1": {"type": "LogicModule.Nodes.AndGate", "params": {"Input1": "True"}},
            "not1": {"type": "LogicModule.Nodes.NotGate"},
        },
        connections=[{"from": "and1", "from_port": "Output", "to": "not1", "to_port": "Input"}],
    )
    assert set(result["node_ids"]) == {"and1", "not1"}
    assert len(result["connection_ids"]) == 1

    pages = server.gpa_list_logic_pages(session_id)
    (page,) = [p for p in pages if p["name"] == "Deklarativ"]
    expected_node_count = 2
    assert page["node_count"] == expected_node_count
    assert page["connection_count"] == 1

    nodes = server.gpa_list_logic_nodes(session_id, result["page_id"])
    and_node = next(n for n in nodes if n["id"] == result["node_ids"]["and1"])
    assert next(p for p in and_node["inputs"] if p["name"] == "Input1")["value"] == "True"


def test_build_logic_sheet_auto_layout_spaces_dependent_nodes(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    result = server.gpa_build_logic_sheet(
        session_id,
        device_id="d1",
        name="Layout",
        nodes={
            "gen": {"type": "LogicModule.Nodes.ValueGenerator"},
            "not1": {"type": "LogicModule.Nodes.NotGate"},
        },
        connections=[{"from": "gen", "from_port": "Output", "to": "not1", "to_port": "Input"}],
    )
    nodes = server.gpa_list_logic_nodes(session_id, result["page_id"])
    gen_node = next(n for n in nodes if n["id"] == result["node_ids"]["gen"])
    not_node = next(n for n in nodes if n["id"] == result["node_ids"]["not1"])
    assert gen_node["x"] < not_node["x"]


def test_build_logic_sheet_explicit_xy_wins_over_auto_layout(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    result = server.gpa_build_logic_sheet(
        session_id,
        device_id="d1",
        name="Explicit",
        nodes={"n1": {"type": "LogicModule.Nodes.NotGate", "x": 42, "y": 99}},
    )
    nodes = server.gpa_list_logic_nodes(session_id, result["page_id"])
    (node,) = nodes
    assert (node["x"], node["y"]) == (42, 99)


def test_build_logic_sheet_rejects_unknown_connection_key(gpa_path: str) -> None:
    session_id = server.gpa_open_file(gpa_path)["session_id"]
    with pytest.raises(ValueError, match="unknown node key"):
        server.gpa_build_logic_sheet(
            session_id,
            device_id="d1",
            name="Bad",
            nodes={"n1": {"type": "LogicModule.Nodes.NotGate"}},
            connections=[
                {"from": "n1", "from_port": "Output", "to": "missing", "to_port": "Input"}
            ],
        )
