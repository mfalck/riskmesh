"""Exact tail contributions (domain/euler.py) and the standard errors of simulated figures."""

import numpy as np
import pytest

from riskmesh.domain import analytic, euler
from riskmesh.domain.compound import AccuracyError, add_up
from riskmesh.domain.risk_model import loss_statistics, sampling_errors


def _loss(events, p10, p90):
    """The annual loss of a risk with `events` a year (Poisson), each lognormal with this P10-P90."""
    return analytic.annual_loss(({"type": "poisson", "rate": events},
                                 {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}))


def test_one_risk_gets_the_whole_tvar():
    d = _loss(0.3, 1e6, 5e6)
    out = euler.contributions({"a": d}, 99)
    assert out["contributions"]["a"]["contribution"] == pytest.approx(d.tvar(0.99), rel=1e-9)
    assert out["tvar"] == pytest.approx(d.tvar(0.99))


def test_contributions_add_up_and_the_rare_large_risk_dominates():
    frequent = _loss(200, 1e4, 3e4)     # large expected loss, small events
    rare = _loss(0.02, 5e7, 2e8)        # smaller expected loss, huge events
    losses = {"frequent": frequent, "rare": rare}
    out = euler.contributions(losses, 99)
    c = {k: v["contribution"] for k, v in out["contributions"].items()}
    assert sum(c.values()) == pytest.approx(add_up(list(losses.values())).tvar(0.99), rel=1e-9)
    assert frequent.mean > rare.mean and c["rare"] > c["frequent"]
    assert all(v >= 0 for v in c.values())


def test_too_coarse_a_grid_is_refused():
    losses = {"a": _loss(0.3, 1e6, 5e6), "b": _loss(2, 1e5, 4e5)}
    with pytest.raises(AccuracyError):
        euler.contributions(losses, 99, points=8)


def test_bad_input():
    with pytest.raises(ValueError):
        euler.contributions({}, 99)
    with pytest.raises(ValueError):
        euler.contributions({"a": _loss(1, 1, 2)}, 100)


def test_standard_errors_match_the_spread_of_repeated_simulations():
    rng = np.random.default_rng(3)
    keys = ("mean", "p90", "p99", "tvar99")
    values, errors = [], []
    for _ in range(150):
        x = rng.lognormal(0, 1.5, 20_000) * (rng.random(20_000) < 0.3)
        s, e = loss_statistics(x), sampling_errors(x)
        values.append([s[k] for k in keys])
        errors.append([e[k] for k in keys])
    ratio = np.mean(errors, axis=0) / np.std(values, axis=0)
    assert np.all((ratio > 0.75) & (ratio < 1.3)), dict(zip(keys, ratio))


def test_too_few_years_give_no_standard_error_in_the_tail():
    e = sampling_errors(np.arange(2000.0))
    assert e["mean"] and e["p50"] and e["p90"]
    assert e["p99"] is None and e["tvar99"] is None
