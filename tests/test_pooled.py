"""Percentiles of all simulated years together: exact, with intervals that contain the true value."""

import numpy as np
import pytest
from scipy import optimize, stats

from riskmesh.domain import analytic, pooled, risk_model

PERCENTILES = (50, 80, 90, 95, 99)
STAGES = (10, 20, 50)


def lognormal(rng, n):
    return rng.lognormal(10, 2, n)


def coin(p, size=1e6):
    return lambda rng, n: np.where(rng.random(n) < p, size, 0.0)


def lattice(rng, n):
    return 1000.0 * rng.poisson(5, n)


def mixture(rng, n):
    """Small amounts, a flat part, and large ones: P90 is at the edge of the flat part."""
    return np.where(rng.random(n) < 0.1, 1e6 + rng.lognormal(10, 1, n), 1000.0 * rng.poisson(5, n))


def gains(rng, n):
    return rng.normal(0.2, 1.0, n) * np.where(rng.random(n) < 0.6, 1e5, 0.0)


KINDS = {"lognormal": lognormal, "p=0.5": coin(0.5), "p=0.2": coin(0.2), "p=0.1": coin(0.1), "p=0.01": coin(0.01),
         "lattice": lattice, "mixture": mixture, "gains": gains, "always the same": lambda rng, n: np.full(n, 7.0),
         "nothing": lambda rng, n: np.zeros(n)}


# -- exactly the value with the right rank ----------------------------------------------------------

@pytest.mark.parametrize("dependent", [False, True])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("blocks", [1, 10, 13, 50])
def test_the_figures_are_those_of_all_years_together(kind, blocks, dependent):
    rng = np.random.default_rng(5)
    pool, everything, size = pooled.Pool(PERCENTILES, STAGES, dependent), [], 2_000
    for _ in range(blocks):
        x = np.sort(KINDS[kind](rng, size))
        everything.append(x)
        pool.add(x)
    x = np.sort(np.concatenate(everything))
    for p in PERCENTILES:
        value = pool.percentile(p)
        # the definition itself: the smallest loss x with F(x) >= q (in whole numbers of years)
        assert value in x and 100 * np.count_nonzero(x <= value) >= p * len(x)
        assert 100 * np.count_nonzero(x < value) < p * len(x)
        r, s = pooled.interval_ranks(p, len(x), pool.level)
        binomial = (x[r - 1] if r >= 1 else None, x[s - 1] if s <= len(x) else None)
        low, high = pool.interval(p)
        if not dependent:
            assert (low, high) == binomial
        elif blocks > 1:  # never narrower than the binomial interval
            assert (low is None or low <= binomial[0]) and (high is None or high >= binomial[1])
    # TVaR: the average of exactly the worst 1% of the years
    tail = len(x) // 100
    assert pool.tvar(99) == pytest.approx(x[-tail:].mean(), rel=1e-12, abs=1e-9)
    assert pool.tvar(99) >= pool.percentile(99)
    assert pooled.exact(x, PERCENTILES) == {p: pool.percentile(p) for p in PERCENTILES}
    assert pooled.block_tvar(x, 99) == pytest.approx(pool.tvar(99), rel=1e-12, abs=1e-9)


def test_ranks_have_no_rounding_errors():
    for percent in range(1, 100):
        for years in (1, 7, 99, 100, 101, 6_000, 100_000, 4_999_999, 5_000_000):
            rank = pooled.rank_of(percent, years)
            assert 100 * rank >= percent * years and (rank == 1 or 100 * (rank - 1) < percent * years)


def test_memory_is_bounded():
    """50 blocks of 100,000: 5 million years, of which less than 1% is kept (and at most 45,000 at any time)."""
    rng = np.random.default_rng(1)
    pool, most = pooled.Pool(PERCENTILES, STAGES), 0
    for _ in range(50):
        pool.add(np.sort(rng.standard_normal(100_000)))
        most = max(most, pool.kept)
    assert most < 45_000 and pool.years == 5_000_000
    assert all(p.values.base is None and p.counts.base is None for b in pool.brackets.values() for p in b.parts)
    for p in PERCENTILES:
        low, high = pool.interval(p)
        assert low < stats.norm.ppf(p / 100) < high


def test_a_value_that_was_not_kept_is_never_guessed():
    """The later blocks are completely different, which independent years never are."""
    pool = pooled.Pool(PERCENTILES, STAGES)
    for block in range(10):
        pool.add(np.sort(np.random.default_rng(block).normal(0 if block < 5 else 100, 1, 10_000)))
    for p in (90, 99):
        with pytest.raises(pooled.PoolError, match=f"P{p} cannot be calculated"):
            pool.percentile(p)


def test_memory_is_bounded_for_correlated_risks_too():
    rng = np.random.default_rng(1)
    pool, most = pooled.Pool(PERCENTILES, STAGES, dependent=True), 0
    for _ in range(50):
        pool.add(np.sort(rng.standard_normal(100_000)))
        most = max(most, pool.kept)
    assert most < 150_000
    assert all(None not in pool.interval(p) for p in PERCENTILES)


def test_the_tests_of_the_blocks_against_all_years():
    """The limits from the blocks, calculated directly from all years (nothing left out)."""
    rng = np.random.default_rng(8)
    blocks = [np.sort(mixture(rng, 3_000)) for _ in range(10)]
    pool = pooled.Pool((50, 90), (10,), dependent=True)
    for x in blocks:
        pool.add(x)
    t = stats.t.ppf((1 + pooled.LEVEL) / 2, 9)
    amounts = np.unique(np.concatenate(blocks))
    share = np.array([np.searchsorted(x, amounts, side="right") / 3_000 for x in blocks])
    mean, error = share.mean(axis=0), share.std(axis=0, ddof=1) / 10 ** 0.5
    for p in (50, 90):
        low, high = pool.brackets[p].by_blocks(pooled.LEVEL)
        assert low == amounts[np.flatnonzero(mean + t * error >= p / 100)[0]]
        assert high == amounts[np.flatnonzero(mean - t * error < p / 100)[-1] + 1]


# -- how often an interval contains the true percentile ------------------------------------------------

def coverage(sample, true, level, years=4_000, blocks=5, repetitions=600, monkeypatch=None):
    monkeypatch.setattr(pooled, "LEVEL", level)
    hits = dict.fromkeys(true, 0)
    for seed in range(repetitions):
        rng = np.random.default_rng([99, seed])
        pool = pooled.Pool(tuple(true), (blocks,))
        for _ in range(blocks):
            pool.add(np.sort(sample(rng, years // blocks)))
        for p, value in true.items():
            low, high = pool.interval(p)
            hits[p] += (low is None or low <= value) and (high is None or value <= high)
    return {p: n / repetitions for p, n in hits.items()}


NEAR = [(p, d) for p in (0.5, 0.2, 0.1, 0.01) for d in (-0.01, 0.0, 0.01)]


@pytest.mark.parametrize("p, distance", NEAR)
def test_intervals_at_and_near_a_jump(p, distance, monkeypatch):
    """A 90% interval must contain the true percentile in at least 90% of the cases, at the jump as well."""
    chance = p * (1 + distance)
    percents = (50, 80, 90, 99)
    # the smallest x with P(loss <= x) >= q. Exactly at the jump it is 0
    true = {q: 0.0 if round(1 - chance, 12) >= q / 100 else 1e6 for q in percents}
    found = coverage(coin(chance), true, 0.90, monkeypatch=monkeypatch)
    for q, share in found.items():
        assert share >= 0.90 - 4 * np.sqrt(0.09 / 600), (q, share)


@pytest.mark.parametrize("kind", ["lognormal", "lattice", "mixture", "gains"])
def test_intervals_of_other_losses(kind, monkeypatch):
    """Continuous losses, where the interval is not only safe but also not much too wide."""
    percents = (50, 80, 90, 99)
    if kind == "lognormal":
        true = {q: float(stats.lognorm(2, scale=np.exp(10)).ppf(q / 100)) for q in percents}
    elif kind == "lattice":
        true = {q: 1000.0 * stats.poisson(5).ppf(q / 100) for q in percents}
    elif kind == "mixture":  # the small part is all of the first 90%
        true = {q: 1000.0 * stats.poisson(5).ppf(q / 90) for q in (50, 80)}
        true[99] = 1e6 + float(stats.lognorm(1, scale=np.exp(10)).ppf(0.9))
    else:
        def cdf(x):
            return 0.4 * (x >= 0) + 0.6 * stats.norm(2e4, 1e5).cdf(x)
        true = {q: 0.0 if cdf(-1e-9) < q / 100 <= cdf(0) else float(
            optimize.brentq(lambda x, q=q: cdf(x) - q / 100, -1e6, 1e6)) for q in percents}
    found = coverage(KINDS[kind], true, 0.90, monkeypatch=monkeypatch)
    for q, share in found.items():
        assert share >= 0.90 - 4 * np.sqrt(0.09 / 600), (q, share)
        if kind == "lognormal":
            assert share <= 0.96, (q, share)


def test_at_the_jump_the_interval_reaches_across_it():
    """With a chance of exactly 10%, P90 is on either side by chance: the interval must show both."""
    sides, across = set(), 0
    for seed in range(400):
        rng = np.random.default_rng(seed)
        pool = pooled.Pool((90,), (10,))
        for _ in range(10):
            pool.add(np.sort(coin(0.1)(rng, 1_000)))
        sides.add(pool.percentile(90))
        across += pool.interval(90) == (0.0, 1e6)
    assert sides == {0.0, 1e6} and across >= 396


def test_zero_is_only_certain_when_enough_years_are_zero():
    def interval(zeros, years=1_000_000):
        pool = pooled.Pool((90,), (1,))
        pool.add(np.concatenate([np.zeros(zeros), np.full(years - zeros, 1e6)]))
        return pool.percentile(90), pool.interval(90)

    assert interval(1_000_000) == (0.0, (0.0, 0.0))
    assert interval(905_000) == (0.0, (0.0, 0.0))
    assert interval(900_100) == (0.0, (0.0, 1e6))    # P90 is 0, but only just
    assert interval(899_900) == (1e6, (0.0, 1e6))
    assert interval(895_000) == (1e6, (1e6, 1e6))


def test_too_few_years_give_no_limit():
    pool = pooled.Pool((99,), (1,))
    pool.add(np.sort(np.random.default_rng(1).random(100)))
    low, high = pool.interval(99)
    assert low is not None and high is None
    assert pooled.t_limits(1.0, [1.0], 0.99) == (None, None)


# -- years that are not independent: correlations and drivers -----------------------------------------------

LOGNORMAL = {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6}
UNITS = {"u": {"name": "U", "parent_id": None}}


def simulated_coverage(risks, correlations, true, monkeypatch, level=0.90, repetitions=400, years=1_000, blocks=6):
    """The share of the repetitions whose interval contains the true value."""
    monkeypatch.setattr(pooled, "LEVEL", level)
    hits = dict.fromkeys(true, 0)
    for repetition in range(repetitions):
        pool = pooled.Pool(tuple(true), (blocks,), dependent=bool(correlations))
        for block in range(blocks):
            result = risk_model.run_simulation(risks, UNITS, years, seed=10_000 + repetition * blocks + block,
                                               correlations=correlations)
            pool.add(np.sort(result.total_losses()))
        for p, value in true.items():
            low, high = pool.interval(p)
            hits[p] += (low is None or low <= value) and (high is None or value <= high)
    return {p: n / repetitions for p, n in hits.items()}


@pytest.mark.parametrize("rho", [-0.9, -0.7, -0.3, 0.6])
def test_intervals_with_correlated_risks(rho, monkeypatch):
    """
    Two lognormal losses each year with a Gaussian copula. The reordering makes the years of a block
    dependent, so the intervals are checked against the exact percentiles of the sum. The binomial
    interval alone contained P50 in only 81% of the cases with -0.7, instead of 90%.
    """
    d = risk_model.build_impact_distribution(LOGNORMAL)
    z = np.linspace(-8, 8, 8_001)
    weight, first = stats.norm.pdf(z), d.ppf(stats.norm.cdf(z))

    def cdf(s):
        other = stats.norm.ppf(np.clip(d.cdf(s - first), 1e-300, 1 - 1e-16))
        inside = np.where(s > first, stats.norm.cdf((other - rho * z) / np.sqrt(1 - rho ** 2)), 0.0)
        return float(np.trapezoid(weight * inside, z) if hasattr(np, "trapezoid") else np.trapz(weight * inside, z))

    true = {p: optimize.brentq(lambda s, p=p: cdf(s) - p / 100, 1e2, 1e9, rtol=1e-10) for p in (50, 90, 99)}
    sure = {"type": "bernoulli", "p": 1.0}
    risks = {k: {"name": k, "business_unit_id": "u", "frequency": sure, "impact": LOGNORMAL} for k in "ab"}
    for p, share in simulated_coverage(risks, [("a", "b", rho)], true, monkeypatch).items():
        assert share >= 0.90 - 4 * np.sqrt(0.09 / 400), (p, share)


def test_intervals_with_a_shared_driver(monkeypatch):
    """Two Poisson risks with fixed losses and one driver: the number of events is a known mixture."""
    sigma = 0.6
    link = [{"id": "d", "sigma": sigma, "f": 1.0, "i": 0.0}]
    risks = {k: {"name": k, "business_unit_id": "u", "frequency": {"type": "poisson", "rate": 40.0},
                 "impact": {"dist": "fixed", "value": 1.0}, "drivers": link} for k in "ab"}
    nodes, weights = np.polynomial.hermite_e.hermegauss(120)
    rates = 80.0 * np.exp(sigma * nodes - sigma ** 2 / 2)
    k = np.arange(0, 3_000)
    cdf = (weights / weights.sum()) @ stats.poisson.cdf(k[None, :], rates[:, None])
    true = {p: float(k[np.searchsorted(cdf, p / 100)]) for p in (50, 80, 90, 99)}
    for p, share in simulated_coverage(risks, [], true, monkeypatch).items():
        assert share >= 0.90 - 4 * np.sqrt(0.09 / 400), (p, share)


@pytest.mark.parametrize("rho", [-0.5, 0.5])
def test_intervals_with_a_shared_driver_and_a_correlation(rho, monkeypatch):
    """
    One loss a year for each of two risks, lognormal, both scaled by the same driver, and correlated
    on top of it. Then the two logarithms are exactly bivariate normal, so the sum is known.
    """
    sigma, s, mu = 0.6, (np.log(1e6) - np.log(1e4)) / (2 * stats.norm.ppf(0.9)), np.log(1e5)
    link = [{"id": "d", "sigma": sigma, "f": 0.0, "i": 1.0}]
    sure = {"type": "bernoulli", "p": 1.0}
    risks = {k: {"name": k, "business_unit_id": "u", "frequency": sure, "impact": LOGNORMAL, "drivers": link}
             for k in "ab"}
    m, v, c = mu - sigma ** 2 / 2, sigma ** 2 + s ** 2, sigma ** 2 + rho * s ** 2
    a = np.linspace(m - 9 * np.sqrt(v), m + 9 * np.sqrt(v), 20_001)
    weight = stats.norm.pdf(a, m, np.sqrt(v))

    def cdf(t):
        rest = np.log(np.clip(t - np.exp(a), 1e-300, None))
        inside = np.where(np.exp(a) < t, stats.norm.cdf(rest, m + c / v * (a - m), np.sqrt(v - c * c / v)), 0.0)
        return float(np.trapezoid(weight * inside, a) if hasattr(np, "trapezoid") else np.trapz(weight * inside, a))

    true = {p: optimize.brentq(lambda t, p=p: cdf(t) - p / 100, 1e2, 1e10, rtol=1e-10) for p in (50, 90, 99)}
    # a correlation acts within strata of years with almost the same driver: it needs many years
    shares = simulated_coverage(risks, [("a", "b", rho)], true, monkeypatch, repetitions=200, years=50_000, blocks=4)
    for p, share in shares.items():
        assert share >= 0.90 - 4 * np.sqrt(0.09 / 200), (p, share)


# -- the same definition as the analytic engine ---------------------------------------------------------------

@pytest.mark.parametrize("specs", [
    [({"type": "bernoulli", "p": 0.15}, {"dist": "fixed", "value": 1e6}), ({"type": "poisson", "rate": 5}, {"dist": "fixed", "value": 1000})],
    [({"type": "poisson", "rate": 2}, LOGNORMAL)],
    [({"type": "bernoulli", "p": 0.3}, {"dist": "fixed", "value": 25_000.0})],
], ids=["flat part", "lognormal", "one amount"])
def test_the_analytic_engine_agrees(specs):
    exact = analytic.aggregate(specs)
    pool = pooled.Pool(PERCENTILES, (5,))
    for block in range(5):
        rng = np.random.default_rng(block)
        pool.add(np.sort(sum(risk_model.simulate_annual_loss(f, i, 100_000, rng) for f, i in specs)))
    for p in PERCENTILES:
        low, high = pool.interval(p)
        value = exact.quantile(p / 100)
        assert low * 0.995 - 1e-6 <= value <= high * 1.005 + 1e-6, p
    assert pool.tvar(99) == pytest.approx(exact.tvar(0.99), rel=0.06)


def test_tvar_counts_only_its_part_of_an_atom():
    """A chance of 0.4% of 1,000,000 and otherwise 1,000: the worst 1% is 0.4% and 0.6%."""
    x = np.sort(np.where(np.arange(100_000) < 400, 1e6, 1_000.0))
    pool = pooled.Pool((99,), (1,))
    pool.add(x)
    assert pool.percentile(99) == 1_000
    assert pool.tvar(99) == pytest.approx(0.4 * 1e6 + 0.6 * 1_000)
    assert pooled.block_tvar(x, 99) == pytest.approx(pool.tvar(99))


# -- looking several times -------------------------------------------------------------------------------------

def test_the_intervals_of_all_looks_hold_together():
    """
    At a jump (P90 with a chance of exactly 10%), the exact distribution of the years without a loss
    after 1, 2 and 5 million years: how often the interval misses at any of the looks. With the
    full 0.1% at each look it was 0.28%.
    """
    rng, n = np.random.default_rng(1), 1_000_000
    zeros, years, missed, once = np.zeros(n), 0, np.zeros(n, bool), 0.0
    level = pooled.Pool((90,), STAGES).level
    for more in (10, 10, 30):
        zeros += rng.binomial(more * 100_000, 0.9, n)
        years += more * 100_000
        r, s = pooled.interval_ranks(90, years, level)
        now = (zeros < r) | (zeros >= s)
        missed |= now
        once = max(once, now.mean())
    assert once < missed.mean() <= 0.001 + 4 * np.sqrt(0.001 / n)
    assert missed.mean() > 0.0007  # and not much wider than needed
