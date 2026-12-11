"""Errors raised for failed 1C OData HTTP responses."""

from __future__ import annotations

import json

from python_1c_odata.atom import parse_atom_error


class ODataError(Exception):
    def __init__(
        self,
        status: int,
        message: str,
        body: str | None = None,
        internal_code: str | None = None,
    ) -> None:
        self.status = status
        self.message = message
        self.body = body
        self.internal_code = internal_code
        super().__init__(f"HTTP {status}: {message}")


class EntityNotFound(ODataError):
    """HTTP 404 — entity or collection is missing."""


class Unauthorized(ODataError):
    """HTTP 401 — wrong login/password or the user has no OData access."""


class AccessDenied(ODataError):
    """HTTP 403 — the session has no rights for this resource."""


class ConcurrencyError(ODataError):
    """HTTP 412 — If-Match / DataVersion precondition failed."""


_BY_STATUS: dict[int, type[ODataError]] = {
    401: Unauthorized,
    403: AccessDenied,
    404: EntityNotFound,
    412: ConcurrencyError,
}


def error_from_response(status: int, text: str) -> ODataError:
    """Always returns an ``ODataError`` (never raises), whatever the body looks like."""
    message = text or f"HTTP {status}"
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        atom = parse_atom_error(text)
        if atom is not None:
            code, atom_message = atom
            return _BY_STATUS.get(status, ODataError)(
                status,
                atom_message or message,
                body=text,
                internal_code=_internal_code(code),
            )
        return _BY_STATUS.get(status, ODataError)(status, message, body=text)
    if not isinstance(payload, dict):
        return _BY_STATUS.get(status, ODataError)(status, message, body=text)
    err = payload.get("odata.error") or payload.get("error") or {}
    if not isinstance(err, dict):
        if isinstance(err, str) and err:
            message = err
        return _BY_STATUS.get(status, ODataError)(status, message, body=text)
    raw = err.get("message")
    if isinstance(raw, dict):
        message = str(raw.get("value") or message)
    elif isinstance(raw, str) and raw:
        message = raw
    internal_code = _internal_code(err.get("code"))
    return _BY_STATUS.get(status, ODataError)(
        status, message, body=text, internal_code=internal_code
    )


def _internal_code(raw: object) -> str | None:
    if raw is None or raw == "":
        return None
    return str(raw)
