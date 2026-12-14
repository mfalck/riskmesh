"""The overview for each role: management, the risk manager and one risk owner."""

import os

import pytest

from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import Person, User
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository())
    seed_demo(s)
    return s


def cards(d):
    return {c["key"]: c for c in d["cards"]}


def person(svc, name):
    return next(p for p in svc.repo.list(Person) if p.name == name)


def test_management(svc):
    d = svc.role_dashboard("management")
    c = cards(d)
    summary = svc.dashboard_summary()
    assert c["expected"]["value"] == pytest.approx(summary["expected_annual_loss_total"])
    assert c["p99"]["value"] > c["expected"]["value"]
    assert c["appetite"]["value"] == 1 and c["appetite"]["level"] == "bad"
    top = d["tables"][0]["rows"]
    assert [r[3] for r in top] == sorted((r[3] for r in top), reverse=True) and len(top) == 5
    assert "change" not in c                                         # no closed period yet


def test_the_change_since_the_last_closed_period(svc):
    svc.close_period("2026-11")
    c = cards(svc.role_dashboard("management"))
    assert c["change"]["label"] == "Change since 2026-11" and c["change"]["value"] == pytest.approx(0, abs=1)


def test_risk_manager_lists_what_needs_doing(svc):
    d = svc.role_dashboard("risk_manager")
    c = cards(d)
    todo = d["tables"][0]["rows"]
    assert c["no_owner"]["value"] == sum(1 for r in todo if r[0] == "Risk without an owner") == 1
    assert ["Risk without an owner", "Fire at headquarters", "Headquarters"] in todo
    assert c["findings"]["value"] == sum(1 for r in todo if r[0].startswith("Finding overdue"))
    # a year later every implemented control is due for a test, and every risk for a new assessment
    later = svc.role_dashboard("risk_manager", as_of="2028-06-01")
    assert cards(later)["untested"]["value"] == sum(1 for x in svc.list_controls()
                                                     if x.implementation_status == "IMPLEMENTED")
    assert cards(later)["stale"]["value"] == len(svc.list_risks())


def test_owner(svc):
    jane = person(svc, "Jane Doe")
    d = svc.role_dashboard("owner", jane.id)
    assert d["person"]["name"] == "Jane Doe"
    risks = d["tables"][0]["rows"]
    mine = [r for r in svc.list_risks() if r.owner_id == jane.id]
    assert sorted(r[0] for r in risks) == sorted(r.name for r in mine)
    assert cards(d)["controls"]["value"] == sum(1 for x in svc.list_controls() if x.owner_id == jane.id)
    with pytest.raises(ValidationError):
        svc.role_dashboard("owner")
    with pytest.raises(ValidationError):
        svc.role_dashboard("owner", "nobody")
    with pytest.raises(ValidationError):
        svc.role_dashboard("auditor")


def test_the_person_a_login_is(svc):
    jane = person(svc, "Jane Doe")
    assert svc.person_for_user(User(username="jdoe", display_name="Jane Doe")).id == jane.id
    svc.update_person(jane.id, email="Jane@Example.org")
    assert svc.person_for_user(User(username="x", email="jane@example.org ")).id == jane.id
    assert svc.person_for_user(User(username="someone else")) is None
    assert svc.person_for_user(None) is None


def test_an_empty_register():
    s = RiskService(MemoryRepository())
    assert cards(s.role_dashboard("management"))["expected"]["value"] == 0
    assert s.role_dashboard("risk_manager")["tables"][0]["rows"] == []


def test_api(svc, monkeypatch):
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation import host_check
    from riskmesh.presentation.api import create_app
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    assert client.get("/api/dashboard/role?view=risk_manager").json()["view"] == "risk_manager"
    jane = person(svc, "Jane Doe")
    assert client.get(f"/api/dashboard/role?view=owner&person_id={jane.id}").json()["person"]["name"] == "Jane Doe"
    assert client.get("/api/dashboard/role?view=owner").status_code == 422


def test_the_page(svc, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    widgets.QApplication.instance() or widgets.QApplication([])
    from riskmesh.gui.pages import DashboardPage
    stored = {}
    monkeypatch.setattr(DashboardPage, "_store", lambda self, value: stored.update({self._settings_key(): value}))
    monkeypatch.setattr(DashboardPage, "_stored", lambda self: stored.get(self._settings_key()))
    page = DashboardPage(svc, lambda: None)
    page.user = User(username="jdoe", display_name="Jane Doe")
    page.refresh()
    assert page.view.currentData() == "owner" and page.person.currentText() == "Jane Doe"   # the login's own
    assert page.stack.currentIndex() == 1 and not page.person.isHidden()
    page.view.setCurrentIndex(page.view.findData("risk_manager"))
    assert stored["dashboard/jdoe"].startswith("risk_manager|") and page.person.isHidden()
    texts = [w.text() for w in page.role_page.findChildren(widgets.QLabel)]
    assert "Risks without an owner" in texts and "To do" in "".join(texts)
    page.view.setCurrentIndex(page.view.findData("overview"))
    assert page.stack.currentIndex() == 0 and page.cards["risks"].value.text() == "7"
    again = DashboardPage(svc, lambda: None)
    again.user = page.user
    again.refresh()
    assert again.view.currentData() == "overview"                   # remembered
