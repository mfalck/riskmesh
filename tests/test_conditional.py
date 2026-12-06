"""Drivers that vary from year to year, and correlations, without simulation (domain/conditional.py), against Monte Carlo."""

import numpy as np
import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import analytic, conditional, risk_model
from riskmesh.domain.compound import AccuracyError, add_up
from riskmesh.services.datasets import seed
from riskmesh.services.drivers import sigma_of


def risk(rid, rate, p10, p90, links=()):
    return {"id": rid, "name": rid, "business_unit_id": "u", "frequency": {"type": "poisson", "rate": rate},
            "impact": {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}, "drivers": list(links)}


def link(driver, uncertainty, f, i):
    return {"id": driver, "level": 1.0, "sigma": sigma_of(uncertainty), "f": f, "i": i}


STRONG = {"a": risk("a", 2, 1e5, 2e6, [link("x", 3, 1, 0.5)]), "b": risk("b", 0.3, 1e6, 3e7, [link("x", 3, 1, 1)]),
          "c": risk("c", 5, 1e4, 1e5, [link("x", 3, 0.5, 0)]), "d": risk("d", 0.1, 1e6, 1e7),
          "e": risk("e", 1, 1e5, 1e6, [link("y", 2, 1, 0)]), "f": risk("f", 0.5, 2e5, 4e6, [link("y", 2, 0, 1)])}


@pytest.fixture(scope="module")
def simulated():
    return risk_model.run_simulation(STRONG, {"u": {"name": "u"}}, n_trials=300_000, seed=11, residual=True)


def test_without_varying_drivers_nothing_changes():
    risks = {"a": risk("a", 1, 1e4, 1e6), "b": risk("b", 0.2, 1e5, 1e7, [link("x", 1, 1, 1)])}  # 1: no variation
    joint = conditional.Joint(risks)
    assert joint.groups == []
    plain = add_up([analytic.annual_loss(analytic._specs(r, True)) for r in risks.values()])
    assert joint.total(risks).quantile(0.99) == plain.quantile(0.99)


def test_groups_join_drivers_that_share_a_risk():
    risks = {"a": risk("a", 1, 1e4, 1e5, [link("x", 2, 1, 0), link("y", 2, 1, 0)]),
             "b": risk("b", 1, 1e4, 1e5, [link("y", 2, 1, 0)]), "c": risk("c", 1, 1e4, 1e5, [link("z", 2, 1, 0)])}
    assert sorted(conditional.driver_groups(risks)) == [(["x", "y"], ["a", "b"]), (["z"], ["c"])]


def test_the_mean_is_kept_and_the_tail_is_heavier():
    joint = conditional.Joint(STRONG)
    total = joint.total(STRONG)
    plain = add_up([analytic.annual_loss(analytic._specs(r, True)) for r in STRONG.values()])
    assert total.mean == pytest.approx(plain.mean, rel=1e-3)   # the multipliers average 1
    assert total.tvar(0.99) > 1.2 * plain.tvar(0.99)           # bad years come together


def test_agrees_with_monte_carlo(simulated):
    total = conditional.Joint(STRONG).total(STRONG)
    x = simulated.total_losses()
    stats, errors = risk_model.loss_statistics(x), risk_model.sampling_errors(x)
    for key, value in (("mean", total.mean), ("p50", total.quantile(0.5)), ("p90", total.quantile(0.9)),
                       ("p99", total.quantile(0.99)), ("tvar99", total.tvar(0.99))):
        assert abs(value - stats[key]) < 4 * errors[key] + 0.005 * stats[key], key


def test_tail_contributions_agree_with_monte_carlo(simulated):
    exact = conditional.Joint(STRONG).tail_contributions(STRONG, 99)
    assert sum(c["contribution"] for c in exact["contributions"].values()) == pytest.approx(exact["tvar"])
    mc = risk_model.tail_contributions(simulated.risk_losses, 99)
    for k, c in exact["contributions"].items():
        m = mc["contributions"][k]
        assert abs(c["contribution"] - m["contribution"]) < 4 * m["std_error"] + 0.01 * m["contribution"], k


def test_too_many_drivers_together_are_refused():
    links = [link(d, 2, 1, 0) for d in "wxyz"]   # 4 drivers in one group: too many points
    with pytest.raises(AccuracyError, match="4 drivers"):
        conditional.Joint({"a": risk("a", 1, 1e4, 1e5, links)})


def test_the_service_uses_it_when_only_drivers_vary():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    seed(svc, "demo")
    assert svc.engine_for("reports")[0] == "monte_carlo"   # the demo's correlations are too strong a chain
    for c in svc.list_correlations():
        svc.delete_correlation(c.id)
    engine, note, vary = svc.engine_for("reports")
    assert (engine, vary) == ("analytic", True) and "drivers' variation" in note
    engine, note, vary = svc.engine_for("interactive")   # browsing stays fast: the variation left out
    assert (engine, vary) == ("analytic", False) and "left out" in note
    report = svc.run_analysis("single", "analytic", vary_drivers=True)
    assert report["drivers"]["variation_applied"] and report["drivers"]["groups"]
    plain = svc.run_analysis("single", "analytic")
    assert not plain["drivers"]["variation_applied"] and plain["run"]["number"] != report["run"]["number"]
    assert report["total"]["mean"] == pytest.approx(plain["total"]["mean"], rel=1e-3)
    tail = svc.tail_contributions(level=99)
    assert tail["engine"] == "analytic" and tail["vary_drivers"] and tail["note"].startswith("Exact, with")
    assert np.isclose(sum(r["contribution"] for r in tail["risks"]), tail["tvar"])


PAIR = {"a": risk("a", 2, 1e5, 2e6), "b": risk("b", 0.3, 1e6, 3e7), "c": risk("c", 5, 1e4, 1e5)}
CORRELATED = [("a", "b", 0.6)]


@pytest.fixture(scope="module")
def simulated_pair():
    return risk_model.run_simulation(PAIR, {"u": {"name": "u"}}, n_trials=300_000, seed=11, residual=True,
                                     correlations=CORRELATED)


def test_a_pair_is_one_factor():
    b = conditional.loadings(["a", "b"], [("a", "b", -0.36)])
    assert b.shape == (2, 1) and (b @ b.T)[0, 1] == pytest.approx(-0.36, abs=1e-6)
    assert (b ** 2).ravel() == pytest.approx([0.36, 0.36], abs=1e-6)


def test_correlations_keep_each_risk_and_the_mean_and_make_the_tail_heavier():
    joint = conditional.Joint(PAIR, True, CORRELATED)
    assert joint.describe_correlations() == [{"risk_count": 2, "factors": 1, "points": len(joint.components[0].weights)}]
    plain = conditional.Joint(PAIR)
    assert joint.annual_loss("a").quantile(0.99) == plain.annual_loss("a").quantile(0.99)
    total, independent = joint.total(PAIR), plain.total(PAIR)
    assert total.mean == pytest.approx(independent.mean, rel=1e-4)
    assert total.quantile(0.99) > 1.03 * independent.quantile(0.99)
    assert not conditional.Joint(PAIR, True, [("a", "b", 0.0)]).dependent   # a coefficient of 0 is no dependence


def test_correlations_agree_with_monte_carlo(simulated_pair):
    total = conditional.Joint(PAIR, True, CORRELATED).total(PAIR)
    x = simulated_pair.total_losses()
    stats, errors = risk_model.loss_statistics(x), risk_model.sampling_errors(x)
    for key, value in (("mean", total.mean), ("p90", total.quantile(0.9)), ("p99", total.quantile(0.99)),
                       ("tvar99", total.tvar(0.99))):
        assert abs(value - stats[key]) < 4 * errors[key] + 0.005 * stats[key], key


def test_tail_contributions_with_correlations_agree_with_monte_carlo(simulated_pair):
    exact = conditional.Joint(PAIR, True, CORRELATED).tail_contributions(PAIR, 99)
    assert sum(c["contribution"] for c in exact["contributions"].values()) == pytest.approx(exact["tvar"])
    mc = risk_model.tail_contributions(simulated_pair.risk_losses, 99)
    for k, c in exact["contributions"].items():
        m = mc["contributions"][k]
        assert abs(c["contribution"] - m["contribution"]) < 4 * m["std_error"] + 0.01 * m["contribution"], k


def test_correlations_and_drivers_together():
    risks = {"a": risk("a", 2, 1e5, 2e6, [link("x", 3, 1, 0.5)]), "b": risk("b", 0.3, 1e6, 3e7, [link("y", 2, 1, 1)]),
             "c": risk("c", 5, 1e4, 1e5, [link("x", 3, 0.5, 0)])}
    joint = conditional.Joint(risks, True, [("a", "b", 0.5)])
    assert len(joint.components) == 1 and len(joint.components[0].groups) == 2   # x and y act together now
    without = conditional.Joint(risks)
    assert joint.total(risks).mean == pytest.approx(without.total(risks).mean, rel=1e-4)
    assert joint.total(risks).tvar(0.99) > without.total(risks).tvar(0.99)
    assert joint.total(["a", "c"]).quantile(0.99) == without.total(["a", "c"]).quantile(0.99)   # b left out


def test_correlations_that_need_too_many_points_are_refused():
    chain = {k: risk(k, 1, 1e5, 1e6) for k in "abcd"}   # strong, and not one factor: 3 with 12 points each
    with pytest.raises(AccuracyError, match="correlated too strongly"):
        conditional.Joint(chain, True, [("a", "b", 0.4), ("c", "a", 0.5), ("c", "d", 0.3)])


def test_the_service_includes_a_correlation_exactly():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    seed(svc, "demo")
    pairs = svc.list_correlations()
    for c in pairs[1:]:
        svc.delete_correlation(c.id)
    engine, note, vary = svc.engine_for("reports")
    assert (engine, vary) == ("analytic", True) and "the correlations" in note
    report = svc.run_analysis("single", "analytic", vary_drivers=True)
    corr = report["correlation"]
    assert corr["applied"] and corr["groups"][0]["factors"] == 1 and not corr["adjusted"]
    assert corr["pairs"][0]["coefficient"] == pairs[0].coefficient and 0 < corr["pairs"][0]["achieved"] < 1
    tail = svc.tail_contributions(level=99)
    assert tail["engine"] == "analytic" and "the correlations" in tail["note"]
