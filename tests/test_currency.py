"""
The workspace's currency (docs/CURRENCY.md), step 1: kept in the data with the amounts that depend on
it, the configuration's defaults until then, never mixed on import, and recorded on runs and periods.
"""

import pytest
from fastapi.testclient import TestClient

from riskmesh.bootstrap import Workspaces, create_sandbox, make_service
from riskmesh.config import Settings
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import CurrencySetting
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services.currency import CurrencyDefaults
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

EUR_BANDS = [5_000.0, 25_000.0, 100_000.0, 500_000.0]


def set_currency(svc, code="EUR", bands=EUR_BANDS, loss=500_000.0):
    return svc._create(CurrencySetting, code=code, impact_bands=bands, significant_loss=loss)


def test_without_a_setting_the_configuration_applies():
    s = Settings(backend="memory", currency="SEK", impact_bands=[1.0, 2.0, 3.0, 4.0], significant_loss=9.0)
    svc = make_service(s.validate())
    assert svc.currency() == {"code": "SEK", "impact_bands": [1.0, 2.0, 3.0, 4.0], "significant_loss": 9.0,
                              "confirmed": False, "source": "configuration"}
    assert svc.scoring.impact_bands == (1.0, 2.0, 3.0, 4.0) and svc.significant_loss == 9.0


def test_the_workspace_s_setting_wins_and_brings_its_amounts():
    svc = RiskService(MemoryRepository())
    svc.currency_defaults = CurrencyDefaults("DKK", (1.0, 2.0, 3.0, 4.0), 3_750_000.0)
    set_currency(svc)
    assert svc.currency_code == "EUR" and svc.currency()["source"] == "workspace"
    assert svc.scoring.impact_bands == tuple(EUR_BANDS) and svc.significant_loss == 500_000.0
    assert svc.scoring.likelihood_bands  # still the configured ones
    assert svc.export_data()["currency"] == "EUR"
    with pytest.raises(ConflictError, match="one currency setting"):
        set_currency(svc, "USD")


@pytest.mark.parametrize("fields, message", [
    ({"code": "euro"}, "ISO 4217"), ({"code": "EU"}, "ISO 4217"),
    ({"impact_bands": [1, 2, 3]}, "four amounts"), ({"impact_bands": [1, 3, 2, 4]}, "larger than"),
    ({"impact_bands": [0, 1, 2, 3]}, "above 0"), ({"significant_loss": 0}, "above 0"),
])
def test_a_setting_is_checked(fields, message):
    svc = RiskService(MemoryRepository())
    with pytest.raises(ValidationError, match=message):
        svc._create(CurrencySetting, **{"code": "EUR", "impact_bands": EUR_BANDS, **fields})


def test_amounts_are_never_mixed_on_import():
    eur = RiskService(MemoryRepository())
    seed_demo(eur)
    set_currency(eur)
    exported = eur.export_data()
    dkk = RiskService(MemoryRepository())  # the default, DKK
    for replace in (False, True):
        with pytest.raises(ConflictError, match="in EUR, this workspace's in DKK"):
            dkk.import_data({**exported, "currency_settings": []}, replace=replace)
    with pytest.raises(ConflictError, match="in EUR"):
        dkk.import_data(exported, replace=False)
    # a restore of everything brings its own setting
    dkk.import_data(exported)
    assert dkk.currency_code == "EUR" and dkk.export_data() == exported
    # a merge never changes it, and a file from before currencies is taken to be in the workspace's
    eur.import_data({k: v for k, v in exported.items() if k not in ("currency", "currency_settings")})
    assert eur.currency_setting() is not None and eur.currency_code == "EUR"
    changed = {**exported, "currency_settings": [{**exported["currency_settings"][0], "impact_bands": [1, 2, 3, 4]}]}
    eur.import_data(changed, replace=False)
    assert eur.scoring.impact_bands == tuple(EUR_BANDS)


def test_example_data_can_still_be_loaded_with_a_currency_set():
    svc = RiskService(MemoryRepository())
    set_currency(svc)
    svc.check_can_load_example()


def test_runs_and_periods_record_their_currency():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    set_currency(svc)
    run = svc.prepare_closing()
    assert run.currency == "EUR"
    period = svc.close_period("2026-11", prepare=False)
    assert period.currency == "EUR"


def test_a_sandbox_has_its_workspace_s_currency(tmp_path):
    pytest.importorskip("sqlalchemy")
    s = Settings(backend="memory", sandbox_path=str(tmp_path / "sandboxes"), currency="DKK").validate()
    ws = Workspaces(s, actor="ada", source="test")
    main = ws.service()
    seed_demo(main)
    set_currency(main)
    for source in ("empty", "copy"):
        create_sandbox(main, ws.settings, f"S {source}", "2030-01-31", source=source)
        assert ws.service(f"default~s-{source}").currency_code == "EUR"
    unit = main.list_business_units()[0].id
    create_sandbox(main, ws.settings, "S units", "2030-01-31", source="units", unit_ids=[unit])
    sandbox = ws.service("default~s-units")
    assert sandbox.currency_code == "EUR"
    risk = next(r for r in sandbox.list_risks())
    preview = main.promotion_preview(sandbox, [risk.id])
    assert preview["items"]
    ws.close()


def test_the_api_says_the_currency(tmp_path):
    app = create_app(settings=Settings(backend="memory", currency="NOK").validate())
    with TestClient(app) as c:
        body = c.get("/api/currency").json()
        assert body["code"] == "NOK" and body["source"] == "configuration" and not body["confirmed"]
        assert c.get("/api/export").json()["currency"] == "NOK"


# -- step 2: shown with every amount ---------------------------------------------------------------

def _texts(content: bytes):
    import io

    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(content))
    return {ws.title: " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
            for ws in wb.worksheets}


def test_reports_workbooks_and_csv_name_the_currency():
    from riskmesh.services.reporting import facts_to_csv
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    set_currency(svc)
    customer = svc.list_customers()[0].id
    assert svc.customer_report(customer)["currency"] == "EUR"
    assert " EUR" in svc.customer_report_html(customer)
    assert "Amounts are in EUR." in _texts(svc.export_dora_extract(customer))["Read me"]
    assert "Annual value (EUR)" in _texts(svc.export_dora_extract(customer))["Contract"]
    assert "Amounts are in EUR." in _texts(svc.export_customer_workbook(customer))["Read me"]
    assert "Every amount in this workbook is in EUR." in _texts(svc.export_excel())["Read me"]
    svc.close_period("2026-11")
    facts = svc.period_facts()
    lines = facts_to_csv(facts, svc.period_details(), svc.facts_certainty(facts), currency="DKK").splitlines()
    header = lines[0].lstrip("﻿").split(",")
    assert "currency" in header and all(line.split(",")[header.index("currency")] == "EUR" for line in lines[1:])


def test_the_cli_and_the_login_page_say_it(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation import cli
    monkeypatch.setattr(cli, "CURRENCY", "EUR")
    assert cli.money(1234567.4).strip() == "1,234,567 EUR"
    app = create_app(settings=Settings(backend="memory", currency="NOK").validate())
    with TestClient(app) as c:
        assert c.get("/api/auth/config").json()["workspace"]["currency"] == "NOK"
