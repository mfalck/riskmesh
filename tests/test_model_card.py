"""The model card: the facts of a set of figures and the conditions for using them."""

import pytest

from riskmesh.domain import modelcard
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def make(*sources):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    risks = [svc.create_risk(unit.id, f"Risk {i}", frequency={"type": "poisson", "rate": 0.5},
                             impact={"dist": "lognorm_p10_p90", "p10": 10_000 * (i + 1), "p90": 500_000 * (i + 1)},
                             estimate_source=s) for i, s in enumerate(sources)]
    return svc, unit, risks


def facts(judgement=0.2, last_check=None, dependence=None, included=True, **extra):
    return {"inputs": {"risks": 4, "share_of_expected_loss": {"judgement": judgement}, "old": 0},
            "method": {"dependence": dependence, "dependence_included": included},
            "outcomes": {"last_check": last_check}, **extra}


# -- the rules -------------------------------------------------------------------------------------

def test_figures_resting_on_judgement_are_orders_of_magnitude():
    c = modelcard.conditions(facts(judgement=0.8))
    assert any("80% of the expected loss rests on judgement" in x for x in c["cautions"])
    assert not any("planning" in x for x in c["fit_for"])
    c = modelcard.conditions(facts(judgement=0.3))
    assert not any("rests on judgement" in x for x in c["cautions"])
    assert any("planning" in x for x in c["fit_for"])


def test_the_forecast_check_decides_whether_the_figures_have_held():
    assert any("not yet been checked" in x for x in modelcard.conditions(facts())["cautions"])
    held = {"period": "2025", "summary": "2 risks had incidents against 2.1 expected", "frequency": "as_expected",
            "p90": "as_expected", "p99": None, "weak": True}
    c = modelcard.conditions(facts(last_check=held))
    assert any("have held against outcomes" in x for x in c["fit_for"])
    assert any("only find large errors" in x for x in c["cautions"])
    failed = {**held, "frequency": "more_than_expected", "weak": False}
    c = modelcard.conditions(facts(last_check=failed))
    assert any("did not hold" in x for x in c["cautions"]) and not any("held against" in x for x in c["fit_for"])


def test_dependence_left_out_and_undecidable_appetites_are_named():
    c = modelcard.conditions(facts(dependence="2 pairs of risks are correlated", included=False))
    assert any("too light" in x for x in c["cautions"])
    ranges = {"figures": {"p99": {"p5": 1.0, "p95": 9.0}},
              "appetite": [{"name": "Board", "share_breached": 0.4}, {"name": "Clear", "share_breached": 0.01}]}
    c = modelcard.conditions(facts(checks={"uncertainty": ranges}))
    assert any("'Board' is kept cannot be decided" in x for x in c["cautions"])
    assert not any("'Clear'" in x for x in c["cautions"])


# -- the card ---------------------------------------------------------------------------------------

def test_the_card_counts_the_sources_by_their_share_of_the_expected_loss():
    svc, _, risks = make("data", "data", "judgement", None)
    card = svc.model_card()
    i = card["inputs"]
    assert i["by_source"] == {"data": 2, "judgement": 1, "none": 1}
    # the risks' losses grow with their number: the last two carry 7/10 of the expected loss
    assert i["share_of_expected_loss"]["judgement"] == pytest.approx(0.7, abs=0.01)
    assert i["share_by_source"]["judgement"] == pytest.approx(0.3, abs=0.01)
    assert any("rests on judgement" in x for x in card["conditions"]["cautions"])
    md = card["markdown"]
    for said in ("# Model card: the whole organisation", "| Data | 2 | 30% |", "Not given (counted as judgement)",
                 "## Conditions and cautions", "Data fingerprint"):
        assert said in md


def test_the_card_of_a_run_says_when_the_data_has_changed():
    svc, unit, risks = make("data")
    run = svc.run_analysis("compare", unit_id=unit.id)["run"]
    card = svc.model_card(run_id=run["id"])
    assert card["run"]["number"] == run["number"] and card["scope"]["unit"] == "IT"
    assert not any("changed since run" in x for x in card["conditions"]["cautions"])
    svc.update_risk(risks[0].id, frequency={"type": "poisson", "rate": 0.9})
    card = svc.model_card(run_id=run["id"])
    assert any(f"changed since run #{run['number']}" in x for x in card["conditions"]["cautions"])


def test_the_checks_add_the_bounds_and_the_ranges():
    svc, _, _ = make("elicitation")
    card = svc.model_card(checks=True)
    assert set(card["checks"]) == {"bounds", "uncertainty"}
    assert any("Ranges from the estimates" in x for x in card["check_lines"])
    assert any("quote it as a range" in x for x in card["conditions"]["cautions"])


def test_nothing_to_describe():
    with pytest.raises(ValidationError, match="no risks"):
        RiskService(MemoryRepository()).model_card()


def test_the_command_line_writes_the_markdown(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    svc, _, _ = make("data")
    out = tmp_path / "card.md"
    from unittest import mock
    with mock.patch("riskmesh.presentation.cli.make_service", return_value=svc):
        main(["model-card", "--out", str(out)])
    assert out.read_text(encoding="utf-8").startswith("# Model card")


def test_the_dialog_shows_the_card_and_adds_the_checks():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.gui.dialogs import ModelCardDialog
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    svc, _, _ = make("data")
    d = ModelCardDialog(svc)
    assert "Model card" in d.text.toPlainText()
    d.add_checks()
    d.background.work.result(timeout=300)
    d.background._check()
    assert "Ranges from the estimates" in d.text.toPlainText() and not d.check.isEnabled()
    empty = ModelCardDialog(RiskService(MemoryRepository()))
    assert "no risks" in empty.text.toPlainText() and not empty.check.isEnabled()
    app.processEvents()


# -- kept with each closing -------------------------------------------------------------------------

def test_a_closing_keeps_its_card_as_it_was():
    svc, unit, risks = make("data", "judgement")
    svc.close_period("2026-11")
    kept = svc.period_model_card("2026-11")
    assert kept["period"] == "2026-11" and kept["run"]["number"] >= 1
    assert "| Data | 1 |" in kept["markdown"] and "markdown" not in svc.get_period("2026-11").model_card
    # a later change of the data does not change what was kept
    svc.update_risk(risks[1].id, estimate_source="data")
    assert svc.period_model_card("2026-11")["inputs"]["by_source"] == {"data": 1, "judgement": 1}
    svc.reopen_period("2026-11", "Corrected estimates")
    assert svc.get_period("2026-11").model_card == {}
    with pytest.raises(Exception, match="not closed"):
        svc.period_model_card("2026-11")


def test_a_period_closed_before_cards_were_kept_says_so():
    svc, _, _ = make("data")
    svc.close_period("2026-11")
    period = svc.get_period("2026-11")
    period.model_card = {}
    svc.repo.save(period)
    with pytest.raises(Exception, match="before model cards were kept"):
        svc.period_model_card("2026-11")


def test_the_api_and_the_reports_page_show_the_kept_card():
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    svc, _, _ = make("data")
    svc.close_period("2026-11")
    client = TestClient(create_app(svc, Settings(backend="memory", auth_mode="none")))
    got = client.get("/api/periods/2026-11/model-card")
    assert got.status_code == 200 and got.json()["markdown"].startswith("# Model card")
    assert client.get("/api/periods/2026-12/model-card").status_code in (404, 409)


def test_the_reports_page_opens_the_kept_card(monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.config import Settings
    from riskmesh.gui import pages
    from riskmesh.gui.app import MainWindow
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    unit = w.svc.create_business_unit("IT")
    w.svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5},
                      impact={"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 500_000}, estimate_source="data")
    w.svc.close_period("2026-11")
    shown = []
    monkeypatch.setattr(pages.ModelCardDialog, "exec", lambda self: shown.append(self.text.toPlainText()))
    page = w.pages[w.PAGES.index("Reports")]
    page.refresh()
    page.periods.selectRow(0)
    page.model_card()
    assert shown and shown[0].startswith("Model card") and page.periods.selected_key() == "2026-11"
    w.close()
    app.processEvents()
