"""
RiskMesh next to ContractMesh and AssuranceMesh ([integration]): what they own is changed only by
`riskmesh sync`, what RiskMesh models stays its own, and nothing changes without [integration].
"""

import pytest

from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import AssuranceReport, Control, ControlEvent, Customer, Finding, Service, Supplier
from riskmesh.services import RiskService
from riskmesh.services.integration import owned_elsewhere, sync
from riskmesh.storage import MemoryRepository

SUP, SVC, CUS = "11111111-0000-4000-8000-000000000001", "11111111-0000-4000-8000-000000000002", \
    "11111111-0000-4000-8000-000000000003"
RPT = "22222222-0000-4000-8000-000000000004"
CTL, TST, FND = "22222222-0000-4000-8000-000000000001", "22222222-0000-4000-8000-000000000002", \
    "22222222-0000-4000-8000-000000000003"


class Answer:
    def __init__(self, body):
        self.status_code, self._body = 200, body

    def json(self):
        return self._body


class FakeApp:
    """Answers GET like ContractMesh's or AssuranceMesh's API (/api/v1); the data is invented."""

    base_url = "https://example.test"

    def __init__(self, routes):
        self.routes, self.asked = routes, []

    def get(self, path):
        self.asked.append(path)
        return Answer(self.routes[path])


def contractmesh(supplier_name="Example Hosting A/S", rto=4.0):
    return FakeApp({
        "/api/v1/suppliers": [{"id": SUP, "name": supplier_name, "tier": "CRITICAL", "country": "DK",
                               "processes_personal_data": True, "subcontractor_ids": []}],
        "/api/v1/services": [{"id": SVC, "name": "Customer data platform", "criticality": "HIGH",
                              "supplier_ids": [SUP], "rto_hours": rto}],
        "/api/v1/customers": [{"id": CUS, "name": "Example Municipality", "sector": "Public"}],
        "/api/v1/agreements": [{"id": "a-1", "customer_id": CUS, "service_ids": [SVC], "penalty_per_hour": 5000.0}],
    })


def assurancemesh(result="PASSED"):
    return FakeApp({
        "/api/v1/controls": [{"id": CTL, "key": "CTL-BACKUP-01", "title": "Backup of customer data",
                              "framework_refs": [{"framework": "ISO/IEC 27001", "version": "2022", "ref": "A.8.13"}]}],
        f"/api/v1/controls/{CTL}": {"versions": [{"description": "Backed up daily."}],
                                    "implementations": [{"state": "IMPLEMENTED"}],
                                    "tests": [{"id": TST, "method": "REPERFORMANCE", "result": result,
                                               "performed_on": "2026-03-31", "description": "Restore test"}]},
        "/api/v1/reports": [{"id": RPT, "title": "ISAE 3402 type 2, 2025", "kind": "ISAE_3402",
                             "report_type": "TYPE_2", "issuer": "Example Audit P/S", "opinion": "QUALIFIED",
                             "subject": {"app": "contractmesh", "type": "supplier", "id": SUP},
                             "period_start": "2025-01-01", "period_end": "2025-12-31",
                             "carve_outs": "Example Datacentre ApS",
                             "user_entity_controls": ["The customer reviews access quarterly."]}],
        "/api/v1/findings": [{"id": FND, "key": "F-1", "title": "Files not in the backup", "control_id": CTL,
                              "severity": "HIGH", "state": "IN_REMEDIATION", "source": "INTERNAL_AUDIT",
                              "found_on": "2026-02-01"}],
    })


@pytest.fixture
def svc(repo):   # every storage backend (conftest)
    s = RiskService(repo)
    s.unit = s.create_business_unit("IT operations")
    s.owned = owned_elsewhere("https://contractmesh.example.test", "https://assurancemesh.example.test")
    return s


def _sync(svc, cm=None, am=None, unit=True):
    return sync(svc, "https://contractmesh.example.test", "https://assurancemesh.example.test",
                clients={"ContractMesh": cm or contractmesh(), "AssuranceMesh": am or assurancemesh()},
                unit_id=svc.unit.id if unit else None)


def test_new_services_and_controls_need_a_unit_and_nothing_is_half_done(svc):
    with pytest.raises(ValidationError, match="give the unit"):
        _sync(svc, unit=False)
    assert svc.repo.list(Supplier) == []          # the suppliers before it were not kept either
    with pytest.raises(ValidationError, match="no unit"):
        sync(svc, "https://contractmesh.example.test", None, clients={"ContractMesh": contractmesh()}, unit_id="x")


def test_sync_brings_in_what_the_others_own_with_their_ids(svc):
    report = _sync(svc)
    assert report == {"ContractMesh": {"created": 3, "updated": 0}, "AssuranceMesh": {"created": 4, "updated": 0}}
    isae = svc.repo.get(AssuranceReport, RPT)
    assert (isae.standard, isae.report_type, isae.opinion, isae.supplier_id) == ("ISAE 3402", "2", "qualified", SUP)
    assert isae.subservice_organisations == ["Example Datacentre ApS"]
    service = svc.repo.get(Service, SVC)
    assert service.supplier_ids == [SUP] and service.rto_hours == 4.0
    assert svc.repo.get(Customer, CUS).penalty_per_hour == 5000.0
    control = svc.repo.get(Control, CTL)
    assert control.iso_refs == ["A.8.13"] and control.implementation_status == "IMPLEMENTED"
    assert svc.repo.get(ControlEvent, TST).status == "PASSED"
    assert svc.repo.get(Finding, FND).status == "IN_PROGRESS"
    sources = {e.source for e in svc.list_audit() if e.entity_type in ("supplier", "control")}
    assert sources == {"sync:contractmesh", "sync:assurancemesh"}
    assert svc.verify_audit()["ok"]


def test_a_second_sync_changes_only_what_changed_there(svc):
    _sync(svc)
    again = _sync(svc, cm=contractmesh(supplier_name="Example Hosting ApS", rto=8.0), am=assurancemesh("FAILED"))
    assert again == {"ContractMesh": {"created": 0, "updated": 2}, "AssuranceMesh": {"created": 0, "updated": 1}}
    assert svc.repo.get(Supplier, SUP).name == "Example Hosting ApS"
    assert svc.repo.get(ControlEvent, TST).status == "FAILED"


def test_what_the_others_own_is_refused_here(svc):
    _sync(svc)
    with pytest.raises(ConflictError, match="kept in ContractMesh"):
        svc.update_supplier(SUP, name="Renamed here")
    with pytest.raises(ConflictError, match="kept in ContractMesh"):
        svc.delete_supplier(SUP)
    with pytest.raises(ConflictError, match="kept in ContractMesh"):
        svc.create_supplier("Made here")
    with pytest.raises(ConflictError, match=r"rto_hours of Service .* kept in ContractMesh"):
        svc.update_service(SVC, rto_hours=1.0)
    with pytest.raises(ConflictError, match="kept in AssuranceMesh"):
        svc.update_finding(FND, status="CLOSED")
    with pytest.raises(ConflictError, match=r"name of Control .* kept in AssuranceMesh"):
        svc.update_control(CTL, name="Renamed here")
    assert svc.repo.get(Supplier, SUP).name == "Example Hosting A/S"


def test_what_riskmesh_models_stays_its_own(svc):
    _sync(svc)
    svc.update_service(SVC, outage_cost_per_hour=20000.0, failover_hours=2.0)
    svc.update_control(CTL, frequency_reduction=0.4, annual_cost=10000.0)
    assert svc.repo.get(Service, SVC).outage_cost_per_hour == 20000.0
    assert svc.repo.get(Control, CTL).frequency_reduction == 0.4
    _sync(svc)
    assert svc.repo.get(Service, SVC).outage_cost_per_hour == 20000.0   # a sync leaves it alone


def test_an_export_comes_back_with_what_the_others_own(svc):
    _sync(svc)
    data = svc.export_data()
    fresh = RiskService(MemoryRepository())
    fresh.unit = svc.unit
    fresh.owned = svc.owned
    fresh.import_data(data)
    assert fresh.repo.get(Supplier, SUP).name == "Example Hosting A/S"


def test_without_integration_riskmesh_owns_everything():
    svc = RiskService(MemoryRepository())
    assert owned_elsewhere(None, None) == {} and svc.owned == {}
    s = svc.create_supplier("Example Hosting A/S")
    svc.update_supplier(s.id, name="Example Hosting ApS")
    svc.delete_supplier(s.id)


def test_only_contractmesh_configured_leaves_controls_here():
    owned = owned_elsewhere("https://contractmesh.example.test", None)
    assert Supplier.kind in owned and Control.kind not in owned and Finding.kind not in owned


def test_the_integration_addresses_must_be_https(tmp_path):
    from riskmesh.config import load_settings
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[integration]\ncontractmesh_url = "http://contractmesh.example.test"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"integration\.contractmesh_url must be an https address"):
        load_settings(str(cfg))
    cfg.write_text('[integration]\ncontractmesh_url = "http://127.0.0.1:8100"\nassurancemesh = "x"\n',
                   encoding="utf-8")
    with pytest.raises(ValueError, match="Did you mean 'assurancemesh_url'"):
        load_settings(str(cfg))
