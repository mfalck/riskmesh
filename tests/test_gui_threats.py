"""The desktop GUI's Threats page and the ATT&CK links in the risk and control dialogs (offscreen).
Invented data only; the catalogue is a small file in STIX's form, not MITRE's."""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.domain import attack  # noqa: E402

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 1_000_000}


def tiny_catalogue():
    def ext(i):
        return [{"source_name": "mitre-attack", "external_id": i}]
    objects = [
        {"type": "x-mitre-collection", "id": "x-mitre-collection--1", "x_mitre_version": "16.1",
         "modified": "2026-10-31T00:00:00.000Z"},
        {"type": "x-mitre-tactic", "id": "x-mitre-tactic--1", "name": "Initial Access",
         "x_mitre_shortname": "initial-access", "external_references": ext("TA0001")},
        {"type": "x-mitre-tactic", "id": "x-mitre-tactic--2", "name": "Impact", "x_mitre_shortname": "impact",
         "external_references": ext("TA0040")},
        {"type": "attack-pattern", "id": "attack-pattern--1", "name": "Phishing", "x_mitre_domains": ["enterprise-attack"],
         "kill_chain_phases": [{"kill_chain_name": "mitre-attack", "phase_name": "initial-access"}],
         "external_references": ext("T1566")},
        {"type": "attack-pattern", "id": "attack-pattern--2", "name": "Data Encrypted for Impact",
         "kill_chain_phases": [{"kill_chain_name": "mitre-attack", "phase_name": "impact"}],
         "external_references": ext("T1486")},
        {"type": "course-of-action", "id": "course-of-action--1", "name": "User Training",
         "external_references": ext("M1017")},
        {"type": "relationship", "id": "relationship--1", "relationship_type": "mitigates",
         "source_ref": "course-of-action--1", "target_ref": "attack-pattern--1"},
    ]
    return attack.extract_bytes(json.dumps({"type": "bundle", "objects": objects}).encode())


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    svc = w.svc
    svc.import_reference_data(tiny_catalogue(), "enterprise-attack-extract.json")
    unit = svc.create_business_unit("IT")
    actor = svc.create_threat_actor("Crime group", motivation="money", capability=4)
    threat = svc.create_threat("Ransomware", actor_ids=[actor.id], technique_ids=["T1566", "T1486"])
    svc.create_weakness("No MFA on the VPN", cves=["CVE-2024-3400"], business_unit_id=unit.id)
    svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.3}, impact=LOSS,
                    category="cyber", threat_ids=[threat.id])
    svc.create_risk(unit.id, "Data leak", frequency={"type": "poisson", "rate": 0.1}, impact=LOSS, category="cyber")
    svc.create_control(unit.id, "Awareness training", implementation_status="IMPLEMENTED",
                       attack_mitigation_ids=["M1017"])
    w.show()
    yield w
    w.close()


def open_page(window, name):
    i = window.PAGES.index(name)
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def texts(table, column):
    return [table.item(i, column).text() for i in range(table.rowCount())]


def test_the_page_lists_threats_actors_weaknesses_and_coverage(window):
    page = open_page(window, "Threats")
    assert texts(page.tables["Threats"], 2) == ["T1566 Phishing, T1486 Data Encrypted for Impact"]
    assert texts(page.tables["Threat actors"], 0) == ["Crime group"]
    assert texts(page.tables["Weaknesses"], 3) == ["CVE-2024-3400"]
    assert page.cards["Cyber risks without a threat"].value.text() == "1"
    assert texts(page.coverage, 0) == ["T1486", "T1566"]  # the gap first
    assert texts(page.coverage, 3) == ["Gap", "Covered"]
    assert texts(page.coverage, 2) == ["Impact", "Initial Access"]
    assert page.cards["Gaps"].value.text() == "1"
    page.coverage.selectRow(1)
    assert "Awareness training (implemented, 100% in place, mitigation M1017)" in page.detail.toPlainText()


def test_the_coverage_follows_the_filters_and_exports_a_navigator_layer(window, monkeypatch, tmp_path):
    page = open_page(window, "Threats")
    page.category_filter.setCurrentIndex(page.category_filter.findData("cyber"))
    assert page.coverage.rowCount() == 2
    path = tmp_path / "layer.json"
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    told = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    page.export_navigator()
    layer = json.loads(path.read_text(encoding="utf-8"))
    assert {t["techniqueID"]: t["score"] for t in layer["techniques"]} == {"T1486": 0, "T1566": 100}
    assert "cyber risks" in layer["name"] and told


def test_threats_actors_and_weaknesses_are_added_edited_and_deleted(window, monkeypatch):
    from PySide6.QtCore import Qt

    from riskmesh.gui import pages
    svc = window.svc
    page = open_page(window, "Threats")

    def new_actor(dialog):
        dialog.name.setText("Insider")
        dialog.actor_type.setCurrentIndex(dialog.actor_type.findData("INSIDER"))
        dialog.group.setText("g0034")
        return True
    page.tabs.setCurrentIndex(page.TABS.index("Threat actors"))
    monkeypatch.setattr(pages.ThreatActorDialog, "exec", new_actor)
    page.add()
    insider = next(a for a in svc.list_threat_actors() if a.name == "Insider")
    assert (insider.actor_type, insider.attack_group_id) == ("INSIDER", "G0034")

    def new_threat(dialog):
        dialog.name.setText("Data theft")
        dialog.techniques.setText("t1567, T1567")
        for i in range(dialog.actors.count()):
            if dialog.actors.item(i).text() == "Insider":
                dialog.actors.item(i).setCheckState(Qt.Checked)
        return True
    page.tabs.setCurrentIndex(page.TABS.index("Threats"))
    monkeypatch.setattr(pages.ThreatDialog, "exec", new_threat)
    page.add()
    theft = next(t for t in svc.list_threats() if t.name == "Data theft")
    assert theft.technique_ids == ["T1567"] and theft.actor_ids == [insider.id]

    def rename(dialog):
        dialog.name.setText("No MFA on remote access")
        dialog.cves.setText("CVE-2024-3400, cve-2023-4966")
        return True
    page.tabs.setCurrentIndex(page.TABS.index("Weaknesses"))
    page.refresh()
    page.tables["Weaknesses"].selectRow(0)
    monkeypatch.setattr(pages.WeaknessDialog, "exec", rename)
    page.edit()
    w = svc.list_weaknesses()[0]
    assert w.name == "No MFA on remote access" and w.cves == ["CVE-2024-3400", "CVE-2023-4966"]

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.refresh()
    page.tables["Weaknesses"].selectRow(0)
    page.delete()
    assert svc.list_weaknesses() == []

    told = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    page.tabs.setCurrentIndex(page.TABS.index("Coverage"))
    page.add()
    assert told and "coverage follows" in told[0]


def test_viewers_cannot_change_threats(window, monkeypatch):
    page = open_page(window, "Threats")
    page.can_edit = False
    told = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    page.add()
    assert told and "viewer" in told[0]


def test_the_risk_and_control_dialogs_carry_the_links(window):
    from PySide6.QtCore import Qt

    from riskmesh.gui.dialogs import ControlDialog, RiskDialog
    svc = window.svc
    risk = next(r for r in svc.list_risks() if r.name == "Data leak")
    dialog = RiskDialog(svc, risk)
    assert dialog.threats.count() == 1 and dialog.weaknesses.count() == 1
    dialog.threats.item(0).setCheckState(Qt.Checked)
    dialog.weaknesses.item(0).setCheckState(Qt.Checked)
    v = dialog.values()
    assert v["threat_ids"] == [svc.list_threats()[0].id] and v["weakness_ids"] == [svc.list_weaknesses()[0].id]
    svc.update_risk(risk.id, threat_ids=v["threat_ids"], weakness_ids=v["weakness_ids"])
    assert svc.get_risk(risk.id).threat_ids == v["threat_ids"]
    dialog.deleteLater()

    control = svc.list_controls()[0]
    dialog = ControlDialog(svc, control)
    assert dialog.mitigations.text() == "M1017"
    dialog.techniques.setText("t1486")
    v = dialog.values()
    assert v["attack_mitigation_ids"] == ["M1017"] and v["technique_ids"] == ["t1486"]
    svc.update_control(control.id, **{k: v[k] for k in ("attack_mitigation_ids", "technique_ids")})
    assert svc.get_control(control.id).technique_ids == ["T1486"]
    dialog.deleteLater()
