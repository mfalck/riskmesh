"""The fixed method for closing periods: the simulation in blocks and its uncertainty."""

import numpy as np
import pytest
from scipy import stats

from riskmesh.domain import closing, risk_model
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

LOGNORMAL = {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6}
TERM = {"key": "service:s", "kind": "service", "id": "s", "name": "S", "per_hour": 100.0, "grace": 0.0, "cap": None}


def poisson(rate):
    return {"type": "poisson", "rate": rate}


def risk(frequency, impact, name="R", unit="u", **more):
    return {"name": name, "business_unit_id": unit, "frequency": frequency, "impact": impact, **more}


UNITS = {"u": {"name": "Unit", "parent_id": None}}


@pytest.fixture
def small(monkeypatch):
    """Small blocks: for what does not depend on their size."""
    monkeypatch.setattr(closing, "BLOCK_YEARS", 2_000)
    monkeypatch.setattr(closing, "STAGES", (3, 5, 8))


# -- risks with many events ------------------------------------------------------------------------

def test_other_simulations_give_exactly_the_same_losses_as_before():
    """Each risk is still one call with its own random numbers, so the Monte Carlo engine version is unchanged."""
    link = {"id": "d", "sigma": 0.3, "f": 1.0, "i": 0.5}
    outage = {"outage_hours": {"dist": "fixed", "value": 3.0}, "consequences": {"terms": [TERM]}}
    risks = {"plain": risk(poisson(2), LOGNORMAL), "driven": risk(poisson(1), LOGNORMAL, drivers=[link]),
             "outage": risk({"type": "bernoulli", "p": 0.5}, LOGNORMAL, **outage),
             "both": risk(poisson(1), LOGNORMAL, drivers=[link], **outage)}

    def rng(key):
        return np.random.default_rng([11, risk_model._stable_key(key)])

    multipliers = risk_model.driver_multipliers([link], {"d": rng("driver:d").standard_normal(500)}, 500)
    severity = {k: risk_model.term_index({k: r}, True)[0][k] for k, r in risks.items()}
    want = {
        "plain": risk_model.simulate_annual_loss(poisson(2), LOGNORMAL, 500, rng("plain")),
        "driven": risk_model.simulate_driven(poisson(1), LOGNORMAL, 500, rng("driven"), *multipliers)[0],
        "outage": risk_model.simulate_with_consequences(risks["outage"]["frequency"], severity["outage"], 500,
                                                        rng("outage"))[0],
        "both": risk_model.simulate_driven(poisson(1), severity["both"], 500, rng("both"), *multipliers)[0],
    }
    for split in (False, True):
        result = risk_model.run_simulation(risks, UNITS, 500, seed=11, split=split)
        assert all(np.array_equal(result.risk_losses[k], want[k]) for k in risks)
    assert risk_model.ENGINE_VERSION == "monte_carlo-2"


def test_a_busy_risk_is_simulated_a_few_years_at_a_time(monkeypatch):
    monkeypatch.setattr(risk_model, "MAX_RISK_EVENTS", 10_000)
    most = []
    real = risk_model.sample_frequency

    def watched(*args):
        counts = real(*args)
        most.append(int(counts.sum()))
        return counts

    monkeypatch.setattr(risk_model, "sample_frequency", watched)
    frequency = {"type": "negbin", "rate": 50.0, "shape": 4.0}
    busy = {"r": risk(frequency, {"dist": "expon", "params": {"scale": 10.0}},
                      outage_hours={"dist": "fixed", "value": 2.0}, consequences={"terms": [TERM]})}
    with pytest.raises(ValidationError, match="fewer trials"):
        risk_model.run_simulation(busy, UNITS, 4_000, seed=1)
    result = risk_model.run_simulation(busy, UNITS, 4_000, seed=1, split=True)
    assert len(most) == 80 and max(most) < 10_000
    losses, outages = result.risk_losses["r"], result.term_losses["service:s"]
    n = stats.nbinom(4.0, 4.0 / 54.0)
    assert outages.mean() / 200 == pytest.approx(50, rel=0.05)
    assert np.percentile(outages / 200, 90) == pytest.approx(n.ppf(0.9), rel=0.08)
    assert (losses - outages).mean() == pytest.approx(500, rel=0.05)
    again = risk_model.run_simulation(busy, UNITS, 4_000, seed=1, split=True)
    assert np.array_equal(losses, again.risk_losses["r"])


def test_drivers_keep_their_years_when_a_risk_is_split(monkeypatch):
    """The busy risk and the quiet one have the same driver: bad years must still be the same years."""
    links = [{"id": "d", "sigma": 0.5, "f": 1.0, "i": 0.0}]
    one = {"dist": "fixed", "value": 1.0}
    risks = {"busy": risk(poisson(200), one, drivers=links), "quiet": risk(poisson(40), one, drivers=links)}
    monkeypatch.setattr(risk_model, "MAX_RISK_EVENTS", 200_000)
    result = risk_model.run_simulation(risks, UNITS, 4_000, seed=3, split=True)
    assert np.corrcoef(result.risk_losses["busy"], result.risk_losses["quiet"])[0, 1] > 0.85


def test_the_limits_for_all_risks_together_still_apply():
    too_many = {str(i): risk(poisson(1000), {"dist": "fixed", "value": 1.0}) for i in range(4)}
    with pytest.raises(ValidationError, match="too large"):
        risk_model.check_simulation_size(too_many, 100_000, True, split=True)


# -- blocks ------------------------------------------------------------------------------------------

def test_the_method_is_fixed_and_repeatable(small):
    risks = {"a": risk(poisson(1), LOGNORMAL, "A"), "b": risk(poisson(0.3), LOGNORMAL, "B")}
    first = closing.simulate(risks, UNITS, [("a", "b", 0.5)])
    assert first == closing.simulate(risks, UNITS, [("a", "b", 0.5)])
    # a risk that has not changed has the same figures when another risk is added
    more = closing.simulate({**risks, "c": risk(poisson(1), LOGNORMAL, "C")}, UNITS, [("a", "b", 0.5)])
    rows = [{r["id"]: r for r in report[0]["residual"]["risks"]} for report in (first, more)]
    assert rows[0]["a"] == rows[1]["a"] and rows[0]["b"] == rows[1]["b"]


def test_the_released_method():
    """Changing any of this changes the figures of every period: it needs a new METHOD."""
    assert (closing.METHOD, closing.BLOCK_YEARS, closing.STAGES, closing.TARGET) == \
        ("closing-1", 100_000, (10, 20, 50), 0.01)


def test_figures_are_the_average_of_the_blocks(small, monkeypatch):
    monkeypatch.setattr(closing, "TARGET", 10.0)
    risks = {"a": risk(poisson(1), LOGNORMAL), "b": risk(poisson(1), LOGNORMAL, residual_frequency=poisson(0.2))}
    reports, _ = closing.simulate(risks, UNITS, [])
    for residual, basis in ((False, "inherent"), (True, "residual")):
        blocks = [risk_model.run_simulation(risks, UNITS, 2_000, seed=s, residual=residual) for s in (1, 2, 3)]
        p99 = [np.percentile(b.total_losses(), 99) for b in blocks]
        report = reports[basis]
        assert report["blocks"] == 3 and report["n_trials"] == 6_000
        assert report["total"]["p99"] == pytest.approx(np.mean(p99))
        assert report["business_units"][0]["rolled_up"] == report["total"]
        assert report["total"]["standard_error"]["p99"] >= np.std(p99, ddof=1) / 3 ** 0.5 * (1 - 1e-12)
        assert [c["prob_exceed"] for c in report["loss_exceedance_curve"]] == \
            sorted((c["prob_exceed"] for c in report["loss_exceedance_curve"]), reverse=True)


def test_more_blocks_only_when_they_are_needed(small):
    calm = {"r": risk(poisson(100), {"dist": "fixed", "value": 10.0})}
    reports, uncertain = closing.simulate(calm, UNITS, [])
    assert reports["residual"]["blocks"] == 3 and uncertain == []
    steps = []
    wild = {"r": risk(poisson(100), {"dist": "fixed", "value": 10.0},
                      residual_frequency=poisson(0.1), residual_impact={"dist": "lognorm_p10_p90", "p10": 1e3, "p90": 1e7})}
    reports, uncertain = closing.simulate(wild, UNITS, [], lambda n, what: steps.append(n))
    assert reports["inherent"]["blocks"] == reports["residual"]["blocks"] == 8 and sum(steps) == 16
    assert {u["id"] for u in uncertain} == {"residual:total:p99", "residual:unit:u:p99"}
    assert all(u["relative_error"] > closing.TARGET and u["value"] > 0 for u in uncertain)


@pytest.mark.parametrize("p", [0.0100, 0.0101, 0.0103])
def test_a_p99_next_to_a_jump_is_never_certain(p):
    """A chance of about 1% of a large loss: P99 is 0 or all of it, and the blocks can agree by chance."""
    scope = closing._Scope()
    for seed in range(10):
        hit = np.random.default_rng(seed).random(closing.BLOCK_YEARS) < p
        scope.add(np.where(hit, 1e7, 0.0))
    # all blocks exactly alike: the spread between them says nothing
    alike = closing._Scope()
    for _ in range(10):
        alike.add(np.where(np.arange(closing.BLOCK_YEARS) < round(0.01005 * closing.BLOCK_YEARS), 1e7, 0.0))
    figures = alike.figures()
    assert np.std([b[closing.FIGURES.index("p99")] for b in alike.blocks]) == 0
    assert figures["standard_error"]["p99"] > closing.TARGET * figures["p99"]
    if p < 0.0102:
        figures = scope.figures()
        assert figures["standard_error"]["p99"] > closing.TARGET * abs(figures["p99"])


def test_the_standard_error_is_about_the_real_error(monkeypatch):
    """Against the exact P99 of a lognormal sum of one event (Bernoulli 1.0): in 60 independent closings."""
    d = stats.lognorm(s=1.2, scale=1e5)
    exact, z = d.ppf(0.99), []
    for repetition in range(60):
        rng = np.random.default_rng(repetition)
        scope = closing._Scope()
        for _ in range(10):
            scope.add(d.rvs(5_000, random_state=rng))
        figures = scope.figures()
        z.append((figures["p99"] - exact) / figures["standard_error"]["p99"])
    assert 0.6 < np.std(z) < 1.15 and abs(np.mean(z)) < 0.45


# -- what the control against the analytic engine cannot check ---------------------------------------------

def test_correlation_against_the_exact_bivariate_normal_copula():
    """
    Two continuous risks with exactly one event a year. The share of years where both are in their
    worst 10% (or 1%) is known for a Gaussian copula: the bivariate normal distribution.
    """
    risks = {k: risk({"type": "bernoulli", "p": 1.0}, LOGNORMAL, k) for k in "ab"}
    for rho in (-0.4, 0.3, 0.8):
        together = {0.1: [], 0.01: []}
        for block in range(10):
            result = risk_model.run_simulation(risks, UNITS, 100_000, seed=block + 1, correlations=[("a", "b", rho)])
            a, b = (result.risk_losses[k] for k in "ab")
            for tail, found in together.items():
                found.append(np.mean((a > np.quantile(a, 1 - tail)) & (b > np.quantile(b, 1 - tail))))
        for tail, found in together.items():
            h = stats.norm.ppf(tail)
            exact = stats.multivariate_normal([0, 0], [[1, rho], [rho, 1]]).cdf([h, h])
            assert np.mean(found) == pytest.approx(exact, abs=4 * np.sqrt(exact / 1e6) + 2e-6), (rho, tail)


def test_driver_variation_against_the_exact_moments():
    """
    A Poisson risk with the rate 5 and fixed losses, whose yearly frequency multiplier M is lognormal
    with the mean 1: Var N = 5 + 25 Var M, and two risks with the same driver have Cov = 5 * 5 * Var M.
    """
    sigma = 0.4
    links = [{"id": "d", "sigma": sigma, "f": 1.0, "i": 0.0}]
    risks = {k: risk(poisson(5), {"dist": "fixed", "value": 1.0}, k, drivers=links) for k in "ab"}
    variance = np.exp(sigma ** 2) - 1
    moments = []
    for block in range(10):
        result = risk_model.run_simulation(risks, UNITS, 100_000, seed=block + 1)
        a, b = (result.risk_losses[k] for k in "ab")
        moments.append([a.mean(), a.var(), np.cov(a, b)[0, 1]])
    found, error = np.mean(moments, axis=0), np.std(moments, axis=0, ddof=1) / 10 ** 0.5
    for value, exact, e in zip(found, (5, 5 + 25 * variance, 25 * variance), error):
        assert abs(value - exact) < 5 * e


def test_the_demo_reaches_the_target_with_the_released_method():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    risks = svc.engine_risks(svc.list_risks())
    units = {u.id: u.to_dict() for u in svc.list_business_units()}
    reports, uncertain = closing.simulate(risks, units, svc.correlation_pairs())
    assert uncertain == [], uncertain
    total = reports["residual"]["total"]
    assert total["standard_error"]["p99"] <= 0.01 * total["p99"]
    exact = sum(risk_model.expected_annual_loss(r.get("residual_frequency") or r["frequency"],
                                                risk_model.term_index({"x": r}, True)[0]["x"]) for r in risks.values())
    assert total["mean"] == pytest.approx(exact, rel=0.02)
    assert reports["residual"]["correlation"]["applied"] and len(reports["residual"]["correlation"]["pairs"]) == 3
