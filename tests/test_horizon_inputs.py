"""The multi-year horizon's inputs (docs/HORIZON.md, step 1): arrivals on threats, horizons on risks and
the horizon fields of controls. Invented data only."""

import pytest

from riskmesh.config import Settings
from riskmesh.domain import horizon
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 1_000_000}
FREQ = {"type": "poisson", "rate": 0.2}
EXPOSURE = {"value_per_year": 2_000_000, "share_taken": 0.1, "confidentiality_years": 10}


@pytest.fixture
def svc():
    return RiskService(MemoryRepository())


# -- the arrival ------------------------------------------------------------------------------------------

def test_an_arrival_gives_the_probability_of_each_year():
    a = horizon.check_arrival({"p10": 2031, "p90": 2046, "source": " an expert survey "}, 2027)
    assert a == {"p10": 2031, "p90": 2046, "as_of": 2027, "source": "an expert survey"}
    assert horizon.arrived_by(a, 2031) == pytest.approx(0.10)
    assert horizon.arrived_by(a, 2046) == pytest.approx(0.90)
    assert horizon.arrived_by(a, 2026) == 0.0
    assert 2035 < horizon.median_year(a) < 2037   # the geometric middle of 5 and 20 years from 2027: 10 years
    years = horizon.arrival_years(a, 2027, 20)
    assert sum(years.values()) == pytest.approx(1.0)
    assert years[None] == pytest.approx(0.10)   # not within the horizon
    later = horizon.arrival_years(a, 2033, 5)   # what fell before the horizon counts in its first year
    assert later[2033] == pytest.approx(horizon.arrived_by(a, 2033))


@pytest.mark.parametrize("arrival, message", [
    ({"p10": 2032}, "p90"),
    ({"p10": 2040, "p90": 2035}, "before p90"),
    ({"p10": 2020, "p90": 2035}, "from 2026"),
    ({"p10": 2032.5, "p90": 2040}, "year"),
    ({"p10": 2032, "p90": 2040, "when": 1}, "p10 and p90"),
    ([2032, 2040], "p10 and p90"),
])
def test_bad_arrivals_are_refused(arrival, message):
    with pytest.raises(ValueError, match=message):
        horizon.check_arrival(arrival, 2026)


# -- a risk's horizon ---------------------------------------------------------------------------------------

def test_paths_and_growth():
    assert horizon.frequency_factor(None, 5) == 1.0
    h = horizon.check_risk_horizon({"path": [1, 1.5, 2]})
    assert [horizon.frequency_factor(h, k) for k in range(5)] == [1.0, 1.5, 2.0, 2.0, 2.0]
    g = horizon.check_risk_horizon({"growth": 0.1})
    assert horizon.frequency_factor(g, 2) == pytest.approx(1.21)
    assert horizon.check_risk_horizon({}) is None


@pytest.mark.parametrize("value, message", [
    ({"path": [1], "growth": 0.1}, "not both"),
    ({"path": []}, "1 to 30"),
    ({"path": [1, -1]}, "factor"),
    ({"growth": 5}, "growth"),
    ({"exposure": {"value_per_year": 1}}, "share_taken"),
    ({"exposure": {**EXPOSURE, "share_taken": 2}}, "share_taken"),
    ({"exposure": EXPOSURE, "starts_at_arrival": True}, "loses it"),
    ({"speed": 1}, "only these parts"),
])
def test_bad_horizons_are_refused(value, message):
    with pytest.raises(ValueError, match=message):
        horizon.check_risk_horizon(value)


def test_a_risk_tied_to_an_arrival_must_name_a_threat_that_has_one(svc):
    unit = svc.create_business_unit("IT")
    plain = svc.create_threat("Phishing")
    crqc = svc.create_threat("Quantum computer breaks today's key exchange",
                             arrival={"p10": 2032, "p90": 2045, "source": "own estimate"})
    with pytest.raises(ValidationError, match="name a threat that has an arrival"):
        svc.create_risk(unit.id, "Harvest now, decrypt later", frequency=FREQ, impact=LOSS, threat_ids=[plain.id],
                        horizon={"exposure": EXPOSURE})
    risk = svc.create_risk(unit.id, "Harvest now, decrypt later", frequency=FREQ, impact=LOSS,
                           threat_ids=[plain.id, crqc.id], horizon={"exposure": EXPOSURE})
    assert svc.arrival_threat(risk).id == crqc.id
    assert risk.horizon["exposure"]["confidentiality_years"] == 10.0
    grows = svc.create_risk(unit.id, "Ageing systems", frequency=FREQ, impact=LOSS, horizon={"growth": 0.05})
    assert grows.horizon == {"growth": 0.05}  # a path or growth needs no threat
    with pytest.raises(ValidationError, match="Risk 'Ageing systems'"):
        svc.update_risk(grows.id, horizon={"growth": "fast"})


def test_controls_have_a_year_and_what_they_do_to_exposure(svc):
    unit = svc.create_business_unit("IT")
    c = svc.create_control(unit.id, "Hybrid key exchange", horizon_from_year=2029, stops_exposure=True)
    assert (c.horizon_from_year, c.stops_exposure) == (2029, True)
    c = svc.update_control(c.id, exposure_confidentiality_years=5)
    assert c.exposure_confidentiality_years == 5.0
    with pytest.raises(ValidationError, match="horizon_from_year"):
        svc.update_control(c.id, horizon_from_year=1999)
    with pytest.raises(ValidationError, match="stops_exposure"):
        svc.update_control(c.id, stops_exposure="yes")


def test_the_inputs_change_no_figure(svc):
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Data harvested", frequency=FREQ, impact=LOSS)
    before = svc.simulation_report(n_trials=500, seed=4)["total"]
    crqc = svc.create_threat("Quantum computer", arrival={"p10": 2032, "p90": 2045})
    svc.update_risk(risk.id, threat_ids=[crqc.id], horizon={"exposure": EXPOSURE})
    svc.create_control(unit.id, "Migration", risk_ids=[risk.id], horizon_from_year=2030, stops_exposure=True)
    assert svc.simulation_report(n_trials=500, seed=4)["total"] == before
    assert svc.verify_audit()["ok"]


def test_workbook_backup_and_api_carry_the_inputs(svc, monkeypatch):
    from fastapi.testclient import TestClient

    from riskmesh.presentation import host_check
    from riskmesh.presentation.api import create_app
    unit = svc.create_business_unit("IT")
    crqc = svc.create_threat("Quantum computer", arrival={"p10": 2032, "p90": 2045})
    risk = svc.create_risk(unit.id, "Data harvested", frequency=FREQ, impact=LOSS, threat_ids=[crqc.id],
                           horizon={"exposure": EXPOSURE})
    svc.create_control(unit.id, "Migration", horizon_from_year=2030, stops_exposure=True)
    preview = svc.import_excel(svc.export_excel(), dry_run=True)
    assert all(c["updated"] == c["created"] == c["removed"] == 0 for c in preview["changes"].values())

    other = RiskService(MemoryRepository())
    other.restore_data(svc.backup_data())
    assert other.get_risk(risk.id).horizon == risk.horizon
    assert other.get_threat(crqc.id).arrival["p90"] == 2045

    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        t = c.post("/api/threats", json={"name": "Climate", "arrival": {"p10": 2030, "p90": 2050}})
        assert t.status_code == 201 and t.json()["arrival"]["as_of"] >= 2026
        assert c.post("/api/threats", json={"name": "Bad", "arrival": {"p10": 2050, "p90": 2030}}).status_code == 422
        r = c.patch(f"/api/risks/{risk.id}", json={"horizon": {"growth": 0.1}})
        assert r.status_code == 200 and r.json()["horizon"] == {"growth": 0.1}
        ctl = c.post("/api/controls", json={"name": "Retention", "business_unit_id": unit.id,
                                            "horizon_from_year": 2028, "exposure_confidentiality_years": 5})
        assert ctl.status_code == 201 and ctl.json()["exposure_confidentiality_years"] == 5
