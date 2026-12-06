"""Read-only access to the project stored on a Gira X1/G1 (what GPA calls "export").

GPA reads the running project with ``GET {ServiceUrl}/configuration/operations/export``
(``Gira.Kingfisher.Core.Project.Operations.GetActiveProjectOperation``). The X1 serves it on
HTTPS port 4433 under ``/service``. This module only issues that GET. It never uploads.
"""

from __future__ import annotations

from pygira.config_service import TlsConfig, _make_client
from pygira.exceptions import InvalidInputError

EXPORT_PATH = "/service/configuration/operations/export"
HTTP_UNAUTHORIZED = 401
HTTP_OK = 200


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


__all__ = ["EXPORT_PATH", "export_project"]
