"""
References between entities: an export can always be read into an empty workspace, whatever refers to
what, and a deleted entity is never left behind as an id nobody has.
"""

import hashlib

import pytest

from riskmesh.domain.errors import NotFoundError, ValidationError
from riskmesh.domain.models import (
    DATA_TYPES,
    NESTED_REFERENCES,
    REFERENCES,
    ApplicabilityDecision,
    AssuranceReport,
    Customer,
    ImportFile,
    Incident,
    Kri,
    Objective,
    Observation,
    Service,
    nested_ids,
)
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

LOGNORMAL = {"dist": "lognorm_p10_p90", "p10": 1000, "p90": 9000}


def small():
    """A unit with a risk and a control, a person, two suppliers, and a report whose CUEC our control does."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    person = svc.create_person("Ann")
    risk = svc.create_risk(unit.id, "Ransomware", {"type": "poisson", "rate": 0.2}, LOGNORMAL)
    control = svc.create_control(unit.id, "Leavers lose access", risk_ids=[risk.id])
    other = svc.create_control(unit.id, "Access review")
    a, b = svc.create_supplier("Hoster A"), svc.create_supplier("Hoster B")
    report = svc._create(AssuranceReport, name="SOC 2 2025", supplier_id=a.id,
                         cuecs=[{"text": "Remove the access of leavers", "control_ids": [control.id, other.id]},
                                {"text": "Approve access", "control_ids": []}])
    return svc, unit, person, risk, control, other, a, b, report


def everything():
    """The demo data, and what it has no example of."""
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    unit, person = svc.list_business_units()[0], svc.list_persons()[0]
    risk, control = svc.list_risks()[0], svc.list_controls()[0]
    a, b = svc.list_suppliers()[:2]
    file = svc._create(ImportFile, file_kind="findings", filename="f.csv", sha256=hashlib.sha256(b"").hexdigest(),
                       size=0, content_b64="")
    service = svc.create_service(unit.id, "Two clouds", supplier_ids=[a.id, b.id],
                                 redundant_supplier_ids=[a.id, b.id])
    svc.create_service(unit.id, "Two networks", supplier_ids=[a.id, b.id], redundancy_groups=[[a.id, b.id]])
    svc._create(ApplicabilityDecision, framework="Ours", control="A.8.8", risk_ids=[risk.id],
                decided_by_id=person.id)
    svc._create(AssuranceReport, name="SOC 2 2025", supplier_id=a.id, service_ids=[service.id],
                subservice_supplier_ids=[b.id], import_file_id=file.id,
                cuecs=[{"text": "Remove the access of leavers", "control_ids": [control.id]}])
    test = svc.create_control_event(control.id, "2026-01-01", event_type="TEST", status="FAILED")
    svc.create_finding("Late patching", "2026-01-01", control_id=control.id, owner_id=person.id,
                       supplier_id=a.id, business_unit_id=unit.id, service_id=service.id,
                       customer_id=svc.repo.list(Customer)[0].id, import_file_id=file.id, test_id=test.id)
    svc._create(Incident, title="Outage", detected_at="2026-01-01T10:00", risk_id=risk.id, owner_id=person.id,
                service_ids=[service.id])
    svc._create(Kri, name="Patched in time", business_unit_id=unit.id)
    svc._create(Observation, date="2026-01-01", category="phishing", risk_id=risk.id)
    svc.create_acceptance(risk.id, "Cheaper to carry", accepted_by_id=person.id,
                          valid_until="2099-12-31", reference="Minutes 4")
    svc.create_acceptance(risk.id, "Known to them", party="CUSTOMER", accepted_by="Their CISO",
                          valid_until="2099-12-31", reference="Letter 2",
                          customer_id=svc.repo.list(Customer)[0].id)
    objective, kri = svc.repo.list(Objective)[0], svc.repo.list(Kri)[0]
    first = svc.create_decision("Which supplier?", options=[{"name": "A"}, {"name": "B"}], business_unit_id=unit.id,
                                owner_id=person.id, risk_ids=[risk.id], control_ids=[control.id], supplier_ids=[a.id],
                                objective_ids=[objective.id], kri_ids=[kri.id])
    svc.decide_decision(first.id, "A", "Cheaper", "2099-12-31", decided_by_id=person.id)
    svc.create_decision("Which supplier now?", replaces_id=first.id)
    more = svc.create_control(unit.id, "Second control", risk_ids=[risk.id])
    svc.create_shared_weakness("Same operator", [control.id, more.id], 0.5, "One team", supplier_id=a.id)
    svc.create_scenario("Service down", outage_service_id=service.id, outage_hours=8)
    function = svc.create_org_dimension("Function", accountable=True)
    group = svc.create_org_node(function.id, "Security")
    node = svc.create_org_node(function.id, "Cloud security", parent_id=group.id, owner_id=person.id)
    svc.update_risk(risk.id, dimension_node_ids=[node.id])
    svc.set_structure_owner(risk.id, function.id, person.id)
    scale = svc.create_consequence_scale("Reputation", ["Local", "National"], 100_000, 3)
    svc.update_risk(risk.id, non_monetary=[{"scale_id": scale.id, "level": 1, "probability": 0.5}])
    return svc


def content(svc):
    return {cls.collection: sorted((e.to_dict() for e in svc.repo.list(cls)), key=lambda d: d["id"])
            for cls in DATA_TYPES if cls is not ImportFile}


def test_an_export_with_every_kind_of_reference_is_read_into_an_empty_workspace():
    svc = everything()
    unused = [f"{src.__name__}.{f}" for src, f, _, _, _ in REFERENCES
              if not any(getattr(e, f) for e in svc.repo.list(src))]
    unused += [f"{src.__name__}.{f}" for src, f, where, _ in NESTED_REFERENCES
               if not any(nested_ids(getattr(e, f), where) for e in svc.repo.list(src))]
    assert unused == []  # a new reference needs an example here, or it is not tested
    fresh = RiskService(MemoryRepository())
    fresh.import_data(svc.export_data())
    assert content(fresh) == content(svc)


def test_a_sandbox_copy_keeps_the_statement_of_applicability_and_the_reports():
    svc = everything()
    data, _ = svc.sandbox_selection("copy", [])
    fresh = RiskService(MemoryRepository())
    fresh.import_data(data)
    assert len(fresh.repo.list(ApplicabilityDecision)) == 1
    assert nested_ids(fresh.repo.list(AssuranceReport)[0].cuecs, "control_ids")


def test_an_unknown_reference_is_still_refused():
    svc, *_, report = small()
    with pytest.raises(NotFoundError):
        svc._create(ApplicabilityDecision, framework="Ours", control="A.8.8", risk_ids=["nope"])
    with pytest.raises(NotFoundError):
        svc._create(ApplicabilityDecision, framework="Ours", control="A.8.8", decided_by_id="nope")
    with pytest.raises(NotFoundError):
        svc.update_assurance_report(report.id, cuecs=[{"text": "x", "control_ids": ["nope"]}])
    data = svc.export_data()
    data["controls"] = []
    with pytest.raises(ValidationError, match="missing entity"):
        RiskService(MemoryRepository()).import_data(data)


def test_a_deleted_control_leaves_the_cuec_but_not_its_id():
    svc, _, _, _, control, other, _, _, report = small()
    svc.delete_control(control.id)
    kept = svc.get_assurance_report(report.id)
    assert [c["text"] for c in kept.cuecs] == ["Remove the access of leavers", "Approve access"]
    assert [c["control_ids"] for c in kept.cuecs] == [[other.id], []]
    assert svc.update_assurance_report(report.id, status="issued").status == "issued"
    assert svc.verify_audit()["ok"]


def test_a_report_with_the_id_of_a_control_deleted_earlier_can_be_edited():
    """Before the link was followed, deleting the control left its id, and no change was possible."""
    svc, _, _, _, control, other, _, _, report = small()
    stored = svc.get_assurance_report(report.id)
    stored.cuecs[0]["control_ids"] = ["gone", other.id]
    svc.repo.save(stored)
    after = svc.update_assurance_report(report.id, bridge_letter_until="2026-06-30")
    assert after.cuecs[0]["control_ids"] == [other.id]


def test_a_sandbox_of_a_unit_drops_the_links_to_what_is_not_copied():
    svc, _, _, _, _, _, a, b, report = small()
    hr = svc.create_business_unit("HR")
    svc.create_service(hr.id, "Payroll", supplier_ids=[a.id, b.id], redundancy_groups=[[a.id, b.id]])
    copies = {cls: {e.id: e for e in svc.repo.list(cls)} for cls in DATA_TYPES}
    for cls, gone in (("controls", None), ("suppliers", b.id)):
        for t in DATA_TYPES:
            if t.collection == cls:
                copies[t] = {} if gone is None else {i: e for i, e in copies[t].items() if i != gone}
    svc._prune(copies)
    assert [c["control_ids"] for c in copies[AssuranceReport][report.id].cuecs] == [[], []]
    assert next(iter(copies[Service].values())).redundancy_groups == []
