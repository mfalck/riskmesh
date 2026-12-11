"""Settings that could weaken the API or the anchors are refused when loaded; `config init` writes safely."""

import os
import re
import stat

import pytest

from riskmesh.config import TEMPLATE, Settings, check_origin, load_settings, write_template
from riskmesh.presentation import cli


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in ("RISKMESH_CONFIG", "RISKMESH_BACKEND", "RISKMESH_CORS_ORIGINS", "RISKMESH_AUDIT_TSA_URL",
                 "RISKMESH_WORKSPACE", "RISKMESH_AUTH_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def config(tmp_path, text):
    p = tmp_path / "cfg" / "riskmesh.toml"
    p.parent.mkdir(exist_ok=True)
    p.write_text('[storage]\nbackend = "memory"\n' + text, encoding="utf-8")
    return str(p)


# -- [api] cors_origins ----------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("https://app.example.com", "https://app.example.com"),
    ("https://app.example.com/", "https://app.example.com"),
    ("HTTPS://App.Example.COM", "https://app.example.com"),
    ("http://localhost:8080", "http://localhost:8080"),
    ("https://app.example.com:443", "https://app.example.com"),
    ("http://127.0.0.1:5173/", "http://127.0.0.1:5173"),
    ("http://[::1]:8080", "http://[::1]:8080"),
])
def test_an_origin_is_written_as_the_browser_sends_it(value, expected):
    assert check_origin(value) == expected


@pytest.mark.parametrize("value", [
    "*", "null", "", "app.example.com", "ftp://app.example.com", "file:///c:/x",
    "https://app.example.com/path", "https://app.example.com/?a=1", "https://app.example.com/#x",
    "https://user@app.example.com", "https://*.example.com", "https://app.example.com:99999",
    "https://app.example.com:", "https:///", "javascript:alert(1)", "https://app example.com",
])
def test_anything_but_an_origin_is_refused(value):
    with pytest.raises(ValueError, match="cors_origins"):
        check_origin(value)


def test_star_in_the_file_is_refused_with_a_reason(tmp_path):
    with pytest.raises(ValueError, match="every web site"):
        load_settings(config(tmp_path, '[api]\ncors_origins = ["*"]\n'))


def test_a_path_in_the_file_is_refused(tmp_path):
    with pytest.raises(ValueError, match=re.escape("api.cors_origins: 'https://a.example/app' is not an origin")):
        load_settings(config(tmp_path, '[api]\ncors_origins = ["https://a.example/app"]\n'))


def test_origins_in_the_file_are_normalised(tmp_path):
    s = load_settings(config(tmp_path, '[api]\ncors_origins = ["https://A.example/", "https://a.example"]\n'))
    assert s.cors_origins == ["https://a.example"]


def test_one_origin_as_a_string_is_not_split_into_letters(tmp_path):
    s = load_settings(config(tmp_path, '[api]\ncors_origins = "https://a.example"\n'))
    assert s.cors_origins == ["https://a.example"]


def test_the_environment_variable_is_checked_and_named(tmp_path, monkeypatch):
    monkeypatch.setenv("RISKMESH_CORS_ORIGINS", "https://a.example/, *")
    with pytest.raises(ValueError, match="RISKMESH_CORS_ORIGINS"):
        load_settings(config(tmp_path, ""))
    monkeypatch.setenv("RISKMESH_CORS_ORIGINS", "https://a.example/, http://localhost:8080")
    assert load_settings(config(tmp_path, "")).cors_origins == ["https://a.example", "http://localhost:8080"]


def test_validate_refuses_star_in_settings_made_in_code():
    with pytest.raises(ValueError, match="every web site"):
        Settings(backend="memory", cors_origins=["*"]).validate()


def test_the_api_refuses_star_even_without_validate():
    from riskmesh.presentation.api import create_app
    with pytest.raises(ValueError, match="every web site"):
        create_app(settings=Settings(backend="memory", cors_origins=["*"]))


def test_a_trailing_slash_still_lets_the_web_app_in():
    """Normalised, the origin matches what browsers send: for CORS and for the host check."""
    from fastapi.testclient import TestClient

    from riskmesh.presentation.api import create_app
    app = create_app(settings=Settings(backend="memory", api_key=None, cors_origins=["https://App.example/"]))
    c = TestClient(app, base_url="http://127.0.0.1:8000")
    r = c.options("/api/risks", headers={"Origin": "https://app.example", "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") == "https://app.example"
    r = c.post("/api/risks", json={"name": "x"}, headers={"Origin": "https://app.example"})
    assert r.status_code != 403


# -- [audit] tsa_url -------------------------------------------------------

@pytest.mark.parametrize("url", ["https://freetsa.org/tsr", "http://localhost:3180/tsr", "http://127.0.0.1/tsr"])
def test_https_or_this_computer_is_accepted_for_the_tsa(tmp_path, url):
    assert load_settings(config(tmp_path, f'[audit]\ntsa_url = "{url}"\n')).audit_tsa_url == url


@pytest.mark.parametrize("url", ["http://freetsa.org/tsr", "ftp://tsa.example/tsr", "freetsa.org/tsr"])
def test_plain_http_to_a_tsa_elsewhere_is_refused(tmp_path, url):
    with pytest.raises(ValueError, match=r"audit\.tsa_url must be an https address"):
        load_settings(config(tmp_path, f'[audit]\ntsa_url = "{url}"\n'))


def test_the_tsa_environment_variable_is_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("RISKMESH_AUDIT_TSA_URL", "http://freetsa.org/tsr")
    with pytest.raises(ValueError, match="RISKMESH_AUDIT_TSA_URL must be an https address"):
        load_settings(config(tmp_path, ""))


def test_validate_checks_the_tsa_url():
    with pytest.raises(ValueError, match="tsa_url"):
        Settings(backend="memory", audit_tsa_url="http://tsa.example/tsr").validate()


# -- riskmesh config init --------------------------------------------------

def test_the_template_is_written_whole_and_private(tmp_path):
    p = write_template(tmp_path / "new" / "riskmesh.toml")
    assert p.read_text(encoding="utf-8") == TEMPLATE
    assert [f.name for f in p.parent.iterdir()] == ["riskmesh.toml"]   # no temporary file left
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_overwriting_makes_an_existing_file_private(tmp_path):
    p = tmp_path / "riskmesh.toml"
    p.write_text("old", encoding="utf-8")
    if os.name == "posix":
        p.chmod(0o644)
    with pytest.raises(FileExistsError, match="--force"):
        write_template(p)
    assert p.read_text(encoding="utf-8") == "old"
    write_template(p, overwrite=True)
    assert p.read_text(encoding="utf-8") == TEMPLATE
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def _symlink(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not let the tests make symbolic links")


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_symbolic_link_is_never_followed(tmp_path, overwrite):
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep me", encoding="utf-8")
    link = tmp_path / "riskmesh.toml"
    _symlink(link, target)
    with pytest.raises(FileExistsError, match="symbolic link"):
        write_template(link, overwrite=overwrite)
    assert target.read_text(encoding="utf-8") == "keep me" and link.is_symlink()


def test_a_dangling_symbolic_link_is_not_followed_either(tmp_path):
    target = tmp_path / "would-be-created.txt"
    link = tmp_path / "riskmesh.toml"
    _symlink(link, target)
    with pytest.raises(FileExistsError):
        write_template(link)
    assert not target.exists()


def test_a_failed_write_leaves_nothing_behind(tmp_path, monkeypatch):
    p = tmp_path / "riskmesh.toml"
    p.write_text("old", encoding="utf-8")

    def broken(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError, match="disk full"):
        write_template(p, overwrite=True)
    assert p.read_text(encoding="utf-8") == "old"
    assert [f.name for f in tmp_path.iterdir()] == ["riskmesh.toml"]


def test_without_hard_links_an_existing_file_is_still_kept(tmp_path, monkeypatch):
    def no_links(src, dst):
        raise OSError("hard links are not supported here")
    monkeypatch.setattr(os, "link", no_links)
    p = write_template(tmp_path / "riskmesh.toml")
    assert p.read_text(encoding="utf-8") == TEMPLATE
    with pytest.raises(FileExistsError):
        write_template(p)
    assert [f.name for f in tmp_path.iterdir()] == ["riskmesh.toml"]


def test_the_cli_refuses_a_link_and_a_folder(tmp_path, capsys):
    (tmp_path / "folder").mkdir()
    assert cli.main(["config", "init", str(tmp_path / "folder"), "--force"]) == 1
    assert "folder" in capsys.readouterr().err
    assert cli.main(["config", "init", str(tmp_path / "riskmesh.toml")]) == 0
    assert cli.main(["config", "init", str(tmp_path / "riskmesh.toml")]) == 1
    assert "--force" in capsys.readouterr().err
    target = tmp_path / "t.txt"
    target.write_text("keep", encoding="utf-8")
    _symlink(tmp_path / "link.toml", target)
    assert cli.main(["config", "init", str(tmp_path / "link.toml"), "--force"]) == 1
    assert target.read_text(encoding="utf-8") == "keep"
