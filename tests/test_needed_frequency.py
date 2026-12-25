"""How often an event must happen before an investment pays for itself (domain/decisions.py)."""

import pytest

from riskmesh.domain.decisions import how_often
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


@pytest.fixture
def svc():
    return RiskService(MemoryRepository())


def test_the_question_turned_around(svc):
    n = svc.needed_frequency(500_000, 50_000_000)
    assert n["events_a_year"] == pytest.approx(0.01) and n["text"] == "every 100 years"
    assert svc.needed_frequency(500_000, 50_000_000, 0.5)["text"] == "every 50 years"
    assert svc.needed_frequency(500_000, 100_000)["text"] == "5 times a year"


@pytest.mark.parametrize("values", [(0, 1), (1, 0), (-1, 1), (1, 1, 0), (1, 1, 1.5), (float("nan"), 1), (True, 1)])
def test_what_cannot_be_answered_is_refused(svc, values):
    with pytest.raises(ValidationError):
        svc.needed_frequency(*values)


@pytest.mark.parametrize("events,text", [
    (None, ""), (0, "never"), (2, "2 times a year"), (1, "once a year"), (0.5, "every 2 years"),
    (0.12, "every 8.3 years"), (0.025, "every 40 years"), (0.0008, "every 1,200 years")])
def test_how_often_in_words(events, text):
    assert how_often(events) == text


@pytest.mark.parametrize("status", ["PLANNED", "IMPLEMENTED"])
@pytest.mark.parametrize("frequency", [{"type": "poisson", "rate": 0.2}, {"type": "bernoulli", "p": 0.2}])
def test_at_the_needed_frequency_a_control_just_pays(svc, status, frequency):
    """Checked by giving the risk that frequency: the control's net value is then nothing."""
    unit = svc.create_business_unit("Unit")
    impact = {"dist": "fixed", "value": 1_000_000}
    r = svc.create_risk(unit.id, "Rare and large", frequency, impact)
    c = svc.create_control(unit.id, "Control", annual_cost=50_000, impact_reduction=0.5, risk_ids=[r.id])
    svc.update_control(c.id, implementation_status=status)
    v = svc.control_values()["controls"][0]
    assert v["frequency_without"] == pytest.approx(0.2)
    key = "rate" if "rate" in frequency else "p"
    svc.update_risk(r.id, frequency={**frequency, key: v["needed_frequency"]})
    again = svc.control_values()["controls"][0]
    assert again["net_benefit"] == pytest.approx(0, abs=1)
    assert again["frequency_without"] == pytest.approx(again["needed_frequency"])


def test_the_dialog_answers_at_once(svc, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from riskmesh.gui.dialogs import NeededFrequencyDialog
    dialog = NeededFrequencyDialog(svc)
    assert "every 100 years" in dialog.answer.text()
    dialog.effect.setValue(50)
    assert "every 50 years" in dialog.answer.text()
    dialog.cost.setValue(6_000_000)
    assert "every 4,2 years" in dialog.answer.text()
    app.processEvents()
