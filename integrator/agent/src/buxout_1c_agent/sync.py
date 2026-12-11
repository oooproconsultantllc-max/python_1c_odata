"""Incremental read-only sync of one 1C entity set.

1C standard OData has no "changed since" filter, but every object carries ``DataVersion``.
So a delta run is a cheap scan of ``Ref_Key, DataVersion, Posted, DeletionMark`` compared with
the local snapshot; only new or changed objects are then read in full. An object that was in the
snapshot but is missing from a COMPLETE scan is reported as deleted.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from python_1c_odata import Infobase
from python_1c_odata.entity import EntitySet

from buxout_1c_agent.config import CompanyConfig, EntityConfig, InfobaseConfig
from buxout_1c_agent.store import SnapshotRow, Store

_LOG = logging.getLogger(__name__)


@dataclass
class SyncResult:
    infobase: str
    entity: str
    rows_seen: int = 0
    new: int = 0
    changed: int = 0
    posted: int = 0
    unposted: int = 0
    marked: int = 0
    unmarked: int = 0
    deleted: int = 0
    foreign_org: int = 0
    queued: int = 0
    #: Newest ``Date`` among this entity's documents: how far the base itself is filled in.
    latest_doc_date: str | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def changes(self) -> int:
        return self.new + self.changed + self.posted + self.unposted + self.marked + self.deleted


def entity_set(infobase: Infobase, name: str) -> EntitySet:
    kind, rest = name.split("_", 1)
    es = EntitySet(infobase, rest)
    es.kind = kind
    if kind not in {
        "Catalog",
        "Document",
        "ChartOfAccounts",
        "ChartOfCharacteristicTypes",
        "ChartOfCalculationTypes",
        "ExchangePlan",
        "BusinessProcess",
        "Task",
    }:
        es.default_orderby = None
    return es


def _flag(row: dict[str, Any], name: str) -> bool | None:
    value = row.get(name)
    return None if value is None else bool(value)


def _snap(row: dict[str, Any]) -> SnapshotRow:
    return SnapshotRow(row.get("DataVersion"), _flag(row, "Posted"), _flag(row, "DeletionMark"))


def change_types(old: SnapshotRow | None, new: SnapshotRow | None) -> list[str]:
    """What happened to one object between two scans (empty list = nothing)."""
    if old is None and new is None:
        return []
    if old is None:
        return ["new"]
    if new is None:
        return ["deleted"]
    out: list[str] = []
    if old.data_version != new.data_version:
        out.append("changed")
    if old.posted is not None and new.posted is not None and old.posted != new.posted:
        out.append("posted" if new.posted else "unposted")
    if (
        old.deletion_mark is not None
        and new.deletion_mark is not None
        and old.deletion_mark != new.deletion_mark
    ):
        out.append("marked" if new.deletion_mark else "unmarked")
    return out


def idempotency_key(ib: str, entity: str, ref: str, snap: SnapshotRow | None) -> str:
    state = "deleted" if snap is None else f"{snap.data_version}|{snap.posted}|{snap.deletion_mark}"
    return hashlib.sha256(f"{ib}|{entity}|{ref}|{state}".encode()).hexdigest()


class EntitySync:
    def __init__(
        self,
        store: Store,
        infobase: Infobase,
        ib_config: InfobaseConfig,
        entity: EntityConfig,
        *,
        agent_id: str,
        page_size: int = 500,
        batch_size: int = 200,
    ) -> None:
        self.store = store
        self.ib = infobase
        self.cfg = ib_config
        self.entity = entity
        self.agent_id = agent_id
        self.page_size = page_size
        self.batch_size = batch_size
        self.es = entity_set(infobase, entity.name)

    def _scan_fields(self) -> list[str]:
        fields = ["Ref_Key", "DataVersion", "DeletionMark"]
        if self.entity.is_document:
            fields += ["Posted", "Date"]
        if self.entity.org_field:
            fields.append(self.entity.org_field)
        return fields

    def _company(self, row: dict[str, Any]) -> CompanyConfig | None:
        field_name = self.entity.org_field
        if not field_name:
            # Entity without organisation (e.g. a catalog): belongs to the base, not one company.
            return None if len(self.cfg.companies) > 1 else self.cfg.companies[0]
        return self.cfg.company_for_org(row.get(field_name))

    def _message(
        self,
        ref: str,
        types: list[str],
        snap: SnapshotRow | None,
        obj: dict[str, Any] | None,
        company: CompanyConfig | None,
    ) -> tuple[str, str, dict[str, Any]]:
        payload = {
            "agent_id": self.agent_id,
            "infobase": self.cfg.alias,
            "infobase_role": self.cfg.role,
            # None = shared by every company of a multi-company base (e.g. counterparties)
            "stir": None if company is None else company.stir,
            "org_ref_key": None if company is None else company.org_ref_key,
            "entity": self.entity.name,
            "ref_key": ref,
            "changes": types,
            "data_version": None if snap is None else snap.data_version,
            "posted": None if snap is None else snap.posted,
            "deletion_mark": None if snap is None else snap.deletion_mark,
            "object": obj,
            "detected_at": time.time(),
            "source": "1c",
        }
        return (
            idempotency_key(self.cfg.alias, self.entity.name, ref, snap),
            "object_change",
            payload,
        )

    async def run(self) -> SyncResult:
        result = SyncResult(self.cfg.alias, self.entity.name)
        run_id = self.store.start_run(self.cfg.alias, self.entity.name)
        try:
            await self._run(result)
        except Exception as exc:  # recorded, re-raised for the caller's report
            self.store.finish_run(run_id, "error", result.rows_seen, result.changes, repr(exc))
            raise
        self.store.finish_run(run_id, "ok", result.rows_seen, result.changes)
        return result

    async def _run(self, result: SyncResult) -> None:
        before = self.store.snapshot(self.cfg.alias, self.entity.name)
        initial = not before
        seen: set[str] = set()
        upserts: list[tuple[str, SnapshotRow]] = []
        messages: list[tuple[str, str, dict[str, Any]]] = []

        def flush() -> None:
            if upserts or messages:
                result.queued += self.store.commit_changes(
                    self.cfg.alias, self.entity.name, upserts, [], messages
                )
                upserts.clear()
                messages.clear()

        select = None if initial else self._scan_fields()
        async for row in self.es.iterate(page_size=self.page_size, select=select):
            ref = str(row["Ref_Key"])
            result.rows_seen += 1
            company = self._company(row)
            if self.entity.org_field and company is None:
                result.foreign_org += 1
                continue
            seen.add(ref)
            doc_date = row.get("Date")
            if (
                self.entity.is_document
                and doc_date
                and (result.latest_doc_date is None or str(doc_date) > result.latest_doc_date)
            ):
                result.latest_doc_date = str(doc_date)
            snap = _snap(row)
            old = before.get(ref)
            types = change_types(old, snap)
            if not types:
                continue
            for t in types:
                if hasattr(result, t):
                    setattr(result, t, getattr(result, t) + 1)
            needs_body = "new" in types or "changed" in types
            obj: dict[str, Any] | None = None
            if needs_body:
                obj = row if initial else await self.es.get(ref)
            messages.append(self._message(ref, types, snap, obj, company))
            upserts.append((ref, snap))
            if len(messages) >= self.batch_size:
                flush()
        flush()

        # The scan finished without an exception, so anything not seen is gone from 1C.
        gone = [ref for ref in before if ref not in seen]
        if gone:
            msgs = [self._message(ref, ["deleted"], None, None, None) for ref in gone]
            result.deleted += len(gone)
            result.queued += self.store.commit_changes(
                self.cfg.alias, self.entity.name, [], gone, msgs
            )
