"""What a customer receives: only the fields that were decided on, checked with a marker in every field."""

import dataclasses
import io
import json
import typing

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from riskmesh.config import Settings
from riskmesh.domain import models as m
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation import cli
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services.excel import CUSTOMER_SHEETS, SHEETS
from riskmesh.storage import MemoryRepository

# The decision of 2026-11-30, written a second time: a change of what is sent must be made here too.
DECIDED = {
    "Agreement": ["Name", "Sector", "Regulation", "Critical function", "Services", "Contract start", "Contract end",
                  "Contract value", "Notify within hours", "Audit rights", "Exit support", "Penalty per hour",
                  "Penalty after hours", "Penalty cap"],
    "Services": ["Name", "Criticality", "RTO hours", "RPO hours", "Suppliers", "ICT service type", "Data locations"],
    "Suppliers": ["Name", "Tier", "Country", "Personal data", "Data locations", "Certifications", "Subcontractors",
                  "LEI", "Company number", "Ultimate parent"],
    "Risks": ["Name", "Category", "Services", "Suppliers"],
    "Controls": ["Name", "Type", "Implementation", "Risks", "ISO 27001"],
}
# the only texts and numbers of each type that may be in the customer's workbook
MAY_SHOW = {
    "customer": {"name", "sector", "contract_value", "notification_hours", "penalty_per_hour", "penalty_grace_hours",
                 "penalty_cap"},
    "service": {"name", "rto_hours", "rpo_hours", "ict_service_type", "data_locations", "criticality"},
    "supplier": {"name", "country", "tier", "data_locations", "certifications", "lei", "company_number",
                 "parent_company"},
    "risk": {"name", "category"},
    "control": {"name", "iso_refs", "control_type", "implementation_status"},
}
# fields that decide what belongs together, and dates, cannot hold a marker (the columns are checked above)
KEEP = ("id", "kind", "detected_at", "date", "found_at", "created_at", "updated_at", "regulations", "method", "metric")


def world():
    """Two customers that share a service, with a marker in every text and number: (service, A, B, markers)."""
    svc = RiskService(MemoryRepository())
    est = {"frequency": {"type": "poisson", "rate": 1.0}, "impact": {"dist": "fixed", "value": 1000}}
    boss, stranger = svc.create_person("Boss", email="b@x.example"), svc.create_person("Other")
    unit = svc.create_business_unit("Operations", risk_owner_id=boss.id)
    secret = svc.create_business_unit("Secret", parent_id=unit.id)
    asset = svc.create_asset(unit.id, "Server", "HARDWARE")
    sub = svc.create_supplier("Sub")
    sup = svc.create_supplier("Shared supplier", subcontractor_ids=[sub.id], owner_id=boss.id)
    b_sup = svc.create_supplier("B supplier")
    shared = svc.create_service(unit.id, "Shared", supplier_ids=[sup.id], asset_ids=[asset.id], owner_id=boss.id)
    b_only = svc.create_service(secret.id, "B only", supplier_ids=[b_sup.id])
    a = svc.create_customer("A", service_ids=[shared.id], account_owner_id=boss.id)
    b = svc.create_customer("B", service_ids=[shared.id, b_only.id], account_owner_id=stranger.id)
    objective = svc.create_objective("Objective", service_ids=[shared.id])
    risk = svc.create_risk(unit.id, "Risk", service_ids=[shared.id], supplier_ids=[sup.id], asset_ids=[asset.id],
                           owner_id=boss.id, objective_ids=[objective.id], outage_hours={"dist": "fixed", "value": 2},
                           **est)
    b_risk = svc.create_risk(secret.id, "B risk", service_ids=[b_only.id], **est)
    control = svc.create_control(secret.id, "Control", risk_ids=[risk.id, b_risk.id], owner_id=boss.id)
    b_control = svc.create_control(secret.id, "B control", risk_ids=[b_risk.id])
    driver = svc.create_driver("Driver", owner_id=boss.id)
    rows = {"": [boss, stranger, unit, secret, asset, sub, sup, shared, a, objective, risk, control, driver,
                 svc.create_driver_effect(driver.id, risk.id, frequency_sensitivity=1.0),
                 svc.create_incident("Incident", "2026-11-20T08:00", service_ids=[shared.id], owner_id=boss.id),
                 svc.create_risk_event(risk.id, "Event", "2026-11-01"),
                 svc.create_control_event(control.id, "2026-11-01"),
                 svc.create_observation("2026-11-01", "x", risk_id=risk.id),
                 svc.create_benchmark("Benchmark", "x", events_per_year=1),
                 svc.create_finding("Finding", "2026-11-01", control_id=control.id), svc.create_kri("KRI")],
            "B": [b_sup, b_only, b, b_risk, b_control]}
    markers, number = {}, 7_000_000
    with svc.repo.transaction():
        for owner, entities in rows.items():
            for entity in entities:
                e = svc.repo.get(type(entity), entity.id)
                hints = typing.get_type_hints(type(e))
                for f in dataclasses.fields(e):
                    if f.name in KEEP or f.name.endswith(("_id", "_ids", "_at", "_on", "_date", "_start", "_end", "_review")):
                        continue
                    args = set(typing.get_args(hints[f.name])) or {hints[f.name]}
                    number += 1
                    text = f"MARK{number}"
                    # (a driver's numbers must be within their limits, or nothing can be calculated)
                    if str in args and typing.get_origin(hints[f.name]) in (None, typing.Union):
                        value = text
                    elif hints[f.name] == typing.List[str]:
                        value = [text]
                    elif {int, float} & args and bool not in args and not e.kind.startswith("driver"):
                        value, text = number, str(number)
                    elif typing.get_origin(hints[f.name]) is dict and f.name.startswith("method"):
                        value = {text: {"name": text, "included": True}}
                    else:
                        continue
                    setattr(e, f.name, value)
                    markers[text] = (owner, e.kind, f.name)
                svc.repo.save(e)
    return svc, a, b, markers


def read(content):
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in load_workbook(io.BytesIO(content))}


def test_the_workbook_has_exactly_the_columns_that_were_decided():
    svc, a, _, _ = world()
    book = read(svc.export_customer_workbook(a.id))
    assert list(book) == ["Read me", *DECIDED]  # and no hidden sheet with names
    assert {t: rows[0] for t, rows in book.items() if t != "Read me"} == DECIDED
    assert all(len(rows) > 1 for rows in book.values())
    known = {cls: {c.header for c in cols} for _, cls, cols in SHEETS}
    assert all(set(headers) <= known[cls] for _, cls, headers in CUSTOMER_SHEETS)


def test_only_the_decided_fields_of_the_customers_own_part_are_shown():
    svc, a, b, markers = world()
    assert len(markers) > 120
    assert {"email", "root_cause", "description", "annual_cost", "outage_cost_per_hour", "own_loss_per_outage_hour",
            "notes", "method_inputs"} <= {field for _, _, field in markers.values()}  # the test looks for these
    text = json.dumps(read(svc.export_customer_workbook(a.id)), default=str)
    shown = {(kind, field) for marker, (owner, kind, field) in markers.items() if marker in text}
    assert not {v for marker, v in markers.items() if marker in text and v[0] == "B"}
    assert shown == {(kind, field) for kind, fields in MAY_SHOW.items() for field in fields}
    # no internal ids, not even where two names are the same
    for cls in m.DATA_TYPES:
        assert not [e.id for e in svc.repo.list(cls) if e.id in text], cls
    assert "B" in [r[0] for r in read(RiskService.export_customer_workbook(named(svc, b), b.id))["Agreement"]]


def named(svc, customer):
    stored = svc.repo.get(m.Customer, customer.id)
    stored.name = "B"
    svc.repo.save(stored)
    return svc


def test_rows_with_the_same_name_do_not_show_their_ids():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    service = svc.create_service(unit.id, "Portal")
    risks = [svc.create_risk(unit.id, "Outage", service_ids=[service.id], frequency={"type": "poisson", "rate": 1},
                             impact={"dist": "fixed", "value": 1}) for _ in range(2)]
    svc.create_control(unit.id, "Backup", risk_ids=[r.id for r in risks])
    customer = svc.create_customer("A", service_ids=[service.id])
    book = read(svc.export_customer_workbook(customer.id))
    assert book["Controls"][1][3] == "Outage; Outage"
    assert not any(r.id in json.dumps(book, default=str) for r in risks)


def test_the_root_cause_of_an_incident_is_not_in_any_report():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    service = svc.create_service(unit.id, "Portal")
    customer = svc.create_customer("A", service_ids=[service.id], regulations=["DORA"], notification_hours=24)
    svc.create_incident("Outage", m_today(), service_ids=[service.id], root_cause="SECRET CAUSE")
    report = svc.customer_report(customer.id)
    assert report["version"] == "4" and [i["title"] for i in report["incidents"]] == ["Outage"]
    for text in (json.dumps(report), svc.customer_report_html(customer.id), json.dumps(svc.dora_extract(customer.id))):
        assert "SECRET CAUSE" not in text


def m_today():
    from datetime import date
    return f"{date.today().isoformat()}T00:01"


def test_api_gives_the_customers_workbook_and_never_the_internal_one():
    svc, a, _, markers = world()
    api = TestClient(create_app(svc, Settings(backend="memory")))
    for query in ("", "?internal_analysis_for=x", "?internal=true"):
        r = api.get(f"/api/customers/{a.id}/export.xlsx{query}")
        assert r.status_code == 200 and list(read(r.content)) == ["Read me", *DECIDED]
    assert api.get("/api/customers/unknown/export.xlsx").status_code == 404
    # the customer's workbook cannot be imported by mistake
    with pytest.raises(ValidationError):
        svc.import_excel(r.content, dry_run=True)


def test_command_line(tmp_path, capsys):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    svc.create_customer("Customer A", service_ids=[svc.create_service(unit.id, "Portal").id])
    args = cli.build_parser().parse_args(["excel", "export", str(tmp_path / "x.xlsx"), "--customer", "Customer A"])
    assert cli._excel(args, svc) == 0
    assert list(read((tmp_path / "x.xlsx").read_bytes())) == ["Read me", *DECIDED]
    args.internal_analysis = True
    assert cli._excel(args, svc) == 0 and "INTERNAL" in capsys.readouterr().out
    book = read((tmp_path / "x.xlsx").read_bytes())
    assert "Organisation" in book and book["Read me"][0][0].startswith("INTERNAL")
    args.customer = None
    assert cli._excel(args, svc) == 1


def test_a_customer_cannot_be_given_to_the_full_export_by_mistake():
    svc, a, _, _ = world()
    with pytest.raises(TypeError):
        svc.export_excel(a.id)
