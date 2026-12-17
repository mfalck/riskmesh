"""The multi-year projection (docs/HORIZON.md, step 2): exact, checked against Monte Carlo and the design's
PQC example. Invented data only."""

import numpy as np
import pytest

from riskmesh.domain import analytic, horizon, projection
from riskmesh.domain.compound import LossDistribution
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

ARRIVAL = {"p10": 2031, "p90": 2046, "as_of": 2027}   # 5 and 20 years ahead, as in docs/HORIZON.md
LOSS = {"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 2_000_000}
NONE = {"type": "poisson", "rate": 0.0}
EXPOSURE = {"value_per_year": 2_000_000, "share_taken": 0.1, "confidentiality_years": 10}


def harvest(migrated=None, retention=None):
    risks = {"r": {"name": "Harvest now, decrypt later", "frequency": NONE, "impact": LOSS,
                   "horizon": {"exposure": EXPOSURE}}}
    controls = []
    if migrated:
        controls.append({"id": "kem", "risk_ids": ["r"], "implemented": False, "from_year": migrated,
                         "stops_exposure": True})
    if retention:
        controls.append({"id": "ret", "risk_ids": ["r"], "implemented": True, "from_year": None,
                         "exposure_confidentiality_years": retention})
    return projection.project(risks, {"q": ARRIVAL}, {"r": "q"}, controls, 2027, years=20, rate=0.04)


@pytest.mark.parametrize("migrated, present_value", [
    (2027, 0), (2028, 78_000), (2029, 166_000), (2030, 259_000), (2032, 444_000), (2035, 667_000)])
def test_the_design_example_is_reproduced(migrated, present_value):
    """The table in docs/HORIZON.md, section 3: the present value of the loss by the year of migration."""
    assert harvest(migrated)["present_value"]["mean"] == pytest.approx(present_value, abs=1_000)


def test_retention_is_a_control_too():
    assert harvest(2032, retention=5)["present_value"]["mean"] == pytest.approx(184_000, abs=1_000)
    out = harvest(2032)
    assert out["total"]["mean"] > out["present_value"]["mean"]           # discounted
    assert out["present_value"]["mean_without_controls"] > out["present_value"]["mean"]
    assert out["per_year"][0]["mean"] == 0                                # nothing lost before the arrival
    assert out["per_year"][-1]["arrived"]["q"] == pytest.approx(0.9)


def portfolio():
    risks = {
        "hndl": {"name": "HNDL", "frequency": {"type": "poisson", "rate": 0.05}, "impact": LOSS,
                 "horizon": {"exposure": EXPOSURE}},
        "sig": {"name": "Forged signatures", "frequency": {"type": "poisson", "rate": 0.01}, "impact": LOSS,
                "horizon": {"starts_at_arrival": True, "frequency_after_arrival": {"type": "poisson", "rate": 0.3}}},
        "comp": {"name": "Rules tighten", "frequency": {"type": "poisson", "rate": 0.2}, "impact": LOSS,
                 "horizon": {"growth": 0.15}},
        "plain": {"name": "Outage", "frequency": {"type": "poisson", "rate": 1.5},
                  "impact": {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000}},
    }
    follows = {"hndl": "q", "sig": "q", "comp": None, "plain": None}
    controls = [
        {"id": "kem", "risk_ids": ["hndl"], "implemented": False, "from_year": 2030, "stops_exposure": True},
        {"id": "dsa", "risk_ids": ["sig"], "effect": (0.8, 0.0), "implemented": False, "from_year": 2031},
        {"id": "late", "risk_ids": ["plain"], "effect": (0.5, 0.0), "implemented": True, "from_year": 2029},
    ]
    return risks, {"q": ARRIVAL}, follows, controls


def test_exact_and_monte_carlo_agree():
    args = portfolio()
    exact = projection.project(*args, 2027, years=10, rate=0.04)
    mc = projection.simulate(*args, 2027, years=10, rate=0.04, trials=200_000, seed=3)
    for key in ("total", "present_value"):
        assert mc[key]["mean"] == pytest.approx(exact[key]["mean"], rel=0.01)
        assert mc[key]["p90"] == pytest.approx(exact[key]["p90"], rel=0.03)
        assert mc[key]["p99"] == pytest.approx(exact[key]["p99"], rel=0.05)
    for e, m in zip(exact["per_year"], mc["per_year"]):
        assert m["mean"] == pytest.approx(e["mean"], rel=0.03)
        assert m["p99"] == pytest.approx(e["p99"], rel=0.06)


def test_a_risk_without_horizon_inputs_is_the_same_year_again():
    risks = {"plain": {"name": "Outage", "frequency": {"type": "poisson", "rate": 1.5}, "impact": LOSS}}
    one = analytic.annual_loss(analytic._specs(risks["plain"], True))
    out = projection.project(risks, {}, {"plain": None}, [], 2027, years=5, rate=0.0)
    assert [y["mean"] for y in out["per_year"]] == pytest.approx([one.mean] * 5)
    assert out["per_year"][2]["p99"] == pytest.approx(one.quantile(0.99), rel=0.01)
    assert out["total"]["mean"] == pytest.approx(5 * one.mean)
    assert out["present_value"]["mean"] == pytest.approx(out["total"]["mean"])   # no discount at 0%
    assert out["per_year"][0]["arrived"] == {}


def test_controls_work_from_their_year():
    risks, arrivals, follows, controls = portfolio()
    out = projection.project(risks, arrivals, follows, controls, 2027, years=6, rate=0.0)
    plain = {"plain": risks["plain"]}
    alone = projection.project(plain, {}, {"plain": None}, controls, 2027, years=6, rate=0.0)["per_year"]
    # implemented, but only from 2029: twice the events before (its effect taken out), today's after
    assert alone[0]["mean"] == pytest.approx(2 * alone[2]["mean"], rel=1e-6)
    assert alone[1]["mean"] == pytest.approx(alone[0]["mean"])
    sig = projection.project({"sig": risks["sig"]}, arrivals, {"sig": "q"}, controls, 2027, years=6,
                             rate=0.0)["per_year"]
    assert sig[0]["mean"] < 0.01 * sig[3]["mean"]               # hardly any chance it has arrived yet
    assert sig[4]["mean"] < sig[3]["mean"]                      # signatures migrated in 2031
    assert out["per_year"][3]["arrived"]["q"] == pytest.approx(horizon.arrived_by(ARRIVAL, 2030))


def test_growth_raises_the_frequency_each_year():
    risks = {"comp": {"name": "Rules tighten", "frequency": {"type": "poisson", "rate": 0.2}, "impact": LOSS,
                      "horizon": {"growth": 0.15}}}
    years = projection.project(risks, {}, {"comp": None}, [], 2027, years=4, rate=0.0)["per_year"]
    assert years[3]["mean"] == pytest.approx(years[0]["mean"] * 1.15 ** 3, rel=1e-6)


def test_a_mixture_keeps_mean_and_variance():
    a = LossDistribution(np.array([0.0, 10.0]), np.array([0.5, 0.5]), 5.0, 25.0, 0.5)
    b = LossDistribution(np.array([100.0]), np.array([1.0]), 100.0, 0.0, 0.0)
    m = projection.mix([(0.75, a), (0.25, b)])
    assert m.mean == pytest.approx(28.75)
    assert m.var == pytest.approx(0.75 * (25 + 25) + 0.25 * 10_000 - 28.75 ** 2)
    assert m.prob_no_event == pytest.approx(0.375)
    assert m.quantile(0.9) == 100.0


@pytest.mark.parametrize("years, rate", [(0, 0.04), (31, 0.04), (10, 0.6), (10, float("nan"))])
def test_bad_settings_are_refused(years, rate):
    with pytest.raises(ValueError):
        projection.project({}, {}, {}, [], 2027, years=years, rate=rate)


# -- on the stored data -------------------------------------------------------------------------------------

@pytest.fixture
def svc():
    s = RiskService(MemoryRepository())
    unit = s.create_business_unit("IT")
    crqc = s.create_threat("Quantum computer breaks today's key exchange", arrival=ARRIVAL)
    risk = s.create_risk(unit.id, "Partner data harvested", frequency=NONE, impact=LOSS, threat_ids=[crqc.id],
                         horizon={"exposure": EXPOSURE})
    s.create_risk(unit.id, "Outage", frequency={"type": "poisson", "rate": 1.0}, impact=LOSS)
    s.create_control(unit.id, "Hybrid key exchange", risk_ids=[risk.id], horizon_from_year=2030, stops_exposure=True)
    s.create_control(unit.id, "Retired thing", risk_ids=[risk.id], implementation_status="RETIRED",
                     horizon_from_year=2027, stops_exposure=True)
    return s


def test_the_service_projects_the_stored_data(svc):
    out = svc.horizon_projection(years=20, rate=0.04, first_year=2027)
    alone = harvest(2030)
    outage = analytic.annual_loss(({"type": "poisson", "rate": 1.0}, LOSS)).mean
    pv_outage = sum(outage * 1.04 ** -k for k in range(20))
    assert out["present_value"]["mean"] == pytest.approx(alone["present_value"]["mean"] + pv_outage, rel=1e-6)
    assert out["threats"][0]["name"].startswith("Quantum") and 2035 < out["threats"][0]["median_year"] < 2037
    assert out["risks"] == {"count": 2, "with_horizon": ["Partner data harvested"]}
    assert any("1 of 2 risks have no horizon inputs" in n for n in out["notes"])
    assert out["method"] == projection.METHOD


def test_the_service_needs_a_rate_and_a_sensible_horizon(svc):
    with pytest.raises(ValidationError, match="discount rate"):
        svc.horizon_projection(years=10)
    with pytest.raises(ValidationError, match="years"):
        svc.horizon_projection(years=40, rate=0.04)
    with pytest.raises(ValidationError, match="no risks"):
        RiskService(MemoryRepository()).horizon_projection(rate=0.0)
    assert svc.horizon_projection(years=3, rate=0.0)["first_year"] > 2025   # the coming year by default
