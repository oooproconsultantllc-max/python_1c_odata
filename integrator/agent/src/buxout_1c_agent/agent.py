"""The agent loop: sync every configured infobase, push the outbox, report status."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import aiohttp

from buxout_1c_agent import __version__
from buxout_1c_agent.config import AgentConfig, InfobaseConfig
from buxout_1c_agent.readonly import ReadOnlyInfobase
from buxout_1c_agent.site_client import SiteClient
from buxout_1c_agent.store import Store
from buxout_1c_agent.sync import EntitySync, SyncResult

_LOG = logging.getLogger(__name__)


def open_infobase(cfg: InfobaseConfig, **kwargs: Any) -> ReadOnlyInfobase:
    return ReadOnlyInfobase(
        cfg.server, cfg.infobase, cfg.username, cfg.password(), retries=2, **kwargs
    )


async def probe(cfg: InfobaseConfig) -> dict[str, Any]:
    """Connect, read $metadata and report which configured entity sets exist."""
    async with open_infobase(cfg, timeout=60) as ib:
        names = await ib.entity_sets()
        configured = [e.name for e in cfg.entities]
        return {
            "alias": cfg.alias,
            "entity_sets": len(names),
            "missing": [n for n in configured if n not in names],
            "documents": sorted(n for n in names if n.startswith("Document_")),
            "accounting_registers": sorted(n for n in names if n.startswith("AccountingRegister_")),
        }


def base_file_info(ib_cfg: InfobaseConfig) -> dict[str, Any]:
    """Size and last write time of a file infobase (1Cv8.1CD), if its folder is configured."""
    if not ib_cfg.base_path:
        return {}
    path = Path(ib_cfg.base_path) / "1Cv8.1CD"
    try:
        st = path.stat()
    except OSError as exc:
        return {"base_file_error": f"{type(exc).__name__}: {path}"}
    return {"base_file_mtime": st.st_mtime, "base_file_bytes": st.st_size}


async def sync_infobase(cfg: AgentConfig, ib_cfg: InfobaseConfig, store: Store) -> dict[str, Any]:
    status: dict[str, Any] = {
        "alias": ib_cfg.alias,
        "role": ib_cfg.role,
        "companies": [c.stir for c in ib_cfg.companies],
        "results": [],
        **base_file_info(ib_cfg),
    }
    try:
        async with open_infobase(ib_cfg) as ib:
            for entity in ib_cfg.entities:
                runner = EntitySync(
                    store,
                    ib,
                    ib_cfg,
                    entity,
                    agent_id=cfg.agent_id,
                    page_size=cfg.page_size,
                    batch_size=cfg.batch_size,
                )
                try:
                    res: SyncResult = await runner.run()
                    status["results"].append(res.__dict__)
                except Exception as exc:  # noqa: BLE001 - one entity failing must not stop the others
                    _LOG.exception("%s %s failed", ib_cfg.alias, entity.name)
                    status["results"].append({"entity": entity.name, "error": repr(exc)})
        status["odata"] = "ok"
        dates = [r.get("latest_doc_date") for r in status["results"] if r.get("latest_doc_date")]
        status["latest_doc_date"] = max(dates) if dates else None
    except Exception as exc:  # noqa: BLE001 - report the base as offline
        _LOG.warning("%s unreachable: %r", ib_cfg.alias, exc)
        status["odata"] = "error"
        status["error"] = repr(exc)
    status["finished_at"] = time.time()
    return status


async def run_once(cfg: AgentConfig, store: Store, site: SiteClient | None) -> dict[str, Any]:
    report = {
        "agent_id": cfg.agent_id,
        "version": __version__,
        "infobases": [await sync_infobase(cfg, ib, store) for ib in cfg.infobases],
    }
    if site is not None:
        report["pushed"] = await site.push(store, cfg.batch_size)
    report["outbox_pending"] = store.pending_count()
    return report


async def run_forever(cfg: AgentConfig) -> None:
    store = Store(cfg.state_path)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        site = SiteClient(cfg.site_url, cfg.agent_id, cfg.token(), session=session)
        last_sync = 0.0
        last_report: dict[str, Any] = {}
        while True:
            now = time.time()
            force = False
            try:
                force = bool(await site.jobs())
            except Exception as exc:  # noqa: BLE001 - offline is normal
                _LOG.info("jobs unavailable: %r", exc)
            if force or now - last_sync >= cfg.sync_interval_seconds:
                last_report = await run_once(cfg, store, site)
                last_sync = now
            else:
                await site.push(store, cfg.batch_size)
            try:
                await site.heartbeat(
                    {
                        "agent_id": cfg.agent_id,
                        "version": __version__,
                        "outbox_pending": store.pending_count(),
                        "last_sync_at": last_sync,
                        "infobases": [
                            {
                                k: ib.get(k)
                                for k in (
                                    "alias",
                                    "role",
                                    "companies",
                                    "odata",
                                    "error",
                                    "latest_doc_date",
                                    "base_file_mtime",
                                )
                            }
                            for ib in last_report.get("infobases", [])
                        ],
                    }
                )
            except Exception as exc:  # noqa: BLE001 - offline is normal
                _LOG.info("heartbeat failed (offline?): %r", exc)
            await asyncio.sleep(cfg.heartbeat_seconds)
