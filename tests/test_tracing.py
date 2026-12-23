"""
One action followed through RiskMesh, ContractMesh and AssuranceMesh: the correlation id and whom a calling
application acts for are kept in the audit log, sent on by a sync, and an analysis request's control status is
recorded with the run it gets. Also when RiskMesh last synced. The data is invented.
"""

import httpx
import pytest
from fastapi.testclient import TestClient
from test_integration import FakeApp, assurancemesh, contractmesh

from riskmesh.config import Settings
from riskmesh.domain import audit
from riskmesh.domain.models import AuditEntry
from riskmesh.presentation.api import create_app
from riskmesh.services.integration import describe_sync, owned_elsewhere, sync, sync_status
from riskmesh.services.risk_service import RiskService
from riskmesh.storage import MemoryRepository

CM, AM = "https://contractmesh.example.test", "https://assurancemesh.example.test"


@pytest.fixture
def svc():
    return RiskService(MemoryRepository())


@pytest.fixture
def client(svc):
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        yield c


def entries(svc, **where):
    return sorted(svc.repo.list(AuditEntry, **where), key=lambda e: e.seq)


def test_the_callers_correlation_id_and_on_behalf_of_are_kept_and_hashed(svc, client):
    answer = client.post("/api/business-units", json={"name": "IT operations"},
                         headers={"X-Correlation-ID": "req-42", "X-On-Behalf-Of": "ann@contractmesh\r\nx"})
    assert answer.status_code in (200, 201) and answer.headers["x-correlation-id"] == "req-42"
    entry = entries(svc, entity_type="business_unit")[-1]
    assert (entry.correlation_id, entry.on_behalf_of, entry.hash_version) == ("req-42", "ann@contractmeshx", 3)
    assert set(audit.HASHED_FIELDS_V3) > {"correlation_id", "on_behalf_of"}
    entry.on_behalf_of = "someone else"          # the hash covers it: changing it breaks the chain
    assert audit.entry_hash(entry) != entry.hash


def test_without_one_each_request_gets_its_own_id_and_names_nobody(svc, client):
    first = client.post("/api/business-units", json={"name": "A"}).headers["x-correlation-id"]
    second = client.post("/api/business-units", json={"name": "B"}).headers["x-correlation-id"]
    made = entries(svc, entity_type="business_unit")
    assert first != second and [e.correlation_id for e in made] == [first, second]
    assert {e.on_behalf_of for e in made} == {None}
    assert svc.verify_audit()["ok"]


class Recording(FakeApp):
    """Remembers the headers the sync sent."""

    def __init__(self, app):
        super().__init__(app.routes)
        self.headers = httpx.Headers({"Authorization": "Bearer invented"})


def test_a_sync_sends_one_correlation_id_and_whom_it_acts_for_and_keeps_it_here(svc):
    svc.unit = svc.create_business_unit("IT operations")
    svc.owned = owned_elsewhere(CM, AM)
    cm, am = Recording(contractmesh()), Recording(assurancemesh())
    with svc.context(actor="ann"):
        sync(svc, CM, AM, clients={"ContractMesh": cm, "AssuranceMesh": am}, unit_id=svc.unit.id)
    sent = cm.headers["X-Correlation-ID"]
    assert am.headers["X-Correlation-ID"] == sent and cm.headers["X-On-Behalf-Of"] == "ann"
    synced = entries(svc, action="SYNC")
    assert len(synced) == 2 and {e.correlation_id for e in synced} == {sent}
    assert {e.correlation_id for e in entries(svc, entity_type="supplier")} == {sent}
    assert svc.correlation_id is None            # the next action gets its own


def test_when_each_application_was_last_synced(svc):
    assert [describe_sync(r) for r in sync_status(svc, CM, None)] == ["ContractMesh: never synced"]
    svc.unit = svc.create_business_unit("IT operations")
    svc.owned = owned_elsewhere(CM, AM)
    with svc.context(actor="ann"):
        sync(svc, CM, None, clients={"ContractMesh": contractmesh()}, unit_id=svc.unit.id)
    at = entries(svc, action="SYNC")[-1].timestamp[:19]
    later = at[:10] + "T23:59:59+00:00"
    row = sync_status(svc, CM, AM, now=later)
    assert [r["app"] for r in row] == ["ContractMesh", "AssuranceMesh"]
    assert row[0]["by"] == "ann" and row[0]["days_ago"] == 0 and row[1]["at"] is None
    assert describe_sync(row[0]).startswith(f"ContractMesh: synced {at[:16].replace('T', ' ')} UTC (today) by ann")
    assert sync_status(svc, None, None) == []


def test_the_api_says_when_it_last_synced(svc):
    settings = Settings(backend="memory", api_key=None, contractmesh_url=CM)
    with TestClient(create_app(svc, settings)) as c:
        assert c.get("/api/integration/syncs").json() == [
            {"app": "ContractMesh", "address": CM, "at": None, "by": None, "details": None, "days_ago": None}]


def test_an_analysis_request_is_recorded_with_its_control_status_and_the_run_still_verifies(svc, client):
    unit = client.post("/api/business-units", json={"name": "IT"}).json()
    assert client.post("/api/risks", json={"name": "Outage", "business_unit_id": unit["id"],
                                           "frequency": {"type": "poisson", "rate": 0.5},
                                           "impact": {"dist": "fixed", "value": 1000}}).status_code == 201
    status = [{"control": {"app": "assurancemesh", "type": "control", "id": "ctl-1"}, "conclusion": "EFFECTIVE"}]
    body = {"request": {"app": "contractmesh", "id": "req-7", "question": "Is the outage covered?",
                        "control_status": status}}
    first = client.post("/api/simulations", json=body, headers={"X-Correlation-ID": "cm-1"}).json()
    again = client.post("/api/simulations", json={**body, "request": {**body["request"], "id": "req-8"}}).json()
    assert first["request"]["recorded"] and again["run"]["id"] == first["run"]["id"]   # one run, two requests
    answers = entries(svc, action="ANSWER")
    assert [e.changes["request"][1]["id"] for e in answers] == ["req-7", "req-8"]
    assert answers[0].changes["request"][1]["control_status"] == status and answers[0].correlation_id == "cm-1"
    assert svc.verify_audit()["ok"]
    assert client.post("/api/simulations", json={"request": {"app": "x"}}).status_code == 422
