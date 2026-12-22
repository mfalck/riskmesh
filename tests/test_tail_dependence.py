"""
Tail dependence: the t-copula and tail stress of the correlations (domain/dependence.py and
domain/conditional.py), checked against known answers and the engines against each other.

The known answers use two risks with at most one event a year (Bernoulli, probability p) and a
fixed loss L. A risk has its event in exactly its worst p of the years, so both have it in a year
exactly when both are beyond their 1 - p quantile under the copula: P(total = 2L) is the copula's
joint exceedance at 1 - p, which has a closed form (bivariate normal, Owen's T) or a single
integral (bivariate t, over the chi-squared scale).
"""

import math

import numpy as np
import pytest
from scipy import integrate, stats

from riskmesh.domain import analytic, conditional, dependence, risk_model
from riskmesh.domain.dependence import GAUSSIAN, STRESSED_YEARS, Copula
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import AnalysisRun
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

P = 0.05
LOSS = 1_000_000
RHO = 0.5
BERNOULLI = {"type": "bernoulli", "p": P}
FIXED = {"dist": "fixed", "value": LOSS}
WIDE = {"dist": "lognorm_p10_p90", "p10": 20_000, "p90": 1_000_000}


def two(freq=BERNOULLI, impact=FIXED):
    return {rid: {"id": rid, "name": rid, "business_unit_id": None, "frequency": freq, "impact": impact}
            for rid in ("a", "b")}


def joint_normal(r: float, q: float) -> float:
    """P(X > c, Y > c) for the bivariate normal with correlation r, c its q quantile (by direct integration)."""
    c = stats.norm.ppf(q)
    s = math.sqrt(1 - r * r)
    value, _ = integrate.quad(lambda x: stats.norm.pdf(x) * stats.norm.sf((c - r * x) / s), c, np.inf,
                              epsabs=1e-14, epsrel=1e-11)
    return float(value)


def joint_t(r: float, q: float, nu: float) -> float:
    """The same for the bivariate t: the normal's, integrated over the chi-squared scale (double integral)."""
    c = stats.t.ppf(q, nu)
    s = math.sqrt(1 - r * r)

    def at(w: float) -> float:
        h = c * math.sqrt(w / nu)
        inner, _ = integrate.quad(lambda x: stats.norm.pdf(x) * stats.norm.sf((h - r * x) / s), h, np.inf,
                                  epsabs=1e-14, epsrel=1e-11)
        return inner * stats.chi2.pdf(w, nu)
    value, _ = integrate.quad(at, 0, np.inf, epsabs=1e-13, epsrel=1e-9, limit=200)
    return float(value)


def both_exact(copula: Copula) -> float:
    """P(total = 2L) for the two Bernoulli risks with correlation RHO under the copula."""
    def one(r: float) -> float:
        return joint_t(r, 1 - P, copula.nu) if copula.t else joint_normal(r, 1 - P)
    if not copula.tail_stress:
        return one(RHO)
    return (1 - STRESSED_YEARS) * one(RHO) + STRESSED_YEARS * one(RHO + copula.tail_stress * (1 - RHO))


def prob_at(dist, x: float) -> float:
    return float(dist.pmf[np.isclose(dist.x, x, rtol=1e-6)].sum())


COPULAS = [Copula.make("t", 4), Copula.make("t", 10), Copula.make("gaussian", None, 0.5),
           Copula.make("t", 4, 0.5)]


# -- the choice ------------------------------------------------------------------------------------

def test_the_copula_is_checked_and_gaussian_without_stress_is_the_default():
    assert GAUSSIAN.is_default and Copula.make() == GAUSSIAN and Copula.from_dict(None) == GAUSSIAN
    assert Copula.make("normal") == GAUSSIAN
    t = Copula.make("t")
    assert t.t and t.nu == dependence.DEFAULT_DEGREES_OF_FREEDOM and not t.is_default
    assert Copula.from_dict(t.as_dict()) == t
    assert Copula.make("gaussian", 7).degrees_of_freedom is None   # only the t-copula has them
    assert not Copula.make("gaussian", None, 0.2).is_default
    for bad in ({"kind": "clayton"}, {"kind": "t", "degrees_of_freedom": 1}, {"kind": "t", "degrees_of_freedom": 500},
                {"tail_stress": -0.1}, {"tail_stress": 1.5}):
        with pytest.raises(ValidationError):
            Copula.make(**bad)
    assert Copula.make("t", 4, 0.25).name() == ("t-copula with 4 degrees of freedom, correlations stressed 25% of "
                                                 "the way towards 1 in 10% of the years")


def test_stress_moves_the_whole_group_towards_one_and_stays_a_valid_matrix():
    pairs = [("a", "b", 0.9), ("b", "c", 0.9)]   # a~c is 0: together with these not a valid set when stressed alone
    stressed = Copula.make("gaussian", None, 0.5).stressed(pairs)
    got = {(a, b): r for a, b, r in stressed}
    target, _ = dependence.correlation_matrix(["a", "b", "c"], pairs)
    assert set(got) == {("a", "b"), ("a", "c"), ("b", "c")}
    assert got[("a", "c")] == pytest.approx(target[0, 2] + 0.5 * (1 - target[0, 2]))
    _, adjusted = dependence.correlation_matrix(["a", "b", "c"], stressed)
    assert not adjusted
    assert Copula.make("gaussian", None, 0.5).stressed([("x", "y", 0.2), ("p", "q", 0.4)]) == [
        ("p", "q", pytest.approx(0.7)), ("x", "y", pytest.approx(0.6))]   # separate groups stay separate


# -- known answers -----------------------------------------------------------------------------------

@pytest.mark.parametrize("copula", [GAUSSIAN, *COPULAS], ids=lambda c: c.name())
def test_the_exact_engine_gives_the_copulas_joint_tail(copula):
    joint = conditional.Joint(two(), True, [("a", "b", RHO)], copula)
    total = joint.total(["a", "b"])
    assert total.mean == pytest.approx(2 * P * LOSS, rel=2e-3)   # as accurate as the quadrature (see conditional.py)
    assert joint.annual_loss("a").mean == pytest.approx(P * LOSS, rel=1e-12)
    assert prob_at(total, 2 * LOSS) == pytest.approx(both_exact(copula), rel=0.02)


@pytest.mark.parametrize("copula", [GAUSSIAN, *COPULAS], ids=lambda c: c.name())
def test_monte_carlo_gives_the_copulas_joint_tail(copula):
    result = risk_model.run_simulation(two(), {}, 400_000, 11, True, [("a", "b", RHO)], copula=copula)
    a, b = result.risk_losses["a"], result.risk_losses["b"]
    assert (a > 0).mean() == pytest.approx(P, abs=1e-6)   # stratified: exactly its own years
    both = float(((a > 0) & (b > 0)).mean())
    exact = both_exact(copula)
    assert both == pytest.approx(exact, rel=4 * math.sqrt(exact * 400_000) / (exact * 400_000) + 0.01)


def test_the_t_copula_and_stress_put_more_of_the_worst_years_together():
    gaussian = both_exact(GAUSSIAN)
    t4, t10 = both_exact(Copula.make("t", 4)), both_exact(Copula.make("t", 10))
    assert t4 > t10 > gaussian
    assert both_exact(Copula.make("gaussian", None, 0.5)) > gaussian
    assert both_exact(Copula.make("t", 4, 0.5)) > t4
    # the t-copula's tail dependence coefficient: the share of one risk's worst years the other shares, far out
    lam = 2 * stats.t.cdf(-math.sqrt(5 * (1 - RHO) / (1 + RHO)), 5)
    assert joint_t(RHO, 0.9999, 4) / 0.0001 == pytest.approx(lam, rel=0.15)
    assert joint_normal(RHO, 0.9999) / 0.0001 < lam / 2


def test_a_risk_alone_and_a_risk_without_correlations_keep_their_losses():
    risks = {**two(impact=WIDE), "c": {"id": "c", "name": "c", "business_unit_id": None,
                                       "frequency": {"type": "poisson", "rate": 0.5}, "impact": WIDE}}
    pairs = [("a", "b", RHO)]
    plain = risk_model.run_simulation(risks, {}, 20_000, 3, True, pairs)
    for copula in COPULAS:
        joint = conditional.Joint(risks, True, pairs, copula)
        base = conditional.Joint(risks, True, pairs)
        for rid in risks:
            assert joint.annual_loss(rid).statistics((50, 99)) == base.annual_loss(rid).statistics((50, 99))
        sim = risk_model.run_simulation(risks, {}, 20_000, 3, True, pairs, copula=copula)
        for rid in risks:   # the same losses, reordered; an uncorrelated risk is not even reordered
            assert np.array_equal(np.sort(sim.risk_losses[rid]), np.sort(plain.risk_losses[rid]))
        assert np.array_equal(sim.risk_losses["c"], plain.risk_losses["c"])


def test_the_gaussian_copula_draws_exactly_as_before():
    risks = two(impact=WIDE)
    before = risk_model.run_simulation(risks, {}, 20_000, 5, True, [("a", "b", RHO)])
    after = risk_model.run_simulation(risks, {}, 20_000, 5, True, [("a", "b", RHO)], copula=GAUSSIAN)
    for rid in risks:
        assert np.array_equal(before.risk_losses[rid], after.risk_losses[rid])
    assert "copula" not in before.report()["correlation"]
    exact = analytic.analyse(risks, {}, vary_drivers=True, correlations=[("a", "b", RHO)])
    assert "copula" not in exact["correlation"]


# -- the engines against each other ------------------------------------------------------------------

@pytest.mark.parametrize("copula", [COPULAS[0], COPULAS[2]], ids=lambda c: c.name())
def test_the_engines_agree_on_the_total_with_tail_dependence(copula):
    risks = {f"r{i}": {"id": f"r{i}", "name": f"R{i}", "business_unit_id": "u",
                       "frequency": {"type": "poisson", "rate": 0.5}, "impact": WIDE} for i in range(3)}
    pairs = [("r0", "r1", 0.5), ("r1", "r2", 0.4)]
    units = {"u": {"id": "u", "name": "U", "parent_id": None}}
    exact = analytic.analyse(risks, units, vary_drivers=True, correlations=pairs, copula=copula)
    assert exact["correlation"]["copula"]["copula"] == copula.kind
    assert copula.name() in exact["correlation"]["note"]
    sim = risk_model.run_simulation(risks, units, 300_000, 9, True, pairs, copula=copula).report()
    assert sim["correlation"]["copula"]["name"] == copula.name()
    for key, tolerance in (("mean", 0.01), ("p90", 0.02), ("p99", 0.03), ("tvar99", 0.04)):
        assert sim["total"][key] == pytest.approx(exact["total"][key], rel=tolerance), key
    gaussian = analytic.analyse(risks, units, vary_drivers=True, correlations=pairs)
    assert exact["total"]["tvar99"] > gaussian["total"]["tvar99"]
    assert exact["total"]["mean"] == pytest.approx(gaussian["total"]["mean"], rel=1e-3)


def test_with_drivers_the_exact_engine_still_agrees():
    driven = {rid: {**r, "drivers": [{"id": "d", "sigma": 0.4, "f": 1.0}]} for rid, r in two(impact=WIDE).items()}
    driven["c"] = {"id": "c", "name": "c", "business_unit_id": None, "frequency": {"type": "poisson", "rate": 0.3},
                   "impact": WIDE, "drivers": [{"id": "d", "sigma": 0.4, "f": 1.0}]}
    copula = Copula.make("t", 4)
    exact = conditional.Joint(driven, True, [("a", "b", RHO)], copula).total(driven).statistics((99,))
    sim = risk_model.run_simulation(driven, {}, 300_000, 4, True, [("a", "b", RHO)], copula=copula).report()
    assert sim["total"]["p99"] == pytest.approx(exact["p99"], rel=0.03)
    assert sim["total"]["mean"] == pytest.approx(exact["mean"], rel=0.01)


def test_what_the_exact_engine_cannot_integrate_raises_so_it_is_simulated():
    risks = {f"r{i}": {"id": f"r{i}", "name": f"R{i}", "business_unit_id": None,
                       "frequency": {"type": "poisson", "rate": 0.5}, "impact": WIDE} for i in range(3)}
    pairs = [("r0", "r1", 0.5), ("r1", "r2", 0.4)]
    with pytest.raises(analytic.AccuracyError, match="tail dependence"):
        conditional.Joint(risks, True, pairs, Copula.make("t", 4, 0.5))


# -- the service, the run register, the bounds and the model card --------------------------------------

def make_service(rho=RHO):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    a = svc.create_risk(unit.id, "Ransomware", frequency=BERNOULLI, impact=FIXED)
    b = svc.create_risk(unit.id, "Cloud outage", frequency=BERNOULLI, impact=FIXED)
    svc.create_correlation(a.id, b.id, rho)
    return svc


def test_the_service_uses_the_chosen_copula_and_runs_keep_theirs():
    svc = make_service()
    assert svc.copula_info()["default"] and svc.copula_info()["copula"] == "gaussian"
    gaussian = svc.run_analysis(mode="single", engine="monte_carlo", n_trials=20_000, seed=1)
    assert "copula" not in gaussian["run"].get("params", {}) and "copula" not in gaussian["correlation"]
    info = svc.set_copula("t", 4)
    assert info["name"] == "t-copula with 4 degrees of freedom"
    t = svc.run_analysis(mode="single", engine="monte_carlo", n_trials=20_000, seed=1)
    assert not t["run"]["cached"] and t["run"]["fingerprint"] != gaussian["run"]["fingerprint"]
    assert t["correlation"]["copula"]["degrees_of_freedom"] == 4
    assert t["total"]["p99"] >= gaussian["total"]["p99"]
    again = svc.run_analysis(mode="single", engine="monte_carlo", n_trials=20_000, seed=1)
    assert again["run"]["cached"]
    reproduced = svc.reproduce_run(again["run"]["id"])
    svc.set_copula()   # back to the default: the Gaussian run is found again, and the t run still reproduces
    assert svc.run_analysis(mode="single", engine="monte_carlo", n_trials=20_000, seed=1)["run"]["cached"]
    assert reproduced["reproducible"] and svc.reproduce_run(again["run"]["id"])["reproducible"]
    with pytest.raises(ValidationError):
        svc.set_copula("t", 1)


def test_the_full_calculation_is_exact_with_the_t_copula_and_says_so():
    svc = make_service()
    svc.set_copula("t", 4)
    engine, note, vary = svc.engine_for("reports", full=True)
    assert (engine, vary) == ("analytic", True) and "t-copula with 4 degrees of freedom" in note
    report = svc.simulation_report(engine="analytic", vary_drivers=True)
    assert report["correlation"]["copula"]["copula"] == "t"
    assert report["total"]["mean"] == pytest.approx(2 * P * LOSS, rel=2e-3)


def test_where_the_exact_engine_cannot_it_simulates_with_a_note():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    ids = [svc.create_risk(unit.id, f"R{i}", frequency={"type": "poisson", "rate": 0.5}, impact=WIDE).id
           for i in range(3)]
    svc.create_correlation(ids[0], ids[1], 0.5)
    svc.create_correlation(ids[1], ids[2], 0.4)
    svc.set_copula("t", 4, 0.5)
    engine, note, _ = svc.engine_for("reports", full=True)
    assert engine == "monte_carlo"
    assert "Simulated" in note and "cannot integrate out" in note and "tail dependence" in note


def test_bounds_and_model_card_name_the_copula():
    svc = make_service()
    svc.set_copula("t", 4)
    result = svc.dependence_bounds(n_trials=20_000, seeds=(1, 2))
    assert result["copula"]["name"] == "t-copula with 4 degrees of freedom"
    assert any("t-copula with 4 degrees of freedom" in n for n in result["notes"])
    assert result["rows"]["modelled"]["source"] == "exact"
    card = svc.model_card()
    assert card["method"]["copula"]["copula"] == "t" and card["method"]["copula"]["applies"]
    assert "- Copula of the correlations: t-copula with 4 degrees of freedom." in card["markdown"]
    assert any("t-copula" in c for c in card["conditions"]["cautions"])
    svc.set_copula()
    card = svc.model_card()
    assert "- Copula of the correlations: Gaussian copula." in card["markdown"]
    assert not any("t-copula" in c for c in card["conditions"]["cautions"])


def test_a_closing_records_a_copula_other_than_the_default():
    svc = make_service()
    before = svc.closing_params()
    assert "copula" not in before
    svc.set_copula("t", 4)
    assert svc.closing_params()["copula"]["copula"] == "t"
    assert svc.analysis_fingerprint(svc.closing_params()) != svc.analysis_fingerprint(before)


def test_the_t_scores_have_their_ends_in_every_scipy():
    """scipy 1.15 gives nan at 1, 1.18 gives +inf at 0: neither may reach the figures."""
    for nu in (2.0, 4.0, 10.0, 100.0):
        got = conditional._t_scores(np.array([0.0, 1e-300, 0.05, 0.5, 0.95, 1.0]), nu)
        assert got[0] == got[1] == -np.inf and got[-1] == np.inf
        assert got[2] == pytest.approx(-got[4]) and got[3] == pytest.approx(0.0, abs=1e-12)


def test_a_choice_made_during_a_calculation_does_not_reach_it(monkeypatch):
    """The API's requests share the service: a result must never be stored under another copula than its own."""
    svc = make_service()
    svc.set_copula("t", 4)
    want = svc.run_analysis(mode="single", engine="monte_carlo", n_trials=5_000, seed=1, use_cache=False)
    other = make_service()
    other.set_copula("t", 4)

    def meanwhile(*args, **kwargs):
        other.set_copula()   # another request chooses the default just before the years are drawn
        return RiskService.simulate(other, *args, **kwargs)
    monkeypatch.setattr(other, "simulate", meanwhile)
    got = other.run_analysis(mode="single", engine="monte_carlo", n_trials=5_000, seed=1)
    assert got["correlation"]["copula"] == want["correlation"]["copula"]
    assert other.copula == GAUSSIAN
    stored = other.repo.list(AnalysisRun)[0]
    assert stored.params["copula"]["copula"] == "t"


def test_a_closing_run_is_reproduced_with_its_own_copula(monkeypatch):
    from riskmesh.domain import closing
    monkeypatch.setattr(closing, "BLOCK_YEARS", 2_000)
    monkeypatch.setattr(closing, "STAGES", (2,))
    monkeypatch.setattr(closing, "CONTROL_BLOCKS", 2)
    svc = make_service()
    svc.set_copula("t", 4)
    run = svc.prepare_closing()
    assert run.params["copula"]["copula"] == "t" and run.report["closing"]["copula"]["copula"] == "t"
    svc.set_copula()
    assert svc.closing_run() is None   # the default needs a run of its own
    assert svc.reproduce_closing_run(run.id)["reproducible"] is True


# -- configuration, API and CLI ---------------------------------------------------------------------

def test_the_configuration_chooses_the_copula(tmp_path):
    from riskmesh.bootstrap import make_service as from_settings
    from riskmesh.config import load_settings
    config = tmp_path / "riskmesh.toml"
    config.write_text('[storage]\nbackend = "memory"\n[analysis]\ncopula = "t"\ndegrees_of_freedom = 5\n'
                      'tail_stress = 0.2\n', encoding="utf-8")
    settings = load_settings(str(config))
    assert (settings.copula, settings.degrees_of_freedom, settings.tail_stress) == ("t", 5, 0.2)
    svc = from_settings(settings)
    assert svc.copula == Copula.make("t", 5, 0.2)
    config.write_text('[storage]\nbackend = "memory"\n[analysis]\ncopula = "clayton"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"analysis\.copula"):
        load_settings(str(config))


def test_the_api_reads_and_chooses_the_copula():
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    svc = make_service()
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as client:
        assert client.get("/api/analysis/copula").json()["copula"] == "gaussian"
        r = client.put("/api/analysis/copula", json={"copula": "t", "degrees_of_freedom": 6, "tail_stress": 0.1})
        assert r.status_code == 200, r.text
        assert r.json()["name"].startswith("t-copula with 6 degrees of freedom")
        assert client.get("/api/analysis/copula").json()["tail_stress"] == 0.1
        assert client.put("/api/analysis/copula", json={"copula": "t", "degrees_of_freedom": 1}).status_code == 422
        assert client.put("/api/analysis/copula", json={"copula": "frank"}).status_code == 422


def test_the_cli_takes_the_copula(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    data = tmp_path / "data.json"
    config = tmp_path / "riskmesh.toml"
    config.write_text(f'[storage]\nbackend = "json"\njson_path = "{data.as_posix()}"\n', encoding="utf-8")
    svc_args = ["--config", str(config)]
    assert main([*svc_args, "demo"]) == 0
    capsys.readouterr()
    assert main([*svc_args, "--copula", "t", "--df", "4", "simulate", "--engine", "monte_carlo",
                 "--trials", "2000"]) == 0
    assert "joined by a t-copula with 4 degrees of freedom" in capsys.readouterr().out
    assert main([*svc_args, "--copula", "t", "--df", "1", "simulate", "--trials", "2000"]) == 1
