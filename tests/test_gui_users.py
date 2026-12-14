"""The desktop GUI's users page: administrators only, users, passwords and tokens (offscreen). Invented data only."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402

PASSWORD = "correct horse battery"  # an invented test password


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


@pytest.fixture
def page(window, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    i = window.PAGES.index("Users")
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def select(page, username):
    page.refresh()
    page.table.selectRow(next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text() == username))


def test_create_edit_password_tokens_and_delete(window, page, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc

    def new_admin(dialog):
        dialog.username.setText("anna.admin")
        dialog.display_name.setText("Anna Admin")
        dialog.role_.setCurrentIndex(dialog.role_.findData("admin"))
        dialog.password.setText(PASSWORD)
        dialog.repeat.setText(PASSWORD)
        return True
    monkeypatch.setattr(pages.UserDialog, "exec", new_admin)
    page.add()

    def new_viewer(dialog):
        dialog.username.setText("victor")
        dialog.password.setText(PASSWORD)
        dialog.repeat.setText(PASSWORD)
        return True
    monkeypatch.setattr(pages.UserDialog, "exec", new_viewer)
    page.add()
    users = {u.username: u for u in svc.list_users()}
    assert users["anna.admin"].role == "admin" and users["victor"].role == "viewer"
    assert svc.authenticate("victor", PASSWORD).username == "victor"

    victor = users["victor"]
    svc.issue_token(victor.id, "api", name="nightly export")
    select(page, "victor")
    assert page.table.item(page.table.currentRow(), 6).text() == "1"
    assert page.tokens.rowCount() == 1 and page.tokens.item(0, 5).text() == "working"

    def promote(dialog):
        dialog.role_.setCurrentIndex(dialog.role_.findData("editor"))
        return True
    monkeypatch.setattr(pages.UserDialog, "exec", promote)
    page.edit()
    assert svc.get_user(victor.id).role == "editor"

    def new_password(dialog):
        dialog.password.setText(PASSWORD + "!")
        dialog.repeat.setText(PASSWORD + "!")
        dialog.revoke.setChecked(True)
        return True
    monkeypatch.setattr(pages.PasswordDialog, "exec", new_password)
    select(page, "victor")
    page.set_password()
    assert svc.authenticate("victor", PASSWORD + "!").username == "victor"
    assert all(t.revoked for t in svc.list_tokens(victor.id))

    select(page, "victor")
    page.delete()
    assert "victor" not in {u.username for u in svc.list_users()}


def test_different_passwords_create_nobody(window, page, monkeypatch):
    from riskmesh.gui import pages
    warned = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: warned.append(a))

    def mismatch(dialog):
        dialog.username.setText("mallory")
        dialog.password.setText(PASSWORD)
        dialog.repeat.setText(PASSWORD + "x")
        return True
    monkeypatch.setattr(pages.UserDialog, "exec", mismatch)
    page.add()
    assert warned and window.svc.list_users() == []


def test_the_last_administrator_is_kept(window, page, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    admin = svc.create_user("solo", role="admin", password=PASSWORD)
    shown = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: shown.append(a))
    monkeypatch.setattr(QtWidgets.QMessageBox, "critical", lambda *a, **k: shown.append(a))

    def demote(dialog):
        dialog.role_.setCurrentIndex(dialog.role_.findData("viewer"))
        return True
    monkeypatch.setattr(pages.UserDialog, "exec", demote)
    select(page, "solo")
    page.edit()
    assert svc.get_user(admin.id).role == "admin" and shown


def test_only_administrators_see_and_change_users(window, page, monkeypatch):
    window.svc.create_user("someone", password=PASSWORD)
    page.is_admin = False
    page.refresh()
    assert page.table.rowCount() == 0 and "Only administrators" in page.intro.text()
    called = []
    from riskmesh.gui import pages
    monkeypatch.setattr(pages.UserDialog, "exec", lambda d: called.append(d) or False)
    page.add()
    assert called == []
