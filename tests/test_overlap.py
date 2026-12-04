"""
Risks that may describe the same loss: their scenario ids against the scenario overlap reference data.
All data here is invented.
"""

import json

import pytest

from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

FREQ = {"type": "poisson", "rate": 0.5}
LOSS = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000}
SCENARIOS = {"domain": "AA", "scenarios": [{"id": "AA-1", "title": "First"}, {"id": "AA-2", "title": "Second"},
                                           {"id": "AA-3", "title": "Third"}]}
OVERLAP = {
    "types": {"AA-1": "Loss", "AA-2": "Cause", "AA-3": "Cause"},
    "groups": [{"id": "G1", "label": "Same loss", "members": ["AA-1", "AA-2"], "keep": "AA-1"},
               {"id": "G2", "label": "Perhaps the same", "members": ["AA-2", "AA-3"]}],
}


def raw(data):
    return json.dumps(data).encode()


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository())
    unit = s.create_business_unit("IT")
    for name, scenarios in (("Alpha", [" AA-1 ", "AA-1", ""]), ("Bravo", ["AA-2"]), ("Charlie", ["AA-1"]),
                            ("Delta", ["ZZ-9"]), ("Echo", ["AA-3"]), ("Foxtrot", [])):
        s.create_risk(unit.id, name, FREQ, LOSS, scenario_ids=scenarios)
    return s


def names(rows):
    return sorted(r["name"] for r in rows)


def test_scenario_ids_are_cleaned(svc):
    alpha = next(r for r in svc.list_risks() if r.name == "Alpha")
    assert alpha.scenario_ids == ["AA-1"]
    assert svc.export_data()["risks"][0]["scenario_ids"] is not None


def test_without_reference_data_only_the_same_scenario_is_shown(svc):
    o = svc.scenario_overlap()
    assert o["linked_risks"] == 5 and not o["reference_data"]
    assert [(x["scenario"]["id"], names(x["risks"])) for x in o["same_scenario"]] == [("AA-1", ["Alpha", "Charlie"])]
    assert o["groups"] == [] and o["unknown"] == []  # nothing to say a scenario id is unknown


def test_the_overlap_groups_and_unknown_ids(svc):
    before = [r.to_dict() for r in svc.list_risks()]
    svc.import_reference_data(raw(SCENARIOS), "scenarios.json")
    svc.import_reference_data(raw(OVERLAP), "overlap.json")
    o = svc.scenario_overlap()
    assert o["same_scenario"][0]["scenario"] == {"id": "AA-1", "title": "First"}
    groups = {g["group"]: g for g in o["groups"]}
    assert names(groups["G1"]["risks"]) == ["Alpha", "Bravo", "Charlie"] and groups["G1"]["keep"] == "AA-1"
    assert names(groups["G2"]["risks"]) == ["Bravo", "Echo"] and groups["G2"]["keep"] is None
    assert [(r["name"], r["scenarios"]) for r in o["unknown"]] == [("Delta", [{"id": "ZZ-9", "title": None}])]
    assert [r.to_dict() for r in svc.list_risks()] == before  # for review: nothing is merged or left out


def test_a_group_with_only_one_of_its_risks_is_not_shown(svc):
    svc.import_reference_data(raw({**OVERLAP, "groups": OVERLAP["groups"][1:]}), "overlap.json")
    echo = next(r for r in svc.list_risks() if r.name == "Echo")
    svc.update_risk(echo.id, scenario_ids=[])
    assert svc.scenario_overlap()["groups"] == []


def test_the_command_line(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "d.json").as_posix()}"\n', encoding="utf-8")

    def run(*args):
        code = main(["--config", str(cfg), *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    assert run("demo")[0] == 0
    code, out = run("overlap")
    assert code == 0 and "No risks may describe the same loss (0 risks have scenarios" in out
    from riskmesh.storage import JsonRepository
    first, second = sorted(r.name for r in RiskService(JsonRepository(str(tmp_path / "d.json"))).list_risks())[:2]
    assert run("overlap", "--risk", first, "--scenarios", "AA-1")[0] == 0
    code, out = run("overlap", "--risk", second, "--scenarios", "AA-1", "AA-2")
    assert code == 0 and f"{second}: scenarios AA-1, AA-2" in out
    assert "Same scenario AA-1:" in out and first in out
    file = tmp_path / "overlap.json"
    file.write_bytes(raw(OVERLAP))
    assert run("reference", "import", str(file))[0] == 0
    code, out = run("overlap")
    assert "Group G1 (Same loss, keep AA-1)" in out
    code, out = run("overlap", "--risk", second, "--scenarios", "-")
    assert code == 0 and f"{second}: scenarios -" in out
    assert run("overlap", "--risk", "nope", "--scenarios", "AA-1")[0] == 1


def test_the_api(svc):
    pytest.importorskip("httpx")
    from test_security import Api
    api = Api()
    assert api.client.get("/api/scenario-overlap").status_code == 401
    unit = api.svc.create_business_unit("IT")
    for name in ("One", "Two"):
        api.svc.create_risk(unit.id, name, FREQ, LOSS, scenario_ids=["AA-1"])
    got = api.call("viewer", "GET", "/api/scenario-overlap")
    assert got.status_code == 200 and names(got.json()["same_scenario"][0]["risks"]) == ["One", "Two"]
    rid = api.svc.list_risks()[0].id
    changed = api.call("editor", "PATCH", f"/api/risks/{rid}", json={"scenario_ids": ["AA-2"]})
    assert changed.status_code == 200 and changed.json()["scenario_ids"] == ["AA-2"]
