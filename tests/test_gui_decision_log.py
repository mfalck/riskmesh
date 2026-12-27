"""The desktop GUI's Decision log page (offscreen). Invented data only."""

import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.services.demo import seed_demo  # noqa: E402

LATER = (date.today() + timedelta(days=90)).isoformat()


@pytest.fixture
def window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.show()
    yield w
    w.close()
    app.processEvents()


def answer(monkeypatch, name, fill):
    from riskmesh.gui import pages
    monkeypatch.setattr(getattr(pages, name), "exec", lambda dialog: fill(dialog) or True)


def test_a_decision_from_question_to_a_new_one(window, monkeypatch):
    from riskmesh.gui import pages
    svc, risk = window.svc, window.svc.list_risks()[0]
    i = window.PAGES.index("Decision log")
    window.nav.setCurrentRow(i)
    page = window.pages[i]
    assert page.table.rowCount() == 0 and page.info.text() == "Nothing to look at"

    def question(dialog):
        dialog.name.setText("How do we protect the backups?")
        dialog.options.setItem(1, 0, QtWidgets.QTableWidgetItem("Offline copy"))
        dialog.options.setItem(1, 1, QtWidgets.QTableWidgetItem("200.000"))
        dialog.assumptions.setPlainText("Restoring takes a day\n\nIt is tested")
        dialog.about["risk_ids"].item(0).setCheckState(pages.Qt.Checked)
    answer(monkeypatch, "DecisionDialog", question)
    page.add()
    d = svc.list_decisions()[0]
    assert [(o["name"], o["cost"]) for o in d["options"]] == [("Do nothing", 0), ("Offline copy", 200_000)]
    assert (d["assumptions"], d["risk_ids"]) == (["Restoring takes a day", "It is tested"], [risk.id])

    def choose(dialog):
        dialog.chosen.setCurrentIndex(dialog.chosen.findData("Offline copy"))
        dialog.why.setPlainText("Worth it")
        dialog.by.setText("Ann")
        dialog.review.setText(LATER)
    answer(monkeypatch, "DecideDialog", choose)
    page.table.selectRow(0)
    page.decide()
    assert page.table.item(0, 1).text() == "Stands" and page.table.item(0, 2).text() == "Offline copy"
    svc.update_risk(risk.id, frequency={"type": "poisson", "rate": 5})
    page.refresh()
    assert page.table.item(0, 1).text() == "Loss has risen" and page.info.text() == "1 to look at"
    first = [page.detail.item(0, c).text() for c in range(3)]
    assert first[0] == f"Expected loss a year: {risk.name}" and first[1] != first[2]

    def look(dialog):
        dialog.note.setPlainText("It took a week")
        dialog.outcome.setCurrentIndex(1)
        assert dialog.review.isHidden()
    answer(monkeypatch, "DecisionReviewDialog", look)
    page.review()
    assert page.table.item(0, 1).text() == "To be decided again"
    answer(monkeypatch, "DecisionDialog", lambda dialog: dialog.name.setText("And now?"))
    page.again()
    second = next(x for x in svc.list_decisions() if x["name"] == "And now?")
    assert second["replaces_id"] == d["id"] and second["options"] == d["options"] and second["status"] == "OPEN"

    told = []
    monkeypatch.setattr(pages.QMessageBox, "information", lambda *a: told.append(a[2]))
    page.table.selectRow([page.table.item(r, 0).text() for r in range(2)].index("And now?"))
    page.review()                                                        # nothing to look back at yet
    assert told == ["Choose a decision that has been taken and still holds."]


def test_only_what_may_change_can_be_edited_afterwards(window):
    from riskmesh.gui.dialogs import DecisionDialog
    svc = window.svc
    d = svc.create_decision("Which?", options=[{"name": "A"}, {"name": "B"}])
    svc.decide_decision(d.id, "A", "Cheaper", LATER, decided_by="Ann")
    dialog = DecisionDialog(svc, svc.get_decision(d.id))
    assert not dialog.name.isEnabled() and not dialog.options.isEnabled() and dialog.reference.isEnabled()
    assert set(dialog.values()) == {"owner_id", "reference", "control_ids"}
    svc.update_decision(d.id, **dialog.values())
