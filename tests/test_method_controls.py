"""
Changes to risks assessed with a method (ISO 27005, FAIR): a control's effect is kept as a visible
adjustment, what cannot be kept is refused, and effects that were lost earlier are found.
"""

import copy
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import methods
from riskmesh.domain.errors import NotFoundError, ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

LOSS = {"min": 50_000, "mode": 100_000, "max": 300_000}
FAIR = {"tef": {"min": 2, "mode": 4, "max": 8}, "vulnerability": {"min": 0.1, "mode": 0.2, "max": 0.5},
        "primary_loss": LOSS, "secondary_probability": 0.2, "secondary_loss": {"min": 1e5, "mode": 5e5, "max": 2e6}}
KINDS = {
    "quantitative": {"frequency": {"type": "poisson", "rate": 1.0}, "impact": {"dist": "pert", **LOSS}},
    "iso27005": {"method": "iso27005", "method_inputs": {"likelihood": 4, "consequence": 3}},
    "iso27005 with residual": {"method": "iso27005", "method_inputs": {
        "likelihood": 4, "consequence": 4, "residual_likelihood": 3, "residual_consequence": 3}},
    "fair": {"method": "fair", "method_inputs": FAIR},
    "fair with residual": {"method": "fair", "method_inputs": {**FAIR, "residual_vulnerability": 0.1}},
    "fair version 1": {"method": "fair", "method_inputs": {**FAIR, "method_version": "1"}},
}
METHODS = [k for k in KINDS if k != "quantitative"]


def make(svc, kind="fair", name="Breach", **extra):
    units = svc.list_business_units()
    unit = units[0] if units else svc.create_business_unit("IT")
    kw = copy.deepcopy({**KINDS[kind], **extra})
    if kind == "fair version 1":  # such risks come from existing data
        svc.import_data({"risks": [{"id": "v1-" + name, "name": name, "business_unit_id": unit.id, "frequency": None,
                                    "impact": None, **kw}]}, replace=False)
        return svc.get_risk("v1-" + name)
    return svc.create_risk(unit.id, name, **kw)


def control(svc, risk, name="EDR", **kw):
    kw = kw or {"frequency_reduction": 0.5}
    return svc.create_control(risk.business_unit_id, name, risk_ids=[risk.id], **kw)


def eal(svc, risk, part="residual"):
    return svc.risk_scores(svc.get_risk(risk.id))[part]["expected_annual_loss"]


def estimates(svc, risk):
    r = svc.get_risk(risk.id)
    return copy.deepcopy((r.frequency, r.impact, r.residual_frequency, r.residual_impact))


# -- the effect is kept ------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", KINDS)
def test_a_control_has_the_same_effect_whatever_the_method(kind):
    svc = RiskService(MemoryRepository())
    risk = make(svc, kind)
    inherent, residual = eal(svc, risk, "inherent"), eal(svc, risk)
    c1 = control(svc, risk, "EDR", frequency_reduction=0.5, impact_reduction=0.2)
    c2 = control(svc, risk, "Backup", impact_reduction=0.5, failure_rate=0.2)  # works 80% of the time
    worth = next(x for x in svc.control_values(tail=False)["controls"] if x["id"] == c1.id)["benefit"]
    assert worth == pytest.approx(residual * 0.6, rel=1e-3)
    svc.implement_control(c1.id)
    assert eal(svc, risk) == pytest.approx(residual * 0.5 * 0.8, rel=1e-4)
    svc.implement_control(c2.id)
    assert eal(svc, risk) == pytest.approx(residual * 0.5 * 0.8 * 0.6, rel=1e-4)
    assert eal(svc, risk, "inherent") == pytest.approx(inherent)
    total = svc.simulation_report()["total"]["mean"]
    assert total == pytest.approx(eal(svc, risk), rel=5e-3)
    # implemented: what we would lose without it
    worth = next(x for x in svc.control_values(tail=False)["controls"] if x["id"] == c1.id)["benefit"]
    assert worth == pytest.approx(residual * 0.6 * 0.6, rel=1e-3)
    assert svc.lost_control_effects() == [] and svc.verify_audit()["ok"]


@pytest.mark.parametrize("kind", METHODS)
def test_the_effect_survives_everything_that_stores_the_risk(svc, kind):
    risk = make(svc, kind)
    svc.implement_control(control(svc, risk, frequency_reduction=0.5, impact_reduction=0.2).id)
    before = estimates(svc, risk)
    svc.update_risk(risk.id, description="Reviewed", category="cyber")
    svc.update_risk(risk.id, **dict(zip(("frequency", "impact", "residual_frequency", "residual_impact"),
                                        copy.deepcopy(before))))  # a form that sends the figures back
    svc.update_risk(risk.id, method_inputs=svc.get_risk(risk.id).method_inputs)
    assert svc.import_excel(svc.export_excel(), dry_run=True)["changes"]["risk"]["updated"] == 0
    svc.import_excel(svc.export_excel())
    svc.import_data(svc.export_data())
    assert estimates(svc, risk) == before
    for load in (lambda o: o.import_data(svc.export_data()), lambda o: o.import_excel(svc.export_excel())):
        other = RiskService(MemoryRepository())
        load(other)
        assert estimates(other, risk) == before
    assert svc.verify_audit()["ok"]


def test_the_effect_is_on_the_record(svc):
    risk = make(svc)
    c = control(svc, risk, frequency_reduction=0.5, impact_reduction=0.2)
    svc.implement_control(c.id)
    entry = next(e for e in svc.list_audit() if e.entity_id == risk.id and e.action == "UPDATE")
    assert {"method_adjustments", "residual_frequency", "residual_impact"} <= set(entry.changes)
    assert "effect of control 'EDR' built in" in entry.reason
    a = svc.risk_view(svc.get_risk(risk.id))["method_adjustments"][c.id]
    assert (a["name"], a["frequency"], a["impact"], a["date"]) == ("EDR", 0.5, 0.8, date.today().isoformat())
    svc.delete_control(c.id)  # the risk follows its control: the effect is taken out again
    assert c.id not in svc.get_risk(risk.id).method_adjustments
    entry = next(e for e in svc.list_audit() if e.entity_id == risk.id and e.action == "UPDATE"
                 and "no longer implemented" in (e.reason or ""))
    assert "method_adjustments" in entry.changes


def test_outages_are_shortened_once(svc):
    unit = svc.create_business_unit("IT")
    service = svc.create_service(unit.id, "Portal", outage_cost_per_hour=1_000)
    risk = make(svc, outage_hours={"dist": "fixed", "value": 10}, service_ids=[service.id])
    svc.implement_control(control(svc, risk, impact_reduction=0.5).id)
    assert svc.get_risk(risk.id).residual_outage_hours["value"] == 5
    svc.update_risk(risk.id, description="Again")
    assert svc.get_risk(risk.id).residual_outage_hours["value"] == 5


def test_updating_the_method_version_keeps_the_adjustment(svc):
    risk = make(svc, "fair version 1")
    svc.implement_control(control(svc, risk).id)
    row = svc.outdated_assessments()[0]
    assert row["residual"] is not None
    for side in ("now", "updated"):
        assert row["residual"][side]["mean"] == pytest.approx(row["inherent"][side]["mean"] / 2, rel=2e-3)
    svc.update_assessment_method(risk.id)
    assert eal(svc, risk) == pytest.approx(eal(svc, risk, "inherent") / 2, rel=1e-4)
    assert eal(svc, risk) == pytest.approx(row["residual"]["updated"]["mean"], rel=2e-3)


# -- counting twice, or losing it again ------------------------------------------------------------------

def test_a_new_assessment_needs_a_decision_about_the_adjustments(svc):
    risk = make(svc, "iso27005")
    c = control(svc, risk)
    svc.implement_control(c.id)
    before = estimates(svc, risk)
    new = {"likelihood": 3, "consequence": 3}
    for change in ({"method_inputs": new}, {"method": "iso27005", "method_inputs": new},
                   {"method": "fair", "method_inputs": FAIR}):
        with pytest.raises(ValidationError, match="EDR"):
            svc.update_risk(risk.id, **copy.deepcopy(change))
    with pytest.raises(ValidationError, match="counted twice"):
        svc.import_data({"risks": [{**svc.get_risk(risk.id).to_dict(), "method_inputs": new}]}, replace=False)
    assert estimates(svc, risk) == before

    kept = svc.get_risk(risk.id).method_adjustments
    svc.update_risk(risk.id, method_inputs=dict(new), method_adjustments=kept)  # it still applies on top
    assert eal(svc, risk) == pytest.approx(eal(svc, risk, "inherent") / 2, rel=1e-4)
    svc.update_risk(risk.id, method_inputs={**new, "likelihood": 2}, method_adjustments={})  # it is included now
    assert svc.get_risk(risk.id).residual_frequency is None
    assert svc.lost_control_effects() == []  # decided, so not reported as lost


def test_adjustments_can_only_be_removed_by_hand(svc):
    risk = make(svc)
    c = control(svc, risk)
    made_up = {c.id: {"name": "EDR", "frequency": 0.01, "impact": 1.0}}
    with pytest.raises(ValidationError, match="only be removed"):
        svc.update_risk(risk.id, method_adjustments=made_up)
    with pytest.raises(ValidationError):
        make(svc, name="Other", method_adjustments=made_up)
    with pytest.raises(ValidationError, match="change the estimates"):
        svc.update_risk(make(svc, "quantitative", "Plain").id, method_adjustments=made_up)
    svc.implement_control(c.id)
    stored = svc.get_risk(risk.id).method_adjustments
    with pytest.raises(ValidationError, match="only be removed"):
        svc.update_risk(risk.id, method_adjustments={c.id: {**stored[c.id], "frequency": 0.1}})
    for bad in ({"x": {"frequency": 0, "impact": 1}}, {"x": {"frequency": 2, "impact": 1}}, {"x": 5}, [1],
                {"x": {"frequency": 0.5, "impact": 1, "included": True}}):
        with pytest.raises(ValidationError):
            svc.import_data({"risks": [{**svc.get_risk(risk.id).to_dict(), "method_adjustments": bad}]}, replace=False)
    svc.update_risk(risk.id, method_adjustments={})
    assert eal(svc, risk) == pytest.approx(eal(svc, risk, "inherent"))


def test_switching_to_quantitative_keeps_the_figures(svc):
    risk = make(svc)
    svc.implement_control(control(svc, risk).id)
    inherent, residual = eal(svc, risk, "inherent"), eal(svc, risk)
    stored = svc.update_risk(risk.id, method="quantitative")
    assert stored.method_adjustments == {}  # already in the estimates
    assert eal(svc, risk, "inherent") == pytest.approx(inherent, rel=1e-5)
    assert eal(svc, risk) == pytest.approx(residual, rel=1e-5) and residual < 0.51 * inherent
    svc.update_risk(risk.id, residual_frequency={"type": "poisson", "rate": 0.1})
    assert svc.get_risk(risk.id).residual_frequency["rate"] == 0.1


# -- what cannot be kept is refused ------------------------------------------------------------------------

@pytest.mark.parametrize("kind", METHODS)
def test_changed_estimates_on_a_method_risk_are_refused(svc, kind):
    risk = make(svc, kind)
    before, n = estimates(svc, risk), len(svc.list_audit())
    for change in ({"frequency": {"type": "poisson", "rate": 9}}, {"impact": {"dist": "fixed", "value": 1}},
                   {"residual_frequency": {"type": "poisson", "rate": 0.01}},
                   {"residual_impact": {"dist": "fixed", "value": 1}}):
        with pytest.raises(ValidationError, match="follow from the method's inputs"):
            svc.update_risk(risk.id, **change)
    assert estimates(svc, risk) == before and len(svc.list_audit()) == n


def test_creating_with_both_a_method_and_estimates_is_refused(svc):
    with pytest.raises(ValidationError, match="follow from"):
        make(svc, frequency={"type": "poisson", "rate": 1})


def test_calibration_of_a_method_risk_is_refused_with_the_reason():
    svc = RiskService(MemoryRepository())
    risk, plain = make(svc), make(svc, "quantitative", "Plain")
    for r in (risk, plain):
        for k in range(4):
            svc.create_observation((date.today() - timedelta(days=60 * k + 5)).isoformat(), "x", risk_id=r.id,
                                   source="log")
    before = estimates(svc, risk)
    assert "method" in svc.calibrate_risk(risk.id)["apply_blocked"]
    with pytest.raises(ValidationError, match="change the inputs"):
        svc.apply_calibration(risk.id)
    assert estimates(svc, risk) == before
    assert svc.calibrate_risk(plain.id)["apply_blocked"] is None
    assert svc.apply_calibration(plain.id).frequency["rate"] != 1.0


@pytest.mark.parametrize("from_method", [False, True])
def test_an_effect_the_loss_distribution_cannot_take_is_refused(from_method):
    """It was silently ignored, for quantitative risks as well."""
    odd = {"dist": "expon", "params": {"scale": 1000}}

    class Odd(methods.RiskMethod):
        key, label = "odd", "Odd"

        def validate(self, inputs):
            return dict(inputs)

        def to_specs(self, inputs, scale):
            return {"frequency": {"type": "poisson", "rate": 1.0}, "impact": odd,
                    "residual_frequency": None, "residual_impact": None}

    methods.register(Odd())
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    kw = ({"method": "odd", "method_inputs": {"a": 1}} if from_method
          else {"frequency": {"type": "poisson", "rate": 1.0}, "impact": odd})
    risk = svc.create_risk(unit.id, "R", **kw)
    c = control(svc, risk, frequency_reduction=0.5, impact_reduction=0.5)
    before, n = estimates(svc, risk), len(svc.list_audit())
    with pytest.raises(ValidationError, match="expon"):
        svc.implement_control(c.id)
    assert estimates(svc, risk) == before and len(svc.list_audit()) == n
    assert svc.get_control(c.id).implementation_status == "PLANNED"
    svc.implement_control(control(svc, risk, "Only fewer events").id)  # the frequency is no problem
    assert eal(svc, risk) == pytest.approx(500, rel=1e-3)


# -- effects that were lost ----------------------------------------------------------------------------------

def implement_as_before(svc, c):
    """What implement_control did before: it wrote the estimates, and the method replaced them again."""
    fr, ir = svc._effect(c)
    with svc.context(reason=f"effect of control '{c.name}' built in: frequency -{fr:.0%}, loss per event -{ir:.0%}"), \
            svc.repo.transaction():
        for rid in c.risk_ids:
            risk = svc.get_risk(rid)
            svc._save(risk, "UPDATE", copy.deepcopy(risk))
        svc._update(type(c), c.id, {"implementation_status": "IMPLEMENTED"})
    return svc.get_control(c.id)


def test_lost_effects_are_found_and_decided_one_by_one(svc):
    first, second = make(svc), make(svc, "iso27005", "Outage")
    c = svc.create_control(first.business_unit_id, "EDR", risk_ids=[first.id, second.id], frequency_reduction=0.5)
    implement_as_before(svc, c)
    svc.update_control(c.id, name="EDR on all endpoints")  # renamed since: still found
    rows = {r["risk"]: r for r in svc.lost_control_effects()}
    assert set(rows) == {"Breach", "Outage"} and rows["Breach"]["control"] == "EDR on all endpoints"
    assert rows["Breach"]["expected_loss_with_effect"] == pytest.approx(rows["Breach"]["expected_loss_now"] / 2)
    assert rows["Breach"]["expected_loss_now"] == pytest.approx(eal(svc, first))
    assert not rows["Breach"]["reassessed_since"]

    before = estimates(svc, second)
    svc.resolve_lost_effect(c.id, first.id, apply=True)
    assert eal(svc, first) == pytest.approx(rows["Breach"]["expected_loss_now"] / 2, rel=1e-4)
    assert "lost effect" in svc.list_audit()[0].reason
    assert [r["risk"] for r in svc.lost_control_effects()] == ["Outage"] and estimates(svc, second) == before
    svc.resolve_lost_effect(c.id, second.id, apply=False)
    assert estimates(svc, second) == before and svc.lost_control_effects() == []
    assert svc.get_risk(second.id).method_adjustments[c.id]["included"] is True
    svc.update_risk(second.id, method_inputs={"likelihood": 2, "consequence": 2})  # nothing active to decide
    for again in (True, False):
        with pytest.raises(ValidationError, match="No lost effect"):
            svc.resolve_lost_effect(c.id, first.id, apply=again)
    with pytest.raises(NotFoundError):
        svc.resolve_lost_effect("nope", first.id, apply=True)
    svc.update_risk(first.id, method_adjustments={})  # removed on purpose: not reported as lost
    assert svc.lost_control_effects() == [] and svc.verify_audit()["ok"]


def test_only_what_was_really_lost_is_reported(svc):
    by_hand, plain, kept = make(svc, name="By hand"), make(svc, "quantitative", "Plain"), make(svc, name="Kept")
    c = control(svc, by_hand, "Set by hand")
    svc.update_control(c.id, implementation_status="IMPLEMENTED")  # nobody asked for the effect to be built in
    svc.implement_control(control(svc, plain, "On a quantitative risk").id)
    svc.update_risk(plain.id, method="fair", method_inputs=copy.deepcopy(FAIR))  # a new assessment, by choice
    svc.implement_control(control(svc, kept, "Kept").id)
    retired = implement_as_before(svc, control(svc, make(svc, name="Retired"), "Retired"))
    svc.update_control(retired.id, implementation_status="RETIRED")
    unlinked = implement_as_before(svc, control(svc, make(svc, name="Unlinked"), "Unlinked"))
    svc.update_control(unlinked.id, risk_ids=[])
    assert svc.lost_control_effects() == []


def test_a_new_assessment_since_is_pointed_out(svc):
    risk = make(svc, "fair version 1")
    implement_as_before(svc, control(svc, risk))
    svc.update_assessment_method(risk.id)  # the same assessment, calculated correctly
    assert [r["reassessed_since"] for r in svc.lost_control_effects()] == [False]
    svc.update_risk(risk.id, method_inputs={**FAIR, "residual_vulnerability": 0.05})
    assert [r["reassessed_since"] for r in svc.lost_control_effects()] == [True]


# -- clients -----------------------------------------------------------------------------------------------------

def test_api_and_cli(tmp_path, capsys):
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    risk, other, third = make(svc), make(svc, "iso27005", "Outage"), make(svc, "iso27005", "Fraud")
    lost = [implement_as_before(svc, control(svc, r, n)) for r, n in ((risk, "EDR"), (other, "Backup"), (third, "Review"))]
    c = TestClient(create_app(svc, Settings(backend="json")))
    assert len(c.get("/api/lost-control-effects").json()) == 3
    r = c.post(f"/api/controls/{lost[0].id}/lost-effect", json={"risk_id": risk.id, "apply": True})
    assert r.status_code == 200 and r.json()["method_adjustments"][lost[0].id]["frequency"] == 0.5
    assert c.post(f"/api/controls/{lost[0].id}/lost-effect", json={"risk_id": risk.id}).status_code == 422
    r = c.patch(f"/api/risks/{risk.id}", json={"frequency": {"type": "poisson", "rate": 5}})
    assert r.status_code == 422 and "inputs" in r.json()["detail"]
    r = c.patch(f"/api/risks/{risk.id}", json={"method_inputs": {**FAIR, "secondary_probability": 0.1}})
    assert r.status_code == 422 and "EDR" in r.json()["detail"]
    r = c.patch(f"/api/risks/{risk.id}", json={"method_adjustments": {}})
    assert r.status_code == 200 and r.json()["method_adjustments"] == {}
    svc.repo.close()

    def run(*args):
        code = main(["--config", str(cfg), *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    code, out = run("lost-effects")
    assert code == 0 and "Backup -> Outage" in out and "Review -> Fraud" in out and "EDR" not in out
    assert run("lost-effects", "--add", "Backup", "Outage")[0] == 0
    assert run("lost-effects", "--included", "Review", "Fraud")[0] == 0
    assert run("lost-effects", "--add", "Nope", "Outage")[0] == 1
    assert "No lost effects" in run("lost-effects")[1]


def test_desktop_form_shows_but_does_not_send_the_estimates(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from riskmesh.gui.dialogs import RiskDialog
    svc = RiskService(MemoryRepository())
    risk, plain = make(svc), make(svc, "quantitative", "Plain")
    svc.implement_control(control(svc, risk).id)
    before = estimates(svc, risk)
    dialog = RiskDialog(svc, svc.get_risk(risk.id))
    values = dialog.values()
    assert not {"frequency", "impact", "residual_frequency", "residual_impact"} & set(values)
    assert not dialog.freq.isEnabled() and any("EDR" in w.text() for w in dialog.findChildren(widgets.QLabel))
    svc.update_risk(risk.id, **{**values, "description": "Edited on the desktop"})
    assert estimates(svc, risk) == before
    dialog = RiskDialog(svc, svc.get_risk(plain.id))
    assert dialog.freq.isEnabled() and "frequency" in dialog.values()
    app.processEvents()
