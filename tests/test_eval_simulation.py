"""The year's losses: the same seed gives the same figures, the exact engine agrees, and nothing is cut off."""
import numpy as np
import pytest
from eval_makers import read
from scipy import stats

from mesh_erm_eval.erm import portfolio_sim as ps
from mesh_erm_eval.erm.graph_contagion import build
from mesh_erm_eval.eval import guardrails, historical_robust, sme_consensus
from riskmesh.domain.dependence import Copula
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.risk_model import build_impact_distribution, run_simulation

SME = ["Risk", "Expert", "Measure", "Low", "Likely", "High", "Currency"]
ROWS = [["R1", "Ane", "frequency", .2, 1, 3, None], ["R1", "Ane", "loss", 1e4, 5e4, 4e5, "DKK"],
        ["R1", "Bo", "frequency", .5, 2, 5, None], ["R1", "Bo", "loss", 2e4, 1e5, 9e5, "DKK"],
        ["R2", "Ane", "frequency", .01, .1, .5, None], ["R2", "Ane", "loss", 1e5, 1e6, 2e7, "DKK"]]


def run(rows=ROWS, correlations=(), **more):
    sheets = {"SME": [SME, *rows]}
    if correlations:
        sheets["Correlations"] = [["Risk A", "Risk B", "Correlation"], *correlations]
    data = read(sheets)
    past, g = historical_robust.evaluate(data), build(data)
    found = sme_consensus.evaluate(data, past, g)
    return ps.simulate(data, found, guardrails.check(data, found, past, g), data.hash(), **{"years": 40_000, **more})


def test_the_same_seed_gives_the_same_figures_and_another_does_not():
    a, b, c = run(seed=7), run(seed=7), run(seed=8)
    assert a == b and a["total"]["cvar99"] != c["total"]["cvar99"]
    assert a["input_snapshot_hash"] == c["input_snapshot_hash"] and a["run_hash"] != c["run_hash"]


def test_the_figures_are_ordered_and_agree_with_the_exact_engine():
    out = run(years=200_000)
    t, exact = out["total"], out["exact"]["figures"]
    assert t["min"] <= t["p50"] <= t["p90"] <= t["p95"] <= t["p99"] <= t["cvar99"] <= t["max"] and t["cvar95"] <= t["cvar99"]
    for name in ("mean", "p50", "p90", "p99", "cvar99"):
        assert t[name] == pytest.approx(exact[name], abs=5 * t["std_errors"][name] + 0.006 * exact[name])


def test_an_independent_calculation_with_nothing_but_numpy():
    out = run([r for r in ROWS if r[0] == "R2"], years=200_000)["total"]
    rng = np.random.default_rng(99)
    f = ps.frequency(.1, .5)
    n = 1_000_000
    counts = rng.poisson(rng.gamma(f["shape"], f["rate"] / f["shape"], n))
    sigma = np.log(2e7 / 1e6) / stats.norm.ppf(.95)
    losses = np.bincount(np.repeat(np.arange(n), counts), np.exp(np.log(1e6) + sigma * rng.standard_normal(counts.sum())), n)
    assert out["prob_any_loss"] == pytest.approx((losses > 0).mean(), abs=.003)
    assert out["p99"] == pytest.approx(np.percentile(losses, 99), rel=.08)


@pytest.mark.parametrize("median, high", [(1, 1.5), (.1, .5), (.02, 1), (30, 45), (2, 2.0001)])
def test_the_rate_keeps_the_median_and_the_high_value(median, high):
    f = ps.frequency(median, high)
    found = stats.gamma.ppf([.5, .95], f["shape"], scale=f["rate"] / f["shape"])
    assert found[0] == pytest.approx(median, rel=1e-6) and found[1] == pytest.approx(high, rel=.01)


def test_the_loss_goes_through_the_two_values_and_on_above_them():
    d = build_impact_distribution(ps.severity(1e5, 1e6))
    assert d.ppf(.5) == pytest.approx(1e5) and d.ppf(.95) == pytest.approx(1e6) and d.ppf(.999) > 5e6


def test_a_range_that_cannot_be_modelled_is_left_out_and_said():
    out = run([*ROWS, ["R3", "Ane", "frequency", 1e-9, 1e-7, 100, None], ["R3", "Ane", "loss", 1, 2, 3, "DKK"],
               ["R4", "Ane", "loss", 1, 2, 3, "DKK"]])
    assert {x["risk"] for x in out["left_out"]} == {"R3", "R4"} and out["provisional"]


def test_correlations_and_stress_make_the_tail_heavier():
    free, tied = run(years=100_000), run(correlations=[["r2", "R1", .8], ["R1", "R7", .5]], years=100_000)
    assert tied["total"]["mean"] == pytest.approx(free["total"]["mean"], rel=1e-9)
    assert tied["total"]["cvar99"] > free["total"]["cvar99"] and tied["exact"] is None
    assert tied["correlations"]["used"] == 1 and tied["correlations"]["without_both_risks"] == ["R1 and R7"]
    assert free["sensitivity"]["stress"]["figures"]["cvar99"] > free["total"]["cvar99"]
    assert run(correlations=[["R1", "R2", .5]], copula=Copula.make("t", 4))["copula"].startswith("t-copula")


def test_the_experts_apart_give_a_range_around_the_combined():
    out = run()
    low, high = (out["sensitivity"][k]["figures"]["mean"] for k in ("lowest", "highest"))
    assert low < out["total"]["mean"] < high


def test_there_is_one_engine():
    """The same as calling RiskMesh directly."""
    out = run()
    risks = {r["risk"]: {"name": r["name"], "frequency": r["frequency"], "impact": r["impact"]} for r in out["risks"]}
    direct = run_simulation({k: risks[k] for k in sorted(risks)}, {}, 40_000, 42).report()["total"]
    assert (direct["p99"], direct["tvar99"]) == (out["total"]["p99"], out["total"]["cvar99"])


def test_what_cannot_be_run():
    for wrong in ({"years": 10}, {"seed": -1}, {"rows": ROWS[:1]}):
        with pytest.raises(ValidationError):
            run(**wrong)
