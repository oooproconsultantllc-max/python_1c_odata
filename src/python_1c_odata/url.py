"""Build 1C standard OData 3.0 URLs without letting a generic HTTP client rewrite them."""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import quote

from python_1c_odata.literals import guid, string_literal, typed_literal

_FIELD_LIST = re.compile(
    r"^\s*[^\W\d]\w*(?:/[^\W\d]\w*)*(?:\s*,\s*[^\W\d]\w*(?:/[^\W\d]\w*)*)*\s*$"
)
# Characters that would end the URL path (query / fragment) or start a percent-escape.
_PATH_UNSAFE = {"%": "%25", "?": "%3F", "#": "%23"}

_ODATA_QUERY_SAFE = "$,'()/:;_!=*"


def infobase_root(server: str, infobase: str) -> str:
    return f"{server.rstrip('/')}/{infobase.strip('/')}/odata/standard.odata"


def entity_path(root: str, entity: str) -> str:
    return f"{root.rstrip('/')}/{entity}"


def entity_key(entity: str, key: str | Mapping[str, str]) -> str:
    """``Catalog_X(guid'...')`` or ``Register_X(Name=guid'...',Period=datetime'...')``."""
    if isinstance(key, Mapping):
        inner = ",".join(f"{name}={_key_literal(value)}" for name, value in key.items())
        return f"{entity}({inner})"
    return f"{entity}({guid(key)})"


def key_path(root: str, entity: str, key: str | Mapping[str, str]) -> str:
    return f"{root.rstrip('/')}/{entity_key(entity, key)}"


def query_string(
    *,
    top: int | None = None,
    skip: int | None = None,
    select: str | None = None,
    odata_filter: str | None = None,
    expand: str | None = None,
    orderby: str | None = None,
    extra: Mapping[str, str] | None = None,
    allowed_only: bool = False,
    inlinecount: bool = False,
    odata_format: str = "json",
) -> str:
    if top is not None and type(top) is not int:
        raise TypeError(f"top={top!r} must be int")
    if skip is not None and type(skip) is not int:
        raise TypeError(f"skip={skip!r} must be int")
    if odata_format not in {"json", "atom"}:
        raise ValueError(f"odata_format={odata_format!r} must be 'json' or 'atom'")

    parts: list[str] = [f"$format={odata_format}"]
    if top is not None:
        parts.append(f"$top={top}")
    if skip is not None:
        parts.append(f"$skip={skip}")
    if select is not None:
        parts.append(f"$select={_enc(select)}")
    if odata_filter is not None:
        parts.append(f"$filter={_enc(odata_filter)}")
    if expand is not None:
        parts.append(f"$expand={_enc(expand)}")
    if orderby is not None:
        parts.append(f"$orderby={_enc(orderby)}")
    if extra:
        for name, value in extra.items():
            parts.append(f"{name}={_enc(value)}")
    if allowed_only:
        parts.append("allowedOnly=true")
    if inlinecount:
        parts.append("$inlinecount=allpages")
    return "?" + "&".join(parts)


def _key_literal(value: str) -> str:
    text = str(value)
    typed = typed_literal(text)
    if typed is not None:
        return typed
    if len(text) >= 2 and text.startswith("'") and text.endswith("'"):
        inner = text[1:-1]
        if "'" not in inner.replace("''", ""):
            return _path_escape(text)
        raise ValueError(f"malformed string key literal: {text!r}")
    try:
        return guid(text)
    except ValueError:
        return _path_escape(string_literal(text))


def slice_path(
    root: str,
    entity: str,
    function: str,
    *,
    period: str | None = None,
    condition: str | None = None,
) -> str:
    args = _named_args(Period=period, Condition=_quoted_condition(condition))
    return f"{entity_path(root, entity)}/{function}({args})"


def accumulation_virtual_path(
    root: str,
    entity: str,
    function: str,
    *,
    period: str | None = None,
    start_period: str | None = None,
    end_period: str | None = None,
    condition: str | None = None,
) -> str:
    args = _named_args(
        Period=period,
        StartPeriod=start_period,
        EndPeriod=end_period,
        Condition=_quoted_condition(condition),
    )
    return f"{entity_path(root, entity)}/{function}({args})"


def calculation_virtual_path(
    root: str,
    entity: str,
    function: str,
    *,
    condition: str | None = None,
    main_register_dimensions: str | None = None,
    base_register_dimensions: str | None = None,
    view_points: str | None = None,
) -> str:
    """Calculation register virtual table: ScheduledData, ActualActionPeriod, Recalculation, Base."""
    args = _named_args(
        Condition=_quoted_condition(condition),
        MainRegisterDimensions=_quoted_field_list(main_register_dimensions),
        BaseRegisterDimensions=_quoted_field_list(base_register_dimensions),
        ViewPoints=_quoted_field_list(view_points),
    )
    return f"{entity_path(root, entity)}/{function}({args})"


def _quoted_condition(condition: str | None) -> str | None:
    if condition is None:
        return None
    return f"'{_path_escape(validate_condition(condition))}'"


def _quoted_field_list(fields: str | None) -> str | None:
    if fields is None:
        return None
    if not _FIELD_LIST.match(fields):
        raise ValueError(f"invalid field list: {fields!r}")
    return f"'{fields}'"


def validate_condition(condition: str) -> str:
    """Reject a virtual-table ``Condition`` that could break out of ``Condition='...'``.

    1C expects the filter text inside the quotes as-is (``Condition='X eq guid'...''``),
    so it cannot simply be escaped. Instead the text must be a well-formed expression:
    every string literal closed (``''`` is an escaped quote), parentheses balanced,
    and no ``,`` / ``=`` outside parentheses and literals (those would start another
    named argument). Control characters are rejected.
    """
    if not isinstance(condition, str):
        raise TypeError(f"condition must be str, got {type(condition).__name__}")
    depth = 0
    in_literal = False
    i = 0
    n = len(condition)
    while i < n:
        ch = condition[i]
        if ord(ch) < 0x20 or ch == "\x7f":
            raise ValueError(f"control character in condition: {condition!r}")
        if in_literal:
            if ch == "'":
                if i + 1 < n and condition[i + 1] == "'":
                    i += 2
                    continue
                in_literal = False
        elif ch == "'":
            in_literal = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ValueError(f"unbalanced ')' in condition: {condition!r}")
        elif ch == "=" or (ch == "," and depth == 0):
            raise ValueError(f"unexpected {ch!r} in condition: {condition!r}")
        i += 1
    if in_literal:
        raise ValueError(f"unterminated string literal in condition: {condition!r}")
    if depth != 0:
        raise ValueError(f"unbalanced '(' in condition: {condition!r}")
    return condition


def _path_escape(text: str) -> str:
    return "".join(_PATH_UNSAFE.get(ch, ch) for ch in text)


def _named_args(**kwargs: str | None) -> str:
    return ",".join(f"{name}={value}" for name, value in kwargs.items() if value is not None)


def _enc(value: str) -> str:
    return quote(value, safe=_ODATA_QUERY_SAFE)
