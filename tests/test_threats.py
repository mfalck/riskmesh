"""Threats, threat actors and weaknesses with MITRE ATT&CK IDs (docs/THREATS.md). Invented data only;
ATT&CK IDs are public identifiers."""

import argparse

import pytest

from riskmesh.config import Settings
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 1_000_000}


@pytest.fixture
def svc():
    return RiskService(MemoryRepository())


def world(svc):
    unit = svc.create_business_unit("IT")
    asset = svc.create_asset(unit.id, "VPN gateway", "network")
    actor = svc.create_threat_actor("Ransomware group", actor_type="CRIMINAL", motivation="money", capability=4,
                                    attack_group_id="g0034")
    threat = svc.create_threat("Ransomware through phishing", actor_ids=[actor.id],
                               technique_ids=["t1566.001", " T1486", "T1486"])
    weakness = svc.create_weakness("No MFA on the VPN", weakness_type="TECHNICAL", asset_ids=[asset.id],
                                   cves=["cve-2024-3400"], business_unit_id=unit.id)
    risk = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.2}, impact=LOSS,
                           category="cyber", threat_ids=[threat.id, threat.id], weakness_ids=[weakness.id])
    control = svc.create_control(unit.id, "MFA everywhere", risk_ids=[risk.id], implementation_status="IMPLEMENTED",
                                 attack_mitigation_ids=["m1032"], technique_ids=["t1110", "T1110"])
    return unit, asset, actor, threat, weakness, risk, control


def test_ids_are_normalised_and_links_are_kept(svc):
    unit, asset, actor, threat, weakness, risk, control = world(svc)
    assert actor.attack_group_id == "G0034"
    assert threat.technique_ids == ["T1566.001", "T1486"]
    assert weakness.cves == ["CVE-2024-3400"]
    assert svc.get_risk(risk.id).threat_ids == [threat.id]
    assert (control.attack_mitigation_ids, control.technique_ids) == (["M1032"], ["T1110"])


@pytest.mark.parametrize("make", [
    lambda s: s.create_threat("x", technique_ids=["T15"]),
    lambda s: s.create_threat("x", technique_ids="T1566"),
    lambda s: s.create_threat("  "),
    lambda s: s.create_threat_actor("x", actor_type="ALIEN"),
    lambda s: s.create_threat_actor("x", capability=6),
    lambda s: s.create_threat_actor("x", capability=True),
    lambda s: s.create_threat_actor("x", attack_group_id="APT28"),
    lambda s: s.create_weakness("x", cves=["2024-3400"]),
    lambda s: s.create_weakness("x", weakness_type="LUCK"),
])
def test_bad_values_are_refused(svc, make):
    with pytest.raises(ValidationError):
        make(svc)


def test_a_control_with_a_bad_mitigation_id_is_refused(svc):
    unit = svc.create_business_unit("IT")
    with pytest.raises(ValidationError):
        svc.create_control(unit.id, "MFA", attack_mitigation_ids=["MFA"])


def test_links_to_unknown_objects_are_refused(svc):
    unit = svc.create_business_unit("IT")
    with pytest.raises(Exception):
        svc.create_risk(unit.id, "R", frequency={"type": "poisson", "rate": 0.1}, impact=LOSS, threat_ids=["nope"])
    with pytest.raises(Exception):
        svc.create_threat("T", actor_ids=["nope"])


def test_deleting_unlinks_and_the_audit_trail_verifies(svc):
    unit, asset, actor, threat, weakness, risk, control = world(svc)
    svc.delete_threat_actor(actor.id)
    assert svc.get_threat(threat.id).actor_ids == []
    svc.delete_threat(threat.id)
    svc.delete_weakness(weakness.id)
    r = svc.get_risk(risk.id)
    assert (r.threat_ids, r.weakness_ids) == ([], [])
    kinds = {e.entity_type for e in svc.audit_log()} if hasattr(svc, "audit_log") else None
    if kinds is not None:
        assert {"threat_actor", "threat", "weakness"} <= kinds
    result = svc.verify_audit()
    assert result is True or result.get("ok") is True


def test_the_figures_do_not_change(svc):
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.2}, impact=LOSS)
    before = svc.simulation_report(n_trials=2_000, seed=1, engine="analytic")["total"]
    threat = svc.create_threat("Ransomware through phishing", technique_ids=["T1566"])
    svc.update_risk(risk.id, threat_ids=[threat.id])
    after = svc.simulation_report(n_trials=2_000, seed=1, engine="analytic")["total"]
    assert before == after


def test_the_register_links_risks_actors_and_open_scan_findings(svc):
    from riskmesh.domain.models import Vulnerability
    unit, asset, actor, threat, weakness, risk, control = world(svc)
    svc.create_risk(unit.id, "Data theft", frequency={"type": "poisson", "rate": 0.1}, impact=LOSS, category="cyber")
    svc.repo.save(Vulnerability(key="vpn|1", host="vpn-1", title="Gateway flaw", severity="CRITICAL",
                                first_found="2026-11-01", last_found="2026-12-01", cve="CVE-2024-3400"))
    reg = svc.threat_register()
    assert reg["actors"][0]["threats"] == ["Ransomware through phishing"]
    assert reg["threats"][0]["actors"] == ["Ransomware group"]
    assert [r["name"] for r in reg["threats"][0]["risks"]] == ["Ransomware"]
    assert reg["weaknesses"][0]["open_vulnerabilities"] == [{"cve": "CVE-2024-3400", "hosts": ["vpn-1"]}]
    assert [r["name"] for r in reg["unlinked_risks"]] == ["Data theft"]


def test_the_workbook_carries_threats_and_links(svc):
    unit, asset, actor, threat, weakness, risk, control = world(svc)
    other = RiskService(MemoryRepository())
    other.import_excel(svc.export_excel())
    t = other.list_threats()[0]
    assert t.technique_ids == ["T1566.001", "T1486"]
    assert [other.get_threat_actor(i).name for i in t.actor_ids] == ["Ransomware group"]
    w = other.list_weaknesses()[0]
    assert w.cves == ["CVE-2024-3400"] and [other.get_asset(i).name for i in w.asset_ids] == ["VPN gateway"]
    r = other.list_risks()[0]
    assert (r.threat_ids, r.weakness_ids) == ([t.id], [w.id])
    c = other.list_controls()[0]
    assert (c.attack_mitigation_ids, c.technique_ids) == (["M1032"], ["T1110"])


def test_a_backup_restores_them(svc):
    world(svc)
    other = RiskService(MemoryRepository())
    other.restore_data(svc.backup_data())
    assert [t.name for t in other.list_threats()] == ["Ransomware through phishing"]
    assert other.list_risks()[0].weakness_ids == [other.list_weaknesses()[0].id]


def test_a_sandbox_of_a_unit_takes_the_threats_of_its_risks(svc):
    unit, asset, actor, threat, weakness, risk, control = world(svc)
    svc.create_threat("Unused threat")
    data, _ = svc.sandbox_selection("units", [unit.id])
    assert [t["name"] for t in data["threats"]] == ["Ransomware through phishing"]
    assert [a["name"] for a in data["threat_actors"]] == ["Ransomware group"]
    assert [w["name"] for w in data["weaknesses"]] == ["No MFA on the VPN"]


def test_the_api(svc, monkeypatch):
    from fastapi.testclient import TestClient

    from riskmesh.presentation import host_check
    from riskmesh.presentation.api import create_app
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        a = c.post("/api/threat-actors", json={"name": "Crime group", "attack_group_id": "g0034"})
        assert a.status_code == 201 and a.json()["attack_group_id"] == "G0034"
        t = c.post("/api/threats", json={"name": "Phishing", "actor_ids": [a.json()["id"]],
                                         "technique_ids": ["t1566"]})
        assert t.status_code == 201 and t.json()["technique_ids"] == ["T1566"]
        assert c.post("/api/threats", json={"name": "Bad", "technique_ids": ["X1"]}).status_code == 422
        w = c.post("/api/weaknesses", json={"name": "No MFA", "cves": ["cve-2024-3400"]})
        assert w.json()["cves"] == ["CVE-2024-3400"]
        unit = c.post("/api/business-units", json={"name": "IT"}).json()
        r = c.post("/api/risks", json={"name": "Ransomware", "business_unit_id": unit["id"],
                                       "frequency": {"type": "poisson", "rate": 0.1}, "impact": LOSS,
                                       "threat_ids": [t.json()["id"]], "weakness_ids": [w.json()["id"]]})
        assert r.json()["threat_ids"] == [t.json()["id"]]
        ctl = c.post("/api/controls", json={"name": "MFA", "business_unit_id": unit["id"],
                                            "attack_mitigation_ids": ["m1032"]})
        assert ctl.json()["attack_mitigation_ids"] == ["M1032"]
        assert c.patch(f"/api/threats/{t.json()['id']}",
                       json={"technique_ids": ["T1566.002"]}).json()["technique_ids"] == ["T1566.002"]
        assert c.get(f"/api/threat-actors/{a.json()['id']}").json()["name"] == "Crime group"
        assert [x["name"] for x in c.get("/api/threats/register").json()["threats"][0]["risks"]] == ["Ransomware"]
        assert c.delete(f"/api/weaknesses/{w.json()['id']}").status_code == 204
        assert c.get("/api/weaknesses").json() == []
        assert "INSIDER" in c.get("/api/meta").json()["threat_actor_types"]


def test_the_command_line(svc, capsys):
    from riskmesh.presentation.cli import run
    assert run(argparse.Namespace(command="threats"), svc) == 0
    assert "No threats" in capsys.readouterr().out
    world(svc)
    assert run(argparse.Namespace(command="threats"), svc) == 0
    out = capsys.readouterr().out
    assert "Ransomware group  (criminal, G0034, capability 4)" in out
    assert "ATT&CK: T1566.001, T1486" in out and "risks: Ransomware" in out
    assert "No MFA on the VPN  (technical)  CVE-2024-3400" in out
