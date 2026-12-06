"""The quantitative engine on its own."""

import numpy as np
import pytest

from riskmesh.domain import risk_model as m


@pytest.mark.parametrize("freq, impact", [
    ({"type": "poisson", "rate": 0.5}, {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6}),
    ({"type": "poisson", "rate": 2.0}, {"dist": "pert", "min": 5e3, "mode": 2.5e4, "max": 2.5e5}),
    ({"type": "bernoulli", "p": 0.2}, {"dist": "triangular", "min": 1, "mode": 5, "max": 10}),
    ({"type": "bernoulli", "p": 0.3}, {"dist": "gamma", "params": {"a": 2, "scale": 1000}}),
])
def test_simulated_mean_matches_analytic(freq, impact):
    losses = m.simulate_annual_loss(freq, impact, 200_000, np.random.default_rng(0))
    assert losses.mean() == pytest.approx(m.expected_annual_loss(freq, impact), rel=0.03)


def test_lognormal_from_p10_p90_hits_the_quantiles():
    d = m.build_impact_distribution({"dist": "lognorm_p10_p90", "p10": 100, "p90": 10_000})
    assert d.ppf(0.1) == pytest.approx(100) and d.ppf(0.9) == pytest.approx(10_000)


def test_bernoulli_has_at_most_one_event():
    counts = m.sample_frequency({"type": "bernoulli", "p": 0.5}, 10_000, np.random.default_rng(0))
    assert set(np.unique(counts)) <= {0, 1}


def test_tvar_is_at_least_var():
    losses = np.random.default_rng(0).lognormal(10, 1, 50_000)
    s = m.loss_statistics(losses)
    assert s["tvar99"] >= s["p99"] >= s["p90"] >= s["p50"]


def test_summarize_distribution_returns_plain_floats():
    out = m.summarize_distribution("norm", loc=0, scale=1)
    assert all(isinstance(out[k], float) for k in ("p10", "p50", "p90", "mean", "std", "skew", "kurtosis"))
    assert out["p90"] == pytest.approx(1.2816, abs=1e-3)


# -- stratified sampling ----------------------------------------------------------------------

def test_stratified_draws_take_each_slice_once_per_batch():
    edges = m.batch_edges(1000)
    assert len(edges) == 21 and edges[-1] == 1000
    u = m.stratified(edges, np.random.default_rng(1))
    for a, b in zip(edges[:-1], edges[1:]):
        assert sorted(np.floor(u[a:b] * (b - a)).astype(int)) == list(range(b - a))


def test_a_stratified_rare_risk_has_exactly_its_share_of_event_years():
    freq = {"type": "bernoulli", "p": 0.02}
    impact = {"dist": "lognorm_p10_p90", "p10": 1e5, "p90": 1e6}
    x = m.simulate_annual_loss(freq, impact, 10_000, np.random.default_rng(3), stratify=True)
    assert (x > 0).sum() == 200   # 10 in each batch of 500 years
    assert sum(m.simulate_annual_loss(freq, impact, 10_000, np.random.default_rng(s)).astype(bool).sum() != 200
               for s in range(5))   # plain draws vary


def test_stratified_simulations_are_more_precise_and_say_so():
    risks = {"a": {"id": "a", "name": "a", "business_unit_id": "u", "frequency": {"type": "poisson", "rate": 2},
                   "impact": {"dist": "lognorm_p10_p90", "p10": 1e5, "p90": 2e6}},
             "b": {"id": "b", "name": "b", "business_unit_id": "u", "frequency": {"type": "bernoulli", "p": 0.05},
                   "impact": {"dist": "lognorm_p10_p90", "p10": 1e6, "p90": 3e7}}}
    spread = {}
    for stratify in (False, True):
        p90 = [m.run_simulation(risks, {"u": {"name": "u"}}, 4_000, seed=s, stratify=stratify).report()["total"]["p90"]
               for s in range(30)]
        spread[stratify] = np.std(p90) / np.mean(p90)
    assert spread[True] < 0.75 * spread[False]
    report = m.run_simulation(risks, {"u": {"name": "u"}}, 10_000, seed=1).report()
    plain = m.sampling_errors(m.run_simulation(risks, {"u": {"name": "u"}}, 10_000, seed=1).total_losses())  # batches only
    assert all(report["total_std_errors"][k] >= plain[k] for k in ("p90", "p99", "tvar99"))
