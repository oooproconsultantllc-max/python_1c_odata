from __future__ import annotations

import json

import aiohttp
import pytest
from conftest import BANK, OTHER_ORG, make_doc, write_config

from buxout_1c_agent.agent import open_infobase, probe, run_once
from buxout_1c_agent.config import ConfigError, load_config
from buxout_1c_agent.readonly import WriteBlocked
from buxout_1c_agent.site_client import SiteClient
from buxout_1c_agent.store import SnapshotRow, Store
from buxout_1c_agent.sync import change_types


@pytest.fixture(autouse=True)
def secrets(monkeypatch):
    monkeypatch.setenv("TEST_1C_PASSWORD", "секрет")
    monkeypatch.setenv("TEST_AGENT_TOKEN", "tok-123")


def _counts(report):
    res = report["infobases"][0]["results"][0]
    return {
        k: res[k]
        for k in (
            "new",
            "changed",
            "posted",
            "unposted",
            "marked",
            "deleted",
            "foreign_org",
            "queued",
            "rows_seen",
        )
    }


async def _run(cfg, store, site_url=None):
    if site_url is None:
        return await run_once(cfg, store, None)
    async with aiohttp.ClientSession() as session:
        site = SiteClient(site_url, cfg.agent_id, cfg.token(), session=session)
        return await run_once(cfg, store, site)


# change detection ---------------------------------------------------------------------------


def test_change_types():
    a = SnapshotRow("v1", True, False)
    assert change_types(None, a) == ["new"]
    assert change_types(a, None) == ["deleted"]
    assert change_types(a, a) == []
    assert change_types(a, SnapshotRow("v2", False, False)) == ["changed", "unposted"]
    assert change_types(SnapshotRow("v1", False, False), SnapshotRow("v2", True, True)) == [
        "changed",
        "posted",
        "marked",
    ]


# full flow -----------------------------------------------------------------------------------


async def test_initial_then_delta_sync(tmp_path, fake_1c):
    for i in range(7):
        fake_1c.docs[make_doc(i)["Ref_Key"]] = make_doc(i)
    cfg = load_config(write_config(tmp_path, fake_1c, "http://site.invalid"))
    store = Store(cfg.state_path)

    first = _counts(await _run(cfg, store))
    assert first["new"] == 7 and first["queued"] == 7 and first["rows_seen"] == 7
    # initial load reads full rows in pages; no per-object GETs
    assert not any("guid'" in path for _, path in fake_1c.requests)

    fake_1c.requests.clear()
    second = _counts(await _run(cfg, store))
    assert second["queued"] == 0 and second["new"] == 0
    # delta scan asks only for the cheap columns
    scans = [p for _, p in fake_1c.requests if BANK + "?" in p]
    assert scans and all("$select=Ref_Key,DataVersion,DeletionMark,Posted" in p for p in scans)

    refs = sorted(fake_1c.docs)
    fake_1c.docs[refs[0]].update(DataVersion="AAAAAgAAAAA=", СуммаДокумента=555)
    fake_1c.docs[refs[1]].update(Posted=False, DataVersion="AAAAAwAAAAA=")
    fake_1c.docs[refs[2]].update(DeletionMark=True, DataVersion="AAAABAAAAAA=")
    del fake_1c.docs[refs[3]]
    fake_1c.docs[make_doc(50)["Ref_Key"]] = make_doc(50)
    third = _counts(await _run(cfg, store))
    assert third["new"] == 1
    assert third["changed"] == 3
    assert third["unposted"] == 1
    assert third["marked"] == 1
    assert third["deleted"] == 1
    assert third["queued"] == 5
    assert store.pending_count() == 7 + 5


async def test_other_company_rows_are_never_queued(tmp_path, fake_1c):
    fake_1c.docs[make_doc(0)["Ref_Key"]] = make_doc(0)
    foreign = make_doc(1, org=OTHER_ORG)
    fake_1c.docs[foreign["Ref_Key"]] = foreign
    cfg = load_config(write_config(tmp_path, fake_1c, "http://site.invalid"))
    store = Store(cfg.state_path)
    counts = _counts(await _run(cfg, store))
    assert counts["foreign_org"] == 1 and counts["queued"] == 1
    payloads = [i.payload for i in store.pending(100)]
    assert all(p["object"]["Организация_Key"] != OTHER_ORG for p in payloads)
    assert all(p["stir"] == "309601954" for p in payloads)


async def test_failed_scan_does_not_report_deletions(tmp_path, fake_1c):
    for i in range(7):
        fake_1c.docs[make_doc(i)["Ref_Key"]] = make_doc(i)
    cfg = load_config(write_config(tmp_path, fake_1c, "http://site.invalid"))
    store = Store(cfg.state_path)
    await _run(cfg, store)
    before = store.pending_count()
    fake_1c.fail_after_rows = 3  # 1C dies mid-scan
    report = await _run(cfg, store)
    assert "error" in report["infobases"][0]["results"][0]
    assert store.pending_count() == before  # nothing marked deleted
    assert store.last_runs(1)[0]["status"] == "error"


async def test_offline_site_keeps_outbox_and_resends_once(tmp_path, fake_1c, fake_site):
    for i in range(5):
        fake_1c.docs[make_doc(i)["Ref_Key"]] = make_doc(i)
    cfg = load_config(write_config(tmp_path, fake_1c, fake_site.url))
    store = Store(cfg.state_path)

    fake_site.online = False
    report = await _run(cfg, store, fake_site.url)
    assert report["pushed"] == 0 and report["outbox_pending"] == 5

    # agent restarts (new Store object on the same file): nothing is lost
    store.close()
    store = Store(cfg.state_path)
    assert store.pending_count() == 5

    fake_site.online = True
    report = await _run(cfg, store, fake_site.url)
    assert report["pushed"] == 5 and report["outbox_pending"] == 0
    assert len(fake_site.stored) == 5
    assert set(fake_site.auth) == {"Bearer tok-123"}

    # same state again -> same idempotency keys -> site would not duplicate
    report = await _run(cfg, store, fake_site.url)
    assert report["pushed"] == 0 and len(fake_site.stored) == 5


# safety --------------------------------------------------------------------------------------


async def test_agent_cannot_write_to_1c(tmp_path, fake_1c):
    cfg = load_config(write_config(tmp_path, fake_1c, "http://site.invalid"))
    async with open_infobase(cfg.infobases[0]) as ib:
        with pytest.raises(WriteBlocked):
            await ib.post(BANK, json={"Number": "x"})
        with pytest.raises(WriteBlocked):
            await ib.patch(BANK, key=make_doc(0)["Ref_Key"], json={"Number": "x"})
        with pytest.raises(WriteBlocked):
            await ib.delete(BANK, key=make_doc(0)["Ref_Key"])
    assert all(method == "GET" for method, _ in fake_1c.requests)


def test_config_rejects_inline_secrets(tmp_path, fake_1c):
    path = write_config(tmp_path, fake_1c, "http://site.invalid", password="plain")
    with pytest.raises(ConfigError):
        load_config(path)


def test_config_requires_https_site(tmp_path, fake_1c):
    path = write_config(tmp_path, fake_1c, "http://site.example")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("allow_insecure_site")
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_config_checks_stir(tmp_path, fake_1c):
    path = write_config(tmp_path, fake_1c, "http://site.invalid", stir="12345")
    with pytest.raises(ConfigError):
        load_config(path)


async def test_probe_lists_missing_entity_sets(tmp_path, fake_1c):
    path = write_config(
        tmp_path,
        fake_1c,
        "http://site.invalid",
        entities=[BANK, "Document_СчетФактураПолученный"],
    )
    cfg = load_config(path)
    out = await probe(cfg.infobases[0])
    assert out["missing"] == ["Document_СчетФактураПолученный"]
    assert BANK in out["documents"]
