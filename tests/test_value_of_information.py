"""The value of information: which estimate could change whether a planned control pays for itself."""
import math

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy.stats import norm

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import information
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.uncertainty import Z90

LOSS = {"dist": "fixed", "value": 1_000_000}


def factors(frequency, loss):
    return {"frequency": frequency, "loss": loss, "frequency_from": "x", "loss_from": "x"}


def control(cost, savings, cid="c"):
    return {"id": cid, "name": cid, "cost": cost, "lifetime_years": 3, "savings": savings}


def risk(name="r", basis=None, cap=None):
    return {"name": name, "estimate_basis": basis, "cap": cap}


def estimate(r, what, rid="r"):
    return next(e for e in r["estimates"] if e["what"] == what and e["id"] == rid)


@pytest.mark.parametrize("cost", [40, 100, 130, 300])
def test_one_uncertain_estimate_is_worth_what_the_formula_says(cost):
    # everything removed and only the frequency uncertain: the saving is 100 times a lognormal factor
    r = information.value([control(cost, {"r": (100, 100)})], {"r": risk()}, {"r": factors(3, 1.0000001)})
    s = math.log(3) / Z90
    d = (math.log(100 / cost) + s * s) / s
    better = 100 * math.exp(s * s / 2) * norm.cdf(d) - cost * norm.cdf(d - s)
    expected = better - max(100 * math.exp(s * s / 2) - cost, 0)
    got = estimate(r, "frequency")
    assert got["worth_knowing"] == pytest.approx(expected, rel=1e-3, abs=1e-3)
    assert got["controls"][0]["turns_at"] == pytest.approx(cost / 100, rel=1e-3)
    # a study that leaves half the uncertainty: the same formula with what it tells
    t = s * math.sqrt(0.75)
    d = (math.log(100 * math.exp(s * s / 2) / cost) + t * t / 2) / t
    study = 100 * math.exp(s * s / 2) * norm.cdf(d) - cost * norm.cdf(d - t) - max(100 * math.exp(s * s / 2) - cost, 0)
    assert got["worth_improving"] == pytest.approx(study, rel=2e-3, abs=2e-3)
    assert got["once"] == pytest.approx(3 * got["worth_improving"])
    d = r["decisions"][0]
    assert d["worth_knowing"] == pytest.approx(expected, rel=0.01, abs=0.05)
    wrong = norm.cdf(math.log(cost / 100) / s)
    assert d["chance_wrong"] == pytest.approx(wrong if d["choice"] == "FUND" else 1 - wrong, abs=0.01)


def test_estimates_that_are_wrong_together_against_plain_simulation():
    risks = {"a": risk("a", "workshop"), "b": risk("b", "Workshop "), "c": risk("c", cap=2.0)}
    unc = {"a": factors(3, 2), "b": factors(2, 3), "c": factors(4, 2)}
    savings = {"a": (50, 100), "b": (60, 80), "c": (30, 90)}
    r = information.value([control(170, savings)], risks, unc)
    n = 400_000
    rng = np.random.default_rng(7)
    sigma = {k: (math.log(u["frequency"]) / Z90, math.log(u["loss"]) / Z90) for k, u in unc.items()}

    def errors(known, value):   # given the error of `known`: correlated 0.75 with b's, 0.25 with c's
        cov = np.array([[1, .75, .25], [.75, 1, .25], [.25, .25, 1]])
        i = "abc".index(known)
        z = rng.multivariate_normal(np.zeros(3), cov, size=n)
        return z + (value - z[:, [i]]) * cov[i]
    effect_error = rng.standard_normal(n) * math.log(2) / Z90

    def net(zf, zl):
        out = np.full(n, -170.0)
        for j, k in enumerate("abc"):
            f = np.exp(sigma[k][0] * zf[:, j])
            f = np.minimum(f, 2.0) if k == "c" else f
            e = savings[k][0] / savings[k][1]
            out += savings[k][1] * f * np.exp(sigma[k][1] * zl[:, j]) / (1 + (1 - e) / e * np.exp(-effect_error))
        return out
    at = np.linspace(-3.5, 3.5, 15)
    free = errors("a", rng.standard_normal((n, 1)))
    means = np.array([net(errors("a", v), free).mean() for v in at])
    w = norm.pdf(at) / norm.pdf(at).sum()
    expected = w @ np.maximum(means, 0) - max(w @ means, 0)
    assert estimate(r, "frequency", "a")["worth_knowing"] == pytest.approx(expected, rel=0.06)
    everything = net(errors("a", rng.standard_normal((n, 1))), free)
    d = r["decisions"][0]
    assert d["net_on_average"] == pytest.approx(everything.mean(), abs=1.0)
    assert d["worth_knowing"] == pytest.approx(np.maximum(everything, 0).mean() - max(everything.mean(), 0), rel=0.05)


def test_an_estimate_that_cannot_change_the_choice_is_worth_nothing():
    unc = {"r": factors(3, 3)}
    clear = information.value([control(0.01, {"r": (500, 1000)})], {"r": risk()}, unc)
    assert all(e["worth_knowing"] < 0.01 for e in clear["estimates"])
    assert clear["decisions"][0]["choice"] == "FUND" and clear["decisions"][0]["chance_wrong"] < 0.001
    close = information.value([control(700, {"r": (500, 1000)})], {"r": risk()}, unc)
    assert all(e["worth_knowing"] > 10 for e in close["estimates"])
    for e in close["estimates"]:   # half as uncertain is worth something, but never more than the truth
        assert 0 < e["worth_improving"] <= e["worth_knowing"] <= close["decisions"][0]["worth_knowing"]


def test_a_control_can_pay_on_average_and_not_at_the_estimates():
    d = information.value([control(110, {"r": (100, 200)})], {"r": risk()}, {"r": factors(3, 3)})["decisions"][0]
    assert d["net_at_estimates"] < 0 < d["net_on_average"]
    assert (d["choice_at_estimates"], d["choice"]) == ("LEAVE_OUT", "FUND")


@pytest.mark.parametrize("wrong", [{"effect_factor": 1}, {"remaining": 1}, {"remaining": -0.1}, {"common": 0.8}])
def test_what_makes_no_sense_is_refused(wrong):
    with pytest.raises(ValueError):
        information.value([], {}, {}, **wrong)


def make():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    unit = svc.create_business_unit("IT")
    r = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.2}, impact=LOSS,
                        estimate_uncertainty={"frequency": 4, "loss": 1.5})
    p = svc.create_risk(unit.id, "Outage", frequency={"type": "bernoulli", "p": 0.5}, impact=LOSS)
    close = svc.create_control(unit.id, "Backup", risk_ids=[r.id], impact_reduction=0.5, annual_cost=110_000,
                               implementation_status="PLANNED")
    svc.create_control(unit.id, "Second line", risk_ids=[p.id], frequency_reduction=0.9, annual_cost=1_000,
                       implementation_status="PLANNED")
    svc.create_control(unit.id, "No price", risk_ids=[r.id], impact_reduction=0.5, implementation_status="PLANNED")
    svc.create_control(unit.id, "In place", risk_ids=[r.id], impact_reduction=0.1, annual_cost=1, implementation_status="IMPLEMENTED")
    return svc, r, close


def test_the_service_finds_the_estimate_that_decides():
    svc, r, close = make()
    out = svc.value_of_information()
    assert [d["name"] for d in out["decisions"]] == ["Backup", "Second line"]
    first = out["estimates"][0]
    assert (first["id"], first["what"], first["factor"]) == (r.id, "frequency", 4)
    assert first["estimate"] == pytest.approx(0.2) and first["controls"][0]["name"] == "Backup"
    effect = estimate(out, "effect", close.id)
    assert effect["estimate"] == pytest.approx(0.5) and 0 < effect["controls"][0]["turns_at_value"] < 1
    assert any("No price" in n for n in out["notes"])
    value = next(v for v in svc.control_values()["controls"] if v["id"] == close.id)
    assert out["decisions"][0]["net_at_estimates"] == pytest.approx(value["net_benefit"])
    assert out == svc.value_of_information()   # the same data gives the same figures


def test_nothing_planned_and_wrong_input():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    assert svc.value_of_information()["estimates"] == []
    for wrong in ({"effect_factor": 1}, {"effect_factor": float("nan")}, {"remaining": 1.0}, {"remaining": True}):
        with pytest.raises(ValidationError):
            svc.value_of_information(**wrong)


def test_the_command_line_says_where_the_choice_turns(capsys):
    from riskmesh.presentation.cli import print_value_of_information
    print_value_of_information(make()[0].value_of_information())
    out = capsys.readouterr().out
    assert "Ransomware: how often" in out and "every 5 years" in out and "Backup" in out


def test_the_api_and_its_limits():
    from riskmesh.presentation.api import create_app
    with TestClient(create_app(make()[0], Settings(backend="memory", api_key=None))) as client:
        assert client.post("/api/simulations/value-of-information").json()["decisions"][0]["name"] == "Backup"
        assert client.post("/api/simulations/value-of-information?remaining=2").status_code in (400, 422)


def test_the_page_shows_the_estimates_and_the_choices():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.gui.views import InformationPage
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    page = InformationPage(make()[0], lambda: None)
    page.refresh()
    assert page.table.item(0, 0).text() == "Ransomware" and page.table.item(0, 6).text() == "Backup"
    assert page.decisions.rowCount() == 2 and "No price" in page.notes.text()
    page.close()
    app.processEvents()
