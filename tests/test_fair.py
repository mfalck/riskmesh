"""
FAIR against independent answers: expected values by hand, and a simulation written here that
keeps every uncertainty and uses none of RiskMesh's own calculations.
"""

import copy

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy import stats

from riskmesh.config import Settings
from riskmesh.domain import analytic, decisions, methods
from riskmesh.domain.compound import discretise
from riskmesh.domain.consequences import Severity
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import AnalysisRun
from riskmesh.domain.risk_model import build_impact_distribution, run_simulation, simulate_annual_loss
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

FIGURES = ("mean", "p50", "p80", "p90", "p95", "p99")


def r3(lo, mode, hi):
    return {"min": lo, "mode": mode, "max": hi}


CASES = {
    "moderate secondary loss": {
        "tef": r3(2, 6, 12), "vulnerability": r3(0.05, 0.15, 0.40), "primary_loss": r3(50_000, 150_000, 600_000),
        "secondary_probability": 0.3, "secondary_loss": r3(100_000, 400_000, 2_000_000)},
    "rare but large secondary loss": {
        "tef": r3(2, 6, 12), "vulnerability": r3(0.05, 0.15, 0.40), "primary_loss": r3(50_000, 150_000, 600_000),
        "secondary_probability": 0.05, "secondary_loss": r3(1_000_000, 5_000_000, 30_000_000)},
    "very uncertain frequency": {
        "tef": r3(0.1, 1, 12), "vulnerability": r3(0.01, 0.10, 0.90), "primary_loss": r3(50_000, 150_000, 600_000)},
    "everything certain": {
        "tef": 4, "vulnerability": 0.25, "primary_loss": 100_000,
        "secondary_probability": 0.5, "secondary_loss": 300_000},
}
RARE = CASES["rare but large secondary loss"]


def three(v):
    return v if isinstance(v, dict) else r3(v, v, v)


def mean3(v):
    v = three(v)
    return (v["min"] + 4 * v["mode"] + v["max"]) / 6


def by_hand(i):
    loss = mean3(i["primary_loss"]) + i.get("secondary_probability", 0) * mean3(i.get("secondary_loss", 0))
    return mean3(i["tef"]) * mean3(i["vulnerability"]) * loss


def draw(v, n, rng):
    v = three(v)
    lo, mode, hi = v["min"], v["mode"], v["max"]
    if hi == lo:
        return np.full(n, float(lo))
    return lo + (hi - lo) * rng.beta(1 + 4 * (mode - lo) / (hi - lo), 1 + 4 * (hi - mode) / (hi - lo), n)


def independent(i, n=2_000_000, seed=11):
    """FAIR year by year: one unknown TEF and vulnerability per year, own losses per event."""
    rng = np.random.default_rng(seed)
    counts = rng.poisson(draw(i["tef"], n, rng) * draw(i["vulnerability"], n, rng))
    events = int(counts.sum())
    loss = draw(i["primary_loss"], events, rng)
    if i.get("secondary_loss"):
        loss += (rng.random(events) < i["secondary_probability"]) * draw(i["secondary_loss"], events, rng)
    return np.bincount(np.repeat(np.arange(n), counts), weights=loss, minlength=n)


def specs(i, version=None):
    """The specs with the bounded PERT these answers are for (version 3 defaults to a lognormal tail)."""
    m = methods.get("fair")
    s = m.to_specs(m.validate({**i, **({"method_version": version} if version else {"loss_tail": "pert"})}), None)
    return s["frequency"], s["impact"]


# -- the figures -------------------------------------------------------------------------------

@pytest.mark.parametrize("name", CASES)
def test_the_exact_engine_gives_what_fair_says(name):
    i = CASES[name]
    s = analytic.aggregate([specs(i)]).statistics((50, 80, 90, 95, 99))
    assert s["mean"] == pytest.approx(by_hand(i), rel=1e-3)
    truth = independent(i)
    for p in (50, 80, 90, 95, 99):
        # compared as probabilities: how often a year is worse than the figure RiskMesh gives. That
        # is also right for discrete losses, and where a percentile lies between two clusters
        step = s["grid_step"]
        assert np.mean(truth > s[f"p{p}"] + step) <= 1 - p / 100 + 0.002
        assert np.mean(truth >= s[f"p{p}"] - step) >= 1 - p / 100 - 0.002


@pytest.mark.parametrize("name", CASES)
def test_monte_carlo_agrees_with_the_exact_engine(name):
    freq, impact = specs(CASES[name])
    exact = analytic.aggregate([(freq, impact)])
    losses = simulate_annual_loss(freq, impact, 1_000_000, np.random.default_rng(3))
    assert losses.mean() == pytest.approx(by_hand(CASES[name]), rel=0.02)
    for x in (50_000, 250_000, 600_000, 2_000_000, 10_000_000):
        x += exact.step_at(x)
        assert np.mean(losses > x) == pytest.approx(exact.prob_exceed(x), abs=0.003)


def test_version_1_was_wrong_in_these_cases():
    """What was corrected, so that nobody brings it back."""
    v1 = analytic.aggregate([specs(RARE, "1")]).statistics()
    v2 = analytic.aggregate([specs(RARE)]).statistics()
    assert v1["mean"] / by_hand(RARE) > 8 and v2["mean"] / by_hand(RARE) == pytest.approx(1, rel=1e-3)
    wide = CASES["very uncertain frequency"]
    assert analytic.aggregate([specs(wide)]).statistics()["p99"] > \
        1.3 * analytic.aggregate([specs(wide, "1")]).statistics()["p99"]


def test_expected_values_hold_for_any_input():
    rng = np.random.default_rng(8)
    for _ in range(300):
        def est(top, low=None):
            # drawn within its own loop: no state is shared between the iterations
            return r3(*sorted((low if low is not None else 0) + rng.uniform(0, top, 3)))
        i = {"tef": est(rng.uniform(0.1, 50)), "vulnerability": est(1), "primary_loss": est(1e6, 1.0),
             "secondary_probability": float(rng.uniform(0, 1)), "secondary_loss": est(10 ** rng.uniform(4, 8), 1.0)}
        freq, impact = specs(i)
        assert freq["rate"] * build_impact_distribution(impact).mean() == pytest.approx(by_hand(i), rel=1e-4)
        if freq["type"] == "negbin":  # the uncertain rate has the right spread as well
            rate = draw(i["tef"], 200_000, rng) * draw(i["vulnerability"], 200_000, rng)
            assert freq["rate"] ** 2 / freq["shape"] == pytest.approx(rate.var(), rel=0.05)


# -- the loss distribution --------------------------------------------------------------------------

PS = {"dist": "primary_secondary", "primary": {"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 800_000},
      "probability": 0.2, "secondary": {"dist": "pert", "min": 1e5, "mode": 5e5, "max": 5e6}}


@pytest.mark.parametrize("spec", [
    PS, {**PS, "probability": 0}, {**PS, "probability": 1},
    {**PS, "primary": {"dist": "fixed", "value": 100_000}},
    {**PS, "secondary": {"dist": "fixed", "value": 900_000}},
    {"dist": "primary_secondary", "primary": {"dist": "fixed", "value": 10}, "probability": 0.4,
     "secondary": {"dist": "fixed", "value": 5}},
])
def test_primary_secondary_is_consistent(spec):
    d = build_impact_distribution(spec)
    x = d.rvs(400_000, np.random.default_rng(2))
    assert x.mean() == pytest.approx(d.mean(), rel=0.01)
    for q in (0.1, 0.5, 0.9, 0.99):
        v = d.ppf(q)
        tol = 1e-6 * v
        assert np.mean(x < v - tol) <= q + 0.004 and np.mean(x <= v + tol) >= q - 0.004
        assert d.cdf(v + tol) >= q - 1e-6
    assert d.median() == d.ppf(0.5) and list(d.ppf([0.5, 0.9])) == [d.ppf(0.5), d.ppf(0.9)]
    assert np.mean(x > d.upper(1e-6)) < 1e-4
    once = analytic.aggregate([({"type": "bernoulli", "p": 1.0}, spec)])  # exactly one event
    assert float(np.dot(once.x, once.pmf)) == pytest.approx(d.mean(), rel=2e-3)


def test_primary_secondary_is_checked():
    for bad in ({**PS, "probability": 1.2}, {**PS, "primary": PS}, {**PS, "secondary": None},
                {"dist": "primary_secondary", "primary": PS["primary"]},
                {**PS, "secondary": {"dist": "pert", "min": 5, "mode": 1, "max": 2}}):
        with pytest.raises(ValueError):
            build_impact_distribution(bad)


def test_controls_drivers_and_outages_work_on_it():
    half = decisions.scale_impact(PS, 0.5)
    assert build_impact_distribution(half).mean() == pytest.approx(build_impact_distribution(PS).mean() / 2)
    assert half["probability"] == PS["probability"] and PS["primary"]["p10"] == 50_000  # a copy
    named = {**PS, "secondary": {"dist": "expon", "params": {"scale": 5}}}   # a named distribution is scaled too
    assert build_impact_distribution(decisions.scale_impact(named, 0.5)).mean() == pytest.approx(
        build_impact_distribution(named).mean() / 2)
    term = {"key": "s", "kind": "service", "id": "s", "name": "S", "per_hour": 10_000, "grace": 0.0, "cap": None}
    freq = {"type": "poisson", "rate": 0.8}
    risk = {"id": "r", "name": "R", "frequency": freq, "impact": PS, "outage_hours": {"dist": "fixed", "value": 7},
            "consequences": {"terms": [term]}, "drivers": [{"id": "d", "sigma": 0.3, "f": 1.0, "i": 0.5}]}
    sev = Severity.from_risk(risk, False)
    mean = build_impact_distribution(PS).mean() + 70_000
    assert sev.mean() == pytest.approx(mean)
    assert analytic.aggregate([(freq, sev)]).statistics()["mean"] == pytest.approx(0.8 * mean, rel=2e-3)
    sim = run_simulation({"r": risk}, {}, n_trials=400_000, seed=5, residual=False)
    assert sim.risk_losses["r"].mean() == pytest.approx(0.8 * mean, rel=0.02)


def test_the_points_of_a_loss_have_its_probabilities_and_moments():
    """What the FAIR figures are built from: the points must be the distribution they stand for."""
    for spec in ({"dist": "lognorm_p10_p90", "p10": 5e4, "p90": 1e6}, {"dist": "pert", "min": 1e4, "mode": 5e4, "max": 4e5}):
        d = (stats.lognorm(s=np.log(20) / (2 * stats.norm.ppf(0.9)), scale=np.sqrt(5e4 * 1e6))
             if spec["dist"] != "pert" else stats.beta(1 + 4 * 4 / 39, 1 + 4 * 35 / 39, loc=1e4, scale=3.9e5))
        (part,) = discretise(spec)
        assert part.p.sum() == pytest.approx(1, abs=1e-12)
        assert np.dot(part.x, part.p) == pytest.approx(d.mean(), rel=1e-6)
        assert np.dot((part.x - d.mean()) ** 2, part.p) == pytest.approx(d.var(), rel=1e-4)
        cdf = np.cumsum(part.p)
        for q in (0.01, 0.1, 0.5, 0.9, 0.99, 0.9999):
            assert part.x[np.searchsorted(cdf, q)] == pytest.approx(d.ppf(q), rel=1e-3)
    assert discretise({"dist": "fixed", "value": 250_000})[0].x.tolist() == [250_000]


# -- stored assessments -----------------------------------------------------------------------------------

def old_risk(svc, inputs=None, name="Data breach"):
    """A risk as version 1 stored it, the way it comes in from a file or an existing database."""
    inputs = copy.deepcopy(inputs or {**RARE, "residual_vulnerability": 0.02})
    units = {u.name: u for u in svc.list_business_units()}
    unit = units.get("IT") or svc.create_business_unit("IT")
    svc.import_data({"risks": [{"id": "old-" + name, "name": name, "business_unit_id": unit.id, "method": "fair",
                                "frequency": None, "impact": None,  # derived from the inputs
                                "method_inputs": {**inputs, "method_version": "1"}}]}, replace=False)
    return svc.get_risk("old-" + name)


def figures(risk):
    return copy.deepcopy((risk.frequency, risk.impact, risk.residual_frequency, risk.residual_impact))


def test_stored_figures_only_change_when_someone_decides_it(svc):
    risk = old_risk(svc)
    # exactly what version 1 stored
    assert risk.frequency == {"type": "poisson", "rate": 1.108333}
    assert risk.impact == {"dist": "pert", "min": 50000.0, "mode": 50000.0, "max": 30600000.0}
    before = figures(risk)

    svc.update_risk(risk.id, description="Reviewed", category="cyber")
    assert figures(svc.get_risk(risk.id)) == before
    svc.update_risk(risk.id, method_inputs=svc.get_risk(risk.id).method_inputs)  # a form that sends it all back
    without = {k: v for k, v in svc.get_risk(risk.id).method_inputs.items() if k != "method_version"}
    svc.update_risk(risk.id, method="fair", method_inputs=without)  # ... or leaves the version out
    svc.import_excel(svc.export_excel())
    svc.import_data(svc.export_data())
    other = RiskService(MemoryRepository())
    other.import_data(svc.export_data())
    for s in (svc, other):
        stored = s.get_risk(risk.id)
        assert figures(stored) == before and stored.method_inputs["method_version"] == "1"

    assert "version 1" in svc.risk_view(svc.get_risk(risk.id))["method_outdated"]
    row = svc.outdated_assessments()[0]
    assert row["inherent"]["now"]["mean"] / row["inherent"]["updated"]["mean"] > 8
    assert row["inherent"]["updated"]["mean"] == pytest.approx(by_hand(RARE), rel=2e-3)
    assert row["residual"]["updated"]["mean"] == pytest.approx(
        by_hand({**RARE, "vulnerability": 0.02}), rel=2e-3)
    assert figures(svc.get_risk(risk.id)) == before  # looking changes nothing

    updated = svc.update_assessment_method(risk.id)
    assert updated.method_inputs["method_version"] == "3" and updated.impact["dist"] == "primary_secondary"
    assert updated.frequency["type"] == updated.residual_frequency["type"] == "negbin"
    entry = next(e for e in svc.list_audit() if e.entity_id == risk.id and e.action == "UPDATE")
    assert "version 1 -> 3" in entry.reason and "P99" in entry.reason and "impact" in entry.changes
    assert svc.outdated_assessments() == [] and svc.risk_view(updated)["method_outdated"] is None
    with pytest.raises(ValidationError, match="already"):
        svc.update_assessment_method(risk.id)
    stable = figures(svc.get_risk(risk.id))
    svc.update_risk(risk.id, description="Again")
    svc.import_excel(svc.export_excel())
    assert figures(svc.get_risk(risk.id)) == stable
    assert svc.verify_audit()["ok"]


def test_new_and_changed_assessments_use_the_current_version(svc):
    it = svc.create_business_unit("IT")
    new = svc.create_risk(it.id, "New", method="fair", method_inputs={**RARE, "method_version": "1"})
    assert new.method_inputs["method_version"] == "3"  # nobody starts on the old one
    risk = old_risk(svc)
    changed = svc.update_risk(risk.id, method_inputs={**risk.method_inputs, "secondary_probability": 0.1})
    assert changed.method_inputs["method_version"] == "3" and changed.impact["probability"] == 0.1
    # a version that was not wrong is kept when the inputs are corrected: the model does not change with them
    v2 = svc.create_risk(it.id, "Bounded", method="fair", method_inputs={**RARE, "method_version": "2"})
    assert v2.method_inputs["method_version"] == "2"
    kept = svc.update_risk(v2.id, method_inputs={**RARE, "secondary_probability": 0.1})
    assert kept.method_inputs["method_version"] == "2" and kept.impact["primary"]["dist"] == "pert"
    assert svc.model_card()["inputs"]["methods"].get("fair v2") == 1
    with pytest.raises(ValidationError, match="version 9"):
        svc.create_risk(it.id, "From the future", method="fair", method_inputs={**RARE, "method_version": "9"})
    with pytest.raises(ValidationError, match="vulnerability"):
        svc.update_risk(old_risk(svc, name="Other").id, method_inputs={**RARE, "vulnerability": 2})


def test_closed_periods_and_runs_are_not_touched_by_an_update(svc):
    risk = old_risk(svc)
    run = svc.run_analysis(mode="single", engine="analytic")["run"]["id"]
    svc.close_period("2026-10")
    facts = [f.to_dict() for f in svc.period_facts("2026-10")]
    stored = svc.repo.get(AnalysisRun, run).to_dict()
    svc.update_assessment_method(risk.id)
    assert [f.to_dict() for f in svc.period_facts("2026-10")] == facts
    assert svc.verify_audit()["ok"]
    assert svc.repo.get(AnalysisRun, run).to_dict() == stored  # what was reported at the time
    assert svc.reproduce_run(run)["run"]["stale"]  # and marked as based on other data


def test_api_and_cli(tmp_path, capsys):
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    first, second = old_risk(svc), old_risk(svc, name="Fraud")
    c = TestClient(create_app(svc, Settings(backend="json")))
    assert {x["name"] for x in c.get("/api/outdated-assessments").json()} == {"Data breach", "Fraud"}
    assert "version 1" in c.get(f"/api/risks/{first.id}").json()["method_outdated"]
    r = c.post(f"/api/risks/{first.id}/update-method")
    assert r.status_code == 200 and r.json()["method_outdated"] is None
    assert c.post(f"/api/risks/{first.id}/update-method").status_code == 422
    assert c.post("/api/risks/nope/update-method").status_code == 404
    svc.repo.close()
    assert main(["--config", str(cfg), "methods"]) == 0
    out = capsys.readouterr().out
    assert "1 assessments use a version" in out and "Fraud" in out and "after controls" in out
    assert main(["--config", str(cfg), "methods", "--update", second.name]) == 0
    assert main(["--config", str(cfg), "methods", "--update", "Nope"]) == 1
    capsys.readouterr()
    assert main(["--config", str(cfg), "methods"]) == 0
    assert "corrected since" not in capsys.readouterr().out.split("Risks by method")[1]


def test_version_3_has_a_tail_beyond_the_maximum():
    """
    By default the loss is a lognormal from the minimum that peaks at the most likely value and
    has the maximum as its 95th percentile: all three points of the estimate are kept.
    """
    m = methods.get("fair")

    def loss(lo, mode, hi, **extra):
        i = {"tef": 1, "vulnerability": 1, "primary_loss": r3(lo, mode, hi), **extra}
        return m.to_specs(m.validate(i), None)["impact"]

    for lo, mode, hi in ((100_000, 300_000, 2_000_000), (0, 20_000, 5_000_000), (50_000, 2_000_000, 3_000_000)):
        dist = build_impact_distribution(loss(lo, mode, hi))
        s = dist.kwds["s"]
        assert dist.ppf(0.95) == pytest.approx(hi, rel=1e-6) and dist.support()[0] == pytest.approx(lo)
        assert lo + dist.kwds["scale"] * np.exp(-s ** 2) == pytest.approx(mode, rel=1e-6)  # the mode
        assert dist.sf(hi * 2) > 0 and dist.mean() < hi   # beyond the maximum, but its mean is below it
    # a most likely value near the maximum moves the mean up, as it does with the PERT
    assert build_impact_distribution(loss(50_000, 2_000_000, 3_000_000)).mean() > 2_000_000
    # nothing to fit the tail to: the PERT
    for lo, mode, hi in ((0, 0, 1_000_000), (10_000, 1_000_000, 1_000_000)):
        assert loss(lo, mode, hi)["dist"] == "pert"
    # a range so wide that the tail would outweigh it
    with pytest.raises(ValueError, match="dominate"):
        loss(1_000, 2_000, 100_000_000)
    assert loss(1_000, 2_000, 100_000_000, loss_tail="pert")["dist"] == "pert"
    # the bounded PERT on request, with a PERT shape, and for version 2 assessments
    for extra in ({"loss_tail": "pert"}, {"pert_shape": 3}, {"method_version": "2"}):
        assert loss(100_000, 300_000, 2_000_000, **extra)["dist"] == "pert"
    i = {"tef": 1, "vulnerability": 1, "primary_loss": r3(100_000, 300_000, 2_000_000)}
    with pytest.raises(ValueError, match="loss_tail"):
        m.validate({**i, "loss_tail": "gpd"})
    with pytest.raises(ValueError, match="version 3"):
        m.validate({**i, "loss_tail": "pert", "method_version": "2"})
