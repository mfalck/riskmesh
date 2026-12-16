"""
Reference data: what is checked, the versions, and that nothing else changes.
All data here is invented: the figures, sources, scenarios and CVE numbers are not real.
"""

import base64
import copy
import hashlib
import json
import re
import time
from datetime import date, timedelta

import pytest

from riskmesh.domain import reference as ref
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import ImportFile
from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

TODAY = date(2026, 11, 20)

EXTERNAL = {
    "_comment": "invented",
    "meta": {"retrieved": "2026-11-01", "fx": {"USD_DKK": 7.0}},
    "sources": [{"id": "S1", "name": "Invented report", "url": "https://example.com/report"}],
    "reference_classes": [
        {"id": "RC1", "label": "Cost of a breach", "stat": "mean", "value_original": 100, "currency": "USD",
         "value_dkk": 700, "source_ids": ["S1"]},
        {"id": "RC2", "label": "Cost of an outage", "stat": "median", "value_dkk": 50, "source_ids": ["S1"]}],
    "mapping": {"AA-1": {"class": "RC1", "strength": "direct"}, "AA-2": {"class": "RC2", "strength": "proxy"},
                "AA-3": {"skip": "It has no cost of its own."}},
    "context": [{"scenarios": ["*"], "source_ids": ["S1"], "text": "Background"}],
}
KEV = {
    "title": "Invented catalogue", "catalogVersion": "2026.11.10", "dateReleased": "2026-11-10T10:00:00Z", "count": 2,
    "vulnerabilities": [
        {"cveID": f"CVE-1999-000{n}", "vendorProject": "Invented", "product": "Thing", "vulnerabilityName": f"Hole {n}",
         "dateAdded": "2026-11-01", "dueDate": "2026-11-20", "knownRansomwareCampaignUse": use}
        for n, use in ((1, "Known"), (2, "Unknown"))],
}
SCENARIOS = {"domain": "AA", "scenarios": [{"id": "AA-1", "title": "First", "description": "Text"},
                                           {"id": "AA-2", "title": "Second"}]}
AREAS = {
    "themes": [{"id": "T1", "name": "Theme"}],
    "areas": [{"id": "K1", "name": "Access", "theme": "T1", "annex_a": ["A.5.15", "A.8.34"], "scenarios": ["AA-1", "AA-2"]},
              {"id": "K2", "name": "Backup", "theme": "T1", "scenarios": ["AA-3"]}],
}
OVERLAP = {
    "types": {"AA-1": "Loss", "AA-2": "Cause", "AA-3": "Cause"},
    "groups": [{"id": "G1", "label": "Same loss", "members": ["AA-1", "AA-2"], "keep": "AA-1"},
               {"id": "G2", "label": "Perhaps the same", "members": ["AA-2", "AA-3"]}],
}
SCALE = {
    "likelihood": {"active_profile": "a", "profiles": {"a": {"edges": [0.5], "labels": ["low", "high"]},
                                                       "b": {"edges": [0.2]}}, "descriptions": ["x", "y"]},
    "consequence": {"edges_dkk": [100], "dkk_labels": ["small", "large"]},
    "levels": [{"name": "High", "scores": [4], "color": "#C00000", "text": "#FFFFFF"}, {"name": "Low", "scores": [1, 2]}],
    "risk_appetite_max_score": 2,
}
ATTACK = {"attack": {"format": 1, "domain": "enterprise-attack", "name": "MITRE ATT&CK Enterprise", "version": "16.1",
                     "modified": "2026-10-31", "source": "Enterprise ATT&CK", "source_sha256": "0" * 64},
          "tactics": [{"id": "TA0001", "name": "Initial Access", "shortname": "initial-access"}],
          "techniques": [{"id": "T1566", "name": "Phishing", "tactics": ["initial-access"], "platforms": [],
                          "revoked": False, "deprecated": False, "replaced_by": None}],
          "mitigations": [{"id": "M1017", "name": "User Training", "techniques": ["T1566"]}],
          "groups": []}
FRAMEWORK = {"framework": {"name": "Our controls", "version": "2"},
             "controls": [{"id": "OC-1", "title": "Patching", "theme": "Operations", "equivalents": ["A.8.8"]},
                          {"id": "OC-2", "title": "Backups"}]}
EPSS = {"epss": {"source": "FIRST EPSS", "model_version": "v2026.06.15", "score_date": "2026-12-01"},
        "scores": [{"cve": "CVE-1999-0001", "epss": 0.5, "percentile": 0.97}]}
SAMPLES = {ref.EXTERNAL: EXTERNAL, ref.KEV: KEV, ref.SCENARIOS: SCENARIOS, ref.AREAS: AREAS, ref.OVERLAP: OVERLAP,
           ref.SCALE: SCALE, ref.ATTACK: ATTACK, ref.FRAMEWORK: FRAMEWORK, ref.EPSS: EPSS}


def raw(data, **kw):
    return json.dumps(data, **kw).encode()


def changed(data, *path, to):
    """A copy with one value replaced (DELETE removes it)."""
    out = copy.deepcopy(data)
    at = out
    for p in path[:-1]:
        at = at[p]
    if to is DELETE:
        del at[path[-1]]
    else:
        at[path[-1]] = to
    return out


DELETE = object()


# -- reading -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", SAMPLES)
def test_the_type_follows_from_the_content(kind):
    data = ref.read(b"\xef\xbb\xbf" + raw(SAMPLES[kind]))  # also with a byte order mark
    report = ref.check(data, TODAY)
    assert ref.identify(data).type == kind and not report.errors
    assert report.summary and report.entries and report.notes is not None
    assert set(ref.TYPES) == set(SAMPLES)


@pytest.mark.parametrize("content, message", [
    (b"", "empty"), (b"[1]", "object"), (b"{", "line 1"), (b'{"a": NaN}', "NaN"), (b'{"a": -Infinity}', "Infinity"),
    (b'{"a": 1e999}', "too large"), (b'{"a": ' + b"9" * 400 + b"}", "too large"), (b'{"a": ' + b"9" * 5000 + b"}", "digits"),
    (b'{"x": {"a": 1, "a": 2}}', "used twice"), (b'{"\\ud800": 1, "\\ud800": 2}', "used twice"),
    (b'{"a": "\\u0000"}', "characters"), (b'{"a": "\\ud800"}', "characters"), (b'{"\\udfff": 1}', "characters"),
    ('{"a": "æ"}'.encode("latin-1"), "UTF-8"), ('{"a": 1}'.encode("utf-16"), "UTF-8"),
    (b'{"a": ' + b"[" * 60 + b"]" * 60 + b"}", "levels"), (b'{"a": ' + b"[" * 200_000 + b"]" * 200_000 + b"}", "levels"),
    (b'{"a": [' + b"1," * 600_000 + b"1]}", "values"), (b" " * 5_000_001, "larger than 5 MB"),
])
def test_json_that_is_not_safe_to_use_is_refused(content, message):
    with pytest.raises(ValueError, match=message) as e:
        ref.read(content)
    str(e.value).encode("utf-8")  # the message itself can be sent


def test_the_type_must_be_clear():
    for data in ({"a": 1}, {**AREAS, **SCALE}, {"areas": {}}, {"scenarios": "x"}):
        with pytest.raises(ValueError):
            ref.identify(data)
    assert ref.identify({**AREAS, "scenarios": []}).type == ref.AREAS


def test_no_damaged_file_can_make_the_check_fail():
    """Every value in every sample is removed or replaced, one at a time."""
    odd = [None, True, 0, -1, 1.5, 10 ** 300, 1e308, "", " ", "x", "http://[", [], {}, [None], [[]], [{}], ["x", "x"],
           {"": None}, {"x": []}, DELETE]

    def places(value, at=()):
        if at:
            yield at
        for key in (value if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else ()):
            yield from places(value[key], at + (key,))

    tried = 0
    for sample in SAMPLES.values():
        for place in places(sample):
            for value in odd:
                data = changed(sample, *place, to=value)
                try:
                    kind = ref.identify(ref.read(raw(data))).type
                except ValueError:
                    continue
                report = ref.check(data, TODAY)
                json.dumps([report.errors, report.warnings, report.entries, report.summary], allow_nan=False)
                ref.scenario_ids(data, kind)
                ref.compare(sample, data)
                tried += 1
    assert tried > 2000


# -- what is checked ---------------------------------------------------------------------------------------

CLASS = ("reference_classes", 0)


@pytest.mark.parametrize("data, message", [
    (changed(EXTERNAL, *CLASS, "value_dkk", to=800), "700 DKK, but the file says 800"),
    (changed(EXTERNAL, *CLASS, "value_dkk", to=-1), "above 0"),
    (changed(EXTERNAL, *CLASS, "value_dkk", to=True), "above 0"),
    (changed(EXTERNAL, *CLASS, "value_dkk", to=DELETE), "currency is missing"),
    (changed(EXTERNAL, *CLASS, "stat", to="average"), "'stat'"),
    (changed(EXTERNAL, *CLASS, "source_ids", to=["S9"]), "unknown source"),
    (changed(EXTERNAL, *CLASS, "id", to="RC2"), "more than once"),
    (changed(EXTERNAL, "meta", "fx", "USD_DKK", to=0), "rate"),
    (changed(EXTERNAL, "meta", "retrieved", to="2026-02-30"), "retrieved"),
    (changed(EXTERNAL, "sources", 0, "url", to="javascript:alert(1)"), "http"),
    (changed(EXTERNAL, "sources", 0, "url", to="https://user@example.com"), "http"),
    (changed(EXTERNAL, "sources", 0, "url", to="https://example.com/a\nb"), "http"),
    (changed(EXTERNAL, "mapping", "AA-1", to={"class": "RC9", "strength": "direct"}), "unknown"),
    (changed(EXTERNAL, "mapping", "AA-1", to={"class": "RC1", "strength": "sure"}), "strength"),
    (changed(EXTERNAL, "mapping", "AA-1", "skip", to="and a class"), "not both"),
    (changed(EXTERNAL, "mapping", "AA-3", "skip", to=" "), "skip"),
    (changed(KEV, "count", to=3), "incomplete"),
    (changed(KEV, "dateReleased", to="soon"), "dateReleased"),
    (changed(KEV, "vulnerabilities", 0, "cveID", to="CVE-1"), "CVE number"),
    (changed(KEV, "vulnerabilities", 0, "cveID", to="CVE-1999-0002"), "more than once"),
    (changed(KEV, "vulnerabilities", 0, "dateAdded", to="11/01/2026"), "dateAdded"),
    (changed(SCENARIOS, "scenarios", 1, "id", to="AA-1"), "more than once"),
    (changed(SCENARIOS, "scenarios", 1, "title", to=DELETE), "title"),
    (changed(SCENARIOS, "scenarios", to=[]), "something in it"),
    (changed(AREAS, "areas", 1, "scenarios", to=["AA-1"]), "count twice"),
    (changed(AREAS, "areas", 0, "scenarios", to=["AA-1", "AA-1"]), "more than once"),
    (changed(AREAS, "areas", 1, "theme", to="T2"), "theme"),
    (changed(OVERLAP, "groups", 0, "keep", to="AA-3"), "not in the group"),
    (changed(OVERLAP, "groups", 0, "members", to=["AA-1", "AA-9"]), "not in 'types'"),
    (changed(OVERLAP, "groups", 0, "members", to=["AA-1"]), "at least two"),
    (changed(SCALE, "levels", 1, "scores", to=[1]), "No level has the score 2"),
    (changed(SCALE, "levels", 1, "scores", to=[1, 2, 4]), "More than one level"),
    (changed(SCALE, "levels", 0, "color", to="red;background:url(//x)"), "colour"),
    (changed(SCALE, "likelihood", "active_profile", to="c"), "active profile"),
    (changed(SCALE, "likelihood", "profiles", "a", "edges", to=[0.5, 0.4]), "increasing"),
    (changed(SCALE, "likelihood", "profiles", "a", "edges", to=[5]), "below 1"),
    (changed(SCALE, "likelihood", "profiles", "a", "labels", to=["one"]), "each of the 2 levels"),
    (changed(SCALE, "consequence", "edges_eur", to=[1]), "one currency"),
    (changed(SCALE, "consequence", "edges_dkk", to=list(range(1, 5000))), "at most 20"),
    (changed(SCALE, "risk_appetite_max_score", to=5), "risk_appetite"),
])
def test_errors(data, message):
    errors = ref.check(data, TODAY).errors
    assert any(message in e for e in errors), errors


@pytest.mark.parametrize("data, message", [
    (EXTERNAL, None), (changed(EXTERNAL, "meta", "fx", to={}), "not checked"),
    (changed(EXTERNAL, "sources", 0, "url", to=DELETE), "no link"), (changed(EXTERNAL, "meta", to=DELETE), "retrieved"),
    (KEV, None), (changed(KEV, "dateReleased", to="2026-10-01"), "newest"),
    (SCENARIOS, None), (AREAS, None), (changed(AREAS, "areas", 0, "annex_a", to=["A.8.35"]), "Annex A"),
    (OVERLAP, "1 of 2 groups do not say which scenario to keep: G2"), (SCALE, "2 likelihood profiles"),
])
def test_warnings_do_not_stop_a_file(data, message):
    report = ref.check(data, TODAY)
    assert not report.errors
    assert any(message in w for w in report.warnings) if message else report.warnings == [] or data is OVERLAP


def test_what_the_data_cannot_be_used_for_is_said():
    assert any("RC1: only a mean" in n and "RC2" not in n for n in ref.check(EXTERNAL, TODAY).notes)
    assert any("cannot be used as a frequency" in n for n in ref.check(KEV, TODAY).notes)
    assert any("does not change RiskMesh's own scale" in n for n in ref.check(SCALE, TODAY).notes)


def test_the_number_of_messages_is_limited_but_counted():
    data = {"scenarios": [{"id": str(n)} for n in range(500)]}
    report = ref.check(data)
    assert len(report.errors) == ref.MAX_MESSAGES and report.more_errors == 450 and len(report.entries) == ref.SHOWN


def test_changes_are_found_everywhere_in_the_file():
    new = changed(EXTERNAL, "meta", "fx", "USD_DKK", to=7.01)
    new = changed(new, "mapping", "AA-3", to=DELETE)
    new["reference_classes"][0]["caveat"] = "new"
    new["sources"] = [{"id": "S2", "name": "Another"}] + new["sources"]
    assert ref.compare(EXTERNAL, new) == {
        "added": {"count": 1, "names": ["sources: S2"]}, "removed": {"count": 1, "names": ["mapping: AA-3"]},
        "changed": {"count": 2, "names": ["meta: fx", "reference_classes: RC1"]}}
    assert all(c["count"] == 0 for c in ref.compare(EXTERNAL, json.loads(raw(EXTERNAL, indent=3))).values())


# -- storing (every storage backend) ----------------------------------------------------------------------------

def external(retrieved, **changes):
    return raw({**changed(EXTERNAL, "meta", "retrieved", to=retrieved), **changes})


def test_a_preview_stores_nothing_and_the_file_is_kept_as_received(svc):
    content = raw(EXTERNAL, indent=2)
    before = len(svc.list_audit())
    shown = svc.preview_reference_data(content, "ext.json")
    assert shown["can_be_stored"] and shown["becomes_current"] and shown["changes"] is None
    assert (shown["name"], shown["date"], shown["rows"]) == ("ext", "2026-11-01", 2)
    assert svc.export_data()["import_files"] == [] and svc.list_reference_data() == []
    assert len(svc.list_audit()) == before

    stored = svc.import_reference_data(content, "ext.json", source="An analyst", sha256=shown["sha256"])
    assert (stored["number"], stored["current"], stored["source"]) == (1, True, "An analyst")
    assert svc.import_file_content(stored["id"]) == ("ext.json", content)
    assert all("content_b64" not in json.dumps(e.changes or {}) for e in svc.list_audit())
    assert svc.verify_audit()["ok"]
    again = svc.preview_reference_data(content, "ext.json")
    assert not again["can_be_stored"] and "already in the archive" in again["errors"][0]
    with pytest.raises(ConflictError):
        svc.import_reference_data(content, "other.json", name="Other")


def test_the_newest_data_is_current_whatever_the_order_of_upload(svc):
    first = svc.import_reference_data(external("2026-11-05"), "a.json", name="Figures")
    old = svc.preview_reference_data(external("2026-10-01"), "b.json", name="figures")
    assert not old["becomes_current"] and "will not be the current version" in old["warnings"][0]
    late = svc.import_reference_data(external("2026-10-01"), "b.json", name=" FIGURES ")
    assert (late["number"], late["current"], late["name"]) == (2, False, "Figures")
    # several with the same date: the last one uploaded, also within the same second
    for n in range(3, 7):
        same_day = svc.import_reference_data(external("2026-11-06", n=n), f"{n}.json", name="Figures")
        assert same_day["current"] and same_day["number"] == n
    assert same_day["changes"]["changed"]["names"] == ["n"] and same_day["changes"]["compared_with"]["number"] == 5
    (row,) = svc.list_reference_data()
    assert [v["number"] for v in row["versions"]] == [6, 5, 4, 3, 1, 2] and row["number"] == 6
    assert [v["current"] for v in row["versions"]] == [True] + [False] * 5
    assert svc.get_reference_data(first["id"])["changes"]["compared_with"]["id"] == late["id"]
    assert svc.verify_audit()["ok"]


def test_it_changes_no_risk_scale_calculation_or_vulnerability(svc):
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "R", frequency={"type": "poisson", "rate": 1}, impact={"dist": "fixed", "value": 10},
                    category="AA-1")
    svc.create_benchmark("B", "AA-1", events_per_year=2)
    svc.import_scan(b"Host,Title,Severity\nsrv1,Hole 1,5\n")

    def state():
        data = svc.export_data()
        return ({k: v for k, v in data.items() if k in ("risks", "benchmarks", "scenarios", "appetites", "controls")},
                {k: v.tolist() for k, v in svc.simulate(n_trials=2000, seed=1).risk_losses.items()},
                svc.analysis_fingerprint({}), svc.calibration_overview(),
                [v.to_dict() for v in svc.list_vulnerabilities()], svc.list_risks()[0].to_dict())
    before = state()
    for kind, data in SAMPLES.items():
        svc.import_reference_data(raw(data), f"{kind}.json")
    assert state() == before
    assert svc.rebuild_vulnerabilities()["scans"] == 1
    assert len(svc.list_reference_data()) == len(SAMPLES)


# -- the service -------------------------------------------------------------------------------------------

@pytest.fixture
def mem():
    return RiskService(MemoryRepository())


def test_a_file_with_errors_is_not_stored(mem):
    bad = raw(changed(EXTERNAL, *CLASS, "stat", to="average"))
    assert not mem.preview_reference_data(bad)["can_be_stored"]
    with pytest.raises(ValidationError, match="was not stored"):
        mem.import_reference_data(bad)
    with pytest.raises(ConflictError, match="not the file that was checked"):
        mem.import_reference_data(raw(EXTERNAL), sha256=hashlib.sha256(b"another").hexdigest())
    assert mem.repo.list(ImportFile) == [] and mem.list_audit() == []


def test_the_date_and_the_name(mem):
    soon, later = ((date.today() + timedelta(days=n)).isoformat() for n in (1, 2))
    with pytest.raises(ValidationError, match="future"):
        mem.import_reference_data(external(later))
    with pytest.raises(ValidationError, match="future"):
        mem.import_reference_data(raw(AREAS), data_date=later)
    with pytest.raises(ValidationError, match="says its data is from 2026-11-01"):
        mem.import_reference_data(raw(EXTERNAL), data_date="2026-11-02")
    for bad in ("2026-13-01", "20261101", "2026-11-01T10:00"):
        with pytest.raises(ValidationError, match="date"):
            mem.import_reference_data(raw(AREAS), data_date=bad)
    for name, filename in (("x" * 101, "a"), ("a\x1b[2Jb", "a"), (None, ".json"), (None, "")):
        with pytest.raises(ValidationError, match="name"):
            mem.import_reference_data(raw(AREAS), filename, name=name)
    with pytest.raises(ValidationError, match="source"):
        mem.import_reference_data(raw(AREAS), source="a\x00b")
    assert mem.import_reference_data(raw(AREAS), "a.json", data_date=soon)["date"] == soon
    assert mem.import_reference_data(raw(SCALE), "s.json")["date"] == date.today().isoformat()


def test_kev_is_one_set_and_other_data_warns_about_a_new_name(mem):
    stored = mem.import_reference_data(raw(KEV), "kev-nov.json", name="Mine")
    assert (stored["name"], stored["source"], stored["version"]) == (ref.KEV_NAME, "CISA", "2026.11.10")
    mem.import_reference_data(raw(AREAS), "areas-v1.json")
    shown = mem.preview_reference_data(raw(changed(AREAS, "areas", 0, "name", to="New")), "areas-v2.json")
    assert "separate data" in shown["warnings"][0] and shown["existing_names"] == ["areas-v1"]
    assert shown["can_be_stored"] and shown["changes"] is None


def test_scenario_ids_are_compared_with_the_other_data(mem, monkeypatch):
    def unknown(data):
        return [w for w in mem.preview_reference_data(raw(data))["warnings"] if "not in any other" in w]
    typing_error = changed(AREAS, "areas", 1, "scenarios", to=["AA3"])
    assert not unknown(typing_error)  # nothing to compare with yet
    mem.import_reference_data(raw(OVERLAP), "overlap.json")
    assert not unknown(AREAS)
    assert len(unknown(typing_error)) == 1 and "AA3" in unknown(typing_error)[0]
    only_background = changed(EXTERNAL, "context", 0, "scenarios", to=["AA-3"])
    shown = mem.preview_reference_data(raw(changed(only_background, "mapping", "AA-3", to=DELETE)))
    assert any("1 scenarios in other reference data are neither mapped nor skipped here: AA-3" in n
               for n in shown["notes"])
    monkeypatch.setattr("riskmesh.services.reference.MAX_COMPARED_BYTES", 10)
    shown = mem.preview_reference_data(raw(typing_error))
    assert any("were not compared" in n for n in shown["notes"])


# -- backup, restore and import --------------------------------------------------------------------------------

def test_a_backup_is_restored_also_when_the_checks_have_become_stricter(mem, monkeypatch, tmp_path):
    for kind, data in SAMPLES.items():
        mem.import_reference_data(raw(data), f"{kind}.json")
    backup = json.loads(json.dumps(mem.export_data()))
    monkeypatch.setattr(ref, "check", lambda data, today=None: ref.Report(errors=["a new rule"]))
    new = RiskService(JsonRepository(str(tmp_path / "data.json")))
    new.import_data(backup)
    assert new.list_reference_data() == mem.list_reference_data() and new.verify_audit()["ok"]
    stored = new.list_reference_data()[0]
    assert new.get_reference_data(stored["id"])["errors"] == ["a new rule"]  # shown, but still there
    new.import_data(backup)  # again: nothing changes


@pytest.mark.parametrize("change", [
    {"rows": 99}, {"received_at": "2099-01-01"}, {"received_at": None}, {"options": {}}, {"options": None},
    {"options": {"type": ref.AREAS, "name": "x", "version": None, "number": 1}},
    {"options": {"type": ref.EXTERNAL, "name": "x", "version": "9", "number": 1}},
    {"options": {"type": ref.EXTERNAL, "name": "", "version": None, "number": 1}},
    {"options": {"type": ref.EXTERNAL, "name": ["x"], "version": None, "number": 1}},
    {"options": {"type": ref.EXTERNAL, "name": "x", "version": None, "number": 0}},
    {"options": {"type": [], "name": "x", "version": None, "number": 1}},
    {"content": b"not json"}, {"content": b"{}"},
], ids=str)
def test_an_import_cannot_say_something_else_than_the_file(mem, change):
    mem.import_reference_data(raw(EXTERNAL), "ext.json")
    file = mem.export_data()["import_files"][0]
    content = change.get("content")
    if content is not None:
        change = {"content_b64": base64.b64encode(content).decode(), "size": len(content),
                  "sha256": hashlib.sha256(content).hexdigest()}
    new = RiskService(MemoryRepository())
    with pytest.raises(ValidationError):
        new.import_data({"import_files": [{**file, **change}]})
    assert new.list_reference_data() == []


# -- the API --------------------------------------------------------------------------------------------------

@pytest.fixture
def api():
    pytest.importorskip("httpx")
    from test_security import Api
    return Api()


def test_roles_and_audit(api):
    content = raw(EXTERNAL)
    for path in ("preview", "import"):
        for role in ("viewer",):
            assert api.call(role, "POST", f"/api/reference-data/{path}", content=content).status_code == 403
        assert api.client.post(f"/api/reference-data/{path}", content=content).status_code == 401
    assert api.client.get("/api/reference-data").status_code == 401
    shown = api.call("editor", "POST", "/api/reference-data/preview?filename=e.json&name=Figures", content=content)
    assert shown.status_code == 200 and shown.json()["can_be_stored"]
    url = f"/api/reference-data/import?filename=e.json&name=Figures&sha256={shown.json()['sha256']}"
    assert api.call("editor", "POST", url, content=content + b" ").status_code == 409
    stored = api.call("editor", "POST", url, content=content)
    assert stored.status_code == 201
    assert api.call("editor", "POST", url, content=content).status_code == 409
    file_id = stored.json()["id"]
    assert api.call("viewer", "GET", "/api/reference-data").json()[0]["id"] == file_id
    assert api.call("viewer", "GET", f"/api/reference-data/{file_id}").json()["name"] == "Figures"
    assert api.call("viewer", "GET", f"/api/import-files/{file_id}/content").content == content
    assert api.call("viewer", "GET", "/api/reference-data/nope").status_code == 404
    for method in ("PUT", "PATCH", "DELETE"):
        assert api.call("admin", method, f"/api/reference-data/{file_id}").status_code == 405
    entries = [e for e in api.svc.list_audit() if e.entity_type == "import_file"]
    assert len(entries) == 2 and {e.user_id for e in entries} == {"editor"}


@pytest.mark.parametrize("sha256", [None, "", "  "])
def test_the_api_stores_only_a_file_that_was_checked(api, sha256):
    """Without the checksum from the preview, a client could store a file nobody saw."""
    url = "/api/reference-data/import?filename=e.json&name=Figures"
    if sha256 is not None:
        url += f"&sha256={sha256}"
    refused = api.call("editor", "POST", url, content=raw(EXTERNAL))
    assert refused.status_code == 422 and "preview" in refused.text
    assert api.svc.list_reference_data() == []


def test_the_api_refuses_bad_files_without_failing(api):
    api.svc.import_findings(b"Title,Found,Severity\nOne,2026-01-10,Low\n")
    finding = api.svc.list_import_files()[0]["id"]
    assert api.call("viewer", "GET", f"/api/reference-data/{finding}").status_code == 422
    for path in ("preview", "import"):
        url = f"/api/reference-data/{path}"
        for content in (b"", b"{", b"[]", b'{"a": NaN}', b'{"\\ud800": 1, "\\ud800": 2}', b"\xff", b"[" * 100_000):
            assert api.call("editor", "POST", url, content=content).status_code == 422, content[:20]
        assert api.call("editor", "POST", url, content=b" " * (ref.MAX_BYTES + 1)).status_code == 413
        assert api.call("editor", "POST", url, content=b" " * 3_000_000).status_code == 422  # received, but not JSON


def test_it_is_not_in_what_a_customer_gets(mem):
    from io import BytesIO
    from zipfile import ZipFile
    customer = mem.create_customer("Customer")
    marker = "MARKER-REFERENCE"
    mem.import_reference_data(raw({**SCENARIOS, "note": marker}), "x.json", name=marker, source=marker)
    book = ZipFile(BytesIO(mem.export_customer_workbook(customer.id)))
    assert all(marker.encode() not in book.read(n) for n in book.namelist())
    assert marker not in json.dumps(mem.customer_report(customer.id), default=str)


# -- the command line --------------------------------------------------------------------------------------------

def test_the_command_line(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "d.json").as_posix()}"\n', encoding="utf-8")

    def run(*args):
        code = main(["--config", str(cfg), "reference", *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    file = tmp_path / "scaleæ.json"
    file.write_bytes(raw(SCALE))
    assert run("list") == (0, "No reference data yet.\n")
    code, out = run("check", str(file), "--date", "2026-11-01")
    assert code == 0 and "Scoring scale" in out and "Warning:" in out
    assert "No reference data" in run("list")[1]  # the check stored nothing
    code, out = run("import", str(file), "--name", "Old scale", "--date", "2026-11-01", "--source", "Us")
    assert code == 0 and "Stored as no. 1" in out and "No risk or calculation was changed" in out
    code, out = run("list")
    stored_id = re.search(r"-\s+(\S+)  scale", out)[1]
    assert "Old scale" in out and "* 2026-11-01" in out
    assert run("show", stored_id)[0] == 0 and run("show", "nope")[0] == 1
    code, out = run("import", str(file))
    assert code == 1 and "already in the archive" in out

    # text from the file cannot control the terminal
    odd = changed(KEV, "catalogVersion", to="1\x1b[2J\x07")
    file.write_bytes(raw(odd))
    for args in (("check", str(file)), ("import", str(file)), ("list",)):
        code, out = run(*args)
        assert code == 0 and "\x1b" not in out and "\x07" not in out and "1?[2J?" in out
    file.write_bytes(raw(changed(KEV, "count", to=9)))
    assert run("check", str(file))[0] == 1 and run("import", str(file))[0] == 1


# -- time ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("data", [
    {"scenarios": [{"id": str(n), "title": "x"} for n in range(120_000)]},
    {"types": {str(n): "x" for n in range(100_000)},
     "groups": [{"id": "g", "label": "x", "members": [str(n) for n in range(100_000)], "keep": "5"}]},
    {"areas": [{"id": str(n), "name": "x", "scenarios": [str(n)]} for n in range(60_000)]},
    {"likelihood": {"edges": [0.5]}, "consequence": {"edges_dkk": [1]},
     "levels": [{"name": str(n), "scores": [n]} for n in range(100_000)]},
], ids=["scenarios", "overlap", "areas", "scale"])
def test_the_largest_files_do_not_take_quadratic_time(mem, data):
    content = raw(data, separators=(",", ":"))
    assert len(content) < ref.MAX_BYTES
    started = time.perf_counter()
    mem.preview_reference_data(content)
    assert time.perf_counter() - started < 10
