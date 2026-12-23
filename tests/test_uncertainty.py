"""The uncertainty of the inputs: estimates with a source or factors of their own, drawn, each draw exact."""

import pytest

from riskmesh.domain import uncertainty
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.services.closing import PreparationStopped
from riskmesh.storage import MemoryRepository

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 2_000_000}


def make(**risk):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    r = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5}, impact=LOSS, **risk)
    return svc, r


# -- where the factors come from --------------------------------------------------------------------

def test_the_factors_come_from_the_risk_then_calibration_then_the_source():
    f = uncertainty.factors({"estimate_source": "data"})
    assert (f["frequency"], f["loss"], f["loss_from"]) == (1.5, 1.5, "source: data")
    f = uncertainty.factors({})
    assert f["frequency"] == 3.0 and f["frequency_from"].startswith("no source")
    f = uncertainty.factors({"estimate_source": "judgement", "estimate_uncertainty": {"loss": 5}}, (1.0, 1.44))
    assert (f["loss"], f["loss_from"]) == (5.0, "the risk's own value")
    assert f["frequency"] == pytest.approx(1.2) and f["frequency_from"] == "calibration with incidents"
    # calibration that says less than the source (few incidents) does not widen it
    f = uncertainty.factors({"estimate_source": "data"}, (0.1, 10.0))
    assert (f["frequency"], f["frequency_from"]) == (1.5, "source: data")


@pytest.mark.parametrize("fields,message", [
    ({"estimate_source": "gut feeling"}, "source of the estimates"),
    ({"estimate_uncertainty": {"impact": 2}}, "frequency and loss"),
    ({"estimate_uncertainty": {"loss": 1}}, "above 1"),
    ({"estimate_uncertainty": {"loss": True}}, "above 1"),
])
def test_the_fields_are_checked(fields, message):
    with pytest.raises(ValidationError, match=message):
        make(**fields)


# -- the ranges ---------------------------------------------------------------------------------------

def test_a_loss_factor_of_two_gives_the_expected_loss_between_half_and_twice_today():
    svc, r = make(estimate_uncertainty={"frequency": 1.0001, "loss": 2})
    out = svc.input_uncertainty(draws=400)
    mean = out["figures"]["mean"]
    assert mean["p50"] == pytest.approx(mean["today"], rel=0.03)
    assert mean["p95"] / mean["today"] == pytest.approx(2, rel=0.05)
    assert mean["p5"] / mean["today"] == pytest.approx(0.5, rel=0.05)
    assert out["risks"][0]["loss_from"] == "the risk's own value"


def test_the_same_seed_gives_the_same_ranges_and_another_seed_others():
    svc, _ = make(estimate_source="elicitation")
    a = svc.input_uncertainty(draws=50, seed=1)["figures"]
    engine = svc._scoped_engine(svc._scoped_risks(None), None)
    factors = {rid: uncertainty.factors(engine[rid]) for rid in engine}
    one = uncertainty.propagate(engine, factors, draws=50, seed=1)["figures"]
    assert one == a
    assert uncertainty.propagate(engine, factors, draws=50, seed=2)["figures"] != a


def test_an_appetite_near_the_figures_is_breached_in_part_of_the_draws():
    svc, _ = make(estimate_source="judgement")
    p99 = svc.input_uncertainty(draws=50)["figures"]["p99"]["today"]
    svc.create_appetite("Board appetite", points=[{"loss": p99 * 1.05, "probability": 0.01}])
    out = svc.input_uncertainty(draws=100)
    a = out["appetite"][0]
    assert a["breached_today"] is False and 0.05 < a["share_breached"] < 0.95
    assert any("cannot say whether it is kept" in n for n in out["notes"])


def test_the_calculation_can_be_stopped_and_reports_its_progress():
    svc, _ = make()
    seen = []
    with pytest.raises(PreparationStopped):
        svc.input_uncertainty(draws=40, stop=lambda: len(seen) >= 3, progress=lambda pct, what: seen.append(pct))
    assert seen == [2, 5, 7]


def test_the_draws_are_checked():
    with pytest.raises(ValidationError, match="draws"):
        make()[0].input_uncertainty(draws=10)


# -- where the fields go -------------------------------------------------------------------------

def test_the_fields_go_through_the_api_and_excel():
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    svc, r = make(estimate_source="data", estimate_uncertainty={"loss": 4})
    client = TestClient(create_app(svc, Settings(backend="memory", auth_mode="none")))
    got = client.get(f"/api/risks/{r.id}").json()
    assert (got["estimate_source"], got["estimate_uncertainty"]) == ("data", {"loss": 4.0})
    assert client.patch(f"/api/risks/{r.id}", json={"estimate_source": "elicitation"}).status_code == 200
    assert svc.get_risk(r.id).estimate_source == "elicitation"
    other = RiskService(MemoryRepository())
    other.import_excel(svc.export_excel(), replace=True)
    copy = other.list_risks()[0]
    assert (copy.estimate_source, copy.estimate_uncertainty) == ("elicitation", {"loss": 4.0})


def test_the_command_line_prints_the_ranges_and_the_factors(capsys):
    from riskmesh.presentation.cli import print_uncertainty
    print_uncertainty(make(estimate_source="data")[0].input_uncertainty(draws=30), factors=True)
    out = capsys.readouterr().out
    for said in ("Expected annual loss", "High (95%)", "Ransomware", "source: data"):
        assert said in out


def test_the_risk_dialog_and_the_page():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.config import Settings
    from riskmesh.gui.app import MainWindow
    from riskmesh.gui.dialogs import RiskDialog
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    unit = w.svc.create_business_unit("IT")
    r = w.svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5}, impact=LOSS,
                          estimate_source="data", estimate_uncertainty={"loss": 4})
    d = RiskDialog(w.svc, w.svc.get_risk(r.id))
    v = d.values()
    assert (v["estimate_source"], v["estimate_uncertainty"]) == ("data", {"loss": 4.0})
    d.source.setCurrentIndex(d.source.findData(None))
    d.loss_unc.setValue(1.0)
    v = d.values()
    assert (v["estimate_source"], v["estimate_uncertainty"]) == (None, {})
    page = w.pages[w.PAGES.index("Sensitivity")]
    page.refresh()
    page.draws.setValue(30)
    page.calculate_ranges()
    page.background.work.result(timeout=120)
    page.background._check()
    assert page.ranges.item(0, 0).text() == "Expected annual loss" and page.range_notes.text()
    w.close()
    app.processEvents()


# -- estimates that are wrong together --------------------------------------------------------------

def _two(basis_a=None, basis_b=None):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    for name, basis in (("Ransomware", basis_a), ("Phishing", basis_b)):
        svc.create_risk(unit.id, name, frequency={"type": "poisson", "rate": 0.5}, impact=LOSS,
                        estimate_uncertainty={"frequency": 1.0001, "loss": 3}, estimate_basis=basis)
    return svc


def _width(out):
    m = out["figures"]["mean"]
    return m["p95"] / m["p5"]


def test_estimates_of_one_basis_widen_the_range_of_the_total():
    independent = _width(_two().input_uncertainty(draws=150, common=0, shared=0))
    common_only = _width(_two().input_uncertainty(draws=150))
    one_basis = _width(_two("IT workshop 2026", " it workshop 2026 ").input_uncertainty(draws=150))
    together = _width(_two().input_uncertainty(draws=150, common=1, shared=0))
    assert independent < common_only < one_basis < together
    # fully shared, two equal risks are one: the total spans the factor 3 each way, 9 in all
    assert together == pytest.approx(9, rel=0.08)


def test_the_result_says_how_the_errors_are_shared():
    svc = _two("IT workshop 2026", None)
    out = svc.input_uncertainty(draws=100)
    assert out["errors"] == {"common": 0.25, "shared": 0.5, "bases": 1, "without_basis": 1}
    assert {x["name"]: x["basis"] for x in out["risks"]} == {"Ransomware": "IT workshop 2026", "Phishing": None}
    assert any("1 of 2 risks have no basis" in n for n in out["notes"])
    assert "25%" in out["note"] and "50%" in out["note"]


@pytest.mark.parametrize("common,shared", [(-0.1, 0.5), (0.6, 0.5), (0.2, 1.1)])
def test_the_shares_are_checked(common, shared):
    with pytest.raises(ValidationError, match="common and shared"):
        _two().input_uncertainty(common=common, shared=shared)


def test_the_basis_is_trimmed_and_checked():
    svc, r = make(estimate_basis="  Workshop  ")
    assert svc.get_risk(r.id).estimate_basis == "Workshop"
    with pytest.raises(ValidationError, match="200 characters"):
        svc.update_risk(r.id, estimate_basis="x" * 201)


def test_the_appetite_of_a_unit_is_checked_in_the_draws_too():
    """It was left out, and the report then said "within" without having looked."""
    svc, r = make()
    top = svc.list_business_units()[0]
    below = svc.create_business_unit("Operations", parent_id=top.id)
    other = svc.create_business_unit("Finance")
    svc.create_risk(below.id, "Outage", frequency={"type": "poisson", "rate": 0.5}, impact=LOSS)
    svc.create_risk(other.id, "Fraud", frequency={"type": "poisson", "rate": 5.0}, impact=LOSS)
    p99 = svc.simulation_report(unit_id=top.id)["total"]["p99"]
    svc.create_appetite("IT", [{"loss": p99 * 1.1, "probability": 0.01}], business_unit_id=top.id)
    for unit_id in (None, top.id):
        a, = svc.input_uncertainty(unit_id=unit_id)["appetite"]
        assert not a["breached_today"] and 0.2 < a["share_breached"] < 0.8
        d = svc.management_report(unit_id=unit_id)
        assert d["appetite"][0]["status"] == ("likely" if a["share_breached"] > 0.5 else "uncertain")
        assert "The losses are within every risk appetite." not in d["summary"]


def test_an_appetite_whose_uncertainty_cannot_be_calculated_is_not_called_within(monkeypatch):
    svc, r = make()
    svc.create_appetite("All", [{"loss": 1e12, "probability": 0.5}])
    assert svc.management_report()["appetite"][0]["status"] == "within"

    def fails(*a, **k):
        raise ValidationError("not here")
    monkeypatch.setattr(svc, "input_uncertainty", fails)
    d = svc.management_report()
    assert d["appetite"][0]["status"] == "not_assessed" and any("could not be calculated" in s for s in d["summary"])
