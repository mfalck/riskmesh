"""Controls that fail on several risks in the same year (domain/common_failure.py), and stronger dependence. Invented data."""

import numpy as np
import pytest
from scipy import stats

from riskmesh.domain import common_failure, conditional, dependence, risk_model
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation import cli
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

ONE = {"dist": "fixed", "value": 1.0}


def setup(risks=2, rate=1.0, effect=0.8, impact=None, loss=ONE, implement=True, **more):
    """`risks` risks of `rate` events a year before controls, and one control on all of them, built in."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    rs = [svc.create_risk(unit.id, f"Risk {i}", {"type": "poisson", "rate": rate}, loss, **more) for i in range(risks)]
    c = svc.create_control(unit.id, "Monitoring", risk_ids=[r.id for r in rs], frequency_reduction=effect,
                           impact_reduction=impact, annual_cost=1)
    if implement:
        svc.implement_control(c.id)
    return svc, [svc.get_risk(r.id) for r in rs], c


def fails(svc, controls, chance, degree=0):
    return svc.create_shared_weakness("Operator", [c.id for c in controls], degree, "One operator", chance=chance)


def exact(svc):
    return svc.simulation_report(engine="analytic", vary_drivers=True)["total"]


def test_without_a_chance_nothing_changes():
    svc, rs, c = setup()
    other = svc.create_control(rs[0].business_unit_id, "Backup", risk_ids=[rs[0].id], frequency_reduction=0.1, annual_cost=1)
    before, prints = svc.engine_risks(rs), svc._analysis_inputs(None)
    svc.create_shared_weakness("Operator", [c.id, other.id], 0.5, "One operator")     # the other one is only planned
    after = svc.engine_risks(rs)
    assert not any("failures" in r for r in after.values()) and svc.dependence() is None
    assert [r["residual_frequency"] for r in after.values()] == [r["residual_frequency"] for r in before.values()]
    assert "failures" not in str(prints) + str(svc._analysis_inputs(None))
    assert svc.common_failure_report()["weaknesses"] == []


@pytest.mark.parametrize("risks, chance", [(2, 0.1), (5, 0.03)])
def test_the_total_is_the_mixture_of_ordinary_and_failed_years(risks, chance):
    """Reference: with losses of 1, the year's total is Poisson(0.2 n) or, with the chance, Poisson(n)."""
    svc, rs, c = setup(risks)
    fails(svc, [c], chance)
    k = np.arange(200)
    cdf = (1 - chance) * stats.poisson.cdf(k, 0.2 * risks) + chance * stats.poisson.cdf(k, risks)
    total = exact(svc)
    assert total["mean"] == pytest.approx((1 - chance) * 0.2 * risks + chance * risks, rel=1e-6)
    for q in (90, 99):
        assert total[f"p{q}"] == pytest.approx(float(np.searchsorted(cdf, q / 100)), abs=0.01)
    assert svc.engine_for("reports")[0] == "analytic" and "fail together" in svc.engine_for("reports")[1]


def test_the_mixture_counts_the_years_together_not_risk_by_risk():
    svc, rs, c = setup(5)
    fails(svc, [c], 0.03)
    together, apart = exact(svc), svc.simulation_report(engine="analytic")["total"]
    assert together["mean"] == pytest.approx(apart["mean"], rel=1e-6) and together["p99"] > apart["p99"]


@pytest.mark.parametrize("frequency", [{"type": "poisson", "rate": 0.8}, {"type": "bernoulli", "p": 0.9},
                                       {"type": "negbin", "rate": 1.0, "shape": 2.0}])
def test_the_two_engines_agree(frequency):
    loss = {"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 900_000}
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    rs = [svc.create_risk(unit.id, f"Risk {i}", frequency, loss) for i in range(3)]
    cs = [svc.create_control(unit.id, f"Control {i}", risk_ids=[r.id for r in rs[i:i + 2]], frequency_reduction=0.7,
                             impact_reduction=0.3 if i else None, annual_cost=1) for i in range(2)]
    for c in cs:
        svc.implement_control(c.id)
    fails(svc, cs, 0.1)
    svc.create_correlation(rs[0].id, rs[1].id, 0.4)
    a, m = exact(svc), svc.simulate(200_000, 1).report()["total"]
    for key, off in (("mean", 0.02), ("p90", 0.02), ("p99", 0.03)):
        assert m[key] == pytest.approx(a[key], rel=off)


def test_before_controls_is_not_touched():
    svc, rs, c = setup()
    before = svc.simulation_report(residual=False, vary_drivers=True)["total"]
    drawn = svc.simulate(5_000, 3, residual=False).report()["total"]
    fails(svc, [c], 0.2)
    assert svc.simulation_report(residual=False, vary_drivers=True)["total"] == before
    assert svc.simulate(5_000, 3, residual=False).report()["total"] == drawn


def test_what_the_control_is_worth_includes_that_it_fails():
    """0.2 in an ordinary year and 1 in a failed one: worth 0.8 in 90% of the years, per risk."""
    svc, rs, c = setup()
    fails(svc, [c], 0.1)
    worth = next(x for x in svc.control_values()["controls"] if x["id"] == c.id)["benefit"]
    assert worth == pytest.approx(2 * 0.8 * 0.9, rel=1e-6)


def test_a_planned_control_fails_too_once_it_counts():
    svc, rs, c = setup(implement=False)
    fails(svc, [c], 0.1)
    assert svc.dependence() is None and exact(svc)["mean"] == pytest.approx(2)
    worth = next(x for x in svc.control_values()["controls"] if x["id"] == c.id)["benefit"]
    assert worth == pytest.approx(2 * 0.8 * 0.9, rel=1e-6)


def test_it_is_never_worse_than_before_the_controls():
    svc, rs, c = setup(1, residual_frequency={"type": "poisson", "rate": 0.5}, implement=False)
    svc.update_control(c.id, implementation_status="IMPLEMENTED")      # in an estimate somebody made by hand
    fails(svc, [c], 0.1)
    link = common_failure.links(svc.engine_risks(rs)[rs[0].id], True)[0]
    assert np.exp(link["f"] + link["i"]) == pytest.approx(2)           # 0.5 to 1, not 0.5 / (1 - 0.8)


def test_taking_the_failures_off_gives_the_ordinary_year_back():
    svc, rs, c = setup(1, effect=0.5, impact=0.4, loss={"dist": "pert", "min": 1, "mode": 2, "max": 9})
    plain = svc.engine_risks(rs)[rs[0].id]
    fails(svc, [c], 0.3)
    risk = svc.engine_risks(rs)[rs[0].id]
    back = common_failure.detached(risk)
    assert back["residual_frequency"]["rate"] == pytest.approx(plain["residual_frequency"]["rate"])
    assert back["residual_impact"]["max"] == pytest.approx(plain["residual_impact"]["max"], rel=1e-4)
    link = risk["failures"]["links"][0]
    kf, ki = common_failure.means(link)
    assert kf * ki == pytest.approx(0.7 + 0.3 * np.exp(link["f"] + link["i"]))


def test_many_failures_at_once_are_simulated():
    risks = {"a": {"id": "a", "name": "A", "frequency": {"type": "poisson", "rate": 1}, "impact": ONE, "failures": {
        "links": [{"id": f"failure:{i}", "p": 0.1, "f": 0.5, "i": 0.0} for i in range(7)]}}}
    with pytest.raises(conditional.AccuracyError, match="without simulation"):
        conditional.Joint(risks, True)
    assert risk_model.run_simulation(risks, {}, 2_000, 1, True).total_losses().mean() == pytest.approx(1, abs=0.1)


def test_the_report():
    svc, rs, c = setup()
    other = svc.create_control(rs[0].business_unit_id, "Backup", risk_ids=[rs[0].id], frequency_reduction=0.5, annual_cost=1)
    svc.implement_control(other.id)
    plain = exact(svc)
    fails(svc, [c], 0.1)
    svc.create_shared_weakness("Power", [other.id], 0, "One site", chance=0.05)
    r = svc.common_failure_report()
    assert r["source"] == "exact" and r["all"]["without"]["mean"] == pytest.approx(plain["mean"])
    first = next(w for w in r["weaknesses"] if w["name"] == "Operator")
    assert first["once_in_years"] == pytest.approx(10) and [x["controls"] for x in first["risks"]] == [["Monitoring"]] * 2
    assert first["loss_when_failed"] == pytest.approx(0.8 + 0.4)
    assert first["with_only"]["mean"] == pytest.approx(0.3 + 0.1 * 1.2)
    assert r["all"]["with"]["mean"] == pytest.approx(exact(svc)["mean"])
    # a chance on a control that is not in any figure changes nothing
    svc2, rs2, c2 = setup(implement=False)
    fails(svc2, [c2], 0.1)
    w = svc2.common_failure_report()["weaknesses"][0]
    assert w["risks"] == [] and w["with_only"] is None


def test_what_is_refused():
    svc, rs, c = setup()
    for chance in (0, 1, -0.1, True, "often"):
        with pytest.raises(ValidationError):
            fails(svc, [c], chance)
    with pytest.raises(ValidationError, match="two controls, or one"):
        svc.create_shared_weakness("Operator", [c.id], 0.5, "One operator")
    with pytest.raises(ValidationError, match="at least"):
        svc.create_shared_weakness("Operator", [], 0, "One operator", chance=0.1)


def test_a_step_moves_every_pair_and_keeps_what_is_stated():
    pairs = [("a", "b", 0.4), ("a", "c", -0.2)]
    assert dependence.strengthened(["a", "b", "c"], pairs, 0) == pairs
    half = {(a, b): r for a, b, r in dependence.strengthened(["c", "b", "a"], pairs, 0.5)}
    assert half == {("a", "b"): pytest.approx(0.7), ("a", "c"): pytest.approx(0.4), ("b", "c"): pytest.approx(0.5)}


def test_stronger_dependence_against_the_bivariate_normal():
    """Two risks of 10% and a loss of 1: both in one year with the chance the normal copula gives at 0.5."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    for i in range(2):
        svc.create_risk(unit.id, f"Risk {i}", {"type": "bernoulli", "p": 0.1}, ONE)
    engine = svc.engine_risks(svc.list_risks())
    total = conditional.Joint(engine, True, dependence.strengthened(list(engine), [], 0.5)).total(engine)
    at = stats.norm.ppf(0.1)
    both = stats.multivariate_normal([0, 0], [[1, 0.5], [0.5, 1]]).cdf([at, at])
    assert total.prob_exceed(1.5) == pytest.approx(both, rel=0.02)
    steps = svc.dependence_bounds(n_trials=1_000, seeds=(1,))["stronger"]["steps"]
    assert [s["share"] for s in steps] == [0.0, 0.1, 0.25, 0.5] and steps[0]["p99_change"] == 0
    assert steps[-1]["tvar99"] > steps[0]["tvar99"] and steps[-1]["mean"] == pytest.approx(steps[0]["mean"], rel=1e-3)


def test_the_steps_change_no_other_figure_and_need_two_risks():
    svc, rs, c = setup(1)
    assert svc.dependence_bounds(n_trials=1_000, seeds=(1,))["stronger"] is None
    svc, rs, c = setup(3)
    inputs, total = svc._analysis_inputs(None), exact(svc)
    svc.dependence_bounds(n_trials=1_000, seeds=(1,))
    assert svc._analysis_inputs(None) == inputs and exact(svc) == total and svc.list_correlations() == []


def test_api_workbook_and_command_line(monkeypatch, capsys):
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    svc, rs, c = setup()
    client = TestClient(create_app(svc, Settings(backend="memory")))
    body = {"name": "Operator", "control_ids": [c.id], "degree": 0, "reason": "One operator", "chance": 0.1}
    assert client.post("/api/shared-weaknesses", json={**body, "chance": 1}).status_code == 422
    made = client.post("/api/shared-weaknesses", json=body)
    assert made.status_code == 201 and made.json()["chance"] == 0.1
    assert client.get("/api/shared-weaknesses/failures").json()["weaknesses"][0]["chance"] == 0.1
    empty = RiskService(MemoryRepository())
    empty.import_excel(svc.export_excel())
    assert empty.list_shared_weaknesses()[0].chance == pytest.approx(0.1)
    client.delete(f"/api/shared-weaknesses/{made.json()['id']}")
    monkeypatch.setattr(cli, "make_service", lambda *a, **k: svc)
    assert cli.main(["shared-weaknesses", "--add", "Operator", "--control", "Monitoring", "--chance", "0.05",
                     "--because", "One operator"]) == 0
    out = capsys.readouterr().out
    assert "all fail in 5.0% of years" in out and "one year in 20" in out and "without such years" in out
    assert cli.main(["bounds", "--trials", "1000", "--seeds", "1"]) == 0
    assert "hang together more than stated" in capsys.readouterr().out


def test_the_model_card_says_so():
    svc, rs, c = setup()
    fails(svc, [c], 0.1)
    assert any("fail together in some years" in x for x in svc.model_card()["conditions"]["cautions"])
