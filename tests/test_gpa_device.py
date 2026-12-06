"""Tests for pygira.gpa.device — export/import against the X1 configurationservice."""

from __future__ import annotations

from pygira.exceptions import InvalidInputError
from pygira.gpa.device import export_project, import_project
from tests import _httpmock as respx
from tests._httpmock import Response

HOST = "192.168.1.100"
USER = "device"
PASS = "secret"


@respx.mock
def test_export_project_returns_zip_bytes() -> None:
    respx.get(f"https://{HOST}:4433/service/configuration/operations/export").mock(
        return_value=Response(200, content=b"PK\x03\x04fake-zip")
    )
    data = export_project(HOST, USER, PASS)
    assert data == b"PK\x03\x04fake-zip"


@respx.mock
def test_export_project_raises_on_401() -> None:
    respx.get(f"https://{HOST}:4433/service/configuration/operations/export").mock(
        return_value=Response(401)
    )
    try:
        export_project(HOST, USER, PASS)
    except InvalidInputError:
        pass
    else:
        msg = "expected InvalidInputError on 401"
        raise AssertionError(msg)


@respx.mock
def test_import_project_sends_octet_stream_body() -> None:
    route = respx.post(f"https://{HOST}:4433/service/configuration/operations/import").mock(
        return_value=Response(200, text="OK")
    )
    result = import_project(HOST, USER, PASS, b"PK\x03\x04project-zip")
    assert route.called
    request = route.calls.last.request
    assert request.headers.get("Content-Type") == "application/octet-stream"
    assert request.read() == b"PK\x03\x04project-zip"
    assert "?" not in request.url
    assert result == "OK"


@respx.mock
def test_import_project_appends_flags_only_when_set() -> None:
    route = respx.post(f"https://{HOST}:4433/service/configuration/operations/import").mock(
        return_value=Response(200, text="")
    )
    import_project(
        HOST,
        USER,
        PASS,
        b"zip",
        app_data_reset=True,
        auto_backup_after_commissioning=True,
    )
    request = route.calls.last.request
    assert "appDataReset=true" in request.url
    assert "autoBackupAfterCommissioning=true" in request.url


@respx.mock
def test_import_project_returns_none_on_empty_body() -> None:
    respx.post(f"https://{HOST}:4433/service/configuration/operations/import").mock(
        return_value=Response(202, text="")
    )
    result = import_project(HOST, USER, PASS, b"zip")
    assert result is None


@respx.mock
def test_import_project_raises_on_401() -> None:
    respx.post(f"https://{HOST}:4433/service/configuration/operations/import").mock(
        return_value=Response(401)
    )
    try:
        import_project(HOST, USER, PASS, b"zip")
    except InvalidInputError:
        pass
    else:
        msg = "expected InvalidInputError on 401"
        raise AssertionError(msg)
