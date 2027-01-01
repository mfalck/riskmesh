"""
The demo data: dates relative to the day it is loaded, three sizes, a history with closed periods,
marked as demo data in every client and report, never loaded over real data, and a guided tour.
"""

import io
import json
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain.errors import ConflictError
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services.datasets import seed
from riskmesh.services.demo import REFERENCE, Dates
from riskmesh.services.demo_history import closing_plan
from riskmesh.storage import MemoryRepository

DAY = date(2026, 12, 7)


@pytest.fixture(scope="module")
def history():
    """The history, loaded once (closing is shrunk by conftest.py in each test, so it is built here)."""
    from riskmesh.domain import closing
    saved = (closing.BLOCK_YEARS, closing.STAGES, closing.MUST_ACCEPT, closing.CONTROL_BLOCKS)
    closing.BLOCK_YEARS, closing.STAGES, closing.MUST_ACCEPT, closing.CONTROL_BLOCKS = 2_000, (3,), (), 2
    try:
        svc = RiskService(MemoryRepository())
        seed(svc, "demo-history", today=date.today())
        return svc
    finally:
        closing.BLOCK_YEARS, closing.STAGES, closing.MUST_ACCEPT, closing.CONTROL_BLOCKS = saved


# -- dates ----------------------------------------------------------------------------------------------

def test_dates_move_by_whole_months_and_never_into_the_future():
    assert Dates(REFERENCE)("2026-10-21T07:40") == "2026-10-21T07:40"  # on the day it was written for: as written
    later = Dates(date(2027, 3, 10))  # before the 25th: three whole months
    assert later.months == 3 and later("2026-10-21") == "2027-01-21"
    assert later("2026-06-30") == "2026-09-30" and later("2026-08-31") == "2026-11-30"  # month-ends stay
    assert later.us("9/2/2026") == "12/2/2026" and later.year(2027) == 2027
    for today in (date(2026, 12, 1), date(2027, 2, 28), date(2028, 1, 24)):
        assert Dates(today)("2026-11-25") <= today.isoformat()


def test_the_small_demo_is_marked_and_moves_with_the_day():
    a, b = RiskService(MemoryRepository()), RiskService(MemoryRepository())
    seed(a, "demo", today=REFERENCE)
    earlier = date(2026, 8, 27)   # in the past: a result cannot be dated in the future
    seed(b, "demo", today=earlier)
    assert a.is_demo and a.dataset_info().name == "demo" and "DEMO DATA" in a.demo_notice()
    def handled(svc):
        return next(i.detected_at for i in svc.list_incidents() if i.status == "CLOSED")
    assert handled(a) == "2026-10-21T07:40" and handled(b) == Dates(earlier)("2026-10-21T07:40") != handled(a)
    assert sorted(r.name for r in a.list_risks()) == sorted(r.name for r in b.list_risks())
    assert len(a.list_risks()) == 7


# -- never over real data -------------------------------------------------------------------------------

def test_demo_data_is_never_loaded_over_real_data():
    svc = RiskService(MemoryRepository())
    svc.create_user("ada", "admin", "correct horse battery")
    seed(svc, "demo")  # users only: nothing real to lose
    seed(svc, "demo")  # demo data may be loaded again
    real = RiskService(MemoryRepository())
    real.create_business_unit("Our company")
    before = real.export_data()
    for name in ("demo", "demo-history", "omin"):
        with pytest.raises(ConflictError, match="workspace of its own"):
            seed(real, name)
    assert real.export_data() == before and not real.is_demo


def test_the_mark_goes_along_with_the_data():
    svc = RiskService(MemoryRepository())
    seed(svc, "demo", today=REFERENCE)
    exported = svc.export_data()
    assert [d["name"] for d in exported["dataset_infos"]] == ["demo"]
    other = RiskService(MemoryRepository())
    other.import_data(json.loads(json.dumps(exported)))
    assert other.is_demo  # wherever the data ends up, it says what it is
    restored = RiskService(MemoryRepository())
    restored.restore_data(svc.backup_data())
    assert restored.is_demo and restored.verify_audit()["ok"]
    other.import_data({k: v for k, v in exported.items() if k != "dataset_infos"})  # replacing everything
    assert not other.is_demo


# -- the history ----------------------------------------------------------------------------------------

def test_the_closing_plan_is_the_last_two_years_and_four_quarters():
    assert closing_plan(DAY) == [(date(2024, 12, 31), ["2024"]), (date(2025, 12, 31), ["2025", "2025-Q4"]),
                                 (date(2026, 3, 31), ["2026-Q1"]), (date(2026, 6, 30), ["2026-Q2"]),
                                 (date(2026, 9, 30), ["2026-Q3"])]
    assert [keys for _, keys in closing_plan(date(2027, 1, 15))][-1] == ["2026", "2026-Q4"]
    assert [keys for _, keys in closing_plan(date(2026, 3, 31))][-1] == ["2026-Q1"]  # ended today: closed


def test_the_history_tells_its_story(history):
    svc, today = history, date.today()
    assert svc.is_demo and svc.dataset_info().loaded_on == today.isoformat()
    assert sorted(p.key for p in svc.list_periods()) == sorted(k for _, keys in closing_plan(today) for k in keys)
    assert all(p.status == "closed" for p in svc.list_periods())
    changes = {e["event_type"] for e in svc.organisation_history()}
    assert {"SPLIT", "MERGED"} <= changes
    names = {u.name for u in svc.list_business_units()}
    assert {"Sales", "Marketing", "Technology"} <= names and "IT" not in names
    trend = [round(p["value"]) for p in svc.trend("eal_residual")]
    assert len(set(trend)) >= 4  # the figures change over the years
    overdue = [f for f in svc.list_findings() if f.status != "CLOSED" and f.due_at < today.isoformat()]
    assert [f.title for f in overdue] == ["Shared admin account on the payment server"]
    assert [i.title for i in svc.list_incidents(open_only=True)] == ["Data centre power loss"]
    assert len(svc.list_import_files()) >= 7  # a scan every quarter
    assert all(d.created_at for d in svc.list_drivers())
    assert svc.verify_audit()["ok"]


def test_the_tour_points_at_what_there_is_to_find(history):
    steps = history.demo_tour()
    ids = [s["id"] for s in steps]
    assert ids == ["demo", "reorganisations", "appetite", "concentration", "incident", "findings", "kris",
                   "periods", "methods", "decisions", "audit"]
    text = {s["id"]: s for s in steps}
    assert "IT risk tolerance" in text["appetite"]["title"]
    assert "Nordic Cloud A/S" in text["concentration"]["title"]
    assert "Shared admin account" in text["findings"]["text"]
    assert all(s["web"].startswith("/") for s in steps)
    assert RiskService(MemoryRepository()).demo_tour() == []  # real data has no tour
    pytest.importorskip("PySide6")  # the desktop app is optional
    from riskmesh.gui.app import MainWindow
    assert all(s["gui"] is None or s["gui"] in MainWindow.PAGES for s in steps)


def test_the_tour_is_in_danish_in_the_desktop_application(history):
    pytest.importorskip("PySide6")
    from riskmesh.gui import i18n
    steps = history.demo_tour()
    i18n.set_language("da")
    try:
        english = [text for s in steps for text in (s["title"], s["text"]) if i18n.tr(text) == text]
        text = {s["id"]: i18n.tr(s["text"]) for s in steps}
    finally:
        i18n.set_language("en")
    assert english == []
    # what is put together from the data is translated too, and the names in it are kept
    assert "Sales and Marketing blev delt i Sales og Marketing den" in text["reorganisations"]
    assert "status inddæmmet" in text["incident"]
    assert f"(kritisk, PT-{date.today().year - 1}-01)" in text["findings"]


def test_the_large_set_has_500_risks_and_loads_quickly():
    svc = RiskService(MemoryRepository())
    began = time.perf_counter()
    seed(svc, "demo-large", today=DAY)
    assert time.perf_counter() - began < 60
    assert len(svc.list_risks()) == 500 and len(svc.list_business_units()) == 49
    assert svc.is_demo and not svc.list_periods()
    assert len({r.name for r in svc.list_risks()}) == 500


# -- marked in every client and report ------------------------------------------------------------------

@pytest.fixture
def demo():
    svc = RiskService(MemoryRepository())
    seed(svc, "demo", today=REFERENCE)
    return svc


def test_reports_say_it_is_demo_data(demo):
    from openpyxl import load_workbook

    from riskmesh.services.reporting import facts_to_csv
    customer = demo.list_customers()[0]
    report = demo.customer_report(customer.id)
    assert report["demo_notice"] == demo.demo_notice()
    assert "DEMO DATA" in demo.customer_report_html(customer.id)
    for content in (demo.export_excel(), demo.export_customer_workbook(customer.id)):
        assert "DEMO DATA" in load_workbook(io.BytesIO(content))["Read me"]["A1"].value
    demo.close_period("2026-11")
    facts = demo.period_facts()
    csv = facts_to_csv(facts, demo.period_details(), demo.facts_certainty(facts), demo.demo_notice())
    header, first = csv.lstrip("﻿").splitlines()[:2]
    assert header.startswith("demo_data,") and first.startswith('"DEMO DATA')


def test_reports_of_real_data_are_unchanged():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("Real")
    service = svc.create_service(unit.id, "Portal")
    customer = svc.create_customer("Customer", service_ids=[service.id])
    assert svc.demo_notice() is None and "demo_notice" not in svc.customer_report(customer.id)
    assert "DEMO" not in svc.customer_report_html(customer.id)


def test_the_api_says_it_is_demo_data(demo):
    with TestClient(create_app(demo, Settings(backend="memory", api_key=None))) as client:
        info = client.get("/api/demo").json()
        assert info["demo"] and info["notice"] == demo.demo_notice() and info["dataset"]["name"] == "demo"
        assert client.get("/api/auth/config").json()["workspace"]["demo"] is True
        assert client.get("/api/auth/me").json()["demo"] is True
        tour = client.get("/api/demo/tour").json()
        assert tour[0]["id"] == "demo" and {"title", "text", "where", "web", "gui"} <= set(tour[0])
        disposition = client.get("/api/export.xlsx").headers["content-disposition"]
        assert 'filename="DEMO-riskmesh-' in disposition
    with TestClient(create_app(RiskService(MemoryRepository()), Settings(backend="memory", api_key=None))) as client:
        assert client.get("/api/demo").json() == {"demo": False, "notice": None, "dataset": None}
        assert client.get("/api/demo/tour").json() == []


def test_the_cli_says_it_is_demo_data(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation.cli import main
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "data.json"))
    assert main(["demo"]) == 0
    assert "DEMO DATA" in capsys.readouterr().out
    assert main(["risks"]) == 0
    out = capsys.readouterr()
    assert "DEMO DATA" in out.err and "DEMO" not in out.out  # output for other programs is unchanged
    assert main(["tour"]) == 0
    assert "1. This is demo data" in capsys.readouterr().out


def test_the_cli_refuses_to_load_demo_data_over_real_data(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation.cli import main
    from riskmesh.storage import JsonRepository
    path = tmp_path / "real.json"
    RiskService(JsonRepository(str(path))).create_business_unit("Our company")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(path))
    assert main(["demo"]) == 1
    assert "workspace of its own" in capsys.readouterr().err
    assert [u.name for u in RiskService(JsonRepository(str(path))).list_business_units()] == ["Our company"]


def test_the_demo_has_threats_and_a_coverage_story():
    from riskmesh.services import RiskService
    from riskmesh.services.demo import seed_demo
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    reg, cov = svc.threat_register(), svc.threat_coverage()
    assert len(reg["actors"]) == len(reg["threats"]) == len(reg["weaknesses"]) == 3
    assert reg["unlinked_risks"] == []  # every cyber risk has a threat
    s = cov["summary"]
    assert s["partly"] and s["gaps"]
    # covered means stopped most of the time, by the controls' effects: the demo's EDR stops 60%, the backups
    # only reduce the loss, so nothing is covered
    for row in cov["techniques"]:
        assert (row["coverage"] == "covered") == (row["in_place"] >= 0.9)
        for c in row["controls"]:
            assert c["stops"] == pytest.approx(c["in_place"] * c["effect"])
    assert cov["notes"] and "No ATT&CK catalogue" in cov["notes"][0]
