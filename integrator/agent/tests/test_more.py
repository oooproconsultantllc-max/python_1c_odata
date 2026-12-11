from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime

import pytest
from conftest import BANK, ORG, OTHER_ORG, make_doc, write_config

from buxout_1c_agent import eventlog
from buxout_1c_agent.agent import base_file_info, run_once
from buxout_1c_agent.config import ConfigError, load_config
from buxout_1c_agent.store import Store


@pytest.fixture(autouse=True)
def secrets(monkeypatch):
    monkeypatch.setenv("TEST_1C_PASSWORD", "секрет")
    monkeypatch.setenv("TEST_AGENT_TOKEN", "tok-123")


async def test_one_base_several_companies(tmp_path, fake_1c):
    fake_1c.docs[make_doc(0)["Ref_Key"]] = make_doc(0, org=ORG)
    fake_1c.docs[make_doc(1)["Ref_Key"]] = make_doc(1, org=OTHER_ORG)
    third = make_doc(2, org="33333333-3333-3333-3333-333333333333")
    fake_1c.docs[third["Ref_Key"]] = third
    path = write_config(
        tmp_path,
        fake_1c,
        "http://site.invalid",
        companies=[
            {"stir": "309601954", "org_ref_key": ORG},
            {"stir": "300000001", "org_ref_key": OTHER_ORG},
        ],
    )
    cfg = load_config(path)
    store = Store(cfg.state_path)
    report = await run_once(cfg, store, None)
    res = report["infobases"][0]["results"][0]
    assert res["new"] == 2 and res["foreign_org"] == 1
    by_stir = {i.payload["stir"]: i.payload["object"]["Организация_Key"] for i in store.pending(10)}
    assert by_stir == {"309601954": ORG, "300000001": OTHER_ORG}


def test_several_companies_need_org_keys(tmp_path, fake_1c):
    path = write_config(
        tmp_path,
        fake_1c,
        "http://site.invalid",
        companies=[{"stir": "309601954"}, {"stir": "300000001"}],
    )
    with pytest.raises(ConfigError):
        load_config(path)


def test_role_is_checked(tmp_path, fake_1c):
    path = write_config(tmp_path, fake_1c, "http://site.invalid", role="production")
    with pytest.raises(ConfigError):
        load_config(path)


async def test_freshness_reports_latest_document_date_and_base_file(tmp_path, fake_1c):
    fake_1c.docs[make_doc(0)["Ref_Key"]] = make_doc(0, Date="2026-08-03T00:00:00")
    fake_1c.docs[make_doc(1)["Ref_Key"]] = make_doc(1, Date="2026-11-11T12:00:00")
    base = tmp_path / "Khania_copy"
    base.mkdir()
    (base / "1Cv8.1CD").write_bytes(b"x" * 10)
    os.utime(base / "1Cv8.1CD", (1_700_000_000, 1_700_000_000))
    cfg = load_config(
        write_config(tmp_path, fake_1c, "http://site.invalid", role="archive", base_path=str(base))
    )
    report = await run_once(cfg, Store(cfg.state_path), None)
    ib = report["infobases"][0]
    assert ib["role"] == "archive"
    assert ib["latest_doc_date"] == "2026-11-11T12:00:00"
    assert ib["base_file_mtime"] == 1_700_000_000 and ib["base_file_bytes"] == 10
    # second (delta) run still knows the latest date from the cheap scan
    report = await run_once(cfg, Store(cfg.state_path), None)
    assert report["infobases"][0]["latest_doc_date"] == "2026-11-11T12:00:00"


def test_base_file_missing_is_reported_not_guessed(tmp_path, fake_1c):
    cfg = load_config(
        write_config(tmp_path, fake_1c, "http://site.invalid", base_path=str(tmp_path / "nope"))
    )
    info = base_file_info(cfg.infobases[0])
    assert "base_file_error" in info and "base_file_mtime" not in info


# event log -----------------------------------------------------------------------------------


def _fake_lgd(path):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE UserCodes (code INTEGER, name TEXT, uuid TEXT);
        CREATE TABLE EventCodes (code INTEGER, name TEXT);
        CREATE TABLE MetadataCodes (code INTEGER, name TEXT, uuid TEXT);
        CREATE TABLE EventLog (rowID INTEGER PRIMARY KEY, severity INTEGER, date INTEGER,
            userCode INTEGER, eventCode INTEGER, metadataCodes TEXT, dataPresentation TEXT,
            transactionStatus INTEGER);
        """
    )
    db.executemany("INSERT INTO UserCodes VALUES (?, ?, '')", [(1, "Бухгалтер 1"), (2, "Бош бух")])
    db.executemany(
        "INSERT INTO EventCodes VALUES (?, ?)",
        [(1, "_$Session$_.Start"), (2, "_$Data$_.New"), (3, "_$Data$_.Post")],
    )
    db.execute("INSERT INTO MetadataCodes VALUES (1, 'Документ.ПоступлениеНаРасчетныйСчет', '')")
    when = int((datetime(2026, 12, 11, 10, 25) - datetime(1, 1, 1)).total_seconds() * 10000)
    db.executemany(
        "INSERT INTO EventLog VALUES (?, 1, ?, ?, ?, ?, ?, 0)",
        [
            (1, when, 1, 1, "", None),
            (2, when, 1, 2, "1", "Поступление на расчетный счет 000000055"),
            (3, when + 10000 * 60, 2, 3, "1", "Поступление на расчетный счет 000000055"),
        ],
    )
    db.commit()
    db.close()


def test_eventlog_reads_who_and_when(tmp_path):
    log = tmp_path / "base" / "1Cv8Log"
    log.mkdir(parents=True)
    _fake_lgd(log / "1Cv8.lgd")
    assert eventlog.detect_format(tmp_path / "base")["format"] == "sqlite"
    events = eventlog.read_events(log / "1Cv8.lgd")
    assert [(e.user, e.change) for e in events] == [("Бухгалтер 1", "new"), ("Бош бух", "posted")]
    assert events[0].time == datetime(2026, 12, 11, 10, 25)
    assert events[0].metadata == "Документ.ПоступлениеНаРасчетныйСчет"
    assert [e.row_id for e in eventlog.read_events(log / "1Cv8.lgd", after_row_id=2)] == [3]
    assert "EventLog" in eventlog.inspect(log / "1Cv8.lgd")


def test_eventlog_is_opened_read_only(tmp_path):
    path = tmp_path / "1Cv8.lgd"
    _fake_lgd(path)
    with eventlog._connect(path) as db, pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM EventLog")


def test_eventlog_unknown_layout_is_an_error_not_a_guess(tmp_path):
    path = tmp_path / "1Cv8.lgd"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE EventLog (rowID INTEGER, date INTEGER)")
    db.close()
    with pytest.raises(eventlog.EventLogError):
        eventlog.read_events(path)


def test_eventlog_text_format_detected(tmp_path):
    (tmp_path / "1Cv8Log").mkdir()
    (tmp_path / "1Cv8Log" / "1Cv8.lgf").write_text("x")
    assert eventlog.detect_format(tmp_path)["format"] == "text"


def test_example_config_loads():
    here = os.path.dirname(__file__)
    cfg = load_config(os.path.join(here, "..", "agent.example.json"))
    assert cfg.infobases[0].role == "test" and cfg.site_url.startswith("https://")
    assert json.dumps([e.name for e in cfg.infobases[0].entities], ensure_ascii=False)
    assert BANK in [e.name for e in cfg.infobases[0].entities]
