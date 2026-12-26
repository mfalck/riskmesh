"""The desktop window for what a customer can fetch itself (offscreen). Invented data only."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.gui import dialogs, i18n  # noqa: E402
from riskmesh.services import RiskService  # noqa: E402
from riskmesh.storage import MemoryRepository  # noqa: E402


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository(), actor="ida")
    s.create_customer("Example Bank")
    return s


@pytest.fixture
def said(monkeypatch):
    out = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda parent, title, text: out.append(text))
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a: QtWidgets.QMessageBox.Yes)
    monkeypatch.setattr(QtWidgets.QInputDialog, "getInt", lambda *a: (30, True))
    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a: ("A wrong figure", True))
    return out


@pytest.fixture
def window(svc, said):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = dialogs.CustomerAccessDialog(svc, svc.list_customers()[0].id)
    w.app = app
    yield w
    w.deleteLater()


def cells(table, column):
    return [table.item(r, column).text() for r in range(table.rowCount())]


def enabled(w):
    return [b.isEnabled() for b in (w.read_button, w.release_button, w.withdraw_button, w.revoke_button)]


def test_prepare_read_release_and_withdraw(window, svc, said, monkeypatch):
    assert enabled(window) == [False] * 4 and "nothing" in window.now.text()
    window.prepare()
    assert cells(window.releases, 1) == ["Draft"] and "nothing" in window.now.text()
    window.releases.selectRow(0)
    assert enabled(window) == [True, True, False, False]
    seen = []
    monkeypatch.setattr(QtWidgets.QDialog, "exec",
                        lambda self: seen.append(self.findChild(QtWidgets.QTextBrowser).toPlainText()))
    window.read()
    assert "Example Bank" in seen[0]
    window.releases.selectRow(0)
    window.release()
    assert "report 1 now" in window.now.text() and cells(window.releases, 5) == ["ida"]
    window.releases.selectRow(0)
    assert enabled(window) == [True, False, True, False]
    window.withdraw()
    assert cells(window.releases, 1) == ["Withdrawn"] and svc.customer_releases(window.customer_id)[0].reason
    assert "nothing" in window.now.text() and said == []


def test_a_token_is_shown_once_and_revoked(window, svc, monkeypatch):
    shown = []
    monkeypatch.setattr(QtWidgets.QDialog, "exec",
                        lambda self: shown.append(self.findChild(QtWidgets.QLineEdit).text()))
    window.new_token()
    assert shown[0].startswith("rmc_") and svc.resolve_customer_token(shown[0])
    assert cells(window.tokens, 4) == ["working"] and shown[0] not in "".join(cells(window.tokens, 0))
    window.tokens.selectRow(0)
    window.revoke()
    assert cells(window.tokens, 4) == ["revoked"]


def test_an_editor_prepares_and_reads_only(svc, said):
    customer = svc.list_customers()[0]
    svc.issue_customer_token(customer.id)
    svc.role = "editor"
    w = dialogs.CustomerAccessDialog(svc, customer.id)
    w.prepare()
    w.releases.selectRow(0)
    assert enabled(w) == [True, False, False, False] and w.tokens.rowCount() == 0
    w.new_token()
    assert "needs the role 'admin'" in said[0]


def test_a_refusal_is_told(svc, said):
    svc.segregation_of_duties = True
    w = dialogs.CustomerAccessDialog(svc, svc.list_customers()[0].id)
    w.prepare()
    w.releases.selectRow(0)
    w.release()
    assert "Segregation of duties" in said[0] and cells(w.releases, 1) == ["Draft"]


def test_every_text_is_in_danish(window, monkeypatch):
    monkeypatch.setattr(i18n, "store_language", lambda code: None, raising=False)
    import ast
    import inspect
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(dialogs.CustomerAccessDialog)))
    danish = i18n.load("da")
    texts = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and " " in n.value and not n.value.startswith("What a customer can fetch itself") and len(n.value) > 9}
    left_out = {"Runs it, says why when it is refused, and shows what is there now. True or its result when it went "
                "well.", "The customer can fetch report "}
    assert sorted(t for t in texts - left_out if t not in danish) == []
