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
