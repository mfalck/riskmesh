"""What a report's tail figures can bear: too few years, what each tail rests on, and assumptions that do not fit together."""

import json

import numpy as np
import pytest
from scipy import stats

from riskmesh.domain import risk_model, soundness
from riskmesh.presentation import cli
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import JsonRepository, MemoryRepository
from riskmesh.storage.sql_store import SqlRepository

LOGNORMAL = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000}
SPLICED = {"dist": "spliced", "body": LOGNORMAL, "threshold": 150_000, "tail_share": 0.12, "xi": 0.3, "scale": 80_000}
FIXED = {"dist": "fixed", "value": 50_000}
RATE = {"type": "poisson", "rate": 0.5}


@pytest.fixture(params=["json", "sql"])
def stored(request, tmp_path):
    repo = JsonRepository(tmp_path / "d.json") if request.param == "json" else SqlRepository(f"sqlite:///{tmp_path / 'd.db'}")
    yield RiskService(repo)
    repo.close()


def make(svc, *risks):
    unit = svc.create_business_unit("IT")
    return [svc.create_risk(unit.id, f"Risk {i}", **{"frequency": RATE, "impact": LOGNORMAL, **r})
            for i, r in enumerate(risks)]


def kinds(report):
    return [w["kind"] for w in report["checks"]["warnings"]]


def simulated(years, p99=100.0, se=None):
    errors = {"p99": se, "tvar99": None}
    return {"n_trials": years, "total": {"p99": p99, "tvar99": 0.0}, "total_std_errors": errors}


# -- the simulation -----------------------------------------------------------------------------------------------

def test_the_fewest_years_are_those_the_engine_gives_an_error_for():
    losses = np.random.default_rng(1).lognormal(10, 1, soundness.FEWEST_YEARS)
    assert risk_model.sampling_errors(losses)["p99"] is not None
    assert risk_model.sampling_errors(losses[:-20])["p99"] is None


def test_too_few_years_and_a_wide_interval_are_said_and_an_exact_report_says_nothing():
    few = soundness.simulated_years(simulated(2_000))
    assert [w["kind"] for w in few] == ["too_few_years"] and "about 20 of 2,000" in few[0]["text"]
    assert soundness.simulated_years(simulated(20_000, se=6.0)) == []                      # 1.645 x 6 = 9.9%
    wide = soundness.simulated_years(simulated(20_000, se=12.2))                           # 20.1%
    assert [w["kind"] for w in wide] == ["imprecise"]
    assert "within 20%" in wide[0]["text"] and "80,000" in wide[0]["text"]
    assert "analytic engine" in soundness.simulated_years(simulated(400_000, se=12.2))[0]["text"]
    assert soundness.simulated_years({"n_trials": None, "total": {}}) == []


# -- what a tail rests on --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("spec,basis", [
    (LOGNORMAL, "assumed"), (FIXED, "bounded"), ({"dist": "pert", "min": 1, "mode": 2, "max": 9}, "bounded"),
    ({"dist": "uniform", "min": 1, "max": 9}, "bounded"), ({"dist": "gamma", "params": {"a": 2, "scale": 3}}, "assumed"),
    (SPLICED, "entered"), ({"dist": "sum", "parts": [{"impact": FIXED}, {"impact": SPLICED}]}, "entered"),
    ({"dist": "primary_secondary", "primary": FIXED, "probability": 0.3, "secondary": LOGNORMAL}, "assumed"),
    ({"dist": "mixture", "parts": [{"weight": 1, "impact": SPLICED}, {"weight": 2, "impact": LOGNORMAL}]}, "assumed"),
])
def test_the_basis_of_each_form_of_loss(spec, basis):
    assert soundness.tail_basis(spec) == basis
    assert soundness.tail_basis(SPLICED, fitted=True) == "fitted"


def test_infinite_variance_is_that_of_the_pareto_tail():
    """The variance of a generalised Pareto is finite below a shape of 0.5 (scipy, independently)."""
    for xi in (0.3, 0.49, 0.5, 0.8):
        assert soundness.infinite_variance({**SPLICED, "xi": xi}) == (not np.isfinite(stats.genpareto(xi).var()))
    assert soundness.infinite_variance({"dist": "sum", "parts": [{"impact": FIXED}, {"impact": {**SPLICED, "xi": 0.7}}]})
    assert not soundness.infinite_variance(LOGNORMAL)


def test_a_tail_fitted_to_losses_is_so_until_someone_changes_it(stored):
    r, _ = make(stored, {}, {"impact": FIXED})
    losses = stats.lognorm(s=1.2, scale=60_000).rvs(size=160, random_state=7)
    for i, x in enumerate(losses):
        stored.create_observation(f"{2020 + i % 6}-{1 + i % 12:02}-10", "Cyber", risk_id=r.id, loss=float(x))
    stored.apply_calibration(r.id, frequency=False, tail=True, reason="160 losses")
    tail = stored.run_analysis("compare")["checks"]["tail"]
    assert {x["name"]: x["basis"] for x in tail["risks"]} == {"Risk 0": "fitted", "Risk 1": "bounded"}
    means = {x["name"]: x["expected_loss"] for x in tail["risks"]}
    assert tail["by_basis"]["fitted"]["share_of_expected_loss"] == pytest.approx(means["Risk 0"] / sum(means.values()))
    changed = {**stored.get_risk(r.id).impact}
    changed["scale"] *= 2
    stored.update_risk(r.id, impact=changed)
    assert {x["name"]: x["basis"] for x in stored.run_analysis("compare")["checks"]["tail"]["risks"]}["Risk 0"] == "entered"


def test_the_tail_after_controls_is_that_of_the_loss_after_controls():
    svc = RiskService(MemoryRepository())
    make(svc, {"residual_impact": FIXED})
    assert svc.run_analysis("single", residual=False)["checks"]["tail"]["risks"][0]["basis"] == "assumed"
    assert svc.run_analysis("single", residual=True)["checks"]["tail"]["risks"][0]["basis"] == "bounded"


# -- assumptions that do not fit together -----------------------------------------------------------------------------

def test_more_than_once_a_year_against_at_most_once(stored):
    once = {"type": "bernoulli", "p": 0.2}
    a, b, c = make(stored, {"frequency": once}, {"frequency": once}, {})
    for day in ("2025-03-01", "2025-11-01"):
        stored.create_observation(day, "Cyber", risk_id=a.id)
        stored.create_observation(day, "Cyber", risk_id=c.id)       # a rate allows it
    stored.create_observation("2023-03-01", "Cyber", risk_id=b.id)
    stored.create_observation("2024-03-01", "Cyber", risk_id=b.id)     # 366 days later
    found = [w for w in stored.run_analysis("compare")["checks"]["warnings"] if w["kind"] == "at_most_once"]
    assert [w["risks"] for w in found] == [["Risk 0"]]


def test_a_correlation_on_top_of_a_shared_driver_and_correlations_left_out():
    svc = RiskService(MemoryRepository())
    a, b = make(svc, {}, {})
    svc.create_correlation(a.id, b.id, 0.5)
    assert kinds(svc.run_analysis("compare")) == ["dependence_left_out"]
    simulation = {"engine": "monte_carlo", "n_trials": 10_000}
    assert not {"dependence_left_out", "joined_twice"} & set(kinds(svc.run_analysis("compare", **simulation)))
    d = svc.create_driver("Phishing", uncertainty=1.0)
    for r in (a, b):
        svc.create_driver_effect(d.id, r.id, frequency_sensitivity=1.0)
    assert "joined_twice" not in kinds(svc.run_analysis("compare", **simulation))      # it does not vary
    svc.update_driver(d.id, uncertainty=2.0)
    found = svc.run_analysis("compare", **simulation)["checks"]["warnings"]
    assert [w["risks"] for w in found if w["kind"] == "joined_twice"] == [["Risk 0 / Risk 1"]]


# -- one loss counted more than once -----------------------------------------------------------------------------------

def twice(report):
    return [w for w in report["checks"]["warnings"] if w["kind"] == "double_count"]


def test_risks_with_the_same_scenario_are_said_with_the_most_that_counts_twice(stored):
    """Expected losses 0.5 x 50,000, 100,000 and 10,000, so 25,000, 50,000 and 5,000: all but the largest is 30,000."""
    a, b, c, d = make(stored, *({"impact": {"dist": "fixed", "value": v}} for v in (50_000, 100_000, 10_000, 40_000)))
    before = stored.run_analysis("compare")
    assert twice(before) == []
    stored.update_risk(a.id, scenario_ids=["RANSOM"])
    assert twice(stored.run_analysis("compare")) == []
    stored.update_risk(b.id, scenario_ids=["RANSOM", "THEFT"])
    stored.update_risk(c.id, scenario_ids=["THEFT"])
    after = stored.run_analysis("compare")
    found, = twice(after)
    assert found["risks"] == ["Risk 0 + Risk 1 + Risk 2"]
    assert "Up to 30,000 of the expected loss of 100,000 a year" in found["text"]
    assert after["residual"] == before["residual"]           # a warning only: all are still counted


def test_only_risks_in_the_figures_count():
    svc = RiskService(MemoryRepository())
    make(svc, {"scenario_ids": ["RANSOM"]})
    other = svc.create_business_unit("Sales")
    svc.create_risk(other.id, "Elsewhere", RATE, FIXED, scenario_ids=["RANSOM"])
    assert len(twice(svc.run_analysis("compare"))) == 1
    assert twice(svc.run_analysis("compare", unit_id=other.id)) == []


def test_groups_of_the_reference_data_count_too():
    svc = RiskService(MemoryRepository())
    make(svc, {"scenario_ids": ["X-1"]}, {"scenario_ids": ["X-2"]}, {"scenario_ids": ["X-3"]})
    assert twice(svc.run_analysis("compare")) == []
    data = {"_meta": {"title": "Overlap", "version": "1"}, "types": {f"X-{i}": "Loss" for i in (1, 2, 3)},
            "groups": [{"id": "G1", "label": "Outage", "members": ["X-1", "X-2"]}]}
    svc.import_reference_data(json.dumps(data).encode(), "overlap.json")
    assert [w["risks"] for w in twice(svc.run_analysis("compare"))] == [["Risk 0 + Risk 1"]]


def test_sets_that_share_a_risk_are_one_and_the_largest_is_first():
    risks = [{"id": i, "name": i} for i in "abcdef"]
    means = dict(zip("abcdef", (1, 2, 3, 40, 50, -5)))
    found, = soundness.double_counts(risks, means, ["ab", "de", "bc", "ax", "f", "abc"])
    assert found["risks"] == ["d + e", "a + b + c"]
    assert "Up to 43 of the expected loss of 96" in found["text"]
    assert soundness.double_counts(risks, means, ["ax"]) == []


def test_a_copula_that_nothing_uses_is_said():
    risks = [{"id": i, "name": i, "impact": LOGNORMAL, "frequency": RATE, "most_in_a_year": 0} for i in "ab"]
    t = {"copula": "t", "tail_stress": None}
    assert [w["kind"] for w in soundness.contradictions(risks, [], {}, t)] == ["copula_without_pairs"]
    assert soundness.contradictions(risks, [("a", "b", 0.3)], {}, t) == []
    assert soundness.contradictions(risks, [], {}, {"copula": "gaussian", "tail_stress": None}) == []


# -- beside the report, not in it ----------------------------------------------------------------------------------------

def test_the_checks_change_no_figure_and_are_not_stored(stored):
    r, = make(stored, {})
    first = stored.run_analysis("compare")
    again = stored.run_analysis("compare")
    assert again["run"]["cached"] and again["checks"] == first["checks"]
    plain = stored.compare_inherent_residual(10_000, 42, None, "analytic")
    assert {k: v for k, v in first.items() if k not in ("run", "checks")} == plain and "checks" not in plain
    assert stored.reproduce_run(first["run"]["id"])["reproducible"]
    few = stored.run_analysis("single", "monte_carlo", 1_000)
    stored.update_risk(r.id, impact=FIXED)
    old = stored.get_run(few["run"]["id"])      # the risks are no longer those it was made of
    assert old["run"]["stale"] and old["checks"]["tail"] is None and kinds(old) == ["too_few_years"]
    json.dumps(first)


def test_the_command_line_prints_them(capsys):
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    cli.print_checks(svc.run_analysis("compare", "monte_carlo", 1_000)["checks"])
    out = capsys.readouterr().out
    assert "assumed by the chosen distribution" in out and "about 10 of 1,000 simulated years" in out


def test_the_desktop_shows_them_in_danish(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from riskmesh.config import Settings
    from riskmesh.gui import i18n
    from riskmesh.gui.app import MainWindow
    from riskmesh.gui.pages import AnalysisPage
    assert app is not None
    i18n.set_language("da")
    try:
        w = MainWindow(Settings(backend="memory", user_name="tester"))
        seed_demo(w.svc)
        w.show()
        page = next(p for p in w.pages if isinstance(p, AnalysisPage))
        w.nav.setCurrentRow(w.pages.index(page))
        page.show_report(w.svc.run_analysis("compare", "monte_carlo", 1_000))
        i18n.translate(w)
        lines = page.checks.text().split("\n")
        assert lines[0].startswith("P99 og TVaR 99 bygger på cirka 10 af 1,000")
        assert lines[1].startswith("Forbundet både af en korrelation") and len(lines) == 2
        for r in w.svc.list_risks()[:2]:
            w.svc.update_risk(r.id, scenario_ids=["RANSOM"])
        page.show_report(w.svc.run_analysis("compare"))
        i18n.translate(w)
        assert any(x.startswith("Kan være det samme tab") and "Op til" in x for x in page.checks.text().split("\n"))
        page.show_report(w.svc.run_analysis("compare", "monte_carlo", 1_000))
        i18n.translate(w)
        assert "antaget ud fra den valgte fordeling" in page.margins.text()
        assert {page.per_risk.item(i, 6).text() for i in range(7)} == {"antaget", "begrænset"}
        w.close()
    finally:
        i18n.set_language("en")
