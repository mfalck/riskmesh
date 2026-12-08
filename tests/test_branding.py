"""Branding: the organisation's logo on customer reports, Excel workbooks and (via the API) the web app."""

import io
import struct
import zipfile
import zlib

import pytest
from fastapi.testclient import TestClient

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings, load_settings
from riskmesh.domain import audit
from riskmesh.domain.branding import parse_logo
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository


def png(width=120, height=40) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + b"\x1e\x3a\x5f" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def jpeg(width=300, height=100) -> bytes:  # the markers up to the frame header are all the size check reads
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in ("RISKMESH_CONFIG", "RISKMESH_BACKEND", "RISKMESH_JSON_PATH", "RISKMESH_WORKSPACE",
                 "RISKMESH_API_KEY", "RISKMESH_AUTH_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def service_with_logo(tmp_path, data=None) -> RiskService:
    path = tmp_path / "logo.png"
    path.write_bytes(data or png())
    svc = RiskService(MemoryRepository())
    svc.logo_path = str(path)
    seed_demo(svc)
    return svc


def bank(svc):
    return next(c for c in svc.list_customers() if "DORA" in c.regulations)


# -- the file ------------------------------------------------------------------------

def test_png_and_jpeg_are_read_with_their_size():
    logo = parse_logo(png(120, 40))
    assert (logo.format, logo.width, logo.height, logo.mime) == ("png", 120, 40, "image/png")
    assert logo.data_uri().startswith("data:image/png;base64,iVBOR")
    assert logo.scaled(60) == (180, 60)
    assert parse_logo(png(1000, 10)).scaled(60) == (240, 2)  # very wide: at most four times the height
    j = parse_logo(jpeg(300, 100))
    assert (j.format, j.width, j.height) == ("jpeg", 300, 100)


@pytest.mark.parametrize("data, message", [
    (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "PNG or JPEG"),
    (b"GIF89a....", "PNG or JPEG"),
    (b"\x89PNG\r\n\x1a\n", "not a valid PNG"),
    (b"\xff\xd8\xff\xe0\x00", "not a valid JPEG"),
    (png() + b"\x00" * 1_000_000, "larger than 1 MB"),
    (png(5000, 1), "pixels on each side"),
])
def test_other_files_are_refused(data, message):
    with pytest.raises(ValueError, match=message):
        parse_logo(data)


# -- configuration -------------------------------------------------------------------

def test_config_resolves_the_logo_per_workspace(tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "ours.png").write_bytes(png())
    (cfg / "acme.jpg").write_bytes(jpeg())
    (cfg / "riskmesh.toml").write_text('''
[storage]
backend = "memory"
[branding]
logo = "ours.png"
[workspaces.acme]
backend = "memory"
logo = "acme.jpg"
[workspaces.bank]
backend = "memory"
[workspaces.plain]
backend = "memory"
logo = ""
''', encoding="utf-8")
    s = load_settings(str(cfg / "riskmesh.toml"))
    assert s.logo == str((cfg / "ours.png").resolve())   # relative to the file
    assert s.for_workspace("acme").logo == str((cfg / "acme.jpg").resolve())
    assert s.for_workspace("bank").logo == s.logo       # inherits [branding]
    assert s.for_workspace("plain").logo is None        # "" = none here
    assert s.for_workspace("acme").for_workspace("default").logo == s.logo
    assert make_service(s.for_workspace("acme")).logo().format == "jpeg"
    assert make_service(s.for_workspace("plain")).logo() is None


@pytest.mark.parametrize("table, content, message", [
    ("[branding]\nlogo = \"missing.png\"", None, "branding.logo: logo file not found"),
    ("[branding]\nlogo = \"logo.png\"", b"<svg/>", "branding.logo: .*PNG or JPEG"),
    ("[workspaces.acme]\nbackend = \"memory\"\nlogo = \"logo.png\"", b"text", "workspaces.acme.logo"),
])
def test_a_bad_logo_stops_the_configuration(tmp_path, table, content, message):
    if content is not None:
        (tmp_path / "logo.png").write_bytes(content)
    (tmp_path / "riskmesh.toml").write_text(f"[storage]\nbackend = \"memory\"\n{table}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_settings(str(tmp_path / "riskmesh.toml"))


def test_without_a_logo_nothing_changes():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    assert svc.logo() is None
    assert "<img" not in svc.customer_report_html(bank(svc).id)
    assert "xl/media/" not in " ".join(zipfile.ZipFile(io.BytesIO(svc.export_excel())).namelist())


def test_a_logo_that_went_missing_is_left_out(tmp_path):
    svc = service_with_logo(tmp_path)
    (tmp_path / "logo.png").unlink()
    assert svc.logo() is None
    assert "<img" not in svc.customer_report_html(bank(svc).id)


# -- the outputs ---------------------------------------------------------------------

def test_customer_report_page_carries_the_logo_but_its_fingerprint_does_not(tmp_path):
    svc = service_with_logo(tmp_path)
    page = svc.customer_report_html(bank(svc).id)
    assert '<img class="logo" src="data:image/png;base64,iVBOR' in page  # inside the page: it stays one file
    r = svc.customer_report(bank(svc).id)
    assert "logo" not in str(r)
    assert r["report_hash"] == audit.sha256({k: v for k, v in r.items() if k != "report_hash"})


@pytest.mark.parametrize("export", ["full", "customer", "dora"])
def test_workbooks_have_the_logo_on_the_read_me_sheet(tmp_path, export):
    data = png()
    svc = service_with_logo(tmp_path, data)
    content = {"full": lambda: svc.export_excel(),
               "customer": lambda: svc.export_customer_workbook(bank(svc).id),
               "dora": lambda: svc.export_dora_extract(bank(svc).id)}[export]()
    z = zipfile.ZipFile(io.BytesIO(content))
    media = [n for n in z.namelist() if n.startswith("xl/media/")]
    assert len(media) == 1 and media[0].endswith(".png") and z.read(media[0]) == data
    drawings = [n for n in z.namelist() if n.startswith("xl/drawings/drawing")]
    assert drawings == ["xl/drawings/drawing1.xml"]
    assert b"drawing1.xml" in z.read("xl/worksheets/_rels/sheet1.xml.rels")  # on the first sheet, "Read me"
    from openpyxl import load_workbook
    assert load_workbook(io.BytesIO(content)).sheetnames[0] == "Read me"  # still opens


def test_api_serves_the_workspace_logo():
    workspaces = {"default": {"title": "Default", "backend": "memory", "logo": None},
                  "acme": {"title": "ACME", "backend": "memory", "logo": None}}
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        path = f"{folder}/acme.png"
        with open(path, "wb") as f:
            f.write(png())
        workspaces["acme"]["logo"] = path
        with TestClient(create_app(settings=Settings(backend="memory", workspaces=workspaces))) as c:
            r = c.get("/api/branding/logo", headers={"X-Workspace": "acme"})
            assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == png()
            assert r.headers["x-content-type-options"] == "nosniff"
            assert c.get("/api/branding/logo").status_code == 404   # the default workspace has none
