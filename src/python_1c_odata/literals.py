"""OData 3.0 literals used by 1C (v4 dropped guid'...' / datetime'...')."""

from __future__ import annotations

import re
from datetime import date, datetime
from uuid import UUID

_DATETIME_BODY = r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,7})?)?)?"
_DATETIME_TEXT = re.compile(rf"^{_DATETIME_BODY}$")
_DATETIME_LITERAL = re.compile(rf"^datetime'({_DATETIME_BODY})'$")
_GUID_LITERAL = re.compile(r"^guid'([0-9A-Fa-f-]{1,36})'$")


def parse_guid(value: str) -> str:
    return str(UUID(str(value)))


def guid(value: str) -> str:
    return f"guid'{parse_guid(value)}'"


def odata_datetime(value: datetime | date | str) -> str:
    """``datetime'YYYY-MM-DDTHH:MM:SS'``. Strings are validated, never pasted as-is."""
    if isinstance(value, str):
        stripped = value.strip()
        literal = _DATETIME_LITERAL.match(stripped)
        if literal:
            return stripped
        if _DATETIME_TEXT.match(stripped):
            return f"datetime'{stripped}'"
        raise ValueError(f"invalid OData datetime: {value!r}")
    if isinstance(value, datetime):
        return f"datetime'{value.strftime('%Y-%m-%dT%H:%M:%S')}'"
    if isinstance(value, date):
        return f"datetime'{value.isoformat()}T00:00:00'"
    raise TypeError(f"unsupported datetime value: {value!r}")


def typed_literal(text: str) -> str | None:
    """Validate a ready ``guid'...'`` / ``datetime'...'`` string.

    Returns the normalized literal, ``None`` when ``text`` is not a typed literal,
    and raises ``ValueError`` when it starts like one but is malformed
    (e.g. ``"guid'x') or (1 eq 1"``).
    """
    if text.startswith("guid'"):
        match = _GUID_LITERAL.match(text)
        if not match:
            raise ValueError(f"malformed guid literal: {text!r}")
        try:
            return guid(match.group(1))
        except ValueError:
            # Hex digits and dashes only, so it cannot carry OData syntax; let 1C judge it.
            return text
    if text.startswith("datetime'"):
        if not _DATETIME_LITERAL.match(text):
            raise ValueError(f"malformed datetime literal: {text!r}")
        return text
    return None


def string_literal(text: str) -> str:
    """OData 3.0 string literal: ``'O''Brien'``."""
    return "'" + text.replace("'", "''") + "'"
