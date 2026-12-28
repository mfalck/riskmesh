"""A KRI about vulnerabilities has no value when nobody has looked: nothing found is not the same as nothing there."""
from datetime import date, timedelta

import pytest

from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


def scan(*rows):
    return ("Host,Plugin ID,Title,Severity,First found,Last found,Fixed\n"
            + "\n".join(",".join(map(str, r)) for r in rows) + "\n").encode()


@pytest.fixture
def svc():
    return RiskService(MemoryRepository())


def row(svc, months=0, day=None):
    return svc.kri_overview(day, months=months)["kris"][0]


@pytest.mark.parametrize("metric", ["open_vulnerabilities", "open_vulnerability_age", "patched_within_days"])
def test_without_a_scan_it_is_not_green(svc, metric):
    svc.create_kri("Holes", metric, green=0, red=5)
    x = row(svc)
    assert (x["value"], x["status"], x["why"]) == (None, "no data", "There is no vulnerability scan.")


def test_an_old_scan_does_not_say_how_it_is_now(svc):
    kri = svc.create_kri("Holes", "open_vulnerabilities", green=0, red=5)
    svc.import_scan(scan(("a", 1, "Weak header", "low", ago(60), ago(46), "")), "s.csv", "Nessus", ago(46))
    x = row(svc)
    assert (x["status"], x["why"]) == ("no data", "The newest vulnerability scan is 46 days old.")
    assert row(svc, day=ago(1))["status"] == "green"                       # the limit is the last day that counts
    svc.update_kri(kri.id, params={"max_scan_age": 100})
    assert (row(svc)["status"], row(svc)["why"]) == ("green", None)
    svc.update_kri(kri.id, params={})
    svc.import_scan(scan(("a", 1, "Weak header", "low", ago(60), ago(2), "")), "t.csv", "Nessus", ago(2))
    assert row(svc)["status"] == "green"
    assert row(svc, day=ago(61))["status"] == "no data"                    # nobody had looked yet


def test_it_suggests_no_driver_level_when_nobody_has_looked(svc):
    driver = svc.create_driver("Patching")
    svc.create_kri("Holes", "open_vulnerabilities", green=0, red=5, driver_id=driver.id, driver_at_green=0.8,
                   driver_at_red=1.5)
    assert svc.kri_overview()["driver_suggestions"] == [] and row(svc)["driver"]["suggested"] is None
    with pytest.raises(ValidationError, match="No KRI with a value"):
        svc.apply_kri_suggestion(driver.id)


def test_the_history_a_scan_brings_with_it_counts(svc):
    svc.create_kri("Holes", "open_vulnerabilities", green=0, red=5)
    svc.import_scan(scan(("a", 1, "Kernel", "critical", ago(200), ago(100), ago(100)),
                         ("a", 2, "TLS", "critical", ago(150), ago(1), "")), "s.csv", "Qualys", ago(1))
    assert row(svc, day=ago(120))["value"] in (2.0, None) and row(svc)["value"] == 1.0
    assert row(svc, day=ago(300))["value"] is None


@pytest.mark.parametrize("metric, missing", [("known_exploited_open", "CISA KEV"), ("expected_exploited", "EPSS")])
def test_the_catalogue_must_be_there_too(svc, metric, missing):
    svc.create_kri("Exploited", metric, green=0, red=2)
    svc.import_scan(scan(("a", 1, "Kernel", "critical", ago(9), ago(1), "")), "s.csv", "Nessus", ago(1))
    assert row(svc)["status"] == "no data" and missing in row(svc)["why"]


def test_the_management_report_names_it_and_the_limit_is_checked(svc):
    svc.create_kri("Holes", "open_vulnerabilities", green=0, red=5)
    with pytest.raises(ValidationError, match="max_scan_age"):
        svc.create_kri("Other", "open_vulnerabilities", params={"max_scan_age": 0})
    x = svc.create_kri("Clicks", params={"max_scan_age": 5})
    svc.create_kri_reading(x.id, ago(20), 4)
    clicks = next(r for r in svc.kri_overview(months=0)["kris"] if r["id"] == x.id)
    assert clicks["value"] == 4 and clicks["why"] is None                  # measured by hand: scans do not matter
