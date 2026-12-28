"""
Reference cases with known answers: small portfolios whose figures follow from formulas, through the
whole chain (estimate -> risk -> unit -> total), for every method and engine.

Each case is built through the service, as a user would enter it, and every engine must give the
formula's answer: the analytic engine (FFT, also with drivers that vary and correlations, see
domain/conditional.py) to its stated accuracy, Monte Carlo within its sampling error, and the
closing method (closing-4) exactly where the loss can only take whole amounts, otherwise within
its 99.9% interval. The formulas are written out here, independently of the engines.

Percentiles: P90 is the smallest loss that at least 90% of the years do not exceed (where the
distribution function first reaches 0.9). TVaR 99 is the mean of exactly the worst 1% of the years.
"""

import itertools
import math
from uuid import UUID

import numpy as np
import pytest
from scipy import integrate, optimize, stats

from riskmesh.domain.risk_model import Z90
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

REAL_CLOSING = True   # the released closing method (see conftest.py); these portfolios are small
TRIALS, SEED = 400_000, 7
PERCENTILES = (50, 80, 90, 95, 99)


@pytest.fixture(autouse=True)
def the_same_ids_every_time(monkeypatch):
    """Each risk draws from a stream of its own id. With new ids in every run, a wide lognormal's sampled mean was
    outside four standard errors about once in 500 runs; with the same ids, the same figures are checked each time."""
    numbers = itertools.count(1)
    monkeypatch.setattr("riskmesh.domain.models.uuid4", lambda: UUID(int=next(numbers), version=4))


def portfolio(*risks, correlation=None, driver=None):
    """
    A service with one unit and the given risks ((name, frequency, impact) or a dict of
    create_risk arguments). `correlation`: a coefficient between the first two; `driver`:
    (level, uncertainty, frequency sensitivity, impact sensitivity), linked to the first.
    """
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    ids = []
    for r in risks:
        if isinstance(r, dict):
            ids.append(svc.create_risk(unit.id, **r).id)
        else:
            name, frequency, impact = r
            ids.append(svc.create_risk(unit.id, name, frequency=frequency, impact=impact).id)
    if correlation is not None:
        svc.create_correlation(ids[0], ids[1], correlation)
    if driver is not None:
        level, uncertainty, f, i = driver
        d = svc.create_driver("Driver", level=level, uncertainty=uncertainty)
        svc.create_driver_effect(d.id, ids[0], frequency_sensitivity=f, impact_sensitivity=i)
    return svc, ids


def analytic(svc, residual=True):
    return svc.simulation_report(engine="analytic", vary_drivers=True, residual=residual)["total"]


def monte_carlo(svc, residual=True):
    return svc.simulation_report(TRIALS, SEED, engine="monte_carlo", residual=residual)["total"]


def closed(svc, residual=True):
    return svc.calculate_closing()["residual" if residual else "inherent"]["total"]


def discrete_tvar(dist, scale: float, level: float = 0.99) -> float:
    """Mean of exactly the worst (1 - level) of a whole-number distribution, times scale."""
    var = dist.ppf(level)
    beyond = dist.sf(var)                                   # the years above the percentile
    n = np.arange(var + 1, dist.ppf(1 - 1e-15) + 1)
    above = float((n * dist.pmf(n)).sum())
    return scale * (above + var * (1 - level - beyond)) / (1 - level)


def lognormal(p10, p90):
    mu, sigma = (math.log(p10) + math.log(p90)) / 2, (math.log(p90) - math.log(p10)) / (2 * Z90)
    return mu, sigma


# -- 1. Events per year with a fixed loss: whole numbers of events ------------------------------------------

POISSON = stats.poisson(2.0)
NEGBIN = stats.nbinom(1.5, 1.5 / 3.5)   # mean 2, shape 1.5: a Poisson whose rate is a gamma


@pytest.mark.parametrize("frequency, count", [
    ({"type": "poisson", "rate": 2.0}, POISSON),
    ({"type": "negbin", "rate": 2.0, "shape": 1.5}, NEGBIN),
    ({"type": "bernoulli", "p": 0.3}, stats.bernoulli(0.3)),
], ids=["poisson", "negative binomial", "bernoulli"])
@pytest.mark.parametrize("engine", [analytic, monte_carlo, closed], ids=["analytic", "monte carlo", "closing"])
def test_events_with_a_fixed_loss(frequency, count, engine):
    svc, _ = portfolio(("R", frequency, {"dist": "fixed", "value": 1000}))
    total = engine(svc)
    for q in PERCENTILES:
        assert total[f"p{q}"] == pytest.approx(1000 * count.ppf(q / 100), abs=1e-6), q
    sampled = engine is not analytic
    assert total["mean"] == pytest.approx(1000 * count.mean(), rel=0.01 if sampled else 1e-9)
    assert total["std"] == pytest.approx(1000 * count.std(), rel=0.01 if sampled else 1e-4)
    assert total["tvar99"] == pytest.approx(discrete_tvar(count, 1000), rel=0.03 if sampled else 1e-3)


def test_monte_carlo_tvar_is_the_mean_of_the_worst_one_percent():
    svc, _ = portfolio(("R", {"type": "poisson", "rate": 2.0}, {"dist": "fixed", "value": 1000}))
    assert monte_carlo(svc)["tvar99"] == pytest.approx(discrete_tvar(POISSON, 1000), rel=0.01)


@pytest.mark.parametrize("p", [0.0098, 0.01, 0.0102])
def test_a_percentile_is_a_loss_that_can_occur(p):
    """At a jump, a percentile is one of the two losses, never an amount between them."""
    svc, _ = portfolio(("R", {"type": "bernoulli", "p": p}, {"dist": "fixed", "value": 1e6}))
    for engine in (analytic, monte_carlo, closed):
        total = engine(svc)
        assert all(total[f"p{q}"] in (0.0, 1e6) for q in PERCENTILES), engine.__name__
        assert total["tvar99"] == pytest.approx(min(p / 0.01, 1) * 1e6, rel=0.05), engine.__name__


# -- 2. A rare event with a lognormal loss: the percentiles of the loss itself ------------------------------

def test_a_rare_event_with_a_lognormal_loss():
    p, p10, p90 = 0.05, 1e4, 1e6
    mu, sigma = lognormal(p10, p90)
    svc, _ = portfolio(("R", {"type": "bernoulli", "p": p}, {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}))
    # P(L <= x) = 1 - p + p F(x): P99 is where F = 0.8, P90 is 0
    p99 = math.exp(mu + sigma * stats.norm.ppf(0.8))
    tail = math.exp(mu + sigma ** 2 / 2) * stats.norm.cdf((mu + sigma ** 2 - math.log(p99)) / sigma)  # E[X; X > P99]
    expected = {"mean": p * math.exp(mu + sigma ** 2 / 2), "p90": 0.0, "p99": p99, "tvar99": p * tail / 0.01}
    a, m, c = analytic(svc), monte_carlo(svc), closed(svc)
    for key, value in expected.items():
        # the mean of the worst 1% of a lognormal this wide rests on few years: about 4% sampling error, skewed
        # upwards (+15% in one run of a thousand):
        # 0.25 is six standard errors. The mean itself has about 3.6% with 400,000 years
        # (sqrt((exp(sigma^2)/p - 1)/n)): 4 standard errors
        # P99 is where F = 0.8, far out: its standard error is sigma * sqrt(0.99 * 0.01 / n) / (p * phi(z)),
        # about 2% here, so 3% failed now and then; four standard errors
        z = stats.norm.ppf(0.8)
        p99_error = 4 * sigma * math.sqrt(0.99 * 0.01 / TRIALS) / (p * stats.norm.pdf(z))
        sampled = {"tvar99": 0.25, "mean": 4 * math.sqrt((math.exp(sigma ** 2) / p - 1) / TRIALS),
                   "p99": p99_error}.get(key, 0.03)
        assert a[key] == pytest.approx(value, rel=2e-3, abs=1e-6), key
        assert m[key] == pytest.approx(value, rel=sampled, abs=1e-6), key
        if key != "p99":   # the closing's P99 is checked against its own interval below
            assert c[key] == pytest.approx(value, rel=sampled, abs=1e-6), key
    low, high = c["interval"]["p99"]
    assert low <= p99 <= high and "p99" not in c["uncertain"]


# -- 3. Controls: 1 - product of what each prevents, for the share of the time it works -------------------

def test_controls_combine_as_one_minus_the_product():
    svc, (rid,) = portfolio(("R", {"type": "poisson", "rate": 2.0}, {"dist": "fixed", "value": 1000}))
    unit = svc.list_risks()[0].business_unit_id
    for name, effect in (("Halves", {"frequency_reduction": 0.5}),
                         ("Fails a quarter of the time", {"frequency_reduction": 0.4, "failure_rate": 0.25}),
                         ("Smaller losses", {"impact_reduction": 0.2})):
        c = svc.create_control(unit, name, risk_ids=[rid], **effect)
        svc.implement_control(c.id)
    after = stats.poisson(2.0 * 0.5 * (1 - 0.4 * 0.75))      # 0.7 events a year
    for engine in (analytic, closed):
        before, now = engine(svc, residual=False), engine(svc)
        assert before["p99"] == 1000 * POISSON.ppf(0.99)     # before controls: unchanged
        for q in PERCENTILES:
            assert now[f"p{q}"] == pytest.approx(800 * after.ppf(q / 100), abs=1e-6), q
        assert now["mean"] == pytest.approx(800 * 0.7, rel=1e-3 if engine is analytic else 0.01)


# -- 4. Drivers: a level scales, variation from year to year mixes ------------------------------------------

def test_a_drivers_level_scales_the_frequency():
    svc, _ = portfolio(("R", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 1000}), driver=(2.0, 1.0, 1.0, 0.0))
    for engine in (analytic, monte_carlo, closed):
        total = engine(svc)
        for q in PERCENTILES:   # Poisson(1) at level 2 with sensitivity 1 is Poisson(2)
            assert total[f"p{q}"] == pytest.approx(1000 * POISSON.ppf(q / 100), abs=1e-6), (engine.__name__, q)


def test_a_driver_that_varies_mixes_the_frequency():
    rate, uncertainty = 1.0, 2.0
    a = math.log(uncertainty) / Z90   # the shock's spread; the multiplier exp(aZ - a^2/2) has mean 1
    svc, _ = portfolio(("R", {"type": "poisson", "rate": rate}, {"dist": "fixed", "value": 1000}),
                       driver=(1.0, uncertainty, 1.0, 0.0))

    def no_event(z):   # P(no event | Z = z), weighted by the shock's density
        return math.exp(-rate * math.exp(a * z - a * a / 2)) * stats.norm.pdf(z)
    p_none = integrate.quad(no_event, -12, 12, epsabs=1e-13)[0]
    std = 1000 * math.sqrt(rate + rate ** 2 * (math.exp(a * a) - 1))   # a mixed Poisson's variance
    t, m = analytic(svc), monte_carlo(svc)
    assert t["mean"] == pytest.approx(1000 * rate, rel=1e-4) and m["mean"] == pytest.approx(1000 * rate, rel=0.01)
    assert t["std"] == pytest.approx(std, rel=1e-3) and m["std"] == pytest.approx(std, rel=0.02)
    assert t["prob_any_loss"] == pytest.approx(1 - p_none, abs=1e-4)
    assert m["prob_any_loss"] == pytest.approx(1 - p_none, abs=0.003)


def _loss_driver(model="bernoulli"):
    p, amount, uncertainty = 0.05, 1e6, 2.0
    a = math.log(uncertainty) / Z90
    freq = {"type": "bernoulli", "p": p} if model == "bernoulli" else {"type": "poisson", "rate": -math.log(1 - p)}
    svc, _ = portfolio(("R", freq, {"dist": "fixed", "value": amount}), driver=(1.0, uncertainty, 0.0, 1.0))
    # the loss is the amount times exp(aZ - a^2/2) in a year with the event: P99 is where that is at its P80
    # (with Poisson, two events in a year - 0.12% of the years - all lie above it, and change it little)
    if model == "bernoulli":
        return svc, p * amount, amount * math.exp(-a * a / 2 + a * stats.norm.ppf(0.8))
    rate = -math.log(1 - p)
    k = np.arange(0, 12)
    pk = stats.poisson.pmf(k, rate)

    def over(x):
        return float(sum(pk[n] * stats.norm.sf((math.log(x / (n * amount)) + a * a / 2) / a) for n in k[1:]))
    return svc, rate * amount, float(optimize.brentq(lambda x: over(x) - 0.01, amount * 0.5, amount * 10))


@pytest.mark.parametrize("engine", [monte_carlo, closed], ids=["monte carlo", "closing"])
def test_a_driver_that_varies_scales_the_loss(engine):
    svc, mean, p99 = _loss_driver()
    total = engine(svc)
    # the mean rests on the 5% of years with the event: its standard error is about 0.8% with 400,000 years
    # (sqrt((exp(a^2)/p - 1)/n)); 4 standard errors. P99's is about 0.6% (measured): 2% is over 3.
    a = math.log(2.0) / Z90
    sampled = max(0.02, 4 * math.sqrt((math.exp(a * a) / 0.05 - 1) / TRIALS))
    assert total["p99"] == pytest.approx(p99, rel=0.02) and total["mean"] == pytest.approx(mean, rel=sampled)


@pytest.mark.parametrize("model", ["bernoulli", "poisson"])
def test_the_analytic_engine_scales_the_loss_by_a_varying_driver(model):
    # a fixed amount times a multiplier: at a few shock levels its percentiles would fall on steps (15% low)
    svc, mean, p99 = _loss_driver(model)
    total = analytic(svc)
    assert total["mean"] == pytest.approx(mean, rel=1e-4)
    assert total["p99"] == pytest.approx(p99, rel=0.01)


# -- 5. Correlations: a Gaussian copula of the annual losses -----------------------------------------------

@pytest.mark.parametrize("rho", [0.0, 0.6])
def test_two_correlated_rare_events(rho):
    p = 0.05
    z = stats.norm.ppf(1 - p)
    both = float(stats.multivariate_normal([0, 0], [[1, rho], [rho, 1]]).cdf([-z, -z]))  # upper orthant
    either = 2 * p - both
    svc, _ = portfolio(*((n, {"type": "bernoulli", "p": p}, {"dist": "fixed", "value": 1000}) for n in "AB"),
                       correlation=rho if rho else None)
    # the total is 0, 1000 or 2000; with rho = 0.6 both happen in 1.55% of the years, independently in 0.25%
    expected = {"p90": 0.0, "p95": 1000.0, "p99": 2000.0 if both > 0.01 else 1000.0,
                "tvar99": 2000.0 if both > 0.01 else (2000 * both + 1000 * (0.01 - both)) / 0.01}
    assert rho == 0 or 0.015 < both < 0.016
    for engine in (analytic, monte_carlo, closed):
        total = engine(svc)
        assert total["mean"] == pytest.approx(2 * p * 1000, rel=0.02 if engine is not analytic else 1e-4)
        assert total["prob_any_loss"] == pytest.approx(either, abs=0.002 if engine is not analytic else 1e-3)
        for key, value in expected.items():
            # with rho = 0, simulated TVaR rests on the 0.25% of the years with both: about 0.6% sampling error
            rel = 0.03 if key == "tvar99" and engine is not analytic else 0.01
            assert total[key] == pytest.approx(value, rel=rel, abs=1e-6), (engine.__name__, key)


# -- 6. The assessment methods -------------------------------------------------------------------------------

@pytest.mark.parametrize("model", ["poisson", "bernoulli"])
def test_iso_27005_levels(model):
    svc, _ = portfolio({"name": "R", "method": "iso27005",
                             "method_inputs": {"likelihood": 3, "consequence": 3, "frequency_model": model}})
    lb, ib = svc.scoring.likelihood_bands, svc.scoring.impact_bands
    chance = math.sqrt(lb[1] * lb[2])          # the middle (geometric) of the likelihood band 20-50%
    mu, sigma = lognormal(ib[1], ib[2])        # the consequence band 250,000 - 1,000,000 as P10-P90
    rate = -math.log(1 - chance) if model == "poisson" else chance
    total = analytic(svc)
    assert total["prob_any_loss"] == pytest.approx(chance, rel=1e-5)   # the same chance of at least one
    assert total["mean"] == pytest.approx(rate * math.exp(mu + sigma ** 2 / 2), rel=1e-4)


def _pert_moments(r, shape=4.0):
    lo, mode, hi = r["min"], r["mode"], r["max"]
    a = 1 + shape * (mode - lo) / (hi - lo)
    b = 1 + shape * (hi - mode) / (hi - lo)
    d = stats.beta(a, b, loc=lo, scale=hi - lo)
    return d.mean(), d.moment(2)


def test_fair():
    tef, vuln = {"min": 2, "mode": 5, "max": 12}, {"min": 0.1, "mode": 0.3, "max": 0.6}
    primary, secondary, p_sec = {"min": 1e4, "mode": 5e4, "max": 4e5}, {"min": 1e5, "mode": 2e5, "max": 1e6}, 0.25
    svc, _ = portfolio({"name": "R", "method": "fair", "method_inputs": {
        "tef": tef, "vulnerability": vuln, "primary_loss": primary,
        "secondary_probability": p_sec, "secondary_loss": secondary, "loss_tail": "pert"}})
    (t1, t2), (v1, v2) = _pert_moments(tef), _pert_moments(vuln)
    (x1, x2), (s1, s2) = _pert_moments(primary), _pert_moments(secondary)
    rate, rate_var = t1 * v1, t2 * v2 - (t1 * v1) ** 2           # TEF and vulnerability independent
    loss1 = x1 + p_sec * s1                                       # one event: primary, maybe secondary
    loss2 = x2 + 2 * p_sec * x1 * s1 + p_sec * s2
    mean = rate * loss1
    std = math.sqrt(rate * loss2 + rate_var * loss1 ** 2)        # a Poisson with an uncertain rate
    a, m = analytic(svc), monte_carlo(svc)
    assert a["mean"] == pytest.approx(mean, rel=1e-4) and m["mean"] == pytest.approx(mean, rel=0.01)
    assert a["std"] == pytest.approx(std, rel=1e-3) and m["std"] == pytest.approx(std, rel=0.02)


def test_fair_with_the_default_tail():
    """Version 3: a lognormal from the minimum, with its mode at the most likely value and its P95 at the maximum."""
    lo, mode, hi = 1e4, 5e4, 4e5
    rate = 1.5
    svc, _ = portfolio({"name": "R", "method": "fair", "method_inputs": {
        "tef": rate, "vulnerability": 1, "primary_loss": {"min": lo, "mode": mode, "max": hi}}})
    # ln((hi-lo)/(mode-lo)) = z*s + s^2, from the definitions of the mode and the P95
    z, gap = stats.norm.ppf(0.95), math.log((hi - lo) / (mode - lo))
    s = (-z + math.sqrt(z * z + 4 * gap)) / 2
    mu = math.log(mode - lo) + s * s
    m1, m2 = math.exp(mu + s * s / 2), math.exp(2 * mu + 2 * s * s)
    mean = rate * (lo + m1)
    std = math.sqrt(rate * (lo * lo + 2 * lo * m1 + m2))         # a compound Poisson: rate * E[X^2]
    a, m = analytic(svc), monte_carlo(svc)
    assert a["mean"] == pytest.approx(mean, rel=2e-3) and m["mean"] == pytest.approx(mean, rel=0.02)
    assert a["std"] == pytest.approx(std, rel=0.01)
    # the tail: a simulation of its own, straight from the definition (standard error of the P99 below 0.5%)
    rng = np.random.default_rng(2026)
    n = rng.poisson(rate, 1_000_000)
    year = np.bincount(np.repeat(np.arange(n.size), n), weights=lo + rng.lognormal(mu, s, n.sum()), minlength=n.size)
    assert a["p99"] == pytest.approx(np.percentile(year, 99), rel=0.02)


# -- 7. NIS2: how often one incident is significant ---------------------------------------------------------

def test_nis2_significant_incidents():
    rate, p10, p90, threshold = 3.0, 1e4, 1e6, 5e5
    mu, sigma = lognormal(p10, p90)
    svc, _ = portfolio(("R", {"type": "poisson", "rate": rate}, {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}))
    for r in svc.list_risks():
        svc.update_risk(r.id, category="cyber")   # NIS2 counts incidents of network and information systems
    share = stats.norm.sf((math.log(threshold) - mu) / sigma)    # an event's chance to cost more
    report = svc.significance_report(loss=threshold)["total"]
    error = 4 * math.sqrt(share * (1 - share) / 20_000)           # its share is from 20,000 drawn events
    assert report["expected_per_year"] == pytest.approx(rate * share, abs=rate * error)
    assert report["prob_at_least_one"] == pytest.approx(1 - math.exp(-rate * share), abs=rate * error)


# -- 8. Risk transfer: insurance with terms per event and per year ------------------------------------------

TOLERANCE = 0.005   # the analytic engine's promise for a percentile (compound.py)


def insured(svc, engine):
    """The report's insurance block (gross, recovered and net), from the analytic engine or Monte Carlo."""
    if engine == "analytic":
        return svc.simulation_report(engine="analytic")["insurance"]
    return svc.simulation_report(TRIALS, SEED, engine="monte_carlo")["insurance"]


def _compound_poisson_exponential(rate: float, scale: float):
    """The distribution function of a Poisson number of exponential losses (a gamma for each count)."""
    counts = np.arange(1, int(stats.poisson(rate).isf(1e-15)) + 2)
    weights = stats.poisson(rate).pmf(counts)

    def cdf(s: float) -> float:
        return float(math.exp(-rate) + np.dot(weights, stats.gamma.cdf(s, counts, scale=scale)))
    return cdf


@pytest.mark.parametrize("engine", ["analytic", "monte_carlo"])
def test_a_deductible_on_exponential_losses(engine):
    """
    Of an exponential loss X (mean m) above the deductible d the insurer pays X - d, which is exponential
    again (no memory), with probability e^(-d/m). So the recovered annual loss is a Poisson number (rate
    lambda e^(-d/m)) of exponential losses, and what is kept of each event is min(X, d), whose mean is
    m (1 - e^(-d/m)) and mean square 2 m^2 (1 - e^(-d/m) (1 + d/m)).
    """
    rate, m, d = 3.0, 100_000.0, 150_000.0
    svc, ids = portfolio(("R", {"type": "poisson", "rate": rate}, {"dist": "expon", "params": {"scale": m}}))
    svc.create_policy("Cover", ids, deductible=d, premium=10_000)
    block = insured(svc, engine)
    policy, total = block["policies"][0], block["total"]
    cdf = _compound_poisson_exponential(rate * math.exp(-d / m), m)
    sampled = engine == "monte_carlo"
    for q in (80, 90, 95, 99):
        exact = optimize.brentq(lambda s, q=q: cdf(s) - q / 100, 1.0, 1e8)
        assert policy["recovered"][f"p{q}"] == pytest.approx(exact, rel=0.02 if sampled else TOLERANCE), q
    kept_mean = rate * m * (1 - math.exp(-d / m))
    kept_square = 2 * m * m * (1 - math.exp(-d / m) * (1 + d / m))
    assert policy["recovered"]["mean"] == pytest.approx(rate * m * math.exp(-d / m), rel=0.01 if sampled else 1e-3)
    assert total["net"]["mean"] == pytest.approx(kept_mean, rel=0.01 if sampled else 1e-3)
    assert total["net"]["std"] == pytest.approx(math.sqrt(rate * kept_square), rel=0.01 if sampled else 2e-3)
    assert total["net_with_premium"]["mean"] == pytest.approx(total["net"]["mean"] + 10_000)
    assert total["gross"]["mean"] == pytest.approx(rate * m, rel=0.01 if sampled else 1e-6)


@pytest.mark.parametrize("engine", ["analytic", "monte_carlo"])
def test_a_layer_of_lognormal_losses(engine):
    """
    A layer L xs d of a lognormal loss: the insurer pays E[min(X, d + L)] - E[min(X, d)] per event, with
    the limited expected value E[min(X, u)] = e^(mu + s^2/2) N((ln u - mu - s^2) / s) + u (1 - N((ln u - mu) / s)).
    """
    rate, p10, p90, d, limit = 2.0, 2e4, 2e6, 1e5, 1e6
    mu, sigma = lognormal(p10, p90)

    def limited(u: float) -> float:
        return (math.exp(mu + sigma ** 2 / 2) * stats.norm.cdf((math.log(u) - mu - sigma ** 2) / sigma)
                + u * stats.norm.sf((math.log(u) - mu) / sigma))
    svc, ids = portfolio(("R", {"type": "poisson", "rate": rate}, {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}))
    svc.create_policy("Layer", ids, deductible=d, limit=limit)
    block = insured(svc, engine)
    recovered = rate * (limited(d + limit) - limited(d))
    sampled = engine == "monte_carlo"
    assert block["policies"][0]["recovered"]["mean"] == pytest.approx(recovered, rel=0.01 if sampled else 2e-3)
    # What is kept has the lognormal's heavy tail (its yearly standard deviation is below that of the whole loss,
    # sqrt(rate E[X^2])), and a risk's random numbers follow its random id: four standard errors, not a fixed 1%
    error = math.sqrt(rate * math.exp(2 * mu + 2 * sigma ** 2) / TRIALS)
    net = rate * math.exp(mu + sigma ** 2 / 2) - recovered
    assert block["total"]["net"]["mean"] == pytest.approx(net, abs=4 * error if sampled else 2e-3 * net)


@pytest.mark.parametrize("engine", ["analytic", "monte_carlo"])
def test_an_annual_deductible_and_limit_on_whole_numbers_of_events(engine):
    """
    A fixed loss of 100 per event and a Poisson number N of events: the insurer pays min(max(100 N - 150,
    0), 200) a year, i.e. 0, 0, 50, 150 and 200 for 0, 1, 2, 3 and 4 or more events.
    """
    svc, ids = portfolio(("R", {"type": "poisson", "rate": 2.0}, {"dist": "fixed", "value": 100}))
    svc.create_policy("Stop loss", ids, aggregate_deductible=150, aggregate_limit=200, premium=40)
    block = insured(svc, engine)
    n = np.arange(0, 60)
    pmf = POISSON.pmf(n)
    paid = np.clip(100 * n - 150, 0, 200)
    net = 100 * n - paid
    sampled = engine == "monte_carlo"
    recovered, kept = block["policies"][0]["recovered"], block["total"]["net"]
    assert recovered["mean"] == pytest.approx(float(paid @ pmf), rel=0.01 if sampled else 1e-9)
    assert kept["mean"] == pytest.approx(float(net @ pmf), rel=0.01 if sampled else 1e-9)
    assert recovered["prob_any_loss"] == pytest.approx(float(pmf[paid > 0].sum()), abs=0.005 if sampled else 1e-9)
    for q in PERCENTILES:
        order = np.argsort(net, kind="stable")
        at = order[np.searchsorted(np.cumsum(pmf[order]), q / 100 - 1e-12)]
        assert kept[f"p{q}"] == pytest.approx(float(net[at]), abs=1e-6), q
        order = np.argsort(paid, kind="stable")
        at = order[np.searchsorted(np.cumsum(pmf[order]), q / 100 - 1e-12)]
        assert recovered[f"p{q}"] == pytest.approx(float(paid[at]), abs=1e-6), q


@pytest.mark.parametrize("engine", ["analytic", "monte_carlo"])
def test_terms_per_event_and_per_year_together(engine):
    """
    Events of 40, 120 and 300 (probabilities 0.5, 0.3, 0.2), a Poisson number of them (rate 2), a
    deductible of 50 and a limit of 100 per event, then an annual deductible of 150 and limit of 200. Of
    each event the organisation keeps 40, 50 and 200 and the per-event terms recover 0, 70 and 100, so
    with independent Poisson numbers A, B and C of each kind the net is 40 A + 50 B + 200 C + g(70 B +
    100 C), where g(y) = y - min(max(y - 150, 0), 200): every year can be counted.
    """
    impact = {"dist": "mixture", "parts": [{"weight": w, "impact": {"dist": "fixed", "value": v}}
                                           for v, w in ((40, 0.5), (120, 0.3), (300, 0.2))]}
    svc, ids = portfolio(("R", {"type": "poisson", "rate": 2.0}, impact))
    svc.create_policy("Layer", ids, deductible=50, limit=100, aggregate_deductible=150, aggregate_limit=200)
    block = insured(svc, engine)
    assert block["engine"] == engine
    n = np.arange(0, 40)
    a, b, c = (stats.poisson(2.0 * share).pmf(n) for share in (0.5, 0.3, 0.2))
    A, B, C = np.meshgrid(n, n, n, indexing="ij")
    pmf = (a[:, None, None] * b[None, :, None] * c[None, None, :]).ravel()
    recovered = (70 * B + 100 * C).ravel()
    paid = np.clip(recovered - 150, 0, 200)
    net = (40 * A + 50 * B + 200 * C).ravel() + recovered - paid
    sampled = engine == "monte_carlo"
    kept, insurer = block["total"]["net"], block["policies"][0]["recovered"]
    assert kept["mean"] == pytest.approx(float(net @ pmf), rel=0.01 if sampled else 1e-6)
    assert insurer["mean"] == pytest.approx(float(paid @ pmf), rel=0.02 if sampled else 1e-6)
    assert kept["std"] == pytest.approx(float(np.sqrt((net - net @ pmf) ** 2 @ pmf)), rel=0.01 if sampled else 1e-6)
    order = np.argsort(net, kind="stable")
    cdf = np.cumsum(pmf[order])
    for q in PERCENTILES:
        if sampled:  # the losses are 10 apart: a sampled percentile is right where the exact cdf crosses q
            value, slack = kept[f"p{q}"], 5 * math.sqrt(q / 100 * (1 - q / 100) / TRIALS)
            assert float(pmf[net < value].sum()) <= q / 100 + slack, q
            assert float(pmf[net <= value].sum()) >= q / 100 - slack, q
            continue
        exact = float(net[order][np.searchsorted(cdf, q / 100 - 1e-12)])
        assert kept[f"p{q}"] == pytest.approx(exact, abs=1e-6), q


# -- Several outcomes of one event: a consequence in a share of the events only --------------------------------
@pytest.mark.parametrize("engine", ["analytic", "monte_carlo"])
def test_a_consequence_in_a_share_of_the_events(engine):
    """
    Ransomware a Poisson number of times a year (rate 2): every attack costs 100 to recover, 30% of them also
    leak data for 1000. Thinning splits the attacks into K ~ Poisson(0.6) with a leak and M ~ Poisson(1.4)
    without, independent, so the annual loss is exactly 1100 K + 100 M. As two separate risks (recovery and
    leak) the leaks would be counted as attacks of their own; here the frequency is counted once.
    """
    rate, share = 2.0, 0.3
    svc, _ = portfolio({"name": "Ransomware", "events": [{
        "name": "Attack", "frequency": {"type": "poisson", "rate": rate},
        "consequences": [{"name": "Recovery", "impact": {"dist": "fixed", "value": 100}},
                         {"name": "Data leak", "impact": {"dist": "fixed", "value": 1000}, "probability": share}]}]})
    total = analytic(svc) if engine == "analytic" else monte_carlo(svc)
    k, m = np.meshgrid(np.arange(40), np.arange(40), indexing="ij")
    pmf = (stats.poisson(rate * share).pmf(k) * stats.poisson(rate * (1 - share)).pmf(m)).ravel()
    loss = (1100 * k + 100 * m).ravel()
    mean = float(loss @ pmf)
    assert mean == pytest.approx(rate * (100 + share * 1000))
    sampled = engine == "monte_carlo"
    assert total["mean"] == pytest.approx(mean, rel=0.01 if sampled else 1e-9)
    assert total["std"] == pytest.approx(math.sqrt(float((loss - mean) ** 2 @ pmf)), rel=0.01 if sampled else 1e-6)
    order = np.argsort(loss, kind="stable")
    cumulative = np.cumsum(pmf[order])
    for q in PERCENTILES:
        exact = float(loss[order][np.searchsorted(cumulative, q / 100 - 1e-12)])
        assert total[f"p{q}"] == pytest.approx(exact, abs=1e-6 if not sampled else 101), q


@pytest.mark.parametrize("engine", ["analytic", "monte_carlo"])
def test_an_outage_in_a_share_of_the_events(engine):
    """
    A compromised supplier, a Poisson number of times a year (rate 2): every case costs 100, 40% of them also
    take the portal down for 3 hours at 1000 an hour. The cases with an outage are Poisson(0.8) and the others
    Poisson(1.2), independent, so the annual loss is exactly 3100 K + 100 M.
    """
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    supplier = svc.create_supplier("SaaS")
    svc.create_service(unit.id, "Portal", supplier_ids=[supplier.id], outage_cost_per_hour=1_000)
    svc.create_risk(unit.id, "Supplier compromised", {"type": "poisson", "rate": 2.0}, {"dist": "fixed", "value": 100},
                    supplier_ids=[supplier.id], outage_hours={"dist": "fixed", "value": 3}, outage_share=0.4)
    total = analytic(svc) if engine == "analytic" else monte_carlo(svc)
    k, m = np.meshgrid(np.arange(40), np.arange(40), indexing="ij")
    pmf = (stats.poisson(0.8).pmf(k) * stats.poisson(1.2).pmf(m)).ravel()
    loss = (3100 * k + 100 * m).ravel()
    mean = float(loss @ pmf)
    assert mean == pytest.approx(2 * (100 + 0.4 * 3000))
    sampled = engine == "monte_carlo"
    assert total["mean"] == pytest.approx(mean, rel=0.01 if sampled else 1e-9)
    assert total["std"] == pytest.approx(math.sqrt(float((loss - mean) ** 2 @ pmf)), rel=0.01 if sampled else 1e-6)
    order = np.argsort(loss, kind="stable")
    cumulative = np.cumsum(pmf[order])
    for q in PERCENTILES:
        exact = float(loss[order][np.searchsorted(cumulative, q / 100 - 1e-12)])
        assert total[f"p{q}"] == pytest.approx(exact, abs=1e-6 if not sampled else 101), q


@pytest.mark.parametrize("engine", ["analytic", "monte_carlo"])
def test_a_customer_s_annual_penalty_cap_over_two_risks(engine):
    """
    Two risks, each a Poisson number of outages a year (rate 1), each 4 hours long, take the customer's service
    down; the penalty is 100 an hour, at most 1000 a year. The outages are Poisson(2), the penalties 400 N, so the
    capped penalties are min(400 N, 1000): 0, 400, 800, then 1000.
    """
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    portal = svc.create_service(unit.id, "Portal")
    svc.create_customer("Customer", service_ids=[portal.id], penalty_per_hour=100, penalty_annual_cap=1_000)
    for name in ("A", "B"):
        svc.create_risk(unit.id, name, {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 0},
                        service_ids=[portal.id], outage_hours={"dist": "fixed", "value": 4})
    report = (svc.simulation_report(engine="analytic") if engine == "analytic"
              else svc.simulation_report(TRIALS, SEED, engine="monte_carlo"))
    row = report["consequences"]["customers"][0]
    n = np.arange(60)
    pmf = POISSON.pmf(n)
    gross, capped = 400 * n, np.minimum(400 * n, 1_000)
    sampled = engine == "monte_carlo"
    assert row["annual_cap"] == 1_000
    assert row["mean"] == pytest.approx(float(gross @ pmf), rel=0.01 if sampled else 1e-9)
    assert row["capped"]["mean"] == pytest.approx(float(capped @ pmf), rel=0.01 if sampled else 1e-8)
    assert row["capped"]["p99"] == pytest.approx(1_000) and row["p99"] > 1_000
    reduction = report["consequences"]["annual_caps"]["expected_reduction"]
    assert reduction == pytest.approx(float((gross - capped) @ pmf), rel=0.02 if sampled else 1e-8)
    total = report["total"]
    if sampled:   # the simulation takes the cap off the totals: they are the capped penalties
        assert report["consequences"]["annual_caps"]["totals_capped"]
        assert total["mean"] == pytest.approx(float(capped @ pmf), rel=0.01)
        assert total["p99"] == pytest.approx(1_000) and total["max"] <= 1_000 + 1e-6
        assert sum(r["mean"] for r in report["risks"]) == pytest.approx(total["mean"])
    else:   # the exact engine says its totals are an upper bound
        assert not report["consequences"]["annual_caps"]["totals_capped"]
        assert total["mean"] == pytest.approx(float(gross @ pmf), rel=1e-6)
