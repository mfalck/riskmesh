"""
Reference tests for the numerical core of the analytic engine: exact solutions, exact moments
and large simulations. The earlier engine failed most of these, without any warning.
"""

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy import stats

from riskmesh.config import Settings
from riskmesh.domain import analytic, compound, risk_model
from riskmesh.domain.consequences import Severity
from riskmesh.domain.models import AnalysisRun
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

LEVELS = (0.5, 0.8, 0.9, 0.95, 0.99, 0.999)
LOGNORMAL = {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6}
PERT = {"dist": "pert", "min": 1, "mode": 2, "max": 9}
SMALL = {"dist": "pert", "min": 500, "mode": 1000, "max": 3000}


def poisson(rate):
    return {"type": "poisson", "rate": rate}


def negbin(rate, shape):
    return {"type": "negbin", "rate": rate, "shape": shape}


def bernoulli(p):
    return {"type": "bernoulli", "p": p}


def fixed(value):
    return {"dist": "fixed", "value": value}


def counts(freq):
    if freq["type"] == "poisson":
        return stats.poisson(freq["rate"])
    return stats.nbinom(freq["shape"], freq["shape"] / (freq["shape"] + freq["rate"]))


def check_percentiles(dist, cdf, std=0.0):
    """Every percentile is as accurate as promised, against the exact distribution function."""
    for q in LEVELS:
        value = dist.quantile(q)
        slack = compound.TOLERANCE * (abs(value) + std) + 1e-9  # strictly below, where it is exactly 0
        margin = compound.PROBABILITY_TOLERANCE * (1 - q)
        assert cdf(value - slack) <= q + margin, (q, value)
        assert cdf(value + slack) >= q - margin, (q, value)


def check_grid_moments(dist, freq, spec):
    """
    The mean and the std of the *points*, against the exact moments. (The reported ones are
    formulas, so they say nothing about whether the percentiles are right.)
    """
    d = risk_model.build_impact_distribution(spec)
    m, v = (float(spec["value"]), 0.0) if d is None else (float(d.mean()), float(d.var()))
    if freq["type"] == "bernoulli":
        n, var_n = freq["p"], freq["p"] * (1 - freq["p"])
    else:
        n = freq["rate"]
        var_n = n + (n ** 2 / freq["shape"] if freq["type"] == "negbin" else 0.0)
    mean, var = n * m, n * v + var_n * m * m
    assert dist.mean == pytest.approx(mean, rel=1e-9) and dist.var == pytest.approx(var, rel=1e-4)
    assert np.dot(dist.x, dist.pmf) + dist.tail_mean == pytest.approx(mean, rel=compound.MEAN_TOLERANCE)
    assert np.dot((dist.x - mean) ** 2, dist.pmf) == pytest.approx(var, rel=0.015)


def check_simulation(specs, trials, seed=1, percentiles=(0.5, 0.9, 0.99)):
    """The percentiles against a simulation: how often a year is worse, within 4 standard errors."""
    dist = analytic.aggregate(specs)
    rng = np.random.default_rng(seed)
    total = np.zeros(trials)
    for freq, impact in specs:
        total += (risk_model.simulate_with_consequences(freq, impact, trials, rng)[0] if isinstance(impact, Severity)
                  else risk_model.simulate_annual_loss(freq, impact, trials, rng))
    for q in percentiles:
        value, error = dist.quantile(q), 4 * np.sqrt(q * (1 - q) / trials)
        slack = compound.TOLERANCE * abs(value)
        assert np.mean(total < value - slack) <= q + error, (q, value, np.quantile(total, q))
        assert np.mean(total <= value + slack) >= q - error, (q, value, np.quantile(total, q))
    return dist


# -- exact solutions ---------------------------------------------------------------------------

@pytest.mark.parametrize("freq", [
    poisson(0.01), poisson(1), poisson(30), poisson(1000), poisson(1e5), poisson(1e6),
    negbin(0.5, 0.45), negbin(100, 0.45), negbin(5000, 5), negbin(1000, 1000), negbin(3, 0.1), negbin(1e4, 1e4)], ids=str)
@pytest.mark.parametrize("shape", [0.3, 1.0, 20.0])
def test_gamma_losses_are_exact(freq, shape):
    """A sum of n gamma losses is again a gamma, so the distribution is known for any number of events."""
    n = counts(freq)
    k = np.arange(max(n.ppf(1e-14), 1), n.isf(1e-14) + 1)
    w, none = n.pmf(k), n.pmf(0)
    spec = {"dist": "gamma", "params": {"a": shape, "scale": 1000.0}}
    dist = analytic.aggregate([(freq, spec)])
    check_percentiles(dist, lambda x: (none if x >= 0 else 0.0) + w @ stats.gamma.cdf(x, k * shape, scale=1000.0))
    check_grid_moments(dist, freq, spec)
    for q in (0.9, 0.99):  # the expected shortfall: E[S; S > v] of a gamma is its mean times a longer gamma's tail
        v = dist.quantile(q)
        above = w @ (k * shape * 1000.0 * stats.gamma.sf(v, k * shape + 1, scale=1000.0))
        exceed = w @ stats.gamma.sf(v, k * shape, scale=1000.0)
        assert dist.tvar(q) == pytest.approx((above + v * (1 - q - exceed)) / (1 - q), rel=compound.TOLERANCE)
        assert dist.prob_exceed(v) == pytest.approx(exceed, rel=0.02)


@pytest.mark.parametrize("value", [0.07, 5.0, 900.0, 250_000.0])
@pytest.mark.parametrize("freq", [poisson(0.02), poisson(3), poisson(2e4), poisson(3e4), poisson(1e6), poisson(1e9),
                                  negbin(2, 0.45), negbin(1e5, 5), negbin(1e6, 100)], ids=str)
def test_fixed_losses_are_exact(freq, value):
    """The old engine rounded a fixed loss to its grid, up as well as down."""
    dist = analytic.aggregate([(freq, fixed(value))])
    n = counts(freq)
    for q in LEVELS:
        assert dist.quantile(q) == pytest.approx(value * n.ppf(q), rel=1e-3)
    check_grid_moments(dist, freq, fixed(value))


def test_gains_as_well_as_losses():
    """Normally distributed losses, some below 0. They used to be counted as 0."""
    for mean, freq in ((0.5, poisson(0.8)), (-0.2, negbin(5, 2)), (3.0, poisson(40))):
        n = counts(freq)
        k = np.arange(1, n.isf(1e-14) + 1)
        w, none = n.pmf(k), n.pmf(0)
        spec = {"dist": "norm", "params": {"loc": mean * 1e5, "scale": 1e5}}
        dist = analytic.aggregate([(freq, spec)])
        check_percentiles(dist, lambda x, k=k, w=w, none=none, mean=mean:
                          (none if x >= 0 else 0.0) + w @ stats.norm.cdf(x, k * mean * 1e5, np.sqrt(k) * 1e5),
                          std=dist.var ** 0.5)
    assert analytic.aggregate([(poisson(2), fixed(-5))]).quantile(0.5) == -10


@pytest.mark.parametrize("small, rate, large", [(900, 60, 1e8), (700, 50, 5e8), (2500, 50, 5e8), (1, 1000, 1e12)])
def test_small_losses_next_to_one_very_large(small, rate, large):
    """
    n small fixed losses plus, with probability 0.005, one uniformly distributed large one. The old
    engine gave P50-P99 of 0 (rounded away), or 15% too much (2500 rounded up to 2870).
    """
    n = stats.poisson(rate)
    k = np.arange(n.ppf(1e-14), n.isf(1e-14) + 1)
    both = stats.uniform(large / 10, large)

    def cdf(x):
        return 0.995 * n.cdf(np.floor(x / small)) + 0.005 * float(n.pmf(k) @ both.cdf(x - k * small))

    dist = analytic.aggregate([(poisson(rate), fixed(small)),
                               (bernoulli(0.005), {"dist": "uniform", "min": large / 10, "max": large * 1.1})])
    check_percentiles(dist, cdf)
    assert dist.quantile(0.5) == pytest.approx(small * n.ppf(0.5), rel=1e-3)
    assert dist.quantile(0.9) == pytest.approx(small * n.ppf(0.9 / 0.995), rel=1e-3)
    assert dist.quantile(0.999) == pytest.approx(both.ppf(0.8), rel=5e-3)
    assert np.dot(dist.x, dist.pmf) + dist.tail_mean == pytest.approx(rate * small + 0.005 * large * 0.6, rel=1e-3)


def test_nothing_wraps_around():
    """Many events with a very heavy tail: a small loss must not get probability from the far end."""
    spec = {"dist": "lomax", "params": {"c": 1.5, "scale": 1000.0}}  # infinite variance
    freq = poisson(50)
    dist = analytic.aggregate([(freq, spec)])
    assert dist.statistics()["std"] is None and dist.mean == pytest.approx(50 * 2000)
    # 1% of the mean: practically impossible with 50 events expected
    assert dist.prob_at_most(1000) < 1e-8
    # one large loss decides the far tail: P(S > x) is about the rate times P(X > x)
    for x in (1e8, 1e10):
        assert dist.prob_exceed(x) == pytest.approx(50 * stats.lomax.sf(x, 1.5, scale=1000.0), rel=0.02)
    check_simulation([(freq, spec)], 100_000)


def test_the_sum_does_not_depend_on_how_the_risks_are_split():
    """Independent Poisson risks with the same loss are one risk with the sum of the rates."""
    one = analytic.aggregate([(poisson(6), LOGNORMAL)])
    many = analytic.aggregate([(poisson(0.06), LOGNORMAL)] * 100)
    for q in LEVELS:
        assert many.quantile(q) == pytest.approx(one.quantile(q), rel=2e-3)
    assert many.mean == pytest.approx(one.mean) and many.var == pytest.approx(one.var)
    assert many.tvar(0.99) == pytest.approx(one.tvar(0.99), rel=2e-3)
    assert many.prob_no_event == pytest.approx(np.exp(-6))


# -- moments of the grids, at any rate ------------------------------------------------------------

@pytest.mark.parametrize("freq", [poisson(1), poisson(100), poisson(1e4), poisson(1e6), poisson(2e7),
                                  negbin(100, 2), negbin(1e6, 2), bernoulli(0.6)], ids=str)
@pytest.mark.parametrize("spec", [PERT, {"dist": "triangular", "min": 1e3, "mode": 5e3, "max": 1e4},
                                  {"dist": "uniform", "min": 1000, "max": 2000}, LOGNORMAL], ids=lambda s: s["dist"])
def test_the_points_have_the_exact_moments(freq, spec):
    dist = analytic.aggregate([(freq, spec)])
    if spec is LOGNORMAL and freq["type"] != "bernoulli":  # a little of the variance is in the far tail
        assert np.dot(dist.x, dist.pmf) + dist.tail_mean == pytest.approx(dist.mean, rel=1e-3)
        assert np.dot((dist.x - dist.mean) ** 2, dist.pmf) == pytest.approx(dist.var, rel=0.03)
    else:
        check_grid_moments(dist, freq, spec)


def test_a_very_large_number_of_events_is_close_to_normal():
    freq, d = poisson(1e7), risk_model.build_impact_distribution(PERT)
    dist = analytic.aggregate([(freq, PERT)])
    mean, std = 1e7 * d.mean(), np.sqrt(1e7 * d.moment(2))
    for q in (0.01, 0.5, 0.9, 0.99):
        assert (dist.quantile(q) - mean) / std == pytest.approx(stats.norm.ppf(q), abs=0.02)


# -- simulation -------------------------------------------------------------------------------------

TERMS = [{"key": "s", "kind": "service", "id": "s", "name": "S", "per_hour": 1000.0, "grace": 0.0, "cap": None},
         {"key": "c", "kind": "customer", "id": "c", "name": "C", "per_hour": 5000.0, "grace": 4.0, "cap": 1e5}]
OUTAGE = Severity({"dist": "lognorm_p10_p90", "p10": 1e3, "p90": 1e5},
                  {"dist": "lognorm_p10_p90", "p10": 1, "p90": 24}, TERMS)
FAIR = {"dist": "primary_secondary", "primary": {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e5},
        "probability": 0.05, "secondary": {"dist": "lognorm_p10_p90", "p10": 1e5, "p90": 5e6}}


@pytest.mark.parametrize("freq, trials", [(poisson(0.5), 400_000), (poisson(10), 200_000), (poisson(300), 20_000),
                                          (negbin(50, 2), 60_000), (bernoulli(0.6), 400_000)], ids=str)
@pytest.mark.parametrize("impact", [
    LOGNORMAL, {"dist": "lognorm_p10_p90", "p10": 1e3, "p90": 1e7}, FAIR, OUTAGE],
    ids=["lognormal", "very wide lognormal", "primary and secondary", "outage"])
def test_agrees_with_simulation(freq, trials, impact):
    dist = check_simulation([(freq, impact)], trials)
    grid_mean = np.dot(dist.x, dist.pmf) + dist.tail_mean
    assert grid_mean == pytest.approx(risk_model.expected_annual_loss(freq, impact), rel=1e-3)


def ordinary(n):
    rng = np.random.default_rng(7)
    out = []
    for _ in range(n):
        low = float(10 ** rng.uniform(3, 5.5))
        out.append((poisson(float(rng.uniform(0.02, 1))),
                    {"dist": "lognorm_p10_p90", "p10": low, "p90": low * float(10 ** rng.uniform(0.7, 2))}))
    return out


@pytest.mark.parametrize("specs", [
    ordinary(100),
    [*ordinary(20), (poisson(300), {"dist": "pert", "min": 100, "mode": 500, "max": 3000})],
    [*[(poisson(5), SMALL)] * 30, (poisson(0.05), {"dist": "lognorm_p10_p90", "p10": 1e6, "p90": 1e9})],
], ids=["ordinary", "one busy risk", "one enormous risk"])
def test_portfolios_agree_with_simulation(specs):
    """The old engine: a mean 10% too low for 200 ordinary risks, P50 and P90 of 0 in the last case."""
    dist = check_simulation(specs, 60_000)
    exact = sum(risk_model.expected_annual_loss(f, i) for f, i in specs)
    assert np.dot(dist.x, dist.pmf) + dist.tail_mean == pytest.approx(exact, rel=1e-3)


def test_capped_consequences_have_the_exact_mean():
    """The duration's points reach the far tail, and the kinks (grace period, cap) are in the right place."""
    d = risk_model.build_impact_distribution(OUTAGE.duration)
    penalty = 5000 * d.expect(lambda h: h - 4, lb=4, ub=24) + 1e5 * d.sf(24)
    assert OUTAGE.consequence_mean() == pytest.approx(1000 * d.mean() + penalty, rel=1e-4)
    rng = np.random.default_rng(1)
    for severity in (OUTAGE, Severity(fixed(100), OUTAGE.duration, TERMS), Severity(None, OUTAGE.duration, TERMS)):
        assert severity.median() == pytest.approx(np.median(severity.sample(400_000, rng)[0]), rel=0.02)
    assert Severity(fixed(100), fixed(6), TERMS).median() == 100 + 6000 + 10_000


@pytest.mark.parametrize("low, high", [(1e3, 1e6), (1e4, 1e6), (1e3, 1e7)])
def test_the_score_of_an_outage_risk_uses_the_right_median(low, high):
    """It was 0, or up to 21% too high: one grid had to reach the most extreme loss."""
    severity = Severity({"dist": "lognorm_p10_p90", "p10": low, "p90": high},
                        {"dist": "lognorm_p10_p90", "p10": 0.5, "p90": 8}, TERMS)
    simulated = np.median(severity.sample(1_000_000, np.random.default_rng(3))[0])
    assert risk_model.typical_event_loss(severity) == pytest.approx(simulated, rel=0.015)


def test_wide_durations_keep_their_whole_mean():
    for low, high in ((0.5, 48), (0.1, 100)):  # 0.4% and 4% of this was missing
        duration = {"dist": "lognorm_p10_p90", "p10": low, "p90": high}
        mean = risk_model.build_impact_distribution(duration).mean()
        assert Severity(None, duration, TERMS[:1]).mean() == pytest.approx(1000 * mean, rel=1e-5)


# -- what cannot be calculated -----------------------------------------------------------------------

@pytest.mark.parametrize("freq, spec, why", [
    (poisson(3), {"dist": "t", "params": {"df": 2.5, "scale": 1000.0}}, "not accurate enough"),
    (poisson(5e9), PERT, "events a year"),
    (poisson(3), {"dist": "halfcauchy", "params": {"scale": 1000.0}}, "no finite average"),
])
def test_it_stops_when_it_cannot_be_accurate(freq, spec, why):
    with pytest.raises(compound.AccuracyError, match=f"(?s){why}.*Monte Carlo"):
        analytic.aggregate([(freq, spec)])


def test_a_grid_that_is_wrong_is_never_returned(monkeypatch):
    """The checks themselves: with too few points allowed, it stops instead of returning a figure."""
    analytic._annual_loss.cache_clear()
    monkeypatch.setattr(compound, "POINTS", 256)
    monkeypatch.setattr(compound, "MAX_POINTS", 256)
    for freq, spec in ((poisson(1e5), PERT), (poisson(3), LOGNORMAL)):
        with pytest.raises(compound.AccuracyError):
            analytic.aggregate([(freq, spec)])
    analytic._annual_loss.cache_clear()


def service_with(spec, name="Currency"):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("Finance")
    svc.create_risk(unit.id, name, frequency=poisson(3), impact=spec)
    return svc


def test_the_error_names_the_risk_and_nothing_is_frozen():
    svc = service_with({"dist": "t", "params": {"df": 2.5, "scale": 1000.0}})
    with pytest.raises(compound.AccuracyError, match="'Currency'"):
        svc.simulation_report()
    with pytest.raises(compound.AccuracyError):
        svc.close_period("2026-10")
    assert not svc.list_periods() and not svc.period_facts() and not svc.repo.list(AnalysisRun)
    assert svc.simulation_report(2_000, 1, engine="monte_carlo")["total"]["p99"] > 0
    assert svc.list_risk_views()[0]["scores"]  # the lists still work
    c = TestClient(create_app(svc, Settings(backend="json")))
    r = c.post("/api/simulations/compare", params={"engine": "analytic"})
    assert r.status_code == 422 and "Monte Carlo" in r.text


def test_customer_reports_do_not_hide_the_error():
    svc = service_with({"dist": "t", "params": {"df": 2.5, "scale": 1000.0}})
    customer = svc.create_customer("Bank")
    with pytest.raises(compound.AccuracyError):
        svc.customer_report(customer.id)


# -- closed periods calculated with an earlier version -----------------------------------------------

def make_old(svc, change):
    """Makes the stored run look like one from the earlier engine."""
    run = svc.repo.list(AnalysisRun)[0]
    run.engine, run.params = "analytic", {"mode": "compare", "engine": "analytic", "engine_version": "analytic-2"}
    for side in ("inherent", "residual"):  # its mean was the sum on the grid, not a simulation
        for figures, fact in ((run.report[side]["total"], svc.period_facts(level="total")[0]),
                              (run.report[side]["risks"][0], svc.period_facts(level="risk")[0]),
                              (run.report[side]["business_units"][0]["rolled_up"],
                               svc.period_facts(level="unit")[0])):
            figures.update(mean=fact.eal_residual if side == "residual" else fact.eal_inherent, grid_step=0.1)
    for side in ("inherent", "residual"):
        change(run.report[side])
    store_as_older(svc, run)


def test_affected_periods_can_be_found_and_nothing_changes():
    svc = service_with(SMALL, "Small losses")
    svc.close_period("2026-10")
    assert svc.period_accuracy() == []  # calculated with this version
    facts = [f.to_dict() for f in svc.period_facts()]

    make_old(svc, lambda report: None)
    (row,) = svc.period_accuracy()
    assert row["period"] == "2026-10" and row["engine_version"] == "analytic-2" and row["affected"] == []
    assert row["outages"] is False

    def damage(report):
        report["total"].update(mean=report["total"]["mean"] * 0.9)
        report["risks"][0].update(p50=0.0, grid_step=20_000.0)
        report["consequences"] = {"customers": [], "services": [{"id": "s"}]}

    make_old(svc, damage)
    (row,) = svc.period_accuracy()
    found = {a["level"]: a for a in row["affected"]}
    assert set(found) == {"total", "risk"} and row["outages"] is True
    assert found["total"]["problems"][0]["error"] == pytest.approx(-0.1)
    assert {"zero", "step"} == {p["sign"] for p in found["risk"]["problems"]}
    assert [f.to_dict() for f in svc.period_facts()] == facts and svc.verify_audit()["ok"]


def test_period_accuracy_on_the_command_line(tmp_path, capsys):
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    unit = svc.create_business_unit("Finance")
    svc.create_risk(unit.id, "Small losses", frequency=poisson(3), impact=SMALL)
    svc.close_period("2026-10")
    svc.repo.close()
    assert main(["--config", str(cfg), "period", "accuracy"]) == 0
    assert "No closed periods" in capsys.readouterr().out
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    make_old(svc, lambda report: report["total"].update(mean=1.0, p50=0.0))
    svc.repo.close()
    assert main(["--config", str(cfg), "period", "accuracy"]) == 0
    out = capsys.readouterr().out
    assert "2026-10 (run #1, analytic-2): 1 with signs of error" in out
    assert "P50 rounded to 0" in out and "mean -100.0%" in out


def store_as_older(svc, run):
    """
    Saves a run as an older RiskMesh left it. The change is audited, so that verify_audit(), which
    compares every run with its last audited state, sees it as RiskMesh's own.
    """
    from riskmesh.domain import audit
    svc.repo.save(run)
    svc._audit("LABEL", run.kind, run.id, "stored as an older version left it (test)", state=audit.state_hash(run))
