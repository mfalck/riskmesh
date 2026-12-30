"""Impact tolerance per service: the chance a year of an outage beyond it, against closed-form answers
(Poisson thinning, the negative binomial's thinned mixture, a lognormal's partial expectation), failover,
validation, the API and the CLI. Invented data only."""

import math

import pytest
from scipy import stats

from riskmesh.domain import tolerance as tol
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.risk_model import Z90
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

DURATION = {"dist": "lognorm_p10_p90", "p10": 0.5, "p90": 8}
MU = (math.log(0.5) + math.log(8)) / 2
SIGMA = (math.log(8) - math.log(0.5)) / (2 * Z90)


def setup(frequency=None, tolerance=4.0, accepted=0.1):
    svc = RiskService(MemoryRepository())
    it = svc.create_business_unit("IT")
    a, b = svc.create_supplier("Cloud A"), svc.create_supplier("Cloud B")
    portal = svc.create_service(it.id, "Portal", supplier_ids=[a.id], rto_hours=2,
                                tolerance_hours=tolerance, tolerance_probability=accepted)
    svc.create_customer("Customer", service_ids=[portal.id])
    risk = svc.create_risk(it.id, "Cloud A down", frequency or {"type": "poisson", "rate": 2.0},
                           {"dist": "fixed", "value": 1_000}, supplier_ids=[a.id], outage_hours=DURATION)
    return svc, portal, risk, a, b


def beyond(hours):
    return 1 - stats.norm.cdf((math.log(hours) - MU) / SIGMA)


def test_a_poisson_number_of_lognormal_outages():
    svc, portal, risk, *_ = setup()
    row = svc.impact_tolerance()["services"][0]
    q = beyond(4)
    assert row["risks"][0]["share_beyond"] == pytest.approx(q, rel=1e-9)
    assert row["breaches_a_year"] == pytest.approx(2 * q, rel=1e-9)
    assert row["probability"] == pytest.approx(1 - math.exp(-2 * q), rel=1e-9)
    assert row["once_in_years"] == pytest.approx(1 / (2 * q), rel=1e-9)
    assert row["probability_beyond_rto"] == pytest.approx(1 - math.exp(-2 * beyond(2)), rel=1e-9)
    # E[(D - T)+] of a lognormal: e^(mu + s^2/2) Phi(d1) - T Phi(d2), d2 = (mu - ln T) / s, d1 = d2 + s
    d2 = (MU - math.log(4)) / SIGMA
    excess = math.exp(MU + SIGMA ** 2 / 2) * stats.norm.cdf(d2 + SIGMA) - 4 * stats.norm.cdf(d2)
    assert row["excess_hours_a_year"] == pytest.approx(2 * excess, rel=2e-3)
    assert row["status"] == "breached" and row["accepted"] == 0.1 and row["customers"] == 1
    svc.update_service(portal.id, tolerance_probability=0.5)
    assert svc.impact_tolerance()["services"][0]["status"] == "within"


@pytest.mark.parametrize("frequency, none", [
    ({"type": "negbin", "rate": 2.0, "shape": 1.5}, lambda q: (1 + 2.0 * q / 1.5) ** -1.5),
    ({"type": "bernoulli", "p": 0.3}, lambda q: 1 - 0.3 * q)])
def test_other_frequencies_are_thinned_exactly(frequency, none):
    svc, *_ = setup(frequency)
    row = svc.impact_tolerance()["services"][0]
    assert row["probability"] == pytest.approx(1 - none(beyond(4)), rel=1e-9)


def test_two_risks_are_independent_and_failover_caps_the_outage():
    svc, portal, risk, a, b = setup()
    it = svc.list_business_units()[0]
    other = svc.create_risk(it.id, "Network down", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 1},
                            service_ids=[portal.id], outage_hours={"dist": "fixed", "value": 6})
    row = svc.impact_tolerance()["services"][0]
    assert {r["name"] for r in row["risks"]} == {"Cloud A down", "Network down"}
    assert row["probability"] == pytest.approx(1 - math.exp(-2 * beyond(4)) * math.exp(-1.0), rel=1e-9)
    # with a backup supplier, Cloud A's outages last at most the failover time
    svc.update_service(portal.id, supplier_ids=[a.id, b.id], redundant_supplier_ids=[a.id, b.id], failover_hours=3)
    r = {x["name"]: x for x in svc.impact_tolerance()["services"][0]["risks"]}
    assert r["Cloud A down"]["failover_hours"] == 3 and r["Cloud A down"]["share_beyond"] == 0
    svc.update_service(portal.id, failover_hours=5)
    r = {x["name"]: x for x in svc.impact_tolerance()["services"][0]["risks"]}
    assert r["Cloud A down"]["share_beyond"] == pytest.approx(beyond(4), rel=1e-9)
    assert r["Cloud A down"]["excess_hours_a_year"] < 2 * 1.0      # at most 1 hour beyond, 2 events a year
    svc.delete_risk(other.id)


def test_inherent_uses_the_figures_before_controls_and_validation():
    svc, portal, risk, *_ = setup()
    svc.update_risk(risk.id, residual_outage_hours={"dist": "fixed", "value": 1})
    assert svc.impact_tolerance()["services"][0]["probability"] == 0
    assert svc.impact_tolerance(residual=False)["services"][0]["probability"] > 0
    it = svc.list_business_units()[0]
    with pytest.raises(ValidationError, match="above 0"):
        svc.create_service(it.id, "Bad", tolerance_hours=0)
    with pytest.raises(ValidationError, match="between 0 and 1"):
        svc.create_service(it.id, "Bad", tolerance_hours=4, tolerance_probability=1.5)
    with pytest.raises(ValidationError, match="needs the tolerance"):
        svc.create_service(it.id, "Bad", tolerance_probability=0.1)
    plain = svc.create_service(it.id, "Payroll")
    assert svc.impact_tolerance()["without_tolerance"] == ["Payroll"]
    with pytest.raises(ValidationError):
        svc.impact_tolerance(service_id=plain.id)
    assert tol.exceed({"dist": "fixed", "value": 5}, 4) == 1 and tol.excess_hours({"dist": "fixed", "value": 5}, 4, 4.5) \
        == pytest.approx(0.5)


def test_api_and_cli(tmp_path, capsys):
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    from riskmesh.presentation.cli import main
    svc, portal, *_ = setup()
    client = TestClient(create_app(svc, Settings(backend="memory")))
    body = client.get("/api/third-parties/tolerance").json()
    assert body["services"][0]["name"] == "Portal" and body["services"][0]["status"] == "breached"
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "d.json").as_posix()}"\n')
    assert main(["--config", str(cfg), "demo"]) == 0
    capsys.readouterr()
    assert main(["--config", str(cfg), "third-party", "tolerance"]) == 0
    out = capsys.readouterr().out
    assert "Citizen self-service portal" in out and "beyond its RTO" in out


def test_the_service_dialog_and_the_tolerance_window():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui.dialogs import ImpactToleranceDialog, ServiceDialog
    svc, portal, *_ = setup()
    v = ServiceDialog(svc, svc.get_service(portal.id)).values()
    assert (v["tolerance_hours"], v["tolerance_probability"]) == (4.0, pytest.approx(0.1))
    d = ServiceDialog(svc, svc.get_service(portal.id))
    d.tolerance.setText("")
    assert d.values()["tolerance_probability"] is None        # no chance without the hours
    w = ImpactToleranceDialog(svc)
    assert w.table.rowCount() == 1 and w.table.item(0, 6).text() == "beyond the accepted"
    w.table.selectRow(0)
    assert "Cloud A down" in w.detail.toPlainText()
    w.inherent.setChecked(True)
    assert w.result["residual"] is False


def test_an_outage_in_a_share_of_the_events_only():
    svc, portal, risk, *_ = setup()
    svc.update_risk(risk.id, outage_share=0.25)
    row = svc.impact_tolerance()["services"][0]
    q = 0.25 * beyond(4)
    assert row["probability"] == pytest.approx(1 - math.exp(-2 * q), rel=1e-9)
    with pytest.raises(ValidationError, match="outage_share"):
        svc.update_risk(risk.id, outage_share=0)
    # NIS2 significance by outage: a quarter of the events can be significant at most
    svc.significant_outage_hours = 0.0001
    share = next(r for r in svc.significance_report()["risks"] if r["id"] == risk.id)["share_of_events"]
    assert share == pytest.approx(0.25, abs=0.01)


def test_dora_major_incidents_by_the_modelled_criteria():
    from riskmesh.services.significance import DoraThresholds
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    portal = svc.create_service(unit.id, "Portal", criticality="CRITICAL")
    intranet = svc.create_service(unit.id, "Intranet", criticality="LOW")
    for i in range(10):   # 2 of 10 clients use the portal: 20%, above 10%
        svc.create_customer(f"Client {i}", service_ids=[portal.id] if i < 2 else [intranet.id])
    poisson = {"type": "poisson", "rate": 1.0}

    def risk(name, hours, loss, service, share=1.0):
        return svc.create_risk(unit.id, name, poisson, {"dist": "fixed", "value": loss}, service_ids=[service.id],
                               outage_hours={"dist": "fixed", "value": hours}, outage_share=share)
    long_ = risk("Long and costly", 30, 1_000_000, portal, share=0.5)   # three criteria, in half the events
    risk("Short but critical", 3, 100, portal)         # clients and the critical downtime: two
    risk("Brief", 1, 100, portal)                       # clients only: not major
    risk("Intranet", 100, 5_000_000, intranet)          # no critical service: never major
    r = svc.dora_major_incidents()
    rows = {x["name"]: x for x in r["risks"]}
    assert set(rows) == {"Long and costly", "Short but critical", "Brief"}
    assert rows["Long and costly"]["critical_services"] == ["Portal"] and rows["Long and costly"]["client_share"] == 0.2
    assert rows["Long and costly"]["share_of_events"] == pytest.approx(0.5, abs=0.02)
    assert rows["Long and costly"]["expected_per_year"] == pytest.approx(0.5, abs=0.02)
    assert rows["Short but critical"]["share_of_events"] == 1.0 and rows["Brief"]["share_of_events"] == 0.0
    assert r["total"]["prob_at_least_one"] == pytest.approx(1 - math.exp(-1.5), abs=0.02)
    assert r["risks"][0]["id"] in (long_.id, rows["Short but critical"]["id"])
    # stricter thresholds: three criteria needed
    strict = svc.dora_major_incidents(thresholds=DoraThresholds(minimum_criteria=3))
    assert {x["name"]: x["share_of_events"] for x in strict["risks"]}["Short but critical"] == 0.0
    assert "data losses" in r["not_modelled"]


def test_dora_a_risk_without_outage_hours_is_not_assessable_and_the_threshold_follows_the_currency():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    portal = svc.create_service(unit.id, "Portal", criticality="CRITICAL")
    svc.create_customer("Client", service_ids=[portal.id])
    svc.create_risk(unit.id, "Ransomware", {"type": "poisson", "rate": 0.5}, {"dist": "fixed", "value": 2_000_000},
                    service_ids=[portal.id])   # no outage hours
    r = svc.dora_major_incidents()
    assert r["risks"] == [] and r["total"]["expected_per_year"] == 0
    [x] = r["not_assessable"]
    assert x["name"] == "Ransomware" and "outage hours" in x["reason"] and x["economic_share"] == 1.0
    assert r["thresholds"]["economic_loss"] == 750_000 and r["currency"] == "DKK"
    svc.currency_defaults = svc.currency_defaults.__class__(code="EUR")
    assert svc.dora_major_incidents()["thresholds"]["economic_loss"] == 100_000
    svc.currency_defaults = svc.currency_defaults.__class__(code="SEK")   # unknown: must be configured
    unknown = svc.dora_major_incidents()
    assert unknown["thresholds"]["economic_loss"] is None and "SEK" in unknown["not_modelled"][0]
    assert unknown["not_assessable"][0]["economic_share"] is None
    with pytest.raises(ValidationError, match="perspective"):
        svc.dora_major_incidents(perspective="regulator")


def test_dora_as_the_ict_provider_per_customer():
    """Two outages a year of 3 hours on the portal; the bank has a critical function and loses 300,000 an hour."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    portal = svc.create_service(unit.id, "Portal")
    svc.create_customer("Bank", service_ids=[portal.id], regulations=["DORA"], critical_function=True,
                               own_loss_per_outage_hour=300_000)
    svc.create_customer("Insurer", service_ids=[portal.id], regulations=["DORA", "NIS2_IMPORTANT"])  # no own loss, not critical
    svc.create_customer("Municipality", service_ids=[portal.id], regulations=["NIS2_ESSENTIAL"])
    svc.create_risk(unit.id, "Hosting down", {"type": "poisson", "rate": 2.0}, {"dist": "fixed", "value": 10},
                    service_ids=[portal.id], outage_hours={"dist": "fixed", "value": 3})
    svc.create_risk(unit.id, "Breach", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 10},
                    service_ids=[portal.id])
    r = svc.dora_major_incidents(perspective="provider")
    rows = {c["name"]: c for c in r["customers"]}
    assert set(rows) == {"Bank", "Insurer"}   # only the customers under DORA
    b = rows["Bank"]
    assert b["incidents_per_year"] == pytest.approx(2.0) and b["long_per_year"] == pytest.approx(2.0)  # 3 h > 2 h
    assert b["major_assessable"] and b["major_per_year"] == pytest.approx(2.0)   # 900,000 > 750,000
    assert b["incidents_prob_at_least_one"] == pytest.approx(1 - math.exp(-2))
    assert b["not_assessable"] == ["Breach"] and b["duration_threshold_hours"] == 2
    i = rows["Insurer"]   # no critical function: 24 hours, and major is not assessed
    assert i["incidents_per_year"] == pytest.approx(2.0) and i["long_per_year"] == 0
    assert not i["major_assessable"] and i["major_per_year"] == 0
    svc.dora_perspective = "provider"
    assert svc.dora_major_incidents()["perspective"] == "provider"


def test_dora_thresholds_come_from_the_configuration(tmp_path):
    from riskmesh.bootstrap import make_service
    from riskmesh.config import load_settings
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "memory"\n\n[dora]\neconomic_loss = 1000000\nminimum_criteria = 3\n',
                   encoding="utf-8")
    settings = load_settings(str(cfg))
    assert settings.dora == {"economic_loss": 1_000_000, "minimum_criteria": 3}
    svc = make_service(settings)
    assert svc.dora_thresholds.economic_loss == 1_000_000 and svc.dora_thresholds.minimum_criteria == 3
    assert svc.dora_thresholds.client_share == 0.10
    assert settings.dora_perspective == "entity"
    cfg.write_text('[dora]\nperspective = "provider"\n', encoding="utf-8")
    assert make_service(load_settings(str(cfg))).dora_perspective == "provider"
    cfg.write_text('[dora]\nperspective = "bank"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="perspective"):
        load_settings(str(cfg))
    cfg.write_text('[dora]\neconomic = 1\n', encoding="utf-8")
    with pytest.raises(ValueError, match="economic"):
        load_settings(str(cfg))


def test_detection_and_response_times_limit_the_outages():
    """An outage of 10 hours; detected in 1 and restored in 2 hours when both controls work (90% and 80%)."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    portal = svc.create_service(unit.id, "Portal", outage_cost_per_hour=1_000)
    risk = svc.create_risk(unit.id, "Ransomware", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 0},
                           service_ids=[portal.id], outage_hours={"dist": "fixed", "value": 10},
                           residual_outage_hours={"dist": "fixed", "value": 3.5})
    detect = svc.create_control(unit.id, "EDR", control_type="DETECTIVE", risk_ids=[risk.id],
                                implementation_status="IMPLEMENTED", detection_hours=1, failure_rate=0.1)
    [row] = svc.response_times()
    assert row["verdict"] == "incomplete" and "responds" in row["explanation"]
    svc.create_control(unit.id, "Restore", control_type="CORRECTIVE", risk_ids=[risk.id],
                       implementation_status="IMPLEMENTED", response_hours=2, failure_rate=0.2)
    svc.create_control(unit.id, "Slow SOC", control_type="DETECTIVE", risk_ids=[risk.id],
                       implementation_status="IMPLEMENTED", detection_hours=5)   # never fails: backs up the EDR
    [row] = svc.response_times()
    # the restore works in 80% of the events; then the EDR detects in 1 hour (90%), otherwise the SOC in 5
    implied = 0.8 * (0.9 * 3 + 0.1 * 7) + 0.2 * 10        # 4.72 hours
    # 20,000 draws, seeded by the risk's random id: the limits are 7 standard errors, so that no run fails by chance
    assert row["limit_hours"] == 3 and row["works"] == pytest.approx(0.8, abs=0.02) and row["detected_by"] == "EDR"
    assert row["limit_hours_typical"] == 3
    assert row["outage_hours_implied"] == pytest.approx(implied, rel=0.03)
    assert row["outage_cost_implied"] == pytest.approx(1_000 * implied, rel=0.03)
    assert row["outage_cost_before"] == pytest.approx(10_000)
    assert row["verdict"] == "lower"      # 3.5 is more than 25% below 4.96
    svc.update_risk(risk.id, residual_outage_hours={"dist": "fixed", "value": 5})
    assert svc.response_times()[0]["verdict"] == "agrees"
    with pytest.raises(ValidationError, match="detection_hours"):
        svc.update_control(detect.id, detection_hours=-1)


def test_a_risk_without_outage_hours_is_named_and_the_service_not_said_to_be_within():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    service = svc.create_service(unit.id, "Portal", tolerance_hours=8, tolerance_probability=0.2)
    known = svc.create_risk(unit.id, "Power cut", frequency={"type": "poisson", "rate": 0.1}, service_ids=[service.id],
                            impact={"dist": "fixed", "value": 1.0}, outage_hours={"dist": "fixed", "value": 24.0})
    assert svc.impact_tolerance()["services"][0]["status"] == "within"
    unknown = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.1},
                              impact={"dist": "fixed", "value": 1.0}, service_ids=[service.id])
    row = svc.impact_tolerance()["services"][0]
    assert row["status"] == "not_assessed" and row["not_assessable"] == ["Ransomware"]
    svc.delete_risk(unknown.id)
    driver = svc.create_driver("Threat level", level=3.0)      # the level counts here as everywhere else
    svc.create_driver_effect(driver.id, known.id, frequency_sensitivity=1.0)
    row = svc.impact_tolerance()["services"][0]
    assert row["probability"] == pytest.approx(1 - 2.718281828 ** -0.3, rel=1e-4) and row["status"] == "breached"
