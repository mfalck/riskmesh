"""What an item is linked to: which links count, their direction, the path, and backups. Invented data only."""

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain.errors import NotFoundError, ValidationError
from riskmesh.domain.models import NESTED_REFERENCES, REFERENCES
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.services.dependencies import ITEM_TYPES, LINKS, NOT_LINKS
from riskmesh.storage import MemoryRepository

FIXED = {"dist": "fixed", "value": 100_000}
RATE = {"type": "poisson", "rate": 0.2}


class World:
    """Sub -> Cloud -> Portal -> two customers; Ransomware can disrupt the portal; Backup reduces it."""

    def __init__(self):
        self.svc = svc = RiskService(MemoryRepository())
        self.unit = svc.create_business_unit("IT")
        self.sub = svc.create_supplier("Sub")
        self.cloud = svc.create_supplier("Cloud", subcontractor_ids=[self.sub.id])
        self.portal = svc.create_service(self.unit.id, "Portal", supplier_ids=[self.cloud.id])
        self.a = svc.create_customer("A", service_ids=[self.portal.id])
        self.b = svc.create_customer("B", service_ids=[self.portal.id])
        self.risk = svc.create_risk(self.unit.id, "Ransomware", RATE, FIXED, service_ids=[self.portal.id])
        self.control = svc.create_control(self.unit.id, "Backup", risk_ids=[self.risk.id],
                                          implementation_status="IMPLEMENTED")

    def rows(self, item, side):
        return {r["name"]: r for r in self.svc.dependencies(item.id)[side]}

    def second_cloud(self):
        """Another cloud that backs the first one up for the portal."""
        other = self.svc.create_supplier("Other cloud")
        self.svc.update_service(self.portal.id, supplier_ids=[self.cloud.id, other.id],
                                redundant_supplier_ids=[self.cloud.id, other.id])
        return other


@pytest.fixture
def world():
    return World()


def test_every_relation_is_a_link_or_deliberately_not():
    targets = {(r[0], r[1]): r[2] for r in REFERENCES} | {(r[0], r[1]): r[3] for r in NESTED_REFERENCES}
    assert not set(LINKS) & NOT_LINKS
    # a new relation: say in services/dependencies.py whether it is a dependency
    assert set(targets) == set(LINKS) | NOT_LINKS
    assert all(holder in ITEM_TYPES and targets[holder, name] in ITEM_TYPES for holder, name in LINKS)


def test_a_control_and_what_its_risks_touch(world):
    affects = world.rows(world.control, "affects")
    assert {n: r["distance"] for n, r in affects.items()} == {"Ransomware": 1, "Portal": 2, "A": 3, "B": 3}
    assert affects["Ransomware"]["direct"] and not affects["A"]["direct"]
    assert affects["Ransomware"]["expected_annual_loss"] == pytest.approx(20_000)
    assert [(s["from"], s["words"], s["to"]) for s in affects["A"]["path"]] == [
        ("Backup", "reduces", "Ransomware"), ("Ransomware", "can disrupt", "Portal"), ("Portal", "is used by", "A")]
    assert world.rows(world.control, "behind") == {}


def test_behind_a_customer_are_suppliers_risks_and_controls_but_no_other_customer(world):
    behind = world.rows(world.a, "behind")
    assert {n: r["distance"] for n, r in behind.items()} == {"Portal": 1, "Cloud": 2, "Ransomware": 2, "Sub": 3,
                                                             "Backup": 3}
    assert [s["from"] for s in behind["Sub"]["path"]] == ["Sub", "Cloud", "Portal"]      # read towards the customer
    assert world.rows(world.a, "affects") == {}


def test_the_distance_can_be_limited(world):
    assert [r["name"] for r in world.svc.dependencies(world.control.id, max_distance=1)["affects"]] == ["Ransomware"]
    with pytest.raises(ValidationError):
        world.svc.dependencies(world.control.id, max_distance=0)
    with pytest.raises(NotFoundError):
        world.svc.dependencies(world.unit.id)              # a business unit is a place, not a dependency


def test_suppliers_in_a_ring_end(world):
    third = world.svc.create_supplier("Third", subcontractor_ids=[world.cloud.id])
    try:
        world.svc.update_supplier(world.sub.id, subcontractor_ids=[third.id])
    except ValidationError:
        pytest.skip("a ring of suppliers is refused")
    assert set(world.rows(world.sub, "affects")) == {"Cloud", "Third", "Portal", "A", "B"}


def test_a_working_backup_is_said_and_a_shared_subcontractor_breaks_it(world):
    other = world.second_cloud()
    affects = world.rows(world.cloud, "affects")
    assert affects["Portal"]["backed_up"] and affects["A"]["backed_up"]
    behind = world.rows(world.a, "behind")
    assert behind["Cloud"]["backed_up"] and behind["Sub"]["backed_up"] and not behind["Ransomware"]["backed_up"]
    world.svc.update_supplier(other.id, subcontractor_ids=[world.sub.id])        # both clouds now need Sub
    assert not world.rows(world.sub, "affects")["Portal"]["backed_up"]
    behind = world.rows(world.a, "behind")
    assert behind["Cloud"]["backed_up"] and not behind["Sub"]["backed_up"]


def test_another_way_that_no_backup_covers_counts(world):
    world.second_cloud()
    world.svc.update_risk(world.risk.id, supplier_ids=[world.cloud.id])          # it is also the source of a risk
    assert not world.rows(world.cloud, "affects")["Portal"]["backed_up"]


def test_an_incident_that_takes_both_backups_down(world):
    other = world.second_cloud()
    one = world.svc.create_incident("One down", "2026-05-01T08:00", supplier_ids=[world.cloud.id])
    both = world.svc.create_incident("Both down", "2026-05-01T08:00", supplier_ids=[world.cloud.id, other.id])
    assert world.rows(one, "affects")["Portal"]["backed_up"]
    assert not world.rows(both, "affects")["Portal"]["backed_up"]
    behind = world.rows(world.a, "behind")
    assert behind["One down"]["backed_up"] and not behind["Both down"]["backed_up"]


def test_what_failed_and_what_it_touches(world):
    svc = world.svc
    empty = svc.dependency_troubles()
    assert empty["troubles"] == [] and empty["risks_without_control"] == []
    svc.create_control_event(world.control.id, "2026-01-01", status="PASSED")
    svc.create_control_event(world.control.id, "2026-02-01", status="FAILED")
    svc.create_control_event(world.control.id, "2026-03-01", status="IN_PROGRESS")
    svc.create_finding("Old servers", "2026-02-01", severity="HIGH", supplier_id=world.cloud.id)
    svc.create_finding("Typo", "2026-02-01", severity="LOW", supplier_id=world.sub.id)
    rows = svc.dependency_troubles()["troubles"]
    assert [(r["name"], r["attention"], r["risks"], r["services"], r["customers"]) for r in rows] == [
        ("Backup", ["TEST_FAILED"], 1, 1, 2), ("Cloud", ["SERIOUS_FINDING"], 0, 1, 2)]
    assert rows[0]["expected_annual_loss"] == pytest.approx(20_000)
    svc.create_control_event(world.control.id, "2026-04-01", status="PASSED")
    assert [r["name"] for r in svc.dependency_troubles()["troubles"]] == ["Cloud"]
    svc.update_control(world.control.id, implementation_status="PLANNED")
    assert [r["name"] for r in svc.dependency_troubles()["risks_without_control"]] == ["Ransomware"]


def test_only_the_latest_report_of_a_supplier_counts(world):
    from riskmesh.domain.models import AssuranceReport

    def report(end, opinion):
        world.svc.repo.save(AssuranceReport(name=end[:4], supplier_id=world.cloud.id, period_end=end, opinion=opinion))
    report("2024-12-31", "qualified")
    assert [r["attention"] for r in world.svc.dependency_troubles()["troubles"]] == [["REPORT_OPINION"]]
    report("2025-12-31", "unqualified")
    assert world.svc.dependency_troubles()["troubles"] == []


def test_the_items_and_their_kinds(world):
    assert [r["name"] for r in world.svc.dependency_items("supplier")] == ["Cloud", "Sub"]
    assert {r["kind"] for r in world.svc.dependency_items()} == {"supplier", "service", "customer", "risk", "control"}
    with pytest.raises(ValidationError):
        world.svc.dependency_items("person")


def test_both_directions_agree_on_the_demo():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    items = svc.dependency_items()
    seen = 0
    for item in items[:: max(1, len(items) // 40)]:
        for row in svc.dependencies(item["id"])["affects"]:
            seen += 1
            if seen % 25 == 0:
                back = {r["id"]: r for r in svc.dependencies(row["id"])["behind"]}[item["id"]]
                assert (back["distance"], back["backed_up"]) == (row["distance"], row["backed_up"])
    assert seen > 50


def test_the_api(world):
    client = TestClient(create_app(world.svc, Settings(backend="memory")))
    kinds = client.get("/api/dependencies/items", params={"kind": "control"}).json()
    assert [k["name"] for k in kinds] == ["Backup"]
    got = client.get(f"/api/dependencies/{world.control.id}", params={"max_distance": 2}).json()
    assert [r["name"] for r in got["affects"]] == ["Ransomware", "Portal"]
    assert client.get("/api/dependencies").json()["troubles"] == []
    assert client.get("/api/dependencies/none").status_code == 404
    assert client.get(f"/api/dependencies/{world.control.id}", params={"max_distance": 0}).status_code == 422
    assert client.get("/api/dependencies/items", params={"kind": "person"}).status_code in (400, 422)


def test_the_command_line(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "data.json"))
    assert main(["demo"]) in (0, None)
    capsys.readouterr()
    assert main(["dependencies"]) == 0
    assert "the latest test failed" in capsys.readouterr().out
    assert main(["dependencies", "offline backups", "--kind", "control"]) == 0
    out = capsys.readouterr().out
    assert "Offline backups (control)" in out and "Offline backups reduces " in out and "connected, not that" in out
    assert main(["dependencies", "offline backups", "--direct"]) == 0
    assert "\n  2  " not in capsys.readouterr().out
    assert main(["dependencies", "nobody"]) == 1
