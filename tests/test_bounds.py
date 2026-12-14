"""The total with independent risks, as modelled and with full correlation, and the seeds' spread."""

import pytest

from riskmesh.domain import bounds
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

POISSON = {"type": "poisson", "rate": 0.3}
LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 2_000_000}


def stats(mean, var, tvar):
    return {"mean": mean, "p99": var, "tvar99": tvar}


def make(correlation=None):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    a = svc.create_risk(unit.id, "Ransomware", frequency=POISSON, impact=LOSS)
    b = svc.create_risk(unit.id, "Cloud outage", frequency=POISSON, impact=LOSS)
    if correlation is not None:
        svc.create_correlation(a.id, b.id, correlation)
    return svc


# -- the summary ------------------------------------------------------------------------------------

def test_full_correlation_adds_up_the_risks_own_figures():
    r = bounds.summarise(stats(10, 100, 150), [stats(4, 60, 90), stats(6, 70, 120)], None,
                         [(1, stats(10, 100, 150))], 10_000, dependent=False, negative=False)
    assert r["rows"]["full_correlation"] == {"mean": 10, "var": 130, "tvar": 210, "tail_ratio": 210 / 130}
    assert r["rows"]["modelled"]["source"] == "exact" and r["rows"]["modelled"]["var"] == 100
    assert r["stability"]["against_exact"] == {"var": 0.0, "tvar": 0.0} and r["stability"]["agrees"]
    assert "Nothing in the model makes the risks depend" in r["notes"][0]


def test_the_modelled_figures_place_themselves_in_the_band_and_the_notes_say_what_is_wrong():
    simulated = [(1, stats(10, 110, 400)), (2, stats(10, 130, 420))]
    r = bounds.summarise(stats(10, 100, 150), [stats(5, 70, 100), stats(5, 70, 100)], None, simulated,
                         10_000, dependent=True, negative=True)
    assert r["rows"]["modelled"] == {"mean": 10, "var": 120, "tvar": 410, "tail_ratio": 410 / 120,
                                     "source": "simulation"}
    assert r["position"] == pytest.approx(0.5)
    assert r["stability"]["var_spread"] == pytest.approx(20 / 120) and r["stability"]["steady"] is False
    text = " ".join(r["notes"])
    for said in ("50% of the way", "no dependence can give", "negative", "3.4 times the P99",
                 "not enough for this tail"):
        assert said in text


def test_an_exact_figure_is_preferred_and_the_simulation_is_checked_against_it():
    r = bounds.summarise(stats(10, 100, 150), [stats(5, 70, 100), stats(5, 70, 100)], stats(10, 110, 160),
                         [(1, stats(10, 120, 170)), (2, stats(10, 120, 170))], 10_000, dependent=True,
                         negative=False)
    assert r["rows"]["modelled"]["source"] == "exact" and r["rows"]["modelled"]["var"] == 110
    assert r["stability"]["against_exact"]["var"] == pytest.approx(10 / 110)
    assert r["stability"]["agrees"] is False and r["stability"]["steady"] is True
    assert any("from the exact figure" in n for n in r["notes"])


# -- the service ------------------------------------------------------------------------------------

def test_independent_risks_give_the_exact_figure_and_a_simulation_that_agrees_with_it():
    svc = make()
    r = svc.dependence_bounds(n_trials=100_000, seeds=(1, 2, 3))
    rows = r["rows"]
    assert r["dependent"] is False and rows["modelled"]["var"] == rows["independent"]["var"]
    assert rows["independent"]["var"] < rows["full_correlation"]["var"]
    assert rows["full_correlation"]["mean"] == pytest.approx(rows["independent"]["mean"])
    assert abs(r["stability"]["against_exact"]["var"]) < 0.05
    assert [s["seed"] for s in r["stability"]["seeds"]] == [1, 2, 3]


def test_a_correlation_moves_the_total_towards_full_correlation_and_the_same_seeds_repeat():
    svc = make(correlation=0.8)
    r = svc.dependence_bounds(n_trials=50_000, seeds=(1, 2))
    rows = r["rows"]
    assert r["dependent"] is True
    assert rows["independent"]["tvar"] < rows["modelled"]["tvar"] <= rows["full_correlation"]["tvar"] * 1.05
    assert 0 < r["position"] < 1.2
    again = svc._dependence_bounds(True, None, 50_000, (1, 2))  # not the remembered one
    assert again["stability"]["seeds"] == r["stability"]["seeds"]


@pytest.mark.parametrize("kwargs,message", [({"n_trials": 500}, "n_trials"), ({"seeds": ()}, "seeds"),
                                            ({"seeds": (1, 1)}, "seeds"),
                                            ({"n_trials": 1_000_000, "seeds": (1, 2, 3)}, "2,000,000")])
def test_the_settings_are_checked(kwargs, message):
    with pytest.raises(ValidationError, match=message):
        make().dependence_bounds(**kwargs)


def test_the_command_line_prints_the_three_totals(capsys):
    from riskmesh.presentation.cli import print_bounds
    print_bounds(make(correlation=0.5).dependence_bounds(n_trials=10_000, seeds=(1, 2)))
    out = capsys.readouterr().out
    for said in ("Independent risks", "As modelled", "Full correlation", "seed 2", "Spread between the seeds"):
        assert said in out


def test_the_aggregation_page_checks_the_dependence_on_request():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.config import Settings
    from riskmesh.gui.app import MainWindow
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    unit = w.svc.create_business_unit("IT")
    for name in ("Ransomware", "Cloud outage"):
        w.svc.create_risk(unit.id, name, frequency=POISSON, impact=LOSS)
    page = w.pages[w.PAGES.index("Aggregation")]
    page.refresh()
    assert page.bounds.rowCount() == 0  # not before it is asked for: it simulates
    page.check_bounds()
    assert [page.bounds.item(i, 0).text() for i in range(3)] == [
        "Independent risks", "As modelled", "Full correlation"]
    assert "5 seeds" in page.bounds_notes.text()
    page.refresh()
    assert page.bounds.rowCount() == 0  # other data or another selection: check again
    w.close()
    app.processEvents()
