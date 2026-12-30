"""
RiskMesh next to ContractMesh and AssuranceMesh ([integration]): what they own is changed only by
`riskmesh sync`, what RiskMesh models stays its own, and nothing changes without [integration].
"""

from datetime import date, timedelta

import httpx
import pytest

from riskmesh.domain import frameworks as fw
from riskmesh.domain.errors import ConflictError, NotFoundError, ValidationError
from riskmesh.domain.models import (
    AssuranceReport,
    Control,
    ControlEvent,
    Customer,
    Driver,
    Finding,
    Risk,
    Service,
    Supplier,
)
from riskmesh.services import RiskService
from riskmesh.services.integration import _identify, numbered, owned_elsewhere, sync
from riskmesh.storage import JsonRepository, MemoryRepository

SUP, SVC, CUS = "11111111-0000-4000-8000-000000000001", "11111111-0000-4000-8000-000000000002", \
    "11111111-0000-4000-8000-000000000003"
RPT = "22222222-0000-4000-8000-000000000004"
CTL, TST, FND = "22222222-0000-4000-8000-000000000001", "22222222-0000-4000-8000-000000000002", \
    "22222222-0000-4000-8000-000000000003"


class Answer:
    def __init__(self, body, code=200):
        self.status_code, self._body = code, body

    def json(self):
        return self._body


class FakeApp:
    """Answers GET like ContractMesh's or AssuranceMesh's API (/api/v1); the data is invented."""

    base_url = "https://example.test"

    def __init__(self, routes):
        self.routes, self.asked = routes, []

    def get(self, path):
        self.asked.append(path)
        if path in ("/api/v1/audit-log/verify", "/api/v1/controls/status") and path not in self.routes:
            return Answer(None, 404)            # an older version, or one that does not say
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


RECENT = (date.today() - timedelta(days=60)).isoformat()     # a conclusion that is not too old
ISO = {"framework": "ISO/IEC 27001", "version": "2022", "ref": "A.8.13"}


def control_status(conclusion="EFFECTIVE", design="EFFECTIVE", places=("Data centre A",), **operating):
    """AssuranceMesh's answer on the control, with its conclusion on each dimension."""
    def said(value, **more):
        return {"conclusion": value} if value == "NOT_ASSESSED" else {
            "conclusion": value, "assessment_id": "a-1", "assessed_on": RECENT, "assessed_by": "Ann Example",
            "implementation_id": None, "period_start": "2026-01-01", "period_end": "2026-03-31",
            "on_current_version": True, "overdue_review": False, "failed_tests_since": 0, "weak_basis": [],
            "not_assessed_in": [], **more}
    return {"control": {"app": "assurancemesh", "type": "control", "id": CTL}, "key": "CTL-BACKUP-01",
            "implementations": [{"id": f"i-{n}", "scope": p, "state": "IMPLEMENTED"} for n, p in enumerate(places)],
            "dimensions": {"DESIGN": said(design), "IMPLEMENTATION": said("EFFECTIVE"),
                           "OPERATING_EFFECTIVENESS": said(conclusion, **operating)}}


def assurancemesh(result="PASSED", implementation="IMPLEMENTED", state="ACTIVE", refs=(ISO,), status=None):
    return FakeApp({
        "/api/v1/controls/status": [status or control_status()],
        "/api/v1/controls": [{"id": CTL, "key": "CTL-BACKUP-01", "title": "Backup of customer data",
                              "state": state, "kind": "CORRECTIVE",
                              "framework_refs": list(refs)}],
        f"/api/v1/controls/{CTL}": {"versions": [{"description": "Backed up daily."}],
                                    "implementations": [{"state": implementation}],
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
    with pytest.raises(NotFoundError, match="No unit has or had"):
        sync(svc, "https://contractmesh.example.test", None, clients={"ContractMesh": contractmesh()}, unit_id="x")


def test_the_unit_can_be_given_by_name_or_number_and_must_be_open(svc):
    def pull(unit):
        return sync(svc, "https://contractmesh.example.test", None, clients={"ContractMesh": contractmesh()},
                    unit_id=unit)
    closed = svc.create_business_unit("Closed department")
    svc.close_business_unit(closed.id, None, None)
    with pytest.raises(ValidationError, match="is closed"):
        pull("Closed department")
    assert svc.repo.list(Service) == []
    unit = svc.create_business_unit("Pilot department")
    pull("pilot department")
    assert {s.business_unit_id for s in svc.repo.list(Service)} == {unit.id}
    pull(unit.number)           # and by its number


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
    assert control.name == "CTL-BACKUP-01 Backup of customer data" and control.control_type == "CORRECTIVE"
    assert svc.repo.get(ControlEvent, TST).status == "PASSED"
    assert svc.repo.get(Finding, FND).status == "IN_PROGRESS"
    sources = {e.source for e in svc.list_audit() if e.entity_type in ("supplier", "control")}
    assert sources == {"sync:contractmesh", "sync:assurancemesh"}
    assert svc.verify_audit()["ok"]


def test_a_control_has_its_number_first_and_once():
    assert numbered("DRI-02", "Restore test") == "DRI-02 Restore test"
    assert numbered("DRI-02", "dri-02 Restore test") == "dri-02 Restore test"
    assert numbered("CTL-BACKUP-01", "Backup") == "CTL-BACKUP-01 Backup" and numbered("RM-01", "Backup") == "RM-01 Backup"
    for key in ("RM-OFFLINE-BACKUPS-IT", "RM-OFFLINE-BACKUPS-IT-2"):       # made when it was moved from RiskMesh
        assert numbered(key, "Offline backups (IT)") == "Offline backups (IT)"
    assert numbered(None, "Restore test") == numbered(" ", "Restore test") == "Restore test"


def test_a_second_sync_changes_only_what_changed_there(svc):
    _sync(svc)
    again = _sync(svc, cm=contractmesh(supplier_name="Example Hosting ApS", rto=8.0), am=assurancemesh("FAILED"))
    assert again == {"ContractMesh": {"created": 0, "updated": 2}, "AssuranceMesh": {"created": 0, "updated": 1}}
    assert svc.repo.get(Supplier, SUP).name == "Example Hosting ApS"
    assert svc.repo.get(ControlEvent, TST).status == "FAILED"


def test_references_to_every_framework_come_along_and_count_in_its_coverage(svc):
    refs = [{**ISO, "ref": "8.13"}, ISO, {"framework": "CIS Controls", "version": "8.1", "ref": "11.2"},
            {"framework": "GDPR", "version": "2016/679", "ref": "Art. 32"},
            {"framework": "Access policy", "version": "3.1", "ref": "4.2"}]
    _sync(svc, am=assurancemesh(refs=refs))
    assert svc.repo.get(Control, CTL).iso_refs == ["A.8.13", "CIS 11.2", "GDPR Art. 32", "Access policy 4.2"]
    for name, number in (("CIS 18", "CIS 11.2"), ("GDPR", "GDPR Article 32"), ("Access policy", "Access policy 4.2")):
        content, _ = fw.from_sheet(f"Id\n{number}\n{number}9\n".encode(), "c.csv", name)
        svc.import_reference_data(content, "c.json")
        assert [r["status"] for r in svc.framework_coverage(name)["rows"]] == ["covered", "none"]
    # nothing is changed again: the references are compared as they are stored
    assert _sync(svc, am=assurancemesh(refs=refs))["AssuranceMesh"] == {"created": 0, "updated": 0}


def test_what_the_others_own_is_refused_here(svc):
    _sync(svc)
    with pytest.raises(ConflictError, match=r"[Kk]ept in ContractMesh"):
        svc.update_supplier(SUP, name="Renamed here")
    with pytest.raises(ConflictError, match=r"[Kk]ept in ContractMesh"):
        svc.delete_supplier(SUP)
    with pytest.raises(ConflictError, match=r"[Kk]ept in ContractMesh"):
        svc.create_supplier("Made here")
    with pytest.raises(ConflictError, match=r"[Kk]ept in ContractMesh: the rto hours of Service"):
        svc.update_service(SVC, rto_hours=1.0)
    with pytest.raises(ConflictError, match=r"[Kk]ept in AssuranceMesh"):
        svc.update_finding(FND, status="CLOSED")
    with pytest.raises(ConflictError, match=r"[Kk]ept in AssuranceMesh: the name of Control"):
        svc.update_control(CTL, name="Renamed here")
    with pytest.raises(ConflictError, match=r"[Kk]ept in AssuranceMesh: the control type of Control"):
        svc.update_control(CTL, control_type="DETECTIVE")
    assert svc.repo.get(Supplier, SUP).name == "Example Hosting A/S"


def test_what_riskmesh_models_stays_its_own(svc):
    _sync(svc)
    svc.update_service(SVC, outage_cost_per_hour=20000.0, failover_hours=2.0)
    svc.update_control(CTL, frequency_reduction=0.4, annual_cost=10000.0)
    assert svc.repo.get(Service, SVC).outage_cost_per_hour == 20000.0
    assert svc.repo.get(Control, CTL).frequency_reduction == 0.4
    _sync(svc)
    assert svc.repo.get(Service, SVC).outage_cost_per_hour == 20000.0   # a sync leaves it alone


def _risk_with_effect(svc, **effect):
    """A risk the synced control acts on; its expected loss after controls."""
    risk = svc.create_risk(svc.unit.id, "Loss of customer data", frequency={"type": "poisson", "rate": 0.5},
                           impact={"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 1_000_000})
    svc.update_control(CTL, risk_ids=[risk.id], **(effect or {"frequency_reduction": 0.5}))

    def loss():
        return svc._own_eal(svc.repo.get(Risk, risk.id).to_dict())
    return loss


def test_the_effect_of_a_control_kept_elsewhere_is_built_in_once_and_only_when_asked(svc):
    _sync(svc, am=assurancemesh(implementation="PLANNED"))
    loss = _risk_with_effect(svc)
    before = loss()
    with pytest.raises(ValidationError, match="AssuranceMesh says whether"):
        svc.implement_control(CTL)
    _sync(svc)
    assert svc.repo.get(Control, CTL).implementation_status == "IMPLEMENTED" and loss() == before
    svc.implement_control(CTL)
    assert loss() == pytest.approx(before / 2)
    with pytest.raises(ValidationError, match="already built into"):
        svc.implement_control(CTL)
    _sync(svc)
    assert loss() == pytest.approx(before / 2) and svc.effects_left() == []
    svc.update_control(CTL, failure_rate=0.5)                  # the risk follows RiskMesh's own fields as before
    assert loss() == pytest.approx(before * 0.75) and svc.verify_audit()["ok"]


def test_only_the_part_that_was_not_in_place_is_built_in(svc):
    _sync(svc)
    loss = _risk_with_effect(svc, frequency_reduction=0.5, in_place=0.5)
    before = loss()
    svc.implement_control(CTL)
    assert loss() == pytest.approx(before * 0.5 / 0.75)


def test_a_control_retired_there_is_retired_here_and_its_effect_taken_out(svc):
    _sync(svc)
    loss = _risk_with_effect(svc)
    before = loss()
    svc.implement_control(CTL)
    _sync(svc, am=assurancemesh(state="RETIRED"))              # its implementation still says implemented
    assert svc.repo.get(Control, CTL).implementation_status == "RETIRED"
    assert loss() == pytest.approx(before) and svc.effects_left() == [] and svc.take_out_effects() == []
    _sync(svc)
    svc.implement_control(CTL)                                 # in place again: it can be built in again
    assert loss() == pytest.approx(before / 2) and svc.verify_audit()["ok"]


def test_without_conclusions_the_effect_of_a_retired_control_is_taken_out_when_asked(svc):
    def old(**state):
        am = assurancemesh(**state)
        del am.routes["/api/v1/controls/status"]
        return am
    _sync(svc, am=old())
    loss = _risk_with_effect(svc)
    before = loss()
    svc.implement_control(CTL)
    _sync(svc, am=old(state="RETIRED"))
    assert loss() == pytest.approx(before / 2)                 # a sync moves no figures, and says so
    assert [(c["name"], c["risks"]) for c in svc.effects_left()] == [("CTL-BACKUP-01 Backup of customer data",
                                                                      ["Loss of customer data"])]
    assert len(svc.take_out_effects()) == 1
    assert loss() == pytest.approx(before) and svc.effects_left() == [] and svc.take_out_effects() == []


def test_a_driver_is_moved_once(svc):
    _sync(svc)
    driver = svc.create_driver("Phishing", level=2.0)
    svc.update_control(CTL, driver_id=driver.id, driver_reduction=0.5)
    svc.implement_control(CTL)
    assert svc.repo.get(Driver, driver.id).level == 1.0
    with pytest.raises(ValidationError, match="already built into"):
        svc.implement_control(CTL)
    _sync(svc, am=assurancemesh(state="RETIRED"))
    assert svc.repo.get(Driver, driver.id).level == 2.0 and svc.effects_left() == []   # as it was without it


def _outage_risk(svc):
    svc.create_risk(svc.unit.id, "Hosting outage", frequency={"type": "poisson", "rate": 1.0},
                    impact={"dist": "uniform", "min": 999, "max": 1001},
                    outage_hours={"dist": "uniform", "min": 19.99, "max": 20.01}, supplier_ids=[SUP])


def _loss(svc):
    risk = next(r for r in svc.list_risks() if r.name == "Hosting outage")
    return svc.risk_scores(risk)["residual"]["expected_annual_loss"]


def _with(agreements, **routes):
    app = contractmesh()
    app.routes.update({"/api/v1/agreements": agreements, **routes})
    return app


def _agreement(i=1, **terms):
    return {"id": f"a-{i}", "customer_id": CUS, "service_ids": [SVC], "penalty_per_hour": 5000.0, **terms}


def test_what_is_emptied_there_is_emptied_here_and_the_moved_figures_are_said(svc):
    _sync(svc, cm=_with([_agreement(penalty_cap=10_000.0)]))
    _outage_risk(svc)
    capped = _loss(svc)
    report = _sync(svc, cm=_with([_agreement(penalty_cap=None)]))
    assert svc.repo.get(Customer, CUS).penalty_cap is None
    moved, = report["ContractMesh"]["moved"]
    assert moved["risk"] == "Hosting outage" and moved["before"] == pytest.approx(capped)
    assert moved["after"] == pytest.approx(_loss(svc)) and moved["after"] == pytest.approx(101_000, rel=0.01)
    _sync(svc, cm=_with([]))                                       # the agreement itself is gone
    customer = svc.repo.get(Customer, CUS)
    assert customer.penalty_per_hour is None and customer.service_ids == []
    assert _loss(svc) == pytest.approx(1000, rel=0.01)
    _sync(svc, cm=contractmesh(rto=None))
    assert svc.repo.get(Service, SVC).rto_hours is None


def test_several_agreements_never_understate_the_penalty_whatever_their_order(svc):
    two = [_agreement(1, penalty_cap=50_000.0, penalty_grace_hours=2.0, contract_value=5e6, notification_hours=24.0),
           _agreement(2, penalty_per_hour=500.0, contract_value=1e6, notification_hours=8.0)]
    for agreements in (two, two[::-1]):
        report = _sync(svc, cm=_with(agreements))
        c = svc.repo.get(Customer, CUS)
        assert (c.penalty_per_hour, c.penalty_grace_hours, c.penalty_cap) == (5500.0, 0.0, None)
        assert (c.contract_value, c.notification_hours) == (6e6, 8.0)
        assert "upper bound" in report["ContractMesh"]["notes"][0]


def test_an_agreement_under_an_ended_contract_is_left_out(svc):
    ended = _with([_agreement(contract_id="k-1")], **{
        "/api/v1/projects": [{"id": "p-1", "key": "OUT-1"}],
        "/api/v1/projects/OUT-1/contracts": [{"id": "k-1", "name": "Hosting 2020", "status": "TERMINATED"}]})
    report = _sync(svc, cm=ended)
    assert svc.repo.get(Customer, CUS).penalty_per_hour is None
    assert "Hosting 2020" in report["ContractMesh"]["notes"][0]


def test_what_is_deleted_there_is_named_and_deleted_here_only_when_asked(svc):
    _sync(svc)
    empty = _with([], **{"/api/v1/customers": [], "/api/v1/services": [], "/api/v1/suppliers": []})
    no_findings = assurancemesh()
    no_findings.routes["/api/v1/findings"] = []
    report = _sync(svc, cm=empty, am=no_findings)
    assert {(x["kind"], x["removed"]) for x in report["ContractMesh"]["missing"]} == {
        ("customer", False), ("service", False), ("supplier", False)}
    assert svc.repo.get(Supplier, SUP) and svc.repo.get(Finding, FND)
    sync(svc, "https://contractmesh.example.test", "https://assurancemesh.example.test", unit_id=svc.unit.id,
         clients={"ContractMesh": empty, "AssuranceMesh": no_findings}, remove_missing=True)
    assert svc.repo.get(Supplier, SUP) is None and svc.repo.get(Finding, FND) is None
    assert svc.repo.list(Service) == [] and svc.repo.list(Customer) == []
    assert svc.verify_audit()["ok"]


def test_a_backup_supplier_taken_off_a_service_there_does_not_stop_the_sync(svc):
    other = "11111111-0000-4000-8000-000000000009"

    def app(*on_service):
        a = contractmesh()
        a.routes["/api/v1/suppliers"].append({"id": other, "name": "Second Hosting ApS"})
        a.routes["/api/v1/services"][0]["supplier_ids"] = list(on_service)
        return a
    _sync(svc, cm=app(SUP, other))
    svc.update_service(SVC, redundant_supplier_ids=[SUP, other])
    report = _sync(svc, cm=app(SUP))
    service = svc.repo.get(Service, SVC)
    assert service.supplier_ids == [SUP] and service.redundant_supplier_ids == []
    assert "backed it up" in report["ContractMesh"]["notes"][0]


def test_an_application_that_cannot_be_reached_is_said_in_one_line(svc):
    class Down(FakeApp):
        def get(self, path):
            raise httpx.ConnectError("refused")

    class NotJson(FakeApp):
        def get(self, path):
            return httpx.Response(200, text="<html>")
    for app, said in ((Down({}), "could not be reached"), (NotJson({}), "did not answer with JSON")):
        with pytest.raises(ValidationError, match=said):
            _sync(svc, cm=app)


def test_the_command_says_which_risks_still_have_an_effect(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation import cli
    from riskmesh.services import integration
    (tmp_path / "riskmesh.toml").write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n[integration]\n'
                                            'assurancemesh_url = "https://assurancemesh.example.test"\n')
    app = assurancemesh()
    monkeypatch.setattr(integration, "_client", lambda url, owner: app)
    command = ["--config", str(tmp_path / "riskmesh.toml"), "sync"]
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    unit = svc.create_business_unit("IT operations")
    svc.repo.close()
    assert cli.main([*command, "--unit", unit.id]) == 0 and "still in" not in capsys.readouterr().out
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    svc.unit, svc.owned = unit, owned_elsewhere(None, "https://assurancemesh.example.test")
    _risk_with_effect(svc)
    svc.implement_control(CTL)
    svc.repo.close()
    app = assurancemesh(state="RETIRED")
    del app.routes["/api/v1/controls/status"]      # one that does not say what it concluded: nothing follows by itself
    assert cli.main(command) == 0
    out = capsys.readouterr().out
    assert "still in the estimates of: Loss of customer data" in out and "--take-out-effects" in out
    assert cli.main([*command, "--take-out-effects"]) == 0
    assert "was taken out of: Loss of customer data" in capsys.readouterr().out
    assert cli.main(command) == 0 and "Loss of customer data" not in capsys.readouterr().out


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


def test_each_sync_is_recorded_with_the_state_it_read(svc):
    from riskmesh.services.integration import last_syncs
    am = assurancemesh()
    am.routes["/api/v1/audit-log/verify"] = {"ok": True, "entries": 7, "head_seq": 7, "head_hash": "ab" * 32}
    _sync(svc, am=am)
    _sync(svc, am=am)                                           # changes nothing, but says how fresh the copy is
    entries = [e for e in svc.list_audit(action="SYNC") if e.changes["owner"][1] == "AssuranceMesh"]
    assert len(entries) == 2 and entries[0].details == "AssuranceMesh: 0 created, 0 updated"
    assert entries[0].changes["source"][1]["head_hash"] == "ab" * 32
    assert set(last_syncs(svc)) == {"ContractMesh", "AssuranceMesh"} and svc.verify_audit()["ok"]


@pytest.mark.parametrize("name, received", [("S\u00f8ren \u00c5berg", "S\u00f8ren \u00c5berg"), ("Pawe\u0142", "Pawe?")])
def test_a_name_outside_ascii_does_not_stop_the_sync(svc, name, received):
    seen = []

    def answer(request):      # as Starlette reads a header in the other applications
        seen.append(dict((k.lower(), v.decode("latin-1")) for k, v in request.headers.raw)[b"x-on-behalf-of"])
        return httpx.Response(200, json=[])
    svc.actor, svc.correlation_id = name, "c-1"
    client = httpx.Client(base_url="https://example.test", transport=httpx.MockTransport(answer))
    _identify(client, svc).get("/")
    assert seen == [received]


def test_a_control_in_place_in_some_of_its_places_is_not_implemented(svc):
    am = assurancemesh()
    am.routes[f"/api/v1/controls/{CTL}"]["implementations"] = [{"state": "IMPLEMENTED"}, {"state": "PLANNED"}]
    _sync(svc, am=am)
    assert svc.repo.get(Control, CTL).implementation_status == "IN_PROGRESS"
    am.routes[f"/api/v1/controls/{CTL}"]["implementations"][1]["state"] = "RETIRED"
    _sync(svc, am=am)
    assert svc.repo.get(Control, CTL).implementation_status == "IMPLEMENTED"


def test_the_sync_brings_how_a_test_was_done_and_who_accepted_a_finding(svc):
    am = assurancemesh()
    am.routes[f"/api/v1/controls/{CTL}"]["tests"][0].update(performed_by="Test Person", sample_size=25, exceptions=2,
                                                            evidence_ids=["ev-1"])
    am.routes["/api/v1/findings"][0].update(state="RISK_ACCEPTED", acceptance={
        "decided_by": "Example Director", "decided_on": "2026-03-01", "until": "2027-03-01", "justification": "Small"})
    _sync(svc, am=am)
    t, f = svc.repo.get(ControlEvent, TST), svc.repo.get(Finding, FND)
    assert (t.tester, t.method, t.sample_size, t.exceptions, t.evidence) == ("Test Person", "reperformance", 25, 2, "ev-1")
    assert (f.status, f.accepted_on, f.accepted_by, f.accepted_until, f.acceptance_reason) == \
        ("ACCEPTED", "2026-03-01", "Example Director", "2027-03-01", "Small")


@pytest.mark.parametrize("how", [
    {},
    {"tester": "Test Person", "method": "sample of restores", "sample_size": 25, "exceptions": 2, "evidence": "Binder 4",
     "dimension": "DESIGN"}])
def test_how_a_test_moved_from_riskmesh_was_done_stays_as_recorded_here(svc, how):
    """AssuranceMesh's import has stand-ins for it: they are not a tester, a method or a missing sample."""
    am = assurancemesh()
    tests = am.routes[f"/api/v1/controls/{CTL}"]["tests"]
    moved = tests.pop()
    _sync(svc, am=am)
    with svc.syncing():
        svc._create(ControlEvent, id=TST, control_id=CTL, date="2026-03-31", event_type="TEST", status="PASSED",
                    description="Restore test", **how)
    before = svc.repo.get(ControlEvent, TST).to_dict()
    tests.append({**moved, "performed_by": "recorded in RiskMesh", "dimension": "OPERATING_EFFECTIVENESS",
                  "sample_size": None, "exceptions": 0, "evidence_ids": []})
    assert _sync(svc, am=am)["AssuranceMesh"] == {"created": 0, "updated": 0}
    assert svc.repo.get(ControlEvent, TST).to_dict() == before
