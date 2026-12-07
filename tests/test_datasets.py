"""The two large example organisations load, hang together and can be analysed."""
import pytest

from riskmesh.services import RiskService
from riskmesh.services.datasets import DATASETS, lei, seed
from riskmesh.services.dora import lei_is_valid
from riskmesh.storage import MemoryRepository


@pytest.fixture(scope="module", params=["wayland-yatani", "omin"])
def loaded(request):
    svc = RiskService(MemoryRepository())
    seed(svc, request.param)
    return request.param, svc


def test_sizes_and_content(loaded):
    name, svc = loaded
    assert 20 <= len(svc.list_business_units()) <= 30
    assert 40 <= len(svc.list_risks()) <= 60 and 30 <= len(svc.list_controls()) <= 40
    risks = svc.list_risks()
    assert any(r.events for r in risks) and any(r.non_monetary for r in risks)
    assert any(any(e.get("consequences") for e in r.events) for r in risks)
    assert any(c.in_place for c in svc.list_controls()) and any(c.event_ids for c in svc.list_controls())
    assert svc.list_consequence_scales() and svc.list_customers() and svc.list_incidents()
    assert all(lei_is_valid(u.lei) for u in svc.list_business_units() if u.lei)


def test_it_can_be_analysed(loaded):
    _, svc = loaded
    total = svc.simulation_report(engine="analytic")["total"]
    assert 10_000_000 < total["mean"] < 500_000_000
    assert svc.non_monetary_report()["expected_annual"] > 0
    assert len(svc.heatmap()["points"]) == len(svc.list_risks())
    for c in svc.list_customers():
        assert svc.dora_extract(c.id)["services"] is not None


def test_omin_is_a_matrix_with_a_gdpr_chain():
    svc = RiskService(MemoryRepository())
    seed(svc, "omin")
    dims = {d.name: d for d in svc.list_org_dimensions()}
    assert set(dims) == {"Business area", "Geography", "Function", "Programme"}
    assert dims["Business area"].accountable and dims["Programme"].accountable
    suppliers = {s.name: s for s in svc.list_suppliers()}
    hosting, vendor = suppliers["Motor City Hosting LLC"], suppliers["Bangalore Code Works Pvt Ltd"]
    names = {s.id: s.name for s in suppliers.values()}
    assert {names[i] for i in hosting.subcontractor_ids} == {"Stratus Cloud Inc", "NotifyNow Messaging B.V."}
    assert "Stratus Cloud Inc" in {names[i] for i in vendor.subcontractor_ids}
    assert all(suppliers[n].processes_personal_data for n in ("Stratus Cloud Inc", "NotifyNow Messaging B.V.",
                                                              "Motor City Hosting LLC", "Bangalore Code Works Pvt Ltd"))
    assert any(r.structure_owner_ids for r in svc.list_risks())


def test_wayland_yatani_is_a_tree_of_subsidiaries():
    svc = RiskService(MemoryRepository())
    seed(svc, "wayland-yatani")
    units = svc.list_business_units()
    assert sum(u.organization_type == "SUBSIDIARY" for u in units) == 5 and not svc.list_org_dimensions()
    assert svc.get_risk(next(r.id for r in svc.list_risks() if r.name == "Specimen containment breach")) \
        .estimates_after_controls


def test_registry_and_lei():
    assert set(DATASETS) == {"demo", "demo-history", "demo-large", "wayland-yatani", "omin"}
    assert lei_is_valid(lei("ANYTHING")) and len(lei("ANYTHING")) == 20
    with pytest.raises(ValueError):
        seed(RiskService(MemoryRepository()), "nope")


def test_cli_loads_a_dataset(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation.cli import main
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "data.json"))
    assert main(["demo", "--dataset", "omin"]) == 0
    assert "Example data 'omin' loaded: 26 business units" in capsys.readouterr().out


def test_a_dataset_is_written_to_disk_once_and_a_held_file_is_tried_again(tmp_path, monkeypatch):
    """A sync client (OneDrive) may hold the file for a moment after each write: seeding writes it once,
    and a refused replace is tried again."""
    import os

    from riskmesh.storage import JsonRepository, json_store
    writes, refused = [], [2]
    real = os.replace

    def held(src, dst):
        if refused[0]:
            refused[0] -= 1
            raise PermissionError(5, "Access is denied")
        writes.append(dst)
        real(src, dst)

    monkeypatch.setattr(json_store.os, "replace", held)
    monkeypatch.setattr(json_store.time, "sleep", lambda s: None)
    svc = RiskService(JsonRepository(str(tmp_path / "d.json")))
    seed(svc, "omin")
    assert len(writes) == 1 and refused == [0]
    assert len(RiskService(JsonRepository(str(tmp_path / "e.json"))).list_risks()) == 0
    svc.repo.close()
    assert len(RiskService(JsonRepository(str(tmp_path / "d.json"))).list_risks()) == 42

    refused[0] = 99
    with pytest.raises(PermissionError):
        json_store._replace(str(tmp_path / "x"), str(tmp_path / "y"))
