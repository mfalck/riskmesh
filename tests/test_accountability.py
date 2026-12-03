"""One owner in each structure, and consequences that are not money (ROADMAP item 7). Invented data only."""
import json

import pytest

from riskmesh.domain import nonmonetary
from riskmesh.domain.errors import ConflictError, NotFoundError, ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

FREQ = {"type": "poisson", "rate": 2}
LOSS = {"dist": "fixed", "value": 1000}
SAFETY = ["First aid", "Lost-time injury", "Permanent injury", "One death", "Several deaths"]


def org():
    """A line with a unit risk owner, a security function and a product dimension (not accountable)."""
    svc = RiskService(MemoryRepository())
    ann, bo, cy = (svc.create_person(n) for n in ("Ann Line", "Bo Security", "Cy Product"))
    line = svc.create_business_unit("Operations")
    svc.assign_risk_owner(line.id, ann.id)
    team = svc.create_business_unit("Night shift", parent_id=line.id)
    function = svc.create_org_dimension("Function", accountable=True)
    security = svc.create_org_node(function.id, "Security", owner_id=bo.id)
    physical = svc.create_org_node(function.id, "Physical security", parent_id=security.id)
    product = svc.create_org_dimension("Product")
    svc.create_org_node(product.id, "Widget", owner_id=cy.id)
    a = svc.create_risk(team.id, "Break-in", frequency=FREQ, impact=LOSS, dimension_node_ids=[physical.id])
    b = svc.create_risk(team.id, "Forklift accident", frequency=FREQ, impact=LOSS)
    return svc, (ann, bo, cy), line, team, function, product, (security, physical), (a, b)


def test_owners_come_from_the_risk_the_unit_and_the_value():
    svc, (ann, bo, cy), line, team, function, product, (security, physical), (a, b) = org()
    rows = {o["structure"]: o for o in svc.risk_owners(a.id)["owners"]}
    assert list(rows) == ["Line", "Function"]  # Product does not place accountability
    assert rows["Line"]["person"] == "Ann Line" and rows["Line"]["source"] == "unit"
    assert rows["Function"]["person"] == "Bo Security" and rows["Function"]["source"] == "value"
    assert rows["Function"]["via"] == "Security"  # the nearest value above with an owner
    # named on the risk, it wins
    svc.set_structure_owner(a.id, function.id, cy.id)
    rows = {o["structure"]: o for o in svc.risk_owners(a.id)["owners"]}
    assert rows["Function"]["person_id"] == cy.id and rows["Function"]["source"] == "risk"
    svc.set_structure_owner(a.id, function.id, None)
    assert svc.get_risk(a.id).structure_owner_ids == {}


def test_the_overview_shows_risks_without_an_owner_and_risks_owned_twice():
    svc, (ann, bo, cy), line, team, function, product, (security, physical), (a, b) = org()
    o = svc.accountability_overview()
    rows = {r["structure"]: r for r in o["structures"]}
    assert rows["Line"]["owned"] == 2 and not rows["Line"]["without_owner"]
    assert [r["name"] for r in rows["Function"]["without_owner"]] == ["Forklift accident"]
    assert not o["complete"]
    # the unit belongs to two values with different owners: the forklift risk is owned twice
    hse = svc.create_org_node(function.id, "Health and safety", owner_id=ann.id)
    svc.update_business_unit(team.id, dimension_node_ids=[security.id, hse.id])
    rows = {r["structure"]: r for r in svc.accountability_overview()["structures"]}
    twice = rows["Function"]["owned_twice"]
    assert [r["name"] for r in twice] == ["Forklift accident"]
    assert {p["name"] for p in twice[0]["owners"]} == {"Ann Line", "Bo Security"}
    # naming one owner on the risk settles it
    svc.set_structure_owner(b.id, function.id, ann.id)
    o = svc.accountability_overview()
    assert o["complete"]


def test_owners_only_in_structures_that_place_accountability():
    svc, (ann, bo, cy), line, team, function, product, (security, physical), (a, b) = org()
    with pytest.raises(ValidationError, match="does not place accountability"):
        svc.update_risk(a.id, structure_owner_ids={product.id: cy.id})
    with pytest.raises(NotFoundError):
        svc.update_risk(a.id, structure_owner_ids={function.id: "no-such-person"})
    with pytest.raises(ValidationError):
        svc.update_risk(a.id, structure_owner_ids={function.id: ["two", "owners"]})
    svc.set_structure_owner(a.id, function.id, cy.id)
    with pytest.raises(ConflictError, match="Remove those owners"):
        svc.update_org_dimension(function.id, accountable=False)
    svc.update_org_dimension(product.id, accountable=True)
    svc.set_structure_owner(a.id, product.id, cy.id)
    assert set(svc.get_risk(a.id).structure_owner_ids) == {function.id, product.id}


def test_deleting_a_person_or_a_dimension_removes_the_owner_and_is_audited():
    svc, (ann, bo, cy), line, team, function, product, (security, physical), (a, b) = org()
    svc.update_org_dimension(product.id, accountable=True)
    svc.update_risk(a.id, structure_owner_ids={function.id: cy.id, product.id: cy.id})
    svc.delete_person(cy.id)
    assert svc.get_risk(a.id).structure_owner_ids == {}
    assert any("structure_owner_ids" in (e.details or "") for e in svc.list_audit(entity_type="risk"))
    svc.set_structure_owner(a.id, product.id, ann.id)
    for n in svc.list_org_nodes(product.id):
        svc.delete_org_node(n.id)
    svc.delete_org_dimension(product.id)
    assert svc.get_risk(a.id).structure_owner_ids == {}
    assert svc.verify_audit()["ok"]


def scale(svc, name="Safety", base=100_000, factor=3):
    return svc.create_consequence_scale(name, SAFETY, base_amount=base, factor=factor)


def test_a_scale_rises_by_a_fixed_factor_from_level_to_level():
    svc = RiskService(MemoryRepository())
    s = scale(svc)
    amounts = [x["amount"] for x in svc.scale_view(s)["amounts"]]
    assert amounts == [100_000, 300_000, 900_000, 2_700_000, 8_100_000]
    assert svc.scale_view(s)["amounts"][3]["description"] == "One death"
    with pytest.raises(ValidationError, match="factor"):
        svc.create_consequence_scale("Environment", ["Minor", "Major"], base_amount=1000, factor=1)
    with pytest.raises(ValidationError, match="description"):
        svc.create_consequence_scale("Environment", ["Minor", " "], base_amount=1000, factor=2)
    with pytest.raises(ValidationError, match="levels"):
        svc.create_consequence_scale("Environment", ["Only one"], base_amount=1000, factor=2)
    with pytest.raises(ConflictError):
        scale(svc, name="safety")


def test_the_non_monetary_figure_is_separate_from_the_economic_loss():
    svc, people, line, team, function, product, nodes, (a, b) = org()
    s = scale(svc)
    rep = svc.create_consequence_scale("Reputation", ["Local news", "National news", "Lasting damage"],
                                       base_amount=50_000, factor=4)
    plain = svc.run_analysis(mode="single", residual=False)
    assert "non_monetary" not in plain
    svc.update_risk(b.id, non_monetary=[{"scale_id": s.id, "level": 2, "probability": 0.1},
                                        {"scale_id": rep.id, "level": 1, "probability": 0.5}])
    report = svc.run_analysis(mode="single", residual=False)
    assert report["run"]["cached"] is False  # the fingerprint includes the consequences
    assert report["total"]["mean"] == pytest.approx(plain["total"]["mean"])  # economic figures unchanged
    nm = report["non_monetary"]
    # 2 events a year x 10% x 300,000 + 2 x 50% x 50,000
    assert nm["expected_annual"] == pytest.approx(2 * 0.1 * 300_000 + 2 * 0.5 * 50_000)
    assert nm["economic_expected_annual"] == pytest.approx(report["total"]["mean"])
    assert nm["total_expected_annual"] == pytest.approx(report["total"]["mean"] + nm["expected_annual"])
    assert [x["name"] for x in nm["by_scale"]] == ["Safety", "Reputation"]
    assert nm["by_risk"][0]["consequences"][0]["level_description"] == "Lost-time injury"
    assert "not losses" in nm["note"]
    # after controls: fewer events, smaller amount
    svc.update_risk(b.id, residual_frequency={"type": "poisson", "rate": 1})
    after = svc.non_monetary_report(residual=True)
    assert after["expected_annual"] == pytest.approx(nm["expected_annual"] / 2)
    # a change of the scale changes the fingerprint
    svc.update_consequence_scale(s.id, base_amount=200_000)
    again = svc.run_analysis(mode="single", residual=False)
    assert again["run"]["cached"] is False
    assert again["non_monetary"]["expected_annual"] > nm["expected_annual"]
    both = svc.run_analysis(mode="compare")
    assert "non_monetary" in both["inherent"] and "non_monetary" in both["residual"]


def test_consequences_are_checked_against_their_scale():
    svc, people, line, team, function, product, nodes, (a, b) = org()
    s = scale(svc)
    for bad, match in (([{"scale_id": s.id, "level": 6, "probability": 0.1}], "levels 1-5"),
                       ([{"scale_id": s.id, "level": 2, "probability": 0}], "probability"),
                       ([{"scale_id": s.id, "level": 2, "probability": 1.5}], "probability"),
                       ([{"scale_id": s.id, "level": 0, "probability": 0.5}], "level"),
                       ([{"scale_id": s.id, "level": 2, "probability": 0.1}] * 2, "only one"),
                       ([{"scale_id": s.id, "level": 2, "probability": 0.1, "amount": 5}], "unknown")):
        with pytest.raises(ValidationError, match=match):
            svc.update_risk(b.id, non_monetary=bad)
    with pytest.raises(NotFoundError):
        svc.update_risk(b.id, non_monetary=[{"scale_id": "nope", "level": 1, "probability": 0.1}])
    svc.update_risk(b.id, non_monetary=[{"scale_id": s.id, "level": 5, "probability": 0.01}])
    with pytest.raises(ConflictError, match="higher level"):
        svc.update_consequence_scale(s.id, levels=SAFETY[:3])
    svc.delete_consequence_scale(s.id)
    assert svc.get_risk(b.id).non_monetary == []
    assert svc.verify_audit()["ok"]


def test_export_and_import_keep_owners_and_consequences():
    svc, (ann, bo, cy), line, team, function, product, nodes, (a, b) = org()
    s = scale(svc)
    svc.update_risk(b.id, structure_owner_ids={function.id: bo.id},
                    non_monetary=[{"scale_id": s.id, "level": 3, "probability": 0.05}])
    data = json.loads(json.dumps(svc.export_data()))
    other = RiskService(MemoryRepository())
    other.import_data(data)
    r = other.get_risk(b.id)
    assert r.structure_owner_ids == {function.id: bo.id} and r.non_monetary[0]["level"] == 3
    # a file that names a person who is not there is refused
    data["risks"][[x["id"] for x in data["risks"]].index(b.id)]["structure_owner_ids"] = {function.id: "ghost"}
    with pytest.raises(ValidationError, match="missing"):
        RiskService(MemoryRepository()).import_data(data)


def test_excel_round_trip():
    svc, (ann, bo, cy), line, team, function, product, nodes, (a, b) = org()
    s = scale(svc)
    svc.update_risk(b.id, structure_owner_ids={function.id: bo.id},
                    non_monetary=[{"scale_id": s.id, "level": 3, "probability": 0.05}])
    content = svc.export_excel()
    other = RiskService(MemoryRepository())
    other.import_excel(content)
    r = other.get_risk(b.id)
    assert r.structure_owner_ids == {function.id: bo.id}
    assert r.non_monetary == [{"scale_id": s.id, "level": 3, "probability": 0.05}]
    got = other.get_consequence_scale(s.id)
    assert got.levels == SAFETY and got.factor == 3
    assert other.list_org_dimensions()[0].accountable is True


def test_amount_formula():
    assert nonmonetary.amount(1000, 2, 1) == 1000 and nonmonetary.amount(1000, 2, 4) == 8000
