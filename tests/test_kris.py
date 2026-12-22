"""KRIs and findings: scans, findings lists, the raw archive, KRI values, driver levels and failure rates."""

import io
from datetime import date, timedelta

import pytest

from riskmesh.domain import kri as k
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import ImportFile, Vulnerability
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def d(days_ago: int) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


def qualys(rows, preamble=True) -> bytes:
    """A Qualys-style export: a report header, then the columns."""
    lines = ['"Scan Results","Company A/S"', '"Report generated","x"', ""] if preamble else []
    lines.append('"IP","DNS","QID","Title","Severity","Vuln Status","First Detected","Last Detected",'
                 '"Date Last Fixed","CVE ID"')
    for r in rows:
        lines.append(",".join(f'"{x}"' for x in r))
    return "\n".join(lines).encode()


def us(day: str) -> str:  # Qualys writes M/D/Y
    y, m, dd = day.split("-")
    return f"{int(m)}/{int(dd)}/{y} 10:00:00"


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository())
    unit = s.create_business_unit("IT")
    s.create_asset(unit.id, name="web01.example.com", asset_type="virtual")
    return s


# -- reading files --------------------------------------------------------------------------

def test_severities_and_dates():
    assert [k.severity(x) for x in ("5", "4", "3", "2", "1", "Critical", "moderate", "9.8", "7,5", "None")] == \
        ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO", "CRITICAL", "MEDIUM", "CRITICAL", "HIGH", "INFO"]
    assert k.parse_date("3/14/2026 10:00:00") == "2026-03-14"   # US, Qualys
    assert k.parse_date("14/03/2026") == "2026-03-14"           # cannot be month first
    assert k.parse_date("14.03.2026") == "2026-03-14"
    assert k.parse_date("2026-03-14T08:00") == "2026-03-14"
    assert k.parse_date("") is None
    assert k.iso_control("ISO 27001 a 8.8") == "A.8.8" and k.iso_control("5.15") == "A.5.15"
    with pytest.raises(ValueError):
        k.severity("whatever")


def test_scan_columns_are_found_below_a_report_header():
    rows = k.parse_scan(qualys([["10.0.0.5", "web01.example.com", "38170", "TLS weak", "4", "Active",
                                 us(d(30)), us(d(1)), "", "CVE-2024-1"]]))
    assert rows == [{"host": "web01.example.com", "plugin_id": "38170", "title": "TLS weak", "severity": "HIGH",
                     "cve": "CVE-2024-1", "first_found": d(30), "last_found": d(1), "status": "OPEN",
                     "fixed_at": None}]
    nessus = b"Plugin ID;Host;Name;Risk\n19506;db01;Nessus Scan Information;None\n"
    assert k.parse_scan(nessus, scan_date="2026-01-31")[0]["first_found"] == "2026-01-31"
    with pytest.raises(ValueError, match="no header row"):
        k.parse_scan(b"a,b\n1,2\n")


# -- scans and the archive ------------------------------------------------------------------

def test_scans_are_archived_once_and_followed_across_scans(svc):
    first = qualys([["10.0.0.5", "web01.example.com", "1", "OpenSSL", "5", "New", us(d(40)), us(d(40)), "", ""],
                    ["10.0.0.6", "db01", "2", "SMB", "3", "Active", us(d(40)), us(d(40)), "", ""]])
    r = svc.import_scan(first, "jan.csv", source="Qualys", scan_date=d(40))
    assert (r["new"], r["unmatched_hosts"]) == (2, ["db01"])
    web = next(v for v in svc.list_vulnerabilities() if v.host == "web01.example.com")
    assert web.asset_id and web.business_unit_id  # matched to the asset by name
    with pytest.raises(ConflictError, match="already imported"):
        svc.import_scan(first, "jan-again.csv")
    second = qualys([["10.0.0.5", "web01.example.com", "1", "OpenSSL", "5", "Fixed", us(d(40)), us(d(10)),
                      us(d(10)), ""]])
    r = svc.import_scan(second, "feb.csv", scan_date=d(10))
    assert r["fixed"] == 1
    web = next(v for v in svc.list_vulnerabilities() if v.host == "web01.example.com")
    assert (web.status, web.fixed_at, web.first_found) == ("FIXED", d(10), d(40))
    # the archive keeps the bytes, with a fingerprint, and the audit log does not
    files = svc.list_import_files()
    assert [f["filename"] for f in files] == ["feb.csv", "jan.csv"] and "content_b64" not in files[0]
    name, data = svc.import_file_content(files[1]["id"])
    assert (name, data) == ("jan.csv", first)
    assert all("content_b64" not in str(e.changes or "") for e in svc.list_audit())
    assert svc.verify_audit()["ok"]
    # everything can be rebuilt from the archive
    before = sorted((v.key, v.status, v.fixed_at) for v in svc.list_vulnerabilities())
    assert svc.rebuild_vulnerabilities() == {"scans": 2, "vulnerabilities": 2}
    assert sorted((v.key, v.status, v.fixed_at) for v in svc.list_vulnerabilities()) == before


def test_a_full_scan_fixes_what_it_no_longer_finds(svc):
    rows = [["", "web01.example.com", "1", "A", "5", "", us(d(30)), us(d(30)), "", ""],
            ["", "web01.example.com", "2", "B", "5", "", us(d(30)), us(d(30)), "", ""]]
    svc.import_scan(qualys(rows), "a.csv", scan_date=d(30))
    r = svc.import_scan(qualys(rows[:1]), "b.csv", scan_date=d(5), full_scan=True)
    assert r["fixed"] == 1
    assert {v.title: v.status for v in svc.list_vulnerabilities()} == {"A": "OPEN", "B": "FIXED"}


def test_a_bad_scan_is_refused_and_not_archived(svc):
    bad = qualys([["", "web01", "1", "A", "urgentish", "", "", "", "", ""]])
    with pytest.raises(ValidationError, match="row"):
        svc.import_scan(bad, "bad.csv")
    assert svc.list_import_files() == []


def test_backup_restore_rebuilds_vulnerabilities(svc):
    svc.import_scan(qualys([["", "web01.example.com", "1", "A", "5", "", us(d(3)), us(d(3)), "", ""]]), "a.csv")
    data = svc.export_data()
    other = RiskService(MemoryRepository())
    other.import_data(data)
    assert [v.title for v in other.list_vulnerabilities()] == ["A"]
    assert other.repo.list(ImportFile)[0].sha256 == svc.repo.list(ImportFile)[0].sha256


# -- findings -------------------------------------------------------------------------------

FINDINGS = """Reference;Finding;Severity;Found;Status;Due;ISO control;Control
ISAE-1;Patching too slow;High;{a};Open;{due};A.8.8;
ISAE-2;Access reviews missing;Medium;{a};Closed;;A 5.18;MFA
""".format(a=d(200), due=d(20))


def test_findings_list_creates_then_updates(svc):
    unit = svc.list_business_units()[0]
    svc.create_control(unit.id, "MFA")
    r = svc.import_findings(FINDINGS.encode(), "isae.csv", source="ISAE 3402 2026", source_type="ISAE3402")
    assert (r["created"], r["updated"]) == (2, 0)
    f = {x.reference: x for x in svc.list_findings()}
    assert f["ISAE-1"].iso_control == "A.8.8" and f["ISAE-2"].iso_control == "A.5.18"
    assert f["ISAE-2"].status == "CLOSED" and f["ISAE-2"].closed_at and f["ISAE-2"].control_id
    svc.update_finding(f["ISAE-1"].id, owner_id=None, description="by hand")
    again = FINDINGS.replace("ISAE-1;Patching too slow;High", "ISAE-1;Patching too slow;Critical") + " "
    r = svc.import_findings(again.encode(), "isae-v2.csv", source_type="ISAE3402")
    assert (r["created"], r["updated"], r["unchanged"]) == (0, 1, 1)
    f1 = svc.get_finding(f["ISAE-1"].id)
    assert f1.severity == "CRITICAL" and f1.description == "by hand"  # what the list does not say is kept
    assert svc.finding_summary()["open"] == 1 and svc.finding_summary()["overdue"] == 1


def test_findings_from_excel_and_unknown_names(svc):
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Title", "Date", "Severity", "Business unit"])
    wb.active.append(["Weak passwords", date(2026, 1, 15), "Low", "IT"])
    buf = io.BytesIO()
    wb.save(buf)
    r = svc.import_findings(buf.getvalue(), "pentest.xlsx", source_type="PENTEST")
    assert r["created"] == 1 and svc.list_findings()[0].business_unit_id
    with pytest.raises(ValidationError, match="no control called 'Nope'"):
        svc.import_findings(b"Title,Found,Control\nX,2026-01-01,Nope\n", "x.csv")


# -- KRIs -----------------------------------------------------------------------------------

def test_patch_kri_trend_and_driver_level(svc):
    rows = []
    for i in range(10):  # 10 critical: 6 fixed in 7 days, 2 fixed after 30 days, 2 still open after 40 days
        fixed = us(d(33)) if i < 6 else us(d(10)) if i < 8 else ""
        rows.append(["", "web01.example.com", str(i), f"V{i}", "5", "Fixed" if fixed else "Active",
                     us(d(40)), us(d(5)), fixed, ""])
    svc.import_scan(qualys(rows), "scan.csv", scan_date=d(5))
    drv = svc.create_driver("Patch hygiene")
    kri = svc.create_kri("Critical patches within 14 days", "patched_within_days", green=90, red=50,
                         driver_id=drv.id, driver_at_green=0.8, driver_at_red=1.5)
    assert kri.higher_is_better and kri.unit == "%"
    o = svc.kri_overview(months=2)
    row = o["kris"][0]
    assert row["value"] == pytest.approx(60.0) and row["status"] == "amber"
    assert len(row["trend"]) == 3
    # 60 is 3/4 of the way from 90 to 50: 0.8 + 0.75 * 0.7
    assert row["driver"]["suggested"] == pytest.approx(1.325)
    assert o["driver_suggestions"][0]["kris"] == [kri.name]
    assert svc.apply_kri_suggestion(drv.id).level == pytest.approx(1.325)
    assert "level from KRIs" in (svc.list_audit()[0].reason or "")
    assert o["vulnerabilities"]["open_by_severity"]["CRITICAL"] == 2


def test_a_vulnerability_never_patched_stays_in_the_measure():
    old = {"severity": "CRITICAL", "first_found": "2026-01-01", "status": "OPEN", "fixed_at": None}
    quick = {"severity": "CRITICAL", "first_found": "2026-07-01", "status": "FIXED", "fixed_at": "2026-07-06"}
    late = {"severity": "CRITICAL", "first_found": "2026-01-01", "status": "FIXED", "fixed_at": "2026-07-10"}
    before = {"severity": "CRITICAL", "first_found": "2026-01-01", "status": "FIXED", "fixed_at": "2026-01-05"}

    def patched(*vulns):
        return k.metric_value("patched_within_days", {"severity": "CRITICAL", "days": 14, "window": 90},
                                "2026-07-20", findings=[], vulnerabilities=list(vulns), readings=[])
    assert patched(quick, *[old] * 3) == 25.0      # it was 100: found before the window, they did not count
    assert patched(quick, late) == 50.0            # nor does patching it late make it disappear
    assert patched(quick, before) == 100.0 and patched(before) is None


def test_other_metrics():
    vulns = [{"severity": "CRITICAL", "first_found": "2026-01-01", "status": "OPEN", "fixed_at": None},
             {"severity": "CRITICAL", "first_found": "2026-01-21", "status": "FIXED", "fixed_at": "2026-01-25"},
             {"severity": "LOW", "first_found": "2025-01-01", "status": "OPEN", "fixed_at": None}]
    assert k.metric_value("open_vulnerabilities", {}, "2026-01-31", vulns, []) == 1
    assert k.metric_value("open_vulnerabilities", {"severity": "LOW"}, "2026-01-31", vulns, []) == 2
    assert k.metric_value("open_vulnerability_age", {}, "2026-01-31", vulns, []) == 30
    assert k.metric_value("open_vulnerabilities", {}, "2026-01-22", vulns, []) == 2  # back in time
    findings = [{"severity": "HIGH", "found_at": "2025-03-01", "status": "CLOSED", "closed_at": "2025-04-01",
                 "iso_control": "A.8.8", "due_at": None},
                {"severity": "HIGH", "found_at": "2026-01-10", "status": "OPEN", "closed_at": None,
                 "iso_control": "A.8.8", "due_at": "2026-01-20"},
                {"severity": "LOW", "found_at": "2026-01-12", "status": "ACCEPTED", "closed_at": None,
                 "iso_control": "A.5.1", "due_at": None}]
    assert k.metric_value("open_findings", {}, "2026-01-31", [], findings) == 1
    assert k.metric_value("overdue_findings", {}, "2026-01-31", [], findings) == 1
    assert k.metric_value("finding_recurrence", {}, "2026-01-31", [], findings) == pytest.approx(100 / 3)
    readings = [{"date": "2026-01-01", "value": 3}, {"date": "2026-02-01", "value": 5}]
    assert k.metric_value("manual", {}, "2026-01-15", [], [], readings) == 3
    assert k.status(5, green=2, red=8, higher_is_better=False) == "amber"
    assert k.status(1, green=2, red=8, higher_is_better=False) == "green"
    assert k.status(None, 2, 8, False) == "no data"
    assert k.suggested_level(100, 90, 50, 0.8, 1.5) == 0.8  # clamped


def test_manual_kri_readings(svc):
    kri = svc.create_kri("Phishing click rate", unit="%", green=3, red=10)
    svc.create_kri_reading(kri.id, "2026-10-20", 12)
    svc.create_kri_reading(kri.id, "2026-11-30", 4)
    # the change is since the last month end: on the 1st, that is the day before
    for day, change in (("2026-11-30", -8), ("2026-12-01", 0)):
        row = svc.kri_overview(day, months=1)["kris"][0]
        assert (row["value"], row["status"], row["change"]) == (4, "amber", change)
    computed = svc.create_kri("Open critical", "open_vulnerabilities")
    with pytest.raises(ValidationError, match="readings are for manual"):
        svc.create_kri_reading(computed.id, d(1), 1)
    with pytest.raises(ValidationError, match="both driver_at_green"):
        svc.create_kri("Bad", driver_at_green=0.9)
    svc.delete_kri(kri.id)
    assert svc.repo.list(Vulnerability) == [] and svc.list_kri_readings(kri.id) == []


# -- control failure rates ----------------------------------------------------------------------

def test_failure_rate_from_tests_and_findings_weakens_the_control(svc):
    unit = svc.list_business_units()[0]
    risk = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 1.0},
                           impact={"dist": "fixed", "value": 100_000})
    c = svc.create_control(unit.id, "Patch management", risk_ids=[risk.id], effectiveness_rating=4,
                           frequency_reduction=0.5, iso_refs=["a 8.8"])
    assert c.iso_refs == ["A.8.8"]
    for status in ("PASSED", "PASSED", "FAILED"):
        svc.create_control_event(c.id, d(100), event_type="TEST", status=status)
    svc.create_finding("Patching too slow", d(50), iso_control="A.8.8", severity="HIGH", control_id=c.id)
    svc.create_finding("Unrelated", d(50), iso_control="A.5.1")
    row = next(r for r in svc.control_failure_rates() if r["id"] == c.id)
    # 2 failures (1 test, 1 finding) in 4 checks, prior 8% weighing 4 checks: (2 + 0.32) / 8
    assert (row["tests"], row["findings"]) == (3, 1)
    assert row["failure_rate"] == pytest.approx(0.29)
    assert row["effective_frequency_reduction"] == pytest.approx(0.5 * 0.71)
    before = next(x for x in svc.control_values()["controls"] if x["id"] == c.id)["benefit"]
    assert svc.apply_failure_rate(c.id).failure_rate == pytest.approx(0.29)
    after = next(x for x in svc.control_values()["controls"] if x["id"] == c.id)["benefit"]
    assert after == pytest.approx(before * 0.71, rel=0.02)


def test_a_finding_counts_for_its_own_control_and_a_shared_reference_is_split(svc):
    """Two controls share A.8.8: a finding named to one counts only there; one with only the reference is split."""
    unit = svc.list_business_units()[0]
    patch = svc.create_control(unit.id, "Patch management", effectiveness_rating=4, iso_refs=["A.8.8"])
    pentest = svc.create_control(unit.id, "Yearly pentest", effectiveness_rating=4, iso_refs=["A.8.8"])
    svc.create_finding("Patching too slow", d(50), iso_control="A.8.8", control_id=patch.id)
    svc.create_finding("Patching too slow again", d(40), iso_control="A.8.8", control_id=patch.id)
    rows = {r["id"]: r for r in svc.control_failure_rates()}
    # 2 findings in 2 checks, prior 8% weighing 4: (2 + 0.32) / 6; the pentest has only its prior
    assert rows[patch.id]["failure_rate"] == pytest.approx(2.32 / 6, abs=1e-4)
    assert rows[pentest.id]["findings"] == 0 and rows[pentest.id]["failure_rate"] == pytest.approx(0.08)
    svc.create_finding("Old servers", d(30), iso_control="A.8.8")      # no control named
    # by default it counts for neither: the row says so
    rows = {r["id"]: r for r in svc.control_failure_rates()}
    assert rows[pentest.id]["failure_rate"] == pytest.approx(0.08) and rows[pentest.id]["unnamed_with_reference"] == 1
    assert "not counted" in rows[pentest.id]["reference_note"]
    # by reference: shared by the two
    rows = {r["id"]: r for r in svc.control_failure_rates(by_reference=True)}
    assert rows[pentest.id]["findings_by_reference"] == 1 and rows[pentest.id]["finding_weight"] == 0.5
    assert rows[pentest.id]["failure_rate"] == pytest.approx((0.5 + 0.32) / 4.5, abs=1e-4)
    assert rows[patch.id]["finding_weight"] == 2.5 and "ISO reference only" in rows[patch.id]["reference_note"]
    # a detective control is not counted against by reference: finding things is its job
    svc.update_control(pentest.id, control_type="DETECTIVE")
    rows = {r["id"]: r for r in svc.control_failure_rates(by_reference=True)}
    assert rows[pentest.id]["finding_weight"] == 0 and "detective" in rows[pentest.id]["reference_note"]
    assert rows[patch.id]["finding_weight"] == 3   # all of it
    # a deviation in a supplier's assurance report is about its controls, not ours
    supplier = svc.create_supplier("Hosting")
    svc.create_finding("Supplier patching", d(20), iso_control="A.8.8", supplier_id=supplier.id)
    assert {r["id"]: r for r in svc.control_failure_rates(by_reference=True)}[patch.id]["finding_weight"] == 3
    assert svc.apply_failure_rate(patch.id, by_reference=True).failure_rate == pytest.approx((3 + 0.32) / 7, abs=1e-4)


# -- API ----------------------------------------------------------------------------------

def test_api_uploads_overview_and_archive(svc):
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    c = TestClient(create_app(svc, Settings(backend="memory")))
    scan = qualys([["", "web01.example.com", "1", "A", "5", "", us(d(30)), us(d(2)), "", ""]])
    r = c.post("/api/vulnerabilities/import?filename=q.csv&source=Qualys", content=scan)
    assert r.status_code == 200 and r.json()["new"] == 1
    assert c.post("/api/vulnerabilities/import", content=scan).status_code == 409
    r = c.post("/api/findings/import?filename=f.csv&source_type=PENTEST",
               content=b"Title,Found,Severity\nSQL injection,2026-01-10,Critical\n")
    assert r.json()["created"] == 1
    assert c.post("/api/kris", json={"name": "Open critical", "metric": "open_vulnerabilities",
                                     "green": 0, "red": 5}).status_code == 201
    o = c.get("/api/kris/overview?months=1").json()
    assert o["kris"][0]["value"] == 1 and o["vulnerabilities"]["open"] == 1
    files = c.get("/api/import-files").json()
    assert {f["file_kind"] for f in files} == {"vulnerability_scan", "findings"}
    raw = c.get(f"/api/import-files/{files[-1]['id']}/content")
    assert raw.content in (scan, b"Title,Found,Severity\nSQL injection,2026-01-10,Critical\n")
    assert c.get("/api/control-failure-rates").status_code == 200
    assert len(c.get("/api/vulnerabilities?severity=critical").json()) == 1
