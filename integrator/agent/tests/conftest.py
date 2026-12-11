"""Fake published 1C infobase and fake BUXOUT SPACE Agent Gateway for agent tests."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any
from urllib.parse import unquote

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

BANK = "Document_ПоступлениеНаРасчетныйСчет"
ORG = "11111111-1111-1111-1111-111111111111"
OTHER_ORG = "22222222-2222-2222-2222-222222222222"


def make_doc(i: int, org: str = ORG, **extra: Any) -> dict[str, Any]:
    row = {
        "Ref_Key": str(uuid.UUID(int=i + 1)),
        "DataVersion": "AAAAAQAAAAA=",
        "Number": f"{i:06d}",
        "Date": "2026-12-01T00:00:00",
        "Posted": True,
        "DeletionMark": False,
        "Организация_Key": org,
        "СуммаДокумента": 1000 * (i + 1),
    }
    row.update(extra)
    return row


class Fake1C:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str]] = []
        self.fail_after_rows: int | None = None
        self.server: TestServer | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.requests.append((request.method, unquote(request.path_qs)))
        if request.method != "GET":
            return web.json_response({"odata.error": "writes not allowed in test"}, status=405)
        tail = request.path.split("/odata/standard.odata/", 1)[-1]
        if tail == "$metadata":
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?><edmx:Edmx xmlns:edmx='
                '"http://schemas.microsoft.com/ado/2007/06/edmx" Version="1.0"><edmx:DataServices>'
                '<Schema xmlns="http://schemas.microsoft.com/ado/2009/11/edm" '
                'Namespace="StandardODATA"><EntityContainer Name="InfoBase" '
                'm:IsDefaultEntityContainer="true" xmlns:m='
                '"http://schemas.microsoft.com/ado/2007/08/dataservices/metadata">'
                f'<EntitySet Name="{BANK}" EntityType="StandardODATA.{BANK}"/>'
                "</EntityContainer></Schema></edmx:DataServices></edmx:Edmx>"
            )
            return web.Response(text=xml, content_type="application/xml")
        m = re.fullmatch(re.escape(BANK) + r"\(guid'([0-9a-f-]+)'\)", tail)
        if m:
            doc = self.docs.get(m.group(1))
            if doc is None:
                return web.json_response({"odata.error": {"code": "6"}}, status=404)
            return web.json_response(doc)
        if tail == BANK:
            rows = sorted(self.docs.values(), key=lambda r: r["Ref_Key"])
            skip = int(request.query.get("$skip", 0))
            top = int(request.query.get("$top", 10**9))
            if self.fail_after_rows is not None and skip >= self.fail_after_rows:
                return web.Response(status=500, text="1C crashed")
            page = rows[skip : skip + top]
            select = request.query.get("$select")
            if select:
                keep = [s.strip() for s in select.split(",")]
                page = [{k: r.get(k) for k in keep} for r in page]
            return web.json_response({"value": page})
        return web.json_response({"odata.error": {"code": "404"}}, status=404)


class FakeSite:
    def __init__(self) -> None:
        self.stored: dict[str, dict[str, Any]] = {}
        self.heartbeats: list[dict[str, Any]] = []
        self.online = True
        self.auth: list[str] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.auth.append(request.headers.get("Authorization", ""))
        if not self.online:
            return web.Response(status=503)
        if request.path.endswith("/heartbeat"):
            self.heartbeats.append(await request.json())
            return web.json_response({"ok": True})
        if request.path.endswith("/jobs"):
            return web.json_response({"jobs": []})
        if request.path.endswith("/changes"):
            body = await request.json()
            accepted = []
            for item in body["items"]:
                self.stored.setdefault(item["idempotency_key"], item)
                accepted.append(item["idempotency_key"])
            return web.json_response({"accepted": accepted})
        return web.Response(status=404)


@pytest.fixture
async def fake_1c():
    fake = Fake1C()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    server = TestServer(app)
    await server.start_server()
    fake.server = server
    yield fake
    await server.close()


@pytest.fixture
async def fake_site():
    fake = FakeSite()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url("")).rstrip("/")  # type: ignore[attr-defined]
    yield fake
    await server.close()


def write_config(tmp_path, fake_1c, site_url: str, **ib_extra: Any):
    cfg = {
        "agent_id": "test-agent",
        "site_url": site_url,
        "allow_insecure_site": True,
        "token_env": "TEST_AGENT_TOKEN",
        "state_path": str(tmp_path / "state.sqlite3"),
        "page_size": 3,
        "batch_size": 2,
        "infobases": [
            {
                "alias": "khania",
                "server": str(fake_1c.server.make_url("")).rstrip("/"),
                "infobase": "khania",
                "username": "odata_read",
                "password_env": "TEST_1C_PASSWORD",
                "stir": "309601954",
                "org_ref_key": ORG,
                "entities": [{"name": BANK, "org_field": "Организация_Key"}],
                **ib_extra,
            }
        ],
    }
    path = tmp_path / "agent.json"
    path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    return path
