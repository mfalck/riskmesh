"""JSON that is read as data: one meaning for every file, and only numbers that can be calculated with."""

import json
import math

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import jsonfile
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

UNIT = '{"id": "u1", "name": "Unit", "organization_type": "COMPANY"}'
DUPLICATE = ('{"business_units": [' + UNIT + '], "persons": [{"id": "p1", "name": "What a reviewer reads", '
             '"name": "What would be stored"}]}').encode()


def asset(value: str) -> bytes:
    return ('{"business_units": [' + UNIT + '], "assets": [{"id": "a1", "business_unit_id": "u1", "name": "A", '
            '"asset_type": "IT", "value": ' + value + '}]}').encode()


NOT_FINITE = ["NaN", "Infinity", "-Infinity", "1e400"]


def client():
    svc = RiskService(MemoryRepository())
    return svc, TestClient(create_app(svc, Settings(backend="memory")), base_url="http://localhost")


# -- the parser -------------------------------------------------------------------------------------

@pytest.mark.parametrize("content, message", [
    (DUPLICATE, "twice"),
    *[(asset(v), "number") for v in NOT_FINITE],
    (b"[]", "object"),
    (b"\xff{}", "UTF-8"),
    (b"[" * 100_000 + b"]" * 100_000, "levels"),            # too deep for the stack, or not on a large one
    (b'{"a": ' + b"[" * 200 + b"]" * 200 + b"}", "levels"),  # deep, but readable on any stack
    (b'{"a": ', "not valid JSON"),
])
def test_the_parser_refuses_what_has_no_single_meaning(content, message):
    with pytest.raises(ValidationError, match=message):
        jsonfile.loads_object(content)


def test_the_parser_reads_an_export_unchanged():
    svc = RiskService(MemoryRepository())
    svc.create_person("Ann")
    raw = json.dumps(svc.export_data()).encode("utf-8")
    assert jsonfile.loads_object(b"\xef\xbb\xbf" + raw) == json.loads(raw)


# -- every way in -----------------------------------------------------------------------------------

@pytest.mark.parametrize("body", [DUPLICATE, *[asset(v) for v in NOT_FINITE]])
def test_the_api_import_refuses_it_and_stores_nothing(body):
    svc, c = client()
    r = c.post("/api/import?replace=false", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 422, r.text
    assert svc.list_persons() == [] and svc.export_data()["assets"] == []
    assert c.get("/api/export").status_code == 200


@pytest.mark.parametrize("value", NOT_FINITE)
def test_an_api_form_refuses_a_number_that_is_not_finite(value):
    svc, c = client()
    unit = svc.create_business_unit("Unit")
    body = '{"business_unit_id": "' + unit.id + '", "name": "A", "asset_type": "IT", "value": ' + value + "}"
    r = c.post("/api/assets", content=body.encode(), headers={"content-type": "application/json"})
    assert r.status_code == 422, r.text
    assert svc.export_data()["assets"] == []


@pytest.mark.parametrize("value", [math.nan, math.inf])
def test_the_service_refuses_a_number_that_is_not_finite(value):
    """The desktop app and the Excel import call the service directly."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("Unit")
    with pytest.raises(ValidationError, match="finite"):
        svc.create_asset(unit.id, "A", "IT", value=value)
    a = svc.create_asset(unit.id, "A", "IT", value=1.0)
    with pytest.raises(ValidationError, match="finite"):
        svc.update_asset(a.id, value=value)
    assert svc.get_asset(a.id).value == 1.0


@pytest.mark.parametrize("command", ["import", "restore"])
def test_the_command_line_refuses_a_file_with_a_name_used_twice(tmp_path, capsys, command):
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    path = tmp_path / "file.json"
    content = DUPLICATE if command == "import" else (
        b'{"format": "riskmesh-backup", "format": "riskmesh-backup", "content": {}}')
    path.write_bytes(content)
    assert main(["--config", str(cfg), command, str(path)]) == 1
    assert "twice" in capsys.readouterr().err


def test_the_depth_limit_does_not_depend_on_the_stack():
    inner = jsonfile.MAX_DEPTH - 1  # with the outer object: exactly the limit
    assert jsonfile.loads_object(b'{"a": ' + b"[" * inner + b"]" * inner + b"}")
    with pytest.raises(ValidationError, match="levels"):
        jsonfile.loads_object(b'{"a": ' + b'{"b": ' * (inner + 1) + b"1" + b"}" * (inner + 1) + b"}")
