"""Read the 1C event log ("Журнал регистрации") of a FILE infobase, read-only.

Standard OData does not say who created or changed a document. The platform writes that to the
event log, which for a file base lives in ``<base>/1Cv8Log/``:

* ``1Cv8.lgd``: SQLite ("new" format), read here directly in read-only mode;
* ``1Cv8.lgf`` + ``*.lgp``: older text format, NOT parsed yet (``detect_format`` reports it).

The table and column names below follow the publicly described .lgd layout and are NOT yet
checked against this company's real file. ``inspect`` prints the real layout so it can be
confirmed before the reader is trusted; ``read_events`` checks the columns it needs exist.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

#: Event codes of data changes, as the platform names them (to be confirmed on a real log).
DATA_EVENTS = {
    "_$Data$_.New": "new",
    "_$Data$_.Update": "changed",
    "_$Data$_.Post": "posted",
    "_$Data$_.Unpost": "unposted",
    "_$Data$_.Delete": "deleted",
}

# 1C writes local wall-clock time of the 1C computer, without a zone: kept naive on purpose.
_EPOCH = datetime(1, 1, 1)  # noqa: DTZ001
_REQUIRED = {"rowID", "date", "userCode", "eventCode", "metadataCodes", "dataPresentation"}


class EventLogError(RuntimeError):
    pass


@dataclass(frozen=True)
class LogEvent:
    row_id: int
    time: datetime
    user: str | None
    event: str
    change: str | None
    metadata: str | None
    data_presentation: str | None
    transaction_status: int | None


def detect_format(base_path: str | Path) -> dict[str, Any]:
    log_dir = Path(base_path) / "1Cv8Log"
    if (log_dir / "1Cv8.lgd").exists():
        return {"format": "sqlite", "path": str(log_dir / "1Cv8.lgd")}
    if (log_dir / "1Cv8.lgf").exists():
        return {"format": "text", "path": str(log_dir / "1Cv8.lgf")}
    return {"format": "none", "path": str(log_dir)}


def decode_date(value: int) -> datetime:
    """``date`` is stored as seconds since 0001-01-01 multiplied by 10 000."""
    return _EPOCH + timedelta(seconds=value / 10000)


def _connect(path: str | Path) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5)


def inspect(path: str | Path) -> dict[str, list[str]]:
    """Tables and their columns, to confirm the layout of a real log file."""
    with _connect(path) as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {t: [c[1] for c in db.execute(f'PRAGMA table_info("{t}")')] for t in tables}


def _codes(db: sqlite3.Connection, table: str) -> dict[int, str]:
    try:
        return {
            int(code): str(name) for code, name in db.execute(f"SELECT code, name FROM {table}")
        }
    except sqlite3.Error:
        return {}


def read_events(
    path: str | Path, *, after_row_id: int = 0, limit: int = 1000, data_only: bool = True
) -> list[LogEvent]:
    """Events with ``rowID > after_row_id`` in order. Nothing is guessed: unknown codes stay None."""
    with _connect(path) as db:
        cols = {c[1] for c in db.execute("PRAGMA table_info(EventLog)")}
        missing = _REQUIRED - cols
        if missing:
            raise EventLogError(f"EventLog table lacks columns {sorted(missing)}; run inspect()")
        users = _codes(db, "UserCodes")
        events = _codes(db, "EventCodes")
        metadata = _codes(db, "MetadataCodes")
        has_ts = "transactionStatus" in cols
        rows = db.execute(
            "SELECT rowID, date, userCode, eventCode, metadataCodes, dataPresentation"
            + (", transactionStatus" if has_ts else ", NULL")
            + " FROM EventLog WHERE rowID > ? ORDER BY rowID LIMIT ?",
            (after_row_id, limit if not data_only else limit * 20),
        )
        out: list[LogEvent] = []
        for row_id, date, user, event, meta, presentation, ts in rows:
            name = events.get(int(event), f"#{event}") if event is not None else "?"
            change = DATA_EVENTS.get(name)
            if data_only and change is None:
                continue
            meta_name = None
            if meta not in (None, ""):
                first = str(meta).split(",")[0].strip()
                meta_name = metadata.get(int(first)) if first.isdigit() else None
            out.append(
                LogEvent(
                    row_id=int(row_id),
                    time=decode_date(int(date)),
                    user=users.get(int(user)) if user is not None else None,
                    event=name,
                    change=change,
                    metadata=meta_name,
                    data_presentation=presentation,
                    transaction_status=None if ts is None else int(ts),
                )
            )
            if len(out) >= limit:
                break
        return out
