"""A risk's own place in the matrix: where line and project (or product) meet."""
import json

import pytest

from riskmesh.domain.errors import NotFoundError, ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

FREQ = {"type": "poisson", "rate": 1}


def matrix():
    """Line A works on projects X and Y. One risk is the line's own, one sits between the line and Y."""
    svc = RiskService(MemoryRepository())
    line = svc.create_business_unit("Line A")
    other = svc.create_business_unit("Line B")
    project = svc.create_org_dimension("Project")
    x, y = svc.create_org_node(project.id, "X"), svc.create_org_node(project.id, "Y")
    product = svc.create_org_dimension("Product")
    p = svc.create_org_node(product.id, "Portal")
    svc.update_business_unit(line.id, dimension_node_ids=[x.id, y.id])
    own = svc.create_risk(line.id, "Line's own", frequency=FREQ, impact={"dist": "fixed", "value": 100})
    edge = svc.create_risk(line.id, "Hand-over to Y", frequency=FREQ, impact={"dist": "fixed", "value": 1000},
                           dimension_node_ids=[y.id, p.id])
    return svc, line, other, project, product, x, y, p, own, edge


def rows(svc, dimension):
    o = svc.dimension_overview(dimension.id)
    return o, {n["name"]: n for n in o["nodes"]}


def test_a_placed_risk_counts_only_where_it_is_placed():
    svc, line, other, project, product, x, y, p, own, edge = matrix()
    o, n = rows(svc, project)
    assert n["X"]["own"]["risk_count"] == 1 and n["X"]["own"]["mean"] == pytest.approx(100)
    assert n["Y"]["own"]["risk_count"] == 2 and n["Y"]["own"]["mean"] == pytest.approx(1100)
    assert [r["name"] for r in n["Y"]["placed_risks"]] == ["Hand-over to Y"] and n["X"]["placed_risks"] == []
    assert o["total"]["mean"] == pytest.approx(1100) and o["placed_risks"] == 1 and o["shared_risks"] == 1
    # in a dimension where the unit has no value, the risk's own place is all there is
    o, n = rows(svc, product)
    assert n["Portal"]["own"]["risk_count"] == 1 and o["unassigned"]["risk_count"] == 1
    # the place goes with the risk to another unit
    svc.update_risk(edge.id, business_unit_id=other.id)
    assert rows(svc, project)[1]["Y"]["own"]["risk_count"] == 2


def test_one_place_per_dimension_and_only_existing_values():
    svc, line, other, project, product, x, y, p, own, edge = matrix()
    with pytest.raises(ValidationError, match="only one place in each dimension"):
        svc.update_risk(edge.id, dimension_node_ids=[x.id, y.id, p.id])
    with pytest.raises(ValidationError, match="only one place"):
        svc.create_risk(line.id, "Two", frequency=FREQ, impact={"dist": "fixed", "value": 1},
                        dimension_node_ids=[x.id, y.id])
    with pytest.raises(NotFoundError):
        svc.update_risk(edge.id, dimension_node_ids=["no-such-value"])
    assert svc.update_risk(edge.id, dimension_node_ids=[y.id, y.id]).dimension_node_ids == [y.id]
    assert svc.get_risk(edge.id).dimension_node_ids == [y.id]


def test_deleting_a_value_lets_the_risk_follow_its_unit_and_is_audited():
    svc, line, other, project, product, x, y, p, own, edge = matrix()
    svc.delete_org_node(y.id)
    assert svc.get_risk(edge.id).dimension_node_ids == [p.id]
    assert rows(svc, project)[1]["X"]["own"]["risk_count"] == 2
    entries = svc.list_audit(entity_id=edge.id)
    assert any("removed reference to deleted" in (e.details or "") for e in entries)
    assert svc.verify_audit()["ok"]


def test_import_keeps_and_checks_the_place():
    svc, line, other, project, product, x, y, p, own, edge = matrix()
    data = svc.export_data()
    again = RiskService(MemoryRepository())
    again.import_data(json.loads(json.dumps(data)), replace=True)
    assert again.get_risk(edge.id).dimension_node_ids == sorted([y.id, p.id])
    # a file from before risks had a place keeps the stored one
    old = json.loads(json.dumps(data))
    for r in old["risks"]:
        r.pop("dimension_node_ids")
    again.import_data(old, replace=False)
    assert again.get_risk(edge.id).dimension_node_ids == sorted([y.id, p.id])
    # two places in one dimension are refused, also when the values come in the same file
    bad = json.loads(json.dumps(data))
    for r in bad["risks"]:
        if r["id"] == edge.id:
            r["dimension_node_ids"] = [x.id, y.id]
    with pytest.raises(ValidationError, match="only one place"):
        RiskService(MemoryRepository()).import_data(bad, replace=True)


def test_excel_round_trip():
    pytest.importorskip("openpyxl")
    svc, *_, edge = matrix()
    content = svc.export_excel()
    again = RiskService(MemoryRepository())
    again.import_excel(content, replace=True)
    assert again.get_risk(edge.id).dimension_node_ids == svc.get_risk(edge.id).dimension_node_ids


def test_the_api():
    pytest.importorskip("httpx")
    from test_security import Api
    api = Api()
    svc = api.svc
    unit = svc.create_business_unit("Line A")
    d = svc.create_org_dimension("Project")
    y = svc.create_org_node(d.id, "Y")
    made = api.call("editor", "POST", "/api/risks", json={
        "name": "Hand-over", "business_unit_id": unit.id, "frequency": FREQ,
        "impact": {"dist": "fixed", "value": 10}, "dimension_node_ids": [y.id]})
    assert made.status_code in (200, 201) and made.json()["dimension_node_ids"] == [y.id]
    rid = made.json()["id"]
    assert api.call("viewer", "PATCH", f"/api/risks/{rid}", json={"dimension_node_ids": []}).status_code == 403
    cleared = api.call("editor", "PATCH", f"/api/risks/{rid}", json={"dimension_node_ids": []})
    assert cleared.status_code == 200 and cleared.json()["dimension_node_ids"] == []


def test_the_command_line(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "d.json").as_posix()}"\n', encoding="utf-8")
    from riskmesh.bootstrap import make_service
    from riskmesh.config import load_settings
    svc = make_service(load_settings(str(cfg)))
    line = svc.create_business_unit("Line A")
    d = svc.create_org_dimension("Project")
    svc.create_org_node(d.id, "Y")
    e = svc.create_org_dimension("Product")
    svc.create_org_node(e.id, "Y")
    svc.create_risk(line.id, "Hand-over", frequency=FREQ, impact={"dist": "fixed", "value": 10})
    svc.repo.close()

    def run(*args):
        code = main(["--config", str(cfg), "org", *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    code, out = run("place", "Hand-over", "Y")
    assert code == 1 and "DIMENSION/VALUE" in out
    assert run("place", "Hand-over", "Project/Y") == (0, "'Hand-over' is placed in Project: Y.\n")
    code, out = run("matrix", "Project")
    assert code == 0 and "placed here: Hand-over" in out
    assert run("place", "Hand-over", "--remove", "Project") == (0, "'Hand-over' now follows its unit in Project.\n")
    assert "placed here" not in run("matrix", "Project")[1]
    assert run("place", "Nobody", "Y")[0] == 1
    assert run("place", "Hand-over")[0] == 1
