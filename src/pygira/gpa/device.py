"""Read and write access to the project stored on a Gira X1/G1 (GPA's "export"/"import").

GPA reads the running project with ``GET {ServiceUrl}/configuration/operations/export``
(``Gira.Kingfisher.Core.Project.Operations.GetActiveProjectOperation``) and writes a new one
with ``POST {ServiceUrl}/configuration/operations/import`` (``DownloadOperation.DownloadAsync``
in GPA's own decompiled source, confirmed 2026-12-06), both on HTTPS port 4433 under
``/service``. Import is "commissioning": it reprograms the device with the project in the
POST body and is not reversible by this library once the device accepts it.

``import_project`` is deliberately a plain data-moving function with no confirmation gate of
its own -- the gate belongs at the call site that has a human in the loop (see
``pygira.gpa_mcp``'s planned ``gpa_upload_to_x1`` tool, which requires the caller to echo back
a diff/device-name confirmation before calling this).
"""

from __future__ import annotations

from pygira.config_service import TlsConfig, _make_client
from pygira.exceptions import InvalidInputError

EXPORT_PATH = "/service/configuration/operations/export"
IMPORT_PATH = "/service/configuration/operations/import"
HTTP_UNAUTHORIZED = 401
HTTP_OK = 200
HTTP_ACCEPTED = 202


def export_project(
    host: str,
    username: str,
    password: str,
    *,
    timeout: float = 120.0,
    tls: TlsConfig | None = None,
) -> bytes:
    """Download the project ZIP the device is running. Read-only.

    Raises ``InvalidInputError`` on a rejected login, and HTTP errors on other failures.
    """
    with _make_client(host, username, password, timeout=timeout, tls=tls) as client:
        resp = client.get(EXPORT_PATH)
    if resp.status_code == HTTP_UNAUTHORIZED:
        msg = f"{host} rejected the credentials (HTTP 401)"
        raise InvalidInputError(msg)
    resp.raise_for_status()
    return resp.content


def import_project(  # noqa: PLR0913 - explicit connection, reset and backup options
    host: str,
    username: str,
    password: str,
    project_zip: bytes,
    *,
    app_data_reset: bool = False,
    auto_backup_after_commissioning: bool = False,
    timeout: float = 300.0,
    tls: TlsConfig | None = None,
) -> str | None:
    """Upload ``project_zip`` to the device, reprogramming it. NOT reversible by this library.

    Mirrors GPA's own ``DownloadOperation``: ``POST .../operations/import``, body
    ``application/octet-stream``, with ``appDataReset=true``/``autoBackupAfterCommissioning=true``
    query parameters appended only when their flag is set (GPA never sends a param for a false
    flag, confirmed from the decompiled source, 2026-12-06). ``app_data_reset=True`` also
    resets the device's own visualization/app data, not only KNX wiring -- leave it ``False``
    unless that reset is specifically wanted.

    Returns the response body (a diagnostic message) on a ``200`` or ``202`` (warning)
    response; raises ``InvalidInputError`` on a rejected login, and HTTP errors on any other
    non-2xx response. A ``202`` is GPA's own "warning, but proceeded" status -- callers should
    still surface the returned text to the user.
    """
    params: dict[str, object] = {}
    if app_data_reset:
        params["appDataReset"] = "true"
    if auto_backup_after_commissioning:
        params["autoBackupAfterCommissioning"] = "true"
    with _make_client(host, username, password, timeout=timeout, tls=tls) as client:
        resp = client.post(
            IMPORT_PATH,
            params=params,
            content=project_zip,
            headers={"Content-Type": "application/octet-stream"},
        )
    if resp.status_code == HTTP_UNAUTHORIZED:
        msg = f"{host} rejected the credentials (HTTP 401)"
        raise InvalidInputError(msg)
    if resp.status_code not in (HTTP_OK, HTTP_ACCEPTED):
        resp.raise_for_status()
    text = resp.content.decode("utf-8", errors="replace").strip()
    return text or None


__all__ = ["EXPORT_PATH", "IMPORT_PATH", "export_project", "import_project"]
