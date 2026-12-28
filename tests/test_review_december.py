"""What the independent reviews of December 2026 found: a figure or a status that said more than was known."""
from datetime import date, timedelta

import numpy as np
import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import kri as k
from riskmesh.domain import survival as sv
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import AssuranceReport, ControlEvent, Vulnerability

TODAY = date.today()
RATE = {"type": "poisson", "rate": 2.0}
LOSS = {"dist": "uniform", "min": 1e5, "max": 2e5}


@pytest.fixture
def svc():
    return make_service(Settings(backend="memory", user_name="tester"))


def ago(days):
    return (TODAY - timedelta(days=int(days))).isoformat()


def scan(*rows, head="Host,Plugin ID,Name,Severity,CVE,First Found,Status"):
    return "\n".join([head, *(",".join(str(c) for c in r) for r in rows)]).encode()


def state(svc):
    return {v.title: v.status for v in svc.list_vulnerabilities()}


# -- scans ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_every_cve_of_a_finding_is_kept_whatever_the_order(svc, order):
    rows = [("a", 1, "Log4Shell", "critical", "CVE-2021-44228", "", ""), ("a", 1, "Log4Shell", "critical", "CVE-2021-45046", "", "")]
    svc.import_scan(scan(*(rows[i] for i in order)), "s.csv", "Nessus")
    (v,) = svc.list_vulnerabilities()
    assert set(v.cve.split(", ")) == {"CVE-2021-44228", "CVE-2021-45046"}


def test_a_weakness_on_two_ports_is_open_while_one_is_and_as_severe_as_the_worst():
    rows = k.parse_scan(scan(("a", 1, "TLS", "critical", "", ago(40), "Active"), ("a", 1, "TLS", "low", "", ago(50), "Active"),
                             ("a", 1, "TLS", "low", "", ago(60), "Fixed")))
    (r,) = k.merge_rows(rows).values()
    assert (r["status"], r["severity"], r["first_found"]) == ("OPEN", "CRITICAL", ago(50))


def test_one_scanner_does_not_close_what_another_found(svc):
    svc.import_scan(scan(("a", 1, "Old kernel", "critical", "", "", "")), "n.csv", "Nessus", ago(30), True)
    r = svc.import_scan(scan(("a", 9, "Weak header", "low", "", "", "")), "w.csv", "Webscan", ago(20), True)
    assert (r["fixed"], r["other_sources"]) == (0, 1) and state(svc)["Old kernel"] == "OPEN"
    r = svc.import_scan(scan(("a", 2, "Other", "low", "", "", "")), "n2.csv", " nessus ", ago(10), True)
    assert r["fixed"] == 1 and state(svc) == {"Old kernel": "FIXED", "Weak header": "OPEN", "Other": "OPEN"}


def test_an_older_scan_is_read_in_its_place(svc):
    both = [("a", 1, "Kernel", "high", "", "", ""), ("a", 2, "TLS", "high", "", "", "")]
    svc.import_scan(scan(*both), "1.csv", "Nessus", ago(40), True)
    svc.import_scan(scan(*both[:1]), "3.csv", "Nessus", ago(10), True)
    ids = {v.title: v.id for v in svc.list_vulnerabilities()}
    svc.import_scan(scan(both[1], ("a", 3, "Gone since", "high", "", "", "")), "2.csv", "Nessus", ago(20), True)
    assert state(svc) == {"Kernel": "OPEN", "TLS": "FIXED", "Gone since": "FIXED"}
    assert svc.list_vulnerabilities()[0].first_found and {v.title: v.id for v in svc.list_vulnerabilities()}["Kernel"] == ids["Kernel"]


# -- how long they stay open ---------------------------------------------------------------------------

def weekly(svc, seed, mean=60, history=500, scanned=180):
    """A steady flow of vulnerabilities, scanned every week for the last half year, with the scanner's own first date."""
    rng = np.random.default_rng(seed)
    all_ = [(int(d), float(rng.exponential(mean))) for d in rng.integers(1, history, 260)]
    for day in range(scanned, -1, -7):
        rows = [("h", i, f"V{i}", "critical", "", ago(found), "") for i, (found, took) in enumerate(all_)
                if found >= day and found - took < day]
        svc.import_scan(scan(*rows), f"{day}.csv", "Nessus", ago(day), True)
    return all_


def test_the_first_scans_show_no_improvement_that_is_not_there(svc):
    all_ = weekly(svc, 1)
    o = svc.time_to_close()
    assert o["late"] > 50 and (o["lately"]["chance"] or 1) > .05
    ninety = o["groups"][0]["within"][-1]
    truth = np.mean([t <= 90 for _, t in all_])
    assert ninety["low"] - .1 <= truth <= ninety["high"] + .1
    assert any("already open at the first scan" in x for x in o["said"])
    x = svc.create_kri("Open critical", "open_vulnerabilities", params={"severity": "CRITICAL"})
    seen = [h["value"] for h in svc.kri_outlook(x.id)["history"]]
    assert 4 <= len(seen) <= 7 and min(seen) > .5 * max(seen)          # from the first scan on, not built up before it


def test_which_is_faster_comes_from_the_same_days_for_both():
    rng = np.random.default_rng(1)

    def group(mean, start, end):
        out = []
        for found, took in zip(rng.integers(start, end, 60), rng.exponential(mean, 60), strict=True):
            out.append((float(min(found, took)), bool(took < found)))
        return out
    wrong = 0
    for _ in range(40):
        chance, faster = sv.compare(group(25, 1, 180), group(60, 200, 700))
        wrong += chance < .05 and not faster
    assert wrong == 0


def test_all_closed_is_only_said_when_everyone_was_followed():
    items = [(float(d), True) for d in range(1, 21)] + [(5.0, False)] * 10
    assert sv.share_closed(items, 30)["closed"] is None
    assert sv.share_closed(items[:20], 30)["closed"] == 1


def test_counting_from_when_it_was_first_seen_gives_the_true_share():
    rng = np.random.default_rng(3)
    took, seen = rng.exponential(50, 6000), rng.uniform(0, 100, 6000)
    items = [(float(t), True, float(s)) for t, s in zip(took, seen, strict=True) if t > s]
    plain = sv.share_closed([i[:2] for i in items], 50)["closed"]
    assert plain < .5 and sv.share_closed(items, 50)["closed"] == pytest.approx(1 - np.exp(-1), abs=.05)


def test_a_register_from_an_older_version_counts_from_the_first_scan(svc):
    svc.import_scan(scan(("a", 1, "Kernel", "high", "", ago(300), "")), "1.csv", "Nessus", ago(20))
    v = svc.list_vulnerabilities()[0]
    v.entered_at, v.seen_by = None, {}
    svc.repo.save(v)
    assert svc.seen_from(v, svc.scanned_since()) == ago(20)
    svc.import_scan(scan(("a", 1, "Kernel", "high", "", ago(300), ""), ("a", 2, "TLS", "low", "", "", "")), "2.csv", "Nessus", ago(5))
    assert {x.title: (x.entered_at, x.seen_by) for x in svc.repo.list(Vulnerability)} == {
        "Kernel": (ago(20), {"nessus": ago(5)}), "TLS": (ago(5), {"nessus": ago(5)})}


# -- controls that are not in the figures --------------------------------------------------------------

def one_estimate(svc, **more):
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Ransomware", RATE, LOSS, **more)
    a = svc.create_control(unit.id, "Backup", risk_ids=[risk.id], frequency_reduction=.5, implementation_status="IMPLEMENTED")
    b = svc.create_control(unit.id, "Access", risk_ids=[risk.id], impact_reduction=.2, implementation_status="IMPLEMENTED")
    return risk, a, b


def loss(svc, residual=True):
    return svc.simulation_report(residual=residual)["total"]["mean"]


def test_a_control_that_is_not_counted_is_not_said_to_remove_nothing(svc):
    risk, a, b = one_estimate(svc)
    (row,) = svc.uncounted_controls()
    assert row["with_controls"] == pytest.approx(.4 * row["estimate"]) and [c["name"] for c in row["controls"]] == ["Access", "Backup"]
    said = svc.management_report()["summary"]
    assert "remove" not in said[0] and any(x.startswith("NOT COUNTED") and "Ransomware" in x for x in said)
    assert ["Effect of its controls is not counted", "Ransomware", "IT"] in svc.role_dashboard("risk_manager")["tables"][0]["rows"]
    svc.residual_check = "require"
    with pytest.raises(ConflictError, match="not in the figures of 'Ransomware'"):
        svc.close_period("2025")


def test_counted_from_before_the_controls_the_risk_follows_them(svc):
    risk, a, b = one_estimate(svc)
    before = loss(svc, False)
    svc.count_controls(risk.id)
    assert loss(svc) == pytest.approx(.4 * before) and loss(svc, False) == pytest.approx(before)
    assert svc.uncounted_controls() == [] and svc.residual_consistency() == []
    svc.update_control(a.id, frequency_reduction=.1)
    assert loss(svc) == pytest.approx(.9 * .8 * before)
    unit = risk.business_unit_id
    c = svc.create_control(unit, "Training", risk_ids=[risk.id], frequency_reduction=.05, implementation_status="IMPLEMENTED")
    assert [x["id"] for x in svc.uncounted_controls()[0]["controls"]] == [c.id]       # a later one is asked about too
    svc.count_controls(risk.id)
    assert loss(svc) == pytest.approx(.95 * .9 * .8 * before)
    svc.update_control(b.id, implementation_status="RETIRED")
    assert loss(svc) == pytest.approx(.95 * .9 * before)
    with pytest.raises(ValidationError, match="counted already"):
        svc.count_controls(risk.id)
    assert svc.verify_audit()["ok"]


def test_a_control_on_two_risks_is_counted_on_each_by_itself(svc):
    risk, a, _ = one_estimate(svc)
    other = svc.create_risk(risk.business_unit_id, "Outage", RATE, LOSS)
    svc.update_control(a.id, risk_ids=[risk.id, other.id])
    svc.count_controls(risk.id)
    assert [r["risk"] for r in svc.uncounted_controls()] == ["Outage"]
    svc.count_controls(other.id)
    assert loss(svc) == pytest.approx((.4 + .5) / 2 * loss(svc, False))


def test_made_with_the_controls_in_place(svc):
    risk, a, b = one_estimate(svc)
    svc.controls_in_estimate(risk.id)
    assert loss(svc) == loss(svc, False) and svc.uncounted_controls()[0]["said"]["by"] == "tester"
    assert any("made with the controls in place" in x for x in svc.management_report()["summary"])
    svc.create_control(risk.business_unit_id, "New", risk_ids=[risk.id], frequency_reduction=.3, implementation_status="IMPLEMENTED")
    assert not svc.uncounted_controls()[0]["said"]


# -- tests by place, and the customer report -----------------------------------------------------------

def test_a_test_passed_in_one_place_does_not_hide_one_failed_in_another(svc):
    unit = svc.create_business_unit("IT")
    c = svc.create_control(unit.id, "Restore test")

    def add(day, status, place=None, **more):
        svc.repo.save(ControlEvent(control_id=c.id, date=ago(day), status=status, place_id=place, place=place, **more))
    add(20, "FAILED", "Fjordby")
    add(5, "PASSED", "Us")
    assert (svc.latest_control_tests()[c.id].status, svc.latest_control_tests()[c.id].place) == ("FAILED", "Fjordby")
    add(3, "PASSED", "Fjordby", dimension="DESIGN")                   # a good design does not make it work
    assert svc.latest_control_tests()[c.id].status == "FAILED"
    add(2, "PASSED", "Fjordby")
    assert svc.latest_control_tests()[c.id].status == "PASSED"
    add(1, "FAILED")                                                  # one that names no place is about them all
    assert svc.latest_control_tests()[c.id].status == "FAILED"


def test_the_customer_report_says_what_it_leaves_out(svc):
    unit = svc.create_business_unit("IT")
    supplier = svc.create_supplier("Fjordby")
    service = svc.create_service(unit.id, "Pension", supplier_ids=[supplier.id])
    customer = svc.create_customer("Nordlys", service_ids=[service.id])
    rival = svc.create_customer("Rival")
    risk = svc.create_risk(unit.id, "Outage", RATE, LOSS, service_ids=[service.id])
    shown = svc.create_control(unit.id, "Restore test", risk_ids=[risk.id], implementation_status="IMPLEMENTED")
    other = svc.create_control(unit.id, "Badge readers", implementation_status="IMPLEMENTED")
    svc.create_finding("Restore took 11 hours", ago(9), severity="HIGH", control_id=shown.id, reference="F-03")
    svc.create_finding("Badges not returned", ago(9), severity="CRITICAL", control_id=other.id)
    svc.create_finding("Secret of the rival", ago(9), severity="HIGH", customer_id=rival.id, control_id=shown.id)
    svc.repo.save(AssuranceReport(name="ISAE 2025", supplier_id=supplier.id, opinion="qualified", report_type="1", period_end="2025-12-31",
                                subservice_method="carve-out", subservice_organisations=["Klippe Backup"],
                                controls=[{"reference": "A.8", "control": "Leavers", "deviations": 2}]))
    r = svc.customer_report(customer.id)
    assert [x["reference"] for x in r["findings"]] == ["F-03"]
    assert r["left_out"] == {"controls": 1, "untested": 1, "findings": 1, "serious_findings": 1}
    page, danish = (svc.customer_report_html(customer.id, x) for x in ("en", "da"))
    for text in ("Restore took 11 hours", "WITH RESERVATIONS", "type 1: design only", "Klippe Backup", "A.8", "not tested",
                 "1 other controls", "What this report does not show"):
        assert text in page
    assert "Badges" not in page and "rival" not in page.lower()
    assert "Det viser rapporten ikke" in danish and "Der er ikke registreret hændelser" in danish
