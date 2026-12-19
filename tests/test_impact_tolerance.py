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
    cfg.write_text(f'[storage]\nbackend = "json"\npath = "{(tmp_path / "d.json").as_posix()}"\n')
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
