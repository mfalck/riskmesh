"""
Features that were built separately and meet in the same data: an organisation that changes,
method versions (FAIR), control adjustments, the matrix, customer extracts and the upgrade.
"""

import copy
import io
import json
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import BusinessUnit, Control
from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

NOBODY = {"risk_owner_id": None, "delegate_ids": []}
FAIR = {"tef": {"min": 2, "mode": 6, "max": 12}, "vulnerability": {"min": 0.05, "mode": 0.15, "max": 0.4},
        "primary_loss": {"min": 50_000, "mode": 150_000, "max": 600_000}, "secondary_probability": 0.05,
        "secondary_loss": {"min": 1e6, "mode": 5e6, "max": 3e7}}
RISKS = {
    "Breach (FAIR)": {"method": "fair", "method_inputs": FAIR},
    "Outage (ISO)": {"method": "iso27005", "method_inputs": {"likelihood": 4, "consequence": 3}},
    "Fire (quantitative)": {"frequency": {"type": "poisson", "rate": 0.5}, "impact": {"dist": "fixed", "value": 1e5}},
}


def figures(svc):
    """Everything that decides the numbers, by risk name."""
    return {r.name: copy.deepcopy((r.frequency, r.impact, r.residual_frequency, r.residual_impact, r.method,
                                   r.method_inputs, r.method_adjustments)) for r in svc.list_risks()}


def lose_effect(svc, control):
    """Leaves the same trace as implementing a control did before adjustments existed."""
    with svc.context(reason=f"effect of control '{control.name}' built in: frequency -50%, loss per event -0%"), \
            svc.repo.transaction():
        for rid in control.risk_ids:
            risk = svc.get_risk(rid)
            svc._save(risk, "UPDATE", copy.deepcopy(risk))
        svc._update(Control, control.id, {"implementation_status": "IMPLEMENTED"})


@pytest.fixture
def world(svc):
    """A unit with every kind of risk, an old FAIR assessment, an adjusted and a lost control effect."""
    old = (date.today() - timedelta(days=100)).isoformat()
    top = svc.create_business_unit("Company", effective_date=old)
    it = svc.create_business_unit("IT", parent_id=top.id, effective_date=old)
    product = svc.create_org_dimension("Product")
    cloud = svc.create_org_node(product.id, "Cloud")
    svc.update_business_unit(it.id, dimension_node_ids=[cloud.id])
    risks = {name: svc.create_risk(it.id, name, **copy.deepcopy(kw)) for name, kw in RISKS.items()}
    svc.import_data({"risks": [{"id": "v1", "name": "Old FAIR", "business_unit_id": it.id, "method": "fair",
                                "frequency": None, "impact": None,
                                "method_inputs": {**FAIR, "method_version": "1"}}]}, replace=False)
    risks["Old FAIR"] = svc.get_risk("v1")
    edr = svc.create_control(it.id, "EDR", risk_ids=[r.id for r in risks.values()], frequency_reduction=0.5)
    svc.implement_control(edr.id)
    lost = svc.create_control(it.id, "Backup", risk_ids=[risks["Outage (ISO)"].id], frequency_reduction=0.5)
    lose_effect(svc, lost)
    return {"top": top, "it": it, "cloud": cloud, "product": product, "edr": edr, "lost": lost}


def state(svc, world):
    total = svc.simulation_report()["total"]
    matrix = svc.dimension_overview(world["product"].id)
    return {"figures": figures(svc),
            "outdated": [(r["name"], r["inherent"], r["residual"]) for r in svc.outdated_assessments()],
            "lost": [(r["control"], r["risk"], r["expected_loss_now"], r["reassessed_since"])
                     for r in svc.lost_control_effects()],
            "total": [total[f] for f in ("mean", "p50", "p80", "p99")],
            "matrix": matrix["nodes"][0]["rolled_up"], "matrix_total": matrix["total"]}


def test_the_starting_point_has_all_of_it(svc, world):
    s = state(svc, world)
    assert [x[0] for x in s["outdated"]] == ["Old FAIR"] and s["lost"][0][:2] == ("Backup", "Outage (ISO)")
    assert s["figures"]["Old FAIR"][5]["method_version"] == "1"
    assert s["figures"]["Breach (FAIR)"][5]["method_version"] == "2"
    assert all(world["edr"].id in s["figures"][n][6] for n in ("Breach (FAIR)", "Outage (ISO)", "Old FAIR"))
    assert s["matrix"]["risk_count"] == 4 and s["matrix"] == s["matrix_total"]


def test_splitting_and_merging_changes_no_risk_figures(svc, world):
    """Method versions, adjustments and lost effects all follow the risks, and nothing is recalculated."""
    before = state(svc, world)
    node = {"dimension_node_ids": [world["cloud"].id]}
    r = svc.reorganise([world["it"].id], [{"key": k, "name": f"IT {k}", "parent_id": world["top"].id, **NOBODY, **node}
                                          for k in "ab"], {"v1": "b"}, default="a")
    assert state(svc, world) == before
    a, b = r["created"]
    assert svc.get_risk("v1").business_unit_id == b
    svc.reorganise([b], [{"id": a, **NOBODY, **node}], default=a)
    assert state(svc, world) == before and svc.get_risk("v1").business_unit_id == a
    svc.update_business_unit(a, name="Technology")
    assert state(svc, world) == before and svc.verify_audit()["ok"]


def test_the_corrections_work_after_a_reorganisation(svc, world):
    svc.reorganise([world["it"].id], [{"key": k, "name": f"IT {k}", "parent_id": world["top"].id, **NOBODY,
                                       "dimension_node_ids": [world["cloud"].id]} for k in "ab"], default="a")
    row = svc.outdated_assessments()[0]
    updated = svc.update_assessment_method("v1")
    assert world["edr"].id in updated.method_adjustments and svc.outdated_assessments() == []
    assert svc.risk_scores(updated)["residual"]["expected_annual_loss"] == pytest.approx(
        row["residual"]["updated"]["mean"], rel=2e-3)
    lost = svc.lost_control_effects()[0]
    svc.resolve_lost_effect(lost["control_id"], lost["risk_id"], apply=True)
    risk = svc.get_risk(lost["risk_id"])
    assert set(risk.method_adjustments) == {world["edr"].id, world["lost"].id}
    assert svc.risk_scores(risk)["residual"]["expected_annual_loss"] == pytest.approx(
        svc.risk_scores(risk)["inherent"]["expected_annual_loss"] / 4, rel=1e-4)
    assert svc.verify_audit()["ok"]


def test_a_risk_in_a_closed_unit_cannot_be_imported_to_get_around_a_decision(svc, world):
    """The checks of both features apply to the same import, and a refused import changes nothing."""
    svc.reorganise([world["it"].id], [{"key": k, "name": f"IT {k}", "parent_id": world["top"].id, **NOBODY,
                                       "dimension_node_ids": []} for k in "ab"], default="a")
    before, log = svc.export_data(), len(svc.list_audit())
    iso = next(r for r in svc.list_risks() if r.name == "Outage (ISO)").to_dict()
    with pytest.raises(ValidationError, match="closed"):
        svc.import_data({"risks": [{**iso, "business_unit_id": world["it"].id}]}, replace=False)
    with pytest.raises(ValidationError, match="counted twice"):
        svc.import_data({"risks": [{**iso, "method_inputs": {"likelihood": 2, "consequence": 2}}]}, replace=False)
    assert svc.export_data() == before and len(svc.list_audit()) == log


def test_export_import_backup_and_excel_keep_it_all(svc, world):
    svc.reorganise([world["it"].id], [{"key": k, "name": f"IT {k}", "parent_id": world["top"].id, **NOBODY,
                                       "dimension_node_ids": [world["cloud"].id]} for k in "ab"], default="a")
    before = state(svc, world)
    history = len(svc.organisation_history())
    preview = svc.import_excel(svc.export_excel(), dry_run=True)["changes"]
    assert all(c["created"] == c["updated"] == c["removed"] == 0 for c in preview.values())
    svc.import_excel(svc.export_excel())
    svc.import_data(svc.export_data())
    assert state(svc, world) == before and len(svc.organisation_history()) == history

    copied = RiskService(MemoryRepository())
    copied.import_data(json.loads(json.dumps(svc.export_data())))
    restored = RiskService(MemoryRepository())
    assert restored.restore_data(json.loads(json.dumps(svc.backup_data())))["verification"]["ok"]
    from_excel = RiskService(MemoryRepository())
    from_excel.import_excel(svc.export_excel())
    for other in (copied, restored, from_excel):
        assert figures(other) == before["figures"]
        assert other.find_unit("BU-0002") == world["it"].id
        assert other.create_business_unit("Next").number == "BU-0005"
        assert other.verify_audit()["ok"]
    assert restored.lost_control_effects()[0]["control"] == "Backup"  # it has the audit log
    assert copied.lost_control_effects() == []  # an export does not, as the README says


def test_the_matrix_includes_adjustments_and_the_new_distribution(svc, world):
    by_hand = sum(svc.risk_scores(r)["residual"]["expected_annual_loss"] for r in svc.list_risks())
    assert svc.dimension_overview(world["product"].id)["total"]["mean"] == pytest.approx(by_hand, rel=5e-3)
    inherent = sum(svc.risk_scores(r)["inherent"]["expected_annual_loss"] for r in svc.list_risks())
    assert svc.dimension_overview(world["product"].id, residual=False)["total"]["mean"] == \
        pytest.approx(inherent, rel=5e-3)
    assert by_hand == pytest.approx(inherent / 2, rel=1e-3)


# -- customer extracts -------------------------------------------------------------------------------

def workbook_text(content):
    wb = load_workbook(io.BytesIO(content))
    return " ".join(str(v) for ws in wb for row in ws.iter_rows(values_only=True) for v in row if v is not None)


@pytest.mark.parametrize("gone", ["deleted", "unlinked", "renamed"])
def test_a_customer_never_sees_controls_that_are_not_theirs(svc, gone):
    """An adjustment stays when its control is deleted or unlinked, with the control's (internal) name."""
    unit = svc.create_business_unit("Operations")
    secret_unit = svc.create_business_unit("Secret project")
    node = svc.create_org_node(svc.create_org_dimension("Internal programmes").id, "Project Nightfall")
    svc.update_business_unit(unit.id, dimension_node_ids=[node.id])
    service = svc.create_service(unit.id, "Portal", outage_cost_per_hour=1_000)
    customer = svc.create_customer("Customer A", service_ids=[service.id])
    risk = svc.create_risk(unit.id, "Outage", method="fair", method_inputs=copy.deepcopy(FAIR),
                           service_ids=[service.id], outage_hours={"dist": "fixed", "value": 4})
    c = svc.create_control(secret_unit.id if gone == "unlinked" else unit.id, "Fix for the Falcon weakness",
                           risk_ids=[risk.id], frequency_reduction=0.5)
    svc.implement_control(c.id)
    if gone == "deleted":
        svc.delete_control(c.id)
    elif gone == "unlinked":
        svc.update_control(c.id, risk_ids=[])
    else:
        svc.update_control(c.id, name="Patch routine")
    for content in (svc.export_customer_workbook(customer.id),
                    svc.export_excel(internal_analysis_for=customer.id)):
        assert "Outage" in workbook_text(content) and "Falcon" not in workbook_text(content)
    text = workbook_text(svc.export_excel(internal_analysis_for=customer.id))
    assert "Nightfall" not in text and "Internal programmes" not in text and "Secret project" not in text
    other = RiskService(MemoryRepository())
    other.import_excel(svc.export_excel(internal_analysis_for=customer.id))
    assert figures(other)["Outage"][:4] == figures(svc)["Outage"][:4]  # the effect itself is kept
    # our own data is untouched; a deleted control has taken its effect out of the risk
    assert ("Falcon" in json.dumps(svc.get_risk(risk.id).method_adjustments)) == (gone != "deleted")
    assert ("Falcon" in workbook_text(svc.export_excel())) == (gone != "deleted")


# -- upgrading existing data ---------------------------------------------------------------------------

def test_one_upgrade_gives_numbers_and_leaves_every_figure_alone(tmp_path):
    """Data from before numbers, FAIR version 2 and adjustments, opened with this version."""
    path = str(tmp_path / "old.json")
    svc = RiskService(JsonRepository(path))
    with svc.repo.transaction():
        unit = svc._create(BusinessUnit, name="IT")  # as it was stored then: no number, no history
    svc.import_data({"risks": [{"id": "v1", "name": "Old FAIR", "business_unit_id": unit.id, "method": "fair",
                                "frequency": None, "impact": None,
                                "method_inputs": {**FAIR, "method_version": "1"}}]}, replace=False)
    lose_effect(svc, svc.create_control(unit.id, "Backup", risk_ids=["v1"], frequency_reduction=0.5))
    svc.close_period((date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m"))
    before, facts = figures(svc), [f.to_dict() for f in svc.period_facts()]
    svc.repo.close()
    for _ in range(2):  # opening it again changes nothing more
        svc = make_service(Settings(backend="json", json_path=path))
        with svc.repo:
            assert [u.number for u in svc.list_business_units()] == ["BU-0001"]
            assert [e["event_type"] for e in svc.organisation_history()] == ["REGISTERED"]
            assert figures(svc) == before and [f.to_dict() for f in svc.period_facts()] == facts
            assert [r["name"] for r in svc.outdated_assessments()] == ["Old FAIR"]
            assert [r["control"] for r in svc.lost_control_effects()] == ["Backup"]
            assert svc.verify_audit()["ok"]
