"""The tail of the loss per event: a spliced loss (lognormal body, GPD tail) and fitting it to data."""

from datetime import date

import numpy as np
import pytest
from scipy import integrate, stats

from riskmesh.domain import calibration, decisions, risk_model
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.cli import _print_tail_fit

BODY = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000}
SPLICED = {"dist": "spliced", "body": BODY, "threshold": 150_000, "tail_share": 0.12, "xi": 0.3, "scale": 80_000}


# -- the spliced loss -----------------------------------------------------------------------------------

def test_the_spliced_loss_is_a_distribution():
    d = risk_model.build_impact_distribution(SPLICED)
    assert d.cdf(150_000) == pytest.approx(0.88) and d.sf(150_000) == pytest.approx(0.12)
    assert d.cdf(0.0) == 0.0 and d.cdf(1e15) == pytest.approx(1.0)
    for q in (0.01, 0.3, 0.88, 0.9, 0.99, 0.9999):
        assert d.cdf(d.ppf(q)) == pytest.approx(q, abs=1e-9)
        assert d.isf(1 - q) == pytest.approx(d.ppf(q), rel=1e-9)
    # above the threshold it is exactly the GPD with the tail's share
    gpd = stats.genpareto(0.3, loc=150_000, scale=80_000)
    assert d.ppf(0.99) == pytest.approx(gpd.ppf(1 - 0.01 / 0.12))
    # mean and variance: closed forms against integrals of the survival function
    mean = integrate.quad(d.sf, 0, 150_000)[0] + integrate.quad(d.sf, 150_000, np.inf)[0]
    assert d.mean() == pytest.approx(mean, rel=1e-6)
    draws = d.rvs(2_000_000, np.random.default_rng(3))
    assert np.mean(draws) == pytest.approx(d.mean(), rel=0.01)
    assert np.var(draws) == pytest.approx(d.var(), rel=0.05)
    below = draws[draws < 150_000]
    assert d._partial(2) == pytest.approx(np.mean(below ** 2), rel=0.01)
    assert risk_model.build_impact_distribution({**SPLICED, "xi": 0.6}).var() == float("inf")


@pytest.mark.parametrize("change", [{"xi": 1.0}, {"tail_share": 0.0}, {"tail_share": 1.0}, {"scale": 0},
                                    {"threshold": -5}, {"body": {"dist": "pert", "min": 1, "mode": 2, "max": 3}},
                                    {"threshold": "much"}])
def test_invalid_spliced_losses(change):
    with pytest.raises(ValueError):
        risk_model.build_impact_distribution({**SPLICED, **change})


def test_both_engines_agree_on_a_spliced_loss(svc):
    unit = svc.create_business_unit("Group")
    svc.create_risk(unit.id, "Spliced", {"type": "poisson", "rate": 2.0}, SPLICED)
    exact = svc.run_analysis(mode="single", engine="analytic")["total"]
    simulated = svc.run_analysis(mode="single", engine="monte_carlo", n_trials=200_000, seed=1)["total"]
    assert exact["mean"] == pytest.approx(2 * risk_model.build_impact_distribution(SPLICED).mean(), rel=1e-6)
    for figure in ("p50", "p90", "p99"):
        assert simulated[figure] == pytest.approx(exact[figure], rel=0.03)


def test_scaling_a_spliced_loss_keeps_its_shape():
    scaled = decisions.scale_impact(SPLICED, 2.0)
    assert scaled["body"]["p90"] == 400_000 and scaled["threshold"] == 300_000 and scaled["scale"] == 160_000
    assert (scaled["xi"], scaled["tail_share"]) == (0.3, 0.12)
    a, b = (risk_model.build_impact_distribution(x) for x in (SPLICED, scaled))
    assert b.ppf(0.99) == pytest.approx(2 * a.ppf(0.99))


# -- fitting the tail -----------------------------------------------------------------------------------

def test_too_few_losses_are_not_fitted():
    assert calibration.fit_tail(BODY, [1000.0] * 49)["status"] == "too_few"
    assert calibration.fit_tail(BODY, [0.0, -1.0] * 100)["status"] == "too_few"


def test_the_shape_of_a_known_tail_is_found():
    rng = np.random.default_rng(7)
    losses = stats.genpareto(0.4, scale=10_000).rvs(5_000, random_state=rng)
    t = calibration.fit_tail(BODY, losses)
    assert t["status"] == "fitted" and t["exceedances"] == 1_000 and t["share_above"] == pytest.approx(0.2)
    low, high = t["xi_interval"]
    assert low < 0.4 < high and abs(t["xi"] - 0.4) < 0.1
    # the GPD's P99 is close to the true one
    assert t["gpd"]["p99"] == pytest.approx(stats.genpareto(0.4, scale=10_000).ppf(0.99), rel=0.1)
    d = risk_model.build_impact_distribution(t["suggested"])
    assert d.ppf(0.99) == pytest.approx(t["gpd"]["p99"], rel=1e-6)
    assert t["warnings"] == []


def test_heavier_and_lighter_than_the_estimate():
    rng = np.random.default_rng(11)
    heavy = (rng.pareto(1.2, 4_000) + 1) * 50_000          # xi about 0.8
    t = calibration.fit_tail({"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 150_000}, heavy)
    assert t["xi"] > 0.5 and t["verdict"] == "heavier" and any("infinite" in w for w in t["warnings"])
    light = rng.uniform(1_000, 2_000, 400)
    assert calibration.fit_tail(BODY, light)["verdict"] == "lighter"
    same = risk_model.build_impact_distribution(BODY).rvs(size=4_000, random_state=rng)
    assert calibration.fit_tail(BODY, same)["verdict"] == "similar"


def test_an_infinite_mean_gives_no_suggestion():
    losses = (np.random.default_rng(5).pareto(0.6, 500) + 1) * 1_000   # xi about 1.7
    t = calibration.fit_tail(BODY, losses)
    assert t["xi"] >= 1 and t["suggested"] is None and t["gpd"]["p99"] is None
    assert any("infinite mean" in w for w in t["warnings"])


def test_without_a_lognormal_estimate_the_body_is_fitted_to_the_losses():
    losses = list(stats.lognorm(1.0, scale=20_000).rvs(300, random_state=np.random.default_rng(2)))
    t = calibration.fit_tail({"dist": "pert", "min": 1, "mode": 10_000, "max": 90_000}, losses)
    assert t["suggested"]["body"]["dist"] == "lognorm_p10_p90"
    assert t["suggested"]["body"]["p10"] < 20_000 < t["suggested"]["body"]["p90"]


# -- calibration of a risk --------------------------------------------------------------------------------

TODAY = date(2026, 12, 1)


@pytest.fixture
def risk_with_losses(svc):
    unit = svc.create_business_unit("Group")
    risk = svc.create_risk(unit.id, "Claims", {"type": "poisson", "rate": 20.0}, BODY)
    losses = stats.genpareto(0.35, scale=40_000).rvs(120, random_state=np.random.default_rng(1)) + 5_000
    for i, loss in enumerate(losses):
        svc.create_observation(f"2025-{1 + i % 12:02d}-{1 + i % 28:02d}", "claims", risk_id=risk.id,
                               loss=float(loss), source="claims log")
    return svc, risk


def test_calibration_shows_and_applies_the_tail(risk_with_losses, capsys):
    svc, risk = risk_with_losses
    c = svc.calibrate_risk(risk.id, today=TODAY)
    t = c["tail"]
    assert t["status"] == "fitted" and t["count"] == 120 and t["exceedances"] == 24
    assert t["suggested"]["body"] == c["impact"]["suggested"]   # the calibrated lognormal below the threshold
    _print_tail_fit(t)
    assert "Loss tail: GPD over" in capsys.readouterr().out
    updated = svc.apply_calibration(risk.id, frequency=False, tail=True)
    assert updated.impact == t["suggested"]
    assert svc.run_analysis(mode="single")["total"]["mean"] > 0


def test_no_tail_to_apply_without_enough_losses(svc):
    unit = svc.create_business_unit("Group")
    risk = svc.create_risk(unit.id, "Rare", {"type": "poisson", "rate": 0.1}, BODY)
    svc.create_observation("2025-03-01", "rare", risk_id=risk.id, loss=50_000.0)
    c = svc.calibrate_risk(risk.id, today=TODAY)
    assert c["tail"]["status"] == "too_few"
    _print_tail_fit(c["tail"])
    with pytest.raises(ValidationError, match="at least 50"):
        svc.apply_calibration(risk.id, tail=True)
