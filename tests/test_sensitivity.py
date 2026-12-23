"""The sensitivity of each input: each risk's frequency and loss moved down and up, exactly."""

import pytest

from riskmesh.domain import sensitivity
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 2_000_000}


def make(appetite_at=None):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    big = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5}, impact=LOSS)
    small = svc.create_risk(unit.id, "Phishing", frequency={"type": "poisson", "rate": 2},
                            impact={"dist": "fixed", "value": 10_000})
    if appetite_at:
        svc.create_appetite("Board appetite", points=[{"loss": appetite_at, "probability": 0.01}])
    return svc, big, small


def test_a_poisson_frequency_and_a_loss_moved_20_percent_move_the_mean_by_40_percent_of_the_risk():
    svc, big, small = make()
    r = svc.input_sensitivity(0.2)
    rows = {(x["risk"], x["input"]): x for x in r["inputs"]}
    for risk in (big, small):
        own = svc.simulation_report(engine="analytic")["risks"]
        mean = next(x["mean"] for x in own if x["id"] == risk.id)
        for what in ("frequency", "loss"):
            assert rows[(risk.name, what)]["swing_mean"] == pytest.approx(0.4 * mean, rel=1e-6)
            assert rows[(risk.name, what)]["low"]["p99"] < r["base"]["p99"] < rows[(risk.name, what)]["high"]["p99"]
    assert r["inputs"][0]["risk"] == "Ransomware"  # the largest swing of the P99 first
    assert r["base"]["p99"] == pytest.approx(svc.simulation_report(engine="analytic")["total"]["p99"])


def test_an_estimate_that_decides_the_appetite_is_named():
    svc, *_ = make()
    p99 = svc.input_sensitivity()["base"]["p99"]
    svc, *_ = make(appetite_at=p99 * 1.02)  # kept today, but only just
    r = svc.input_sensitivity(0.2)
    assert r["base"]["appetite"][0]["breached"] is False
    flipped = [x for x in r["inputs"] if x["low"]["appetite"][0]["breached"] != x["high"]["appetite"][0]["breached"]]
    assert flipped and any("decide" in n and "Ransomware" in n for n in r["notes"])


def test_any_named_loss_is_scaled_and_one_that_cannot_be_keeps_it_and_says_so(monkeypatch):
    risks = {"a": {"id": "a", "name": "Odd", "frequency": {"type": "poisson", "rate": 1},
                   "impact": {"dist": "expon", "params": {"scale": 50_000}}}}
    assert all(x["scalable"] for x in sensitivity.tornado(risks)["inputs"])
    monkeypatch.setattr(sensitivity, "scale_impact", lambda spec, k: None)
    r = sensitivity.tornado(risks)
    assert [(x["input"], x["scalable"]) for x in r["inputs"]] == [("frequency", True), ("loss", False)]
    assert any("cannot be scaled" in n for n in r["notes"])


@pytest.mark.parametrize("swing", [0, 0.95, True, "0.2"])
def test_the_swing_is_checked(swing):
    with pytest.raises(ValidationError, match="swing"):
        make()[0].input_sensitivity(swing)


def test_the_command_line_lists_the_largest_first(capsys):
    from riskmesh.presentation.cli import print_sensitivity
    print_sensitivity(make()[0].input_sensitivity(), "mean")
    out = capsys.readouterr().out.splitlines()
    assert "Expected annual loss" in out[0] and out[2].startswith("Ransomware")


def test_the_sensitivity_page_calculates_on_request():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.config import Settings
    from riskmesh.gui.app import MainWindow
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    unit = w.svc.create_business_unit("IT")
    w.svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5}, impact=LOSS)
    page = w.pages[w.PAGES.index("Sensitivity")]
    page.refresh()
    assert page.table.rowCount() == 0 and page.chart.rows == []
    page.calculate()
    assert page.table.rowCount() == 2 and len(page.chart.rows) == 2
    page.measure.setCurrentIndex(page.measure.findData("mean"))
    assert page.chart.x_label.startswith("Expected annual loss")
    page.swing.setValue(30)
    assert page.table.rowCount() == 0  # another swing: calculate again
    w.close()
    app.processEvents()
