"""Outbound-only HTTPS client to the BUXOUT SPACE Agent Gateway.

Endpoints (the site side implements them; see docs in integrator/README.md):

* ``POST {site}/api/onec-agent/heartbeat``  agent status, infobase status, outbox length
* ``POST {site}/api/onec-agent/changes``     a batch of outbox items; the site answers with the
  idempotency keys it stored (``{"accepted": [...]}``); keys it already had count as accepted
* ``GET  {site}/api/onec-agent/jobs``        manual / period re-sync jobs for this agent
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

from buxout_1c_agent.store import Store

_LOG = logging.getLogger(__name__)


class SiteClient:
    def __init__(
        self, site_url: str, agent_id: str, token: str, *, session: aiohttp.ClientSession
    ) -> None:
        self.base = site_url.rstrip("/") + "/api/onec-agent"
        self.agent_id = agent_id
        self.session = session
        self.headers = {"Authorization": f"Bearer {token}", "X-Agent-Id": agent_id}

    async def heartbeat(self, status: dict[str, Any]) -> None:
        async with self.session.post(
            f"{self.base}/heartbeat", json=status, headers=self.headers
        ) as resp:
            resp.raise_for_status()

    async def jobs(self) -> list[dict[str, Any]]:
        async with self.session.get(f"{self.base}/jobs", headers=self.headers) as resp:
            resp.raise_for_status()
            data = await resp.json()
            return list(data.get("jobs", []))

    async def push(self, store: Store, batch_size: int) -> int:
        """Send pending outbox items until empty or the site fails. Returns items accepted."""
        sent = 0
        while True:
            items = store.pending(batch_size)
            if not items:
                return sent
            body = {
                "agent_id": self.agent_id,
                "items": [
                    {"idempotency_key": i.idempotency_key, "kind": i.kind, "payload": i.payload}
                    for i in items
                ],
            }
            try:
                async with self.session.post(
                    f"{self.base}/changes", json=body, headers=self.headers
                ) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
            except (aiohttp.ClientError, TimeoutError) as exc:
                store.mark_failed([i.id for i in items], repr(exc))
                _LOG.warning("site unreachable, %d items stay queued: %r", len(items), exc)
                return sent
            accepted = set(data.get("accepted", []))
            ok_ids = [i.id for i in items if i.idempotency_key in accepted]
            bad_ids = [i.id for i in items if i.idempotency_key not in accepted]
            if ok_ids:
                store.mark_sent(ok_ids)
                sent += len(ok_ids)
            if bad_ids:
                store.mark_failed(bad_ids, f"site rejected: {data.get('errors')}")
                return sent
