"""The MITRE ATT&CK catalogue as reference data (docs/THREATS.md, step 2).

The tests use a small bundle in STIX's form, written here. It is not MITRE's catalogue: only a few public
ATT&CK IDs and names, and STIX ids made up for the test."""

import argparse
import hashlib
import json

import pytest

from riskmesh.domain import attack
from riskmesh.domain import reference as ref
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def ext(external_id):
    return [{"source_name": "mitre-attack", "external_id": external_id, "url": "https://attack.mitre.org/"}]


def bundle(version="16.1", modified="2026-10-31T00:00:00.000Z", extra=()):
    objects = [
        {"type": "x-mitre-collection", "id": "x-mitre-collection--1", "name": "Enterprise ATT&CK",
         "x_mitre_version": version, "modified": modified},
        {"type": "x-mitre-tactic", "id": "x-mitre-tactic--1", "name": "Initial Access",
         "x_mitre_shortname": "initial-access", "external_references": ext("TA0001")},
        {"type": "x-mitre-tactic", "id": "x-mitre-tactic--2", "name": "Impact", "x_mitre_shortname": "impact",
         "external_references": ext("TA0040")},
        {"type": "x-mitre-tactic", "id": "x-mitre-tactic--3", "name": "Credential Access",
         "x_mitre_shortname": "credential-access", "external_references": ext("TA0006")},
        {"type": "attack-pattern", "id": "attack-pattern--1", "name": "Phishing", "x_mitre_domains": ["enterprise-attack"],
         "kill_chain_phases": [{"kill_chain_name": "mitre-attack", "phase_name": "initial-access"}],
         "x_mitre_platforms": ["Windows", "Linux"], "external_references": ext("T1566")},
        {"type": "attack-pattern", "id": "attack-pattern--2", "name": "Spearphishing Attachment",
         "kill_chain_phases": [{"kill_chain_name": "mitre-attack", "phase_name": "initial-access"}],
         "x_mitre_is_subtechnique": True, "external_references": ext("T1566.001")},
        {"type": "attack-pattern", "id": "attack-pattern--3", "name": "Data Encrypted for Impact",
         "kill_chain_phases": [{"kill_chain_name": "mitre-attack", "phase_name": "impact"}],
         "external_references": ext("T1486")},
        {"type": "attack-pattern", "id": "attack-pattern--4", "name": "Brute Force",
         "kill_chain_phases": [{"kill_chain_name": "mitre-attack", "phase_name": "credential-access"}],
         "external_references": ext("T1110")},
        {"type": "attack-pattern", "id": "attack-pattern--5", "name": "Old technique", "revoked": True,
         "external_references": ext("T1193")},
        {"type": "attack-pattern", "id": "attack-pattern--6", "name": "Outdated technique",
         "x_mitre_deprecated": True, "external_references": ext("T1064")},
        {"type": "course-of-action", "id": "course-of-action--1", "name": "Multi-factor Authentication",
         "external_references": ext("M1032")},
        {"type": "course-of-action", "id": "course-of-action--2", "name": "User Training",
         "external_references": ext("M1017")},
        {"type": "intrusion-set", "id": "intrusion-set--1", "name": "Example Group", "aliases": ["Example Group", "EG"],
         "external_references": ext("G9999")},
        {"type": "relationship", "id": "relationship--1", "relationship_type": "mitigates",
         "source_ref": "course-of-action--1", "target_ref": "attack-pattern--4"},
        {"type": "relationship", "id": "relationship--2", "relationship_type": "mitigates",
         "source_ref": "course-of-action--2", "target_ref": "attack-pattern--2"},
        {"type": "relationship", "id": "relationship--3", "relationship_type": "uses",
         "source_ref": "intrusion-set--1", "target_ref": "attack-pattern--1"},
        {"type": "relationship", "id": "relationship--4", "relationship_type": "uses", "revoked": True,
         "source_ref": "intrusion-set--1", "target_ref": "attack-pattern--3"},
        {"type": "relationship", "id": "relationship--5", "relationship_type": "revoked-by",
         "source_ref": "attack-pattern--5", "target_ref": "attack-pattern--2"},
        *extra,
    ]
    return json.dumps({"type": "bundle", "id": "bundle--1", "objects": objects}).encode("utf-8")


def test_the_extract_keeps_what_riskmesh_uses():
    raw = bundle()
    data = attack.extract(attack.read_stix(raw), hashlib.sha256(raw).hexdigest())
    meta = data["attack"]
    assert (meta["domain"], meta["name"], meta["version"], meta["modified"]) == \
        ("enterprise-attack", "MITRE ATT&CK Enterprise", "16.1", "2026-10-31")
    assert meta["source_sha256"] == hashlib.sha256(raw).hexdigest()
    t = {x["id"]: x for x in data["techniques"]}
    assert t["T1566"]["tactics"] == ["initial-access"] and t["T1566"]["platforms"] == ["Linux", "Windows"]
    assert t["T1193"]["revoked"] and t["T1193"]["replaced_by"] == "T1566.001"
    assert t["T1064"]["deprecated"] and not t["T1064"]["revoked"]
    assert {m["id"]: m["techniques"] for m in data["mitigations"]} == {"M1017": ["T1566.001"], "M1032": ["T1110"]}
    group = data["groups"][0]
    assert (group["id"], group["aliases"], group["techniques"]) == ("G9999", ["EG"], ["T1566"])  # not the revoked use
    assert [x["id"] for x in data["tactics"]] == ["TA0001", "TA0006", "TA0040"]
    assert attack.extract_bytes(raw) == attack.extract_bytes(raw)  # the same file always gives the same extract


@pytest.mark.parametrize("content, message", [
    (b"", "empty"),
    (b"[1]", "not a STIX bundle"),
    (b'{"type": "bundle", "objects": [{"type": "identity"}]}', "no MITRE ATT&CK techniques"),
    (b"{nope", "not valid JSON"),
])
def test_files_that_are_not_a_catalogue_are_refused(content, message):
    with pytest.raises(ValueError, match=message):
        attack.extract_bytes(content)


def test_the_extract_is_checked_like_other_reference_data():
    data = json.loads(attack.extract_bytes(bundle()))
    identity = ref.identify(data)
    assert (identity.type, identity.version, identity.date, identity.rows) == (ref.ATTACK, "16.1", "2026-10-31", 6)
    report = ref.check(data)
    assert report.errors == [] and ("Techniques in use", "4") in report.summary
    data["techniques"].append({"id": "T15", "name": "Bad", "tactics": []})
    data["attack"]["source_sha256"] = "x"
    errors = ref.check(data).errors
    assert any("'T15' is not an ATT&CK technique ID" in e for e in errors)
    assert any("source_sha256" in e for e in errors)


def test_uploads_are_versions_of_one_catalogue_and_change_no_figure():
    svc = RiskService(MemoryRepository())
    first = attack.extract_bytes(bundle())
    shown = svc.preview_reference_data(first, "whatever.json", name="Another name")
    assert shown["name"] == "MITRE ATT&CK Enterprise" and shown["can_be_stored"]
    stored = svc.import_reference_data(first, "enterprise-attack-extract.json", sha256=shown["sha256"])
    assert stored["source"] == "MITRE" and stored["number"] == 1
    newer = attack.extract_bytes(bundle(version="17.0", modified="2026-11-30T00:00:00.000Z"))
    stored = svc.import_reference_data(newer, "enterprise-attack-17-extract.json")
    assert stored["number"] == 2 and stored["current"]
    assert stored["changes"]["changed"]["count"] >= 1
    cat = svc.attack_catalogue()
    assert cat["catalogues"][0]["version"] == "17.0" and cat["techniques"]["T1486"]["name"] == "Data Encrypted for Impact"
    with pytest.raises(Exception):
        svc.import_reference_data(first, "again.json")  # the same file is in the archive already


def test_ids_in_use_that_the_catalogue_does_not_have_or_has_revoked_are_listed():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    svc.create_threat_actor("Group", attack_group_id="G0001")
    svc.create_threat("Phishing", technique_ids=["T1566.001", "T1193", "T1064", "T9999"])
    svc.create_control(unit.id, "MFA", attack_mitigation_ids=["M1032", "M1999"])
    assert svc.attack_id_problems() == []  # without a catalogue, IDs are only checked by their form
    svc.import_reference_data(attack.extract_bytes(bundle()), "enterprise-attack-extract.json")
    problems = {(p["kind"], p["id"]): p for p in svc.attack_id_problems()}
    assert set(problems) == {("technique", "T1193"), ("technique", "T1064"), ("technique", "T9999"),
                             ("mitigation", "M1999"), ("group", "G0001")}
    assert problems[("technique", "T1193")]["problem"] == "revoked by MITRE"
    assert problems[("technique", "T1193")]["replaced_by"] == "T1566.001"
    assert problems[("technique", "T1064")]["problem"] == "deprecated by MITRE"
    assert problems[("mitigation", "M1999")]["used_by"] == ["control MFA"]
    assert svc.get_threat(svc.list_threats()[0].id).technique_ids[1] == "T1193"  # nothing is renamed
    reg = svc.threat_register()
    assert reg["technique_names"]["T1566.001"] == "Spearphishing Attachment"
    assert reg["catalogues"][0]["name"] == "MITRE ATT&CK Enterprise"


def test_a_backup_with_a_catalogue_restores(tmp_path):
    svc = RiskService(MemoryRepository())
    svc.import_reference_data(attack.extract_bytes(bundle()), "enterprise-attack-extract.json")
    other = RiskService(MemoryRepository())
    other.restore_data(svc.backup_data())
    assert other.attack_catalogue()["techniques"]["T1566"]["name"] == "Phishing"


def test_the_command_line_reads_mitres_file(tmp_path, capsys):
    from riskmesh.presentation.cli import run
    svc = RiskService(MemoryRepository())
    source = tmp_path / "enterprise-attack.json"
    source.write_bytes(bundle())
    out = tmp_path / "extract.json"
    args = argparse.Namespace(command="reference", reference_command="attack", file=str(source), store=False,
                              out=str(out))
    assert run(args, svc) == 0
    assert "MITRE ATT&CK" in capsys.readouterr().out and svc.list_reference_data() == []
    assert json.loads(out.read_bytes())["attack"]["version"] == "16.1"
    args.store, args.out = True, None
    assert run(args, svc) == 0
    assert "Stored as MITRE ATT&CK Enterprise no. 1" in capsys.readouterr().out
    svc.create_threat("Phishing", technique_ids=["T1566"])
    assert run(argparse.Namespace(command="threats"), svc) == 0
    text = capsys.readouterr().out
    assert "ATT&CK: T1566 Phishing" in text and "Catalogue: MITRE ATT&CK Enterprise 16.1" in text


def test_a_stix_file_is_refused_where_only_reference_data_is_read():
    svc = RiskService(MemoryRepository())
    with pytest.raises(ValidationError):
        svc.preview_reference_data(bundle(), "enterprise-attack.json")


# -- the coverage view and the Navigator layer (step 3) ------------------------------------------------------

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 1_000_000}
GROUP_ALSO_USES_BRUTE_FORCE = ({"type": "relationship", "id": "relationship--9", "relationship_type": "uses",
                                "source_ref": "intrusion-set--1", "target_ref": "attack-pattern--4"},)


def coverage_world(with_catalogue=True):
    svc = RiskService(MemoryRepository())
    if with_catalogue:
        svc.import_reference_data(attack.extract_bytes(bundle(extra=GROUP_ALSO_USES_BRUTE_FORCE)), "enterprise-extract.json")
    it, finance = svc.create_business_unit("IT"), svc.create_business_unit("Finance")
    actor = svc.create_threat_actor("Crime group", attack_group_id="G9999")
    ransom = svc.create_threat("Ransomware", actor_ids=[actor.id], technique_ids=["T1566.001", "T1486"])
    spray = svc.create_threat("Password spraying", technique_ids=["T1110"])
    big = svc.create_risk(it.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5}, impact=LOSS,
                          category="cyber", threat_ids=[ransom.id])
    small = svc.create_risk(finance.id, "Account takeover", frequency={"type": "poisson", "rate": 0.1}, impact=LOSS,
                            category="fraud", threat_ids=[spray.id])
    svc.create_control(it.id, "MFA", implementation_status="IMPLEMENTED", attack_mitigation_ids=["M1032"])
    svc.create_control(it.id, "Mail filtering", implementation_status="IN_PROGRESS", in_place=0.5,
                       technique_ids=["T1566"])
    svc.create_control(it.id, "WAF", implementation_status="IMPLEMENTED", technique_ids=["T1190"])
    svc.create_control(it.id, "Old backup", implementation_status="RETIRED", technique_ids=["T1486"])
    return svc, it, finance, big, small


def test_coverage_shows_gaps_first_by_expected_loss():
    svc, *_ = coverage_world()
    before = svc.simulation_report(n_trials=500, seed=3)["total"]
    cov = svc.threat_coverage()
    rows = {r["id"]: r for r in cov["techniques"]}
    assert [r["id"] for r in cov["techniques"]] == ["T1486", "T1566.001", "T1110"]
    assert rows["T1486"]["coverage"] == "gap" and rows["T1486"]["controls"] == []  # a retired control counts not
    assert rows["T1566.001"]["coverage"] == "partly" and rows["T1566.001"]["controls"][0]["how"] == "directly"
    assert rows["T1566.001"]["planned"] == ["Mail filtering"]  # it stops the parent, T1566
    assert rows["T1110"]["coverage"] == "covered" and rows["T1110"]["controls"][0]["how"] == "mitigation M1032"
    assert rows["T1486"]["expected_loss"] > rows["T1110"]["expected_loss"] > 0
    assert rows["T1486"]["name"] == "Data Encrypted for Impact" and rows["T1486"]["tactics"] == ["impact"]
    assert cov["summary"] == {"techniques": 3, "covered": 1, "partly": 1, "gaps": 1,
                              "gap_expected_loss": rows["T1486"]["expected_loss"], "risks_with_gaps": 1}
    assert [t["tactic"] for t in cov["tactics"]] == ["initial-access", "credential-access", "impact"]  # MITRE's order
    assert cov["tactics"][0]["name"] == "Initial Access"
    assert [c["name"] for c in cov["idle_controls"]] == ["WAF"]
    assert cov["group_techniques"] == [{"actor": "Crime group", "group": "G9999", "group_name": "Example Group",
                                        "techniques": [{"id": "T1110", "name": "Brute Force"}]}]
    assert cov["notes"] == []
    assert svc.simulation_report(n_trials=500, seed=3)["total"] == before  # it describes only


def test_a_risk_behind_several_gaps_counts_once_in_their_total():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    threat = svc.create_threat("Ransomware", technique_ids=["T1566", "T1486", "T1490"])
    svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5}, impact=LOSS,
                    threat_ids=[threat.id])
    cov = svc.threat_coverage()
    assert cov["summary"]["gaps"] == 3
    assert cov["summary"]["gap_expected_loss"] == pytest.approx(cov["techniques"][0]["expected_loss"])


def test_coverage_for_a_unit_or_a_category():
    svc, it, finance, big, small = coverage_world()
    assert [r["id"] for r in svc.threat_coverage(unit_id=finance.id)["techniques"]] == ["T1110"]
    by_category = svc.threat_coverage(category=" Cyber ")
    assert by_category["scope"]["risks"] == 1 and {r["id"] for r in by_category["techniques"]} == {"T1486", "T1566.001"}
    with pytest.raises(Exception):
        svc.threat_coverage(unit_id="no-such-unit")


def test_coverage_without_a_catalogue_counts_only_what_controls_name():
    svc, *_ = coverage_world(with_catalogue=False)
    cov = svc.threat_coverage()
    rows = {r["id"]: r for r in cov["techniques"]}
    assert rows["T1110"]["coverage"] == "gap"  # M1032 cannot be matched without the catalogue
    assert rows["T1110"]["name"] is None and cov["tactics"][0]["tactic"] == "(tactic not known)"
    assert "No ATT&CK catalogue" in cov["notes"][0]


def test_the_navigator_layer():
    svc, it, *_ = coverage_world()
    layer = svc.threat_coverage_navigator()
    assert layer["domain"] == "enterprise-attack" and layer["versions"]["attack"] == "16"
    assert layer["versions"]["layer"] == "4.5"
    t = {x["techniqueID"]: x for x in layer["techniques"]}
    assert (t["T1486"]["score"], t["T1566.001"]["score"], t["T1110"]["score"]) == (0, 50, 100)
    assert "No control covers it" in t["T1486"]["comment"] and "Mail filtering" in t["T1566.001"]["comment"]
    assert "in IT and below" in svc.threat_coverage_navigator(unit_id=it.id)["name"]
    json.dumps(layer)


def test_coverage_in_the_api_and_on_the_command_line(tmp_path, capsys, monkeypatch):
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation import host_check
    from riskmesh.presentation.api import create_app
    from riskmesh.presentation.cli import run
    svc, it, *_ = coverage_world()
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        cov = c.get("/api/threats/coverage", params={"category": "cyber"})
        assert cov.status_code == 200 and cov.json()["summary"]["techniques"] == 2
        nav = c.get("/api/threats/coverage/navigator", params={"unit_id": it.id})
        assert nav.status_code == 200 and "attachment" in nav.headers["content-disposition"]
        assert nav.json()["versions"]["layer"] == "4.5"
        assert c.get("/api/threats/coverage", params={"unit_id": "nope"}).status_code == 404
    out = tmp_path / "layer.json"
    args = argparse.Namespace(command="threats", threats_command="coverage", unit=None, category=None,
                              navigator=str(out))
    assert run(args, svc) in (0, None)
    text = capsys.readouterr().out
    assert "1 covered, 1 partly, 1 gaps" in text and "GAP     T1486 Data Encrypted for Impact" in text
    assert "Mail filtering (stops 50%)" in text and "Controls whose ATT&CK techniques no threat" in text
    assert json.loads(out.read_text(encoding="utf-8"))["techniques"]
    args.unit = "Nowhere"
    assert run(args, svc) == 1



def test_a_control_that_often_fails_covers_only_partly():
    """A failure rate from tests weakens the coverage; two controls on one technique count together."""
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    t = svc.create_threat("Ransomware", technique_ids=["T1486"])
    r = svc.create_risk(bu.id, "R", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 1000},
                        threat_ids=[t.id])
    backup = svc.create_control(bu.id, "Backup", risk_ids=[r.id], technique_ids=["T1486"],
                                implementation_status="IMPLEMENTED", failure_rate=0.3)
    row = svc.threat_coverage()["techniques"][0]
    assert row["coverage"] == "partly" and row["in_place"] == pytest.approx(0.7)
    svc.create_control(bu.id, "Immutable copies", risk_ids=[r.id], technique_ids=["T1486"],
                       implementation_status="IMPLEMENTED", failure_rate=0.2)
    row = svc.threat_coverage()["techniques"][0]
    assert row["coverage"] == "covered" and row["in_place"] == pytest.approx(1 - 0.3 * 0.2)
    svc.update_control(backup.id, failure_rate=0.0)
    assert svc.threat_coverage()["techniques"][0]["in_place"] == pytest.approx(1.0)


def test_coverage_weighs_what_a_control_stops():
    """A banner that stops 5% does not cover; a loss-only control does not stop; tests suggest a failure rate."""
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    t = svc.create_threat("Phishing", technique_ids=["T1566"])
    r = svc.create_risk(bu.id, "R", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 1000},
                        threat_ids=[t.id])
    banner = svc.create_control(bu.id, "Banner on external mail", risk_ids=[r.id], technique_ids=["T1566"],
                                implementation_status="IMPLEMENTED", frequency_reduction=0.05)
    row = svc.threat_coverage()["techniques"][0]
    assert row["coverage"] == "partly" and row["in_place"] == pytest.approx(0.05)
    assert row["controls"][0]["effect_basis"] == "stated"
    svc.update_control(banner.id, frequency_reduction=None, impact_reduction=0.5)
    row = svc.threat_coverage()["techniques"][0]
    assert row["coverage"] == "gap" and row["mitigated_only"] == ["Banner on external mail"]
    svc.update_control(banner.id, impact_reduction=None)
    row = svc.threat_coverage()["techniques"][0]
    assert row["coverage"] == "covered" and row["effect_not_stated"] == ["Banner on external mail"]
    # a failed test and no stored failure rate: the rate the tests suggest is used, and said
    svc.create_control_event(banner.id, "2026-12-01", event_type="TEST", status="FAILED")
    c = svc.threat_coverage()["techniques"][0]["controls"][0]
    assert c["failure_basis"].startswith("suggested") and c["failure_rate"] > 0.1 and c["in_place"] < 0.9
