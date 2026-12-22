"""The desktop GUI's choice of copula (Calculation > Tail dependence), offscreen, also in Danish."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.gui import i18n  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    w.show()
    yield w
    w.close()


def test_the_dialog_shows_and_returns_the_choice(window):
    from riskmesh.gui.dialogs import CopulaDialog
    d = CopulaDialog(window.svc)
    assert d.kind.currentData() == "gaussian" and not d.nu.isEnabled() and d.stress.value() == 0
    d.kind.setCurrentIndex(d.kind.findData("t"))
    assert d.nu.isEnabled() and d.nu.value() == 4
    d.nu.setValue(6)
    d.stress.setValue(30)
    assert d.values() == ("t", 6.0, 0.3)
    d.kind.setCurrentIndex(d.kind.findData("gaussian"))
    assert d.values() == ("gaussian", None, 0.3)


def test_the_menu_sets_the_copula_of_the_session(window, monkeypatch):
    from riskmesh.gui import dialogs
    monkeypatch.setattr(dialogs.CopulaDialog, "exec", lambda self: 1)
    monkeypatch.setattr(dialogs.CopulaDialog, "values", lambda self: ("t", 5.0, 0.0))
    assert window.copula_action.text() == "Tail dependence…"
    window.copula_action.trigger()
    assert window.svc.copula.t and window.svc.copula.nu == 5
    assert "t-copula with 5 degrees of freedom" in window.statusBar().currentMessage()
    d = dialogs.CopulaDialog(window.svc)
    assert d.kind.currentData() == "t" and d.nu.value() == 5   # it opens with the choice in use


def test_the_dialog_in_danish(window):
    from riskmesh.gui.dialogs import CopulaDialog
    i18n.set_language("da")
    try:
        window.svc.set_copula("t", 4, 0.25)
        d = CopulaDialog(window.svc)
        i18n.translate(d)
        assert d.windowTitle() == "Haleafhængighed"
        assert d.kind.itemText(0) == "Gaussisk copula (standard)"
        assert i18n.tr(f"Correlated risks are joined by a {window.svc.copula.name()}.") == (
            "Korrelerede risici er bundet sammen af en t-copula med 4 frihedsgrader, korrelationerne stresset "
            "25% af vejen mod 1 i 10% af årene.")
    finally:
        i18n.set_language("en")
