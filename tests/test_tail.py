"""Who causes the bad years: TVaR split over risks, units and categories (Euler allocation)."""
import json

import numpy as np
import pytest

from riskmesh.domain import risk_model
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def test_by_hand():
    # ten years; P80 is 8 (8 of the 10 years are at most that), the worst 20% are years 9 and 10
    a = np.array([0, 0, 0, 0, 0, 0, 0, 0, 10, 40], dtype=float)
    b = np.array([1, 2, 3, 4, 5, 6, 7, 8, 40, 10], dtype=float)
    c = np.zeros(10)
    out = risk_model.tail_contributions({"a": a, "b": b, "c": c}, level=80)
    assert out["var"] == 8 == risk_model.sample_percentile(a + b, 80)
    assert out["tail_years"] == 2 and out["tvar"] == pytest.approx(50)
    assert {k: v["contribution"] for k, v in out["contributions"].items()} == pytest.approx({"a": 25, "b": 25, "c": 0})
    assert out["contributions"]["c"]["std_error"] == 0
    assert out["tvar"] == pytest.approx(risk_model.loss_statistics(a + b + c, (), tail_level=80)["tvar80"])


def test_one_year_in_the_tail_has_no_standard_error():
    out = risk_model.tail_contributions({"a": np.arange(10.0)}, level=95)
    assert out["tail_years"] == 1 and out["contributions"]["a"] == {"contribution": 9.0, "std_error": None}


@pytest.mark.parametrize("level", [0, 100, -1, 101])
def test_level_outside(level):
    with pytest.raises(ValueError):
        risk_model.tail_contributions({"a": np.ones(10)}, level)
    with pytest.raises(ValueError):
        risk_model.tail_contributions({}, 99)


def two_kinds():
    """A frequent small risk with the larger expected loss, and a rare large one that makes the bad years."""
    svc = RiskService(MemoryRepository())
    top = svc.create_business_unit("Group")
    it = svc.create_business_unit("IT", parent_id=top.id)
    svc.create_risk(it.id, "Frequent", category="operational", frequency={"type": "poisson", "rate": 20},
                    impact={"dist": "fixed", "value": 10_000})
    svc.create_risk(top.id, "Rare", category="hazard", frequency={"type": "bernoulli", "p": 0.02},
                    impact={"dist": "fixed", "value": 5_000_000})
    svc.create_risk(it.id, "No category", frequency={"type": "poisson", "rate": 1},
                    impact={"dist": "fixed", "value": 1_000})
    return svc, top, it


def test_the_rare_risk_causes_the_bad_years():
    svc, top, it = two_kinds()
    out = svc.tail_contributions(20_000, seed=7, engine="monte_carlo")
    rows = {r["name"]: r for r in out["risks"]}
    assert rows["Frequent"]["mean"] > rows["Rare"]["mean"]       # 200,000 against about 100,000 a year
    assert out["risks"][0]["name"] == "Rare"  # but the rare one is the tail
    assert rows["Rare"]["share"] > 0.9
    for rows_ in (out["risks"], out["categories"]):
        assert sum(r["contribution"] for r in rows_) == pytest.approx(out["tvar"], rel=1e-12)
        assert sum(r["share"] for r in rows_) == pytest.approx(1)
    assert {c["category"] for c in out["categories"]} == {"operational", "hazard", None}
    units = {u["name"]: u for u in out["business_units"]}
    assert units["Group"]["rolled_up"]["contribution"] == pytest.approx(out["tvar"])
    assert units["Group"]["own"]["risk_count"] == 1 and units["IT"]["rolled_up"]["risk_count"] == 2
    assert sum(u["own"]["contribution"] for u in units.values()) == pytest.approx(out["tvar"])
    assert out["tvar"] == pytest.approx(svc.simulate(20_000, 7).report()["total"]["tvar99"])
    # the same data and seed give the same figures; nothing is stored as a run
    assert svc.tail_contributions(20_000, seed=7, engine="monte_carlo") == out and svc.list_runs() == []
    assert svc.tail_contributions(20_000, seed=7, unit_id=it.id)["tvar"] < out["tvar"]
    assert svc.tail_contributions(20_000, seed=7, level=90)["level"] == 90


def test_few_tail_years_get_a_note_and_bad_levels_are_refused():
    svc, *_ = two_kinds()
    assert "note" not in svc.tail_contributions(10_000, engine="monte_carlo")
    assert svc.tail_contributions(1_000, engine="monte_carlo")["note"].startswith("Only ")  # about 10, more with ties
    for level in (49, 99.95, 100):
        with pytest.raises(ValidationError):
            svc.tail_contributions(1_000, level=level)


def test_independent_risks_are_split_exactly():
    """No simulation: the rare risk's 5 million is in every tail year, and the rest is the frequent one's."""
    svc, top, it = two_kinds()
    exact = svc.tail_contributions()
    assert exact["engine"] == "analytic" and exact["n_trials"] is None and "note" not in exact
    rows = {r["name"]: r for r in exact["risks"]}
    assert rows["Rare"]["contribution"] == pytest.approx(5_000_000, rel=1e-9) and rows["Rare"]["std_error"] is None
    from riskmesh.domain import analytic
    total = analytic.aggregate([analytic._specs(r, True) for r in svc._scoped_engine(svc._scoped_risks(None), None)
                                .values()])
    assert exact["tvar"] == pytest.approx(total.tvar(0.99), rel=1e-12)
    for rows_ in (exact["risks"], exact["categories"]):
        assert sum(r["contribution"] for r in rows_) == pytest.approx(exact["tvar"], rel=1e-12)
    assert svc.tail_contributions(engine="analytic") == exact == svc.tail_contributions(engine="independent")


def test_monte_carlo_agrees_within_its_standard_errors():
    """With continuous losses (no atom at VaR, which Monte Carlo would count whole) the two agree."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    for name, rate, p10, p90 in (("Often", 5.0, 5_000, 50_000), ("Sometimes", 0.5, 50_000, 2_000_000),
                                 ("Seldom", 0.03, 1_000_000, 40_000_000)):
        svc.create_risk(unit.id, name, {"type": "poisson", "rate": rate},
                        {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90})
    exact = {r["name"]: r["contribution"] for r in svc.tail_contributions()["risks"]}
    simulated = svc.tail_contributions(400_000, seed=3, engine="monte_carlo")
    for r in simulated["risks"]:
        assert abs(r["contribution"] - exact[r["name"]]) < 4 * r["std_error"]


def test_correlated_risks_are_simulated_and_say_why():
    from riskmesh.services.datasets import seed
    svc = RiskService(MemoryRepository())
    seed(svc, "demo")
    auto = svc.tail_contributions(20_000)
    assert auto["engine"] == "monte_carlo" and "pairs of risks are correlated" in auto["note"]
    assert all(r["std_error"] is not None for r in auto["risks"])
    with pytest.raises(ValidationError, match="cannot be calculated exactly"):
        svc.tail_contributions(engine="analytic")
    independent = svc.tail_contributions(engine="independent")
    assert independent["engine"] == "analytic" and "as if the risks were independent" in independent["note"]
    with pytest.raises(ValidationError, match="engine"):
        svc.tail_contributions(engine="exact")


def test_controls_are_used():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "R", frequency={"type": "poisson", "rate": 1}, impact={"dist": "fixed", "value": 1000},
                    residual_impact={"dist": "fixed", "value": 100})
    after, before = svc.tail_contributions(1_000), svc.tail_contributions(1_000, residual=False)
    assert after["residual"] and not before["residual"]
    assert before["tvar"] == pytest.approx(10 * after["tvar"])


def test_the_api():
    pytest.importorskip("httpx")
    from test_security import Api
    api = Api()
    svc = api.svc
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "R", frequency={"type": "poisson", "rate": 1}, impact={"dist": "fixed", "value": 1000})
    assert api.client.post("/api/simulations/tail").status_code == 401
    got = api.call("viewer", "POST", "/api/simulations/tail?n_trials=1000&level=95")
    assert got.status_code == 200 and got.json()["risks"][0]["share"] == 1 and got.json()["level"] == 95
    for bad in ("n_trials=10", "n_trials=2000000", "level=99.99"):
        assert api.call("viewer", "POST", f"/api/simulations/tail?{bad}").status_code == 422


def test_the_command_line(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "d.json").as_posix()}"\n', encoding="utf-8")
    assert main(["--config", str(cfg), "demo"]) == 0
    capsys.readouterr()
    out_file = tmp_path / "tail.json"
    assert main(["--config", str(cfg), "tail", "--trials", "2000", "--level", "95", "--json", str(out_file)]) == 0
    text = capsys.readouterr().out
    assert "TVaR 95" in text and "Category" in text and "add up to the TVaR" in text
    assert json.loads(out_file.read_text(encoding="utf-8"))["n_trials"] == 2000
    assert main(["--config", str(cfg), "tail", "--trials", "5"]) == 1
