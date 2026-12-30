"""
A control kept in AssuranceMesh lowers the figures only while it is concluded there to work
(services/control_assurance.py and services/effectiveness.py). All data is invented.
"""

import io
import json
import zipfile
from datetime import date, timedelta

import pytest
from test_integration import (  # noqa: F401
    CTL,
    RECENT,
    Answer,
    _risk_with_effect,
    _sync,
    assurancemesh,
    contractmesh,
    control_status,
    svc,
)

from riskmesh.config import Settings
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import Control, Driver, Risk
from riskmesh.services import RiskService, effectiveness
from riskmesh.services.anonymize import anonymise_export
from riskmesh.services.control_assurance import assess, state_of
from riskmesh.services.integration import sync
from riskmesh.storage import MemoryRepository

OE = "OPERATING_EFFECTIVENESS"
NAME = "CTL-BACKUP-01 Backup of customer data"
LATER = (date.today() + timedelta(days=30)).isoformat()


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


def said(conclusion="INEFFECTIVE", **more):
    """AssuranceMesh with a conclusion; how often the control runs and its last proof are said of the control itself."""
    whole = {k: more.pop(k) for k in ("frequency", "proven_until") if k in more}
    return assurancemesh(status={**control_status(conclusion, **more), **whole})


def control(svc):  # noqa: F811
    return svc.repo.get(Control, CTL)


def built(svc, **effect):  # noqa: F811
    """A synced, effective control whose effect is built into its risk: the loss, and what it was before."""
    _sync(svc)
    loss = _risk_with_effect(svc, **effect)
    before = loss()
    svc.implement_control(CTL)
    return loss, before


# -- the state -------------------------------------------------------------------------------------

@pytest.mark.parametrize("operating, more, state, why", [
    ("EFFECTIVE", {}, "effective", []),
    ("EFFECTIVE", {"design": "INEFFECTIVE"}, "ineffective", ["DESIGN"]),
    ("EFFECTIVE", {"design": "NOT_ASSESSED"}, "effective", []),
    ("INEFFECTIVE", {}, "ineffective", [OE]),
    ("INEFFECTIVE", {"failed_tests_since": 1}, "ineffective", [OE]),
    ("NOT_ASSESSED", {}, "unassessed", []),
    ("INSUFFICIENT_EVIDENCE", {}, "unassessed", []),
    ("NOT_APPLICABLE", {}, "unassessed", []),
    ("EFFECTIVE", {"failed_tests_since": 2}, "stale", ["FAILED_SINCE"]),
    ("EFFECTIVE", {"on_current_version": False}, "stale", ["OLD_VERSION"]),
    ("EFFECTIVE", {"overdue_review": True}, "stale", ["REVIEW_OVERDUE"]),
    ("EFFECTIVE", {"assessed_on": (date.today() - timedelta(days=366)).isoformat()}, "stale", ["TOO_OLD"]),
    ("EFFECTIVE", {"assessed_on": (date.today() - timedelta(days=365)).isoformat()}, "effective", []),
    ("EFFECTIVE", {"assessed_on": None}, "stale", ["TOO_OLD"]),
    ("EFFECTIVE", {"frequency": "DAILY", "proven_until": ago(91)}, "stale", ["PROOF_OLD"]),
    ("EFFECTIVE", {"frequency": "DAILY", "proven_until": ago(90)}, "effective", []),
    ("EFFECTIVE", {"frequency": "QUARTERLY", "proven_until": ago(185)}, "effective", []),
    ("EFFECTIVE", {"frequency": "YEARLY", "proven_until": ago(400)}, "effective", []),
    ("EFFECTIVE", {"frequency": None, "proven_until": ago(400)}, "effective", []),
    ("EFFECTIVE", {"frequency": "DAILY", "proven_until": None, "assessed_on": ago(91)}, "stale", ["PROOF_OLD"]),
    ("EFFECTIVE", {"frequency": "DAILY", "proven_until": ago(400), "assessed_on": ago(366)}, "stale", ["TOO_OLD"]),
    ("INEFFECTIVE", {"frequency": "DAILY", "proven_until": ago(400)}, "ineffective", [OE]),
    ("PARTIALLY_EFFECTIVE", {}, "partly_effective", []),
    ("EFFECTIVE", {"weak_basis": ["NO_PERIOD"], "not_assessed_in": ["Data centre B"]}, "effective", []),
])
def test_only_an_effective_control_counts(svc, operating, more, state, why):  # noqa: F811
    loss, before = built(svc)
    assert loss() == pytest.approx(before / 2)
    report = _sync(svc, am=said(operating, **more))["AssuranceMesh"]
    a = control(svc).assurance
    assert (a["state"], a["why"], a["factor"]) == (state, why, 1.0 if state == "effective" else 0.0)
    assert a["effective_factor_source"] == "assurance_conclusion"
    if state == "effective":
        assert loss() == pytest.approx(before / 2) and "moved" not in report
    else:
        assert loss() == pytest.approx(before)
        (moved,) = report["moved"]
        assert moved["before"] == pytest.approx(before / 2) and moved["after"] == pytest.approx(before)
        assert [(x["name"], x["factor"]) for x in report["controls"]] == [(NAME, 0.0)]
        assert any(f"it is {state.replace('_', ' ')} in AssuranceMesh" in (e.reason or "") for e in svc.list_audit())
        assert svc.unproven_effects()["controls"][0]["taken_out"] == ["Loss of customer data"]
    _sync(svc)                                                 # concluded effective again
    assert loss() == pytest.approx(before / 2) and svc.unproven_effects()["controls"] == []
    assert svc.verify_audit()["ok"]


def test_the_state_needs_no_assurancemesh_to_be_worked_out():
    assert state_of({}, date.today(), 365)["state"] == "unassessed"
    c = Control(name="Backup", business_unit_id="u", implementation_status="IMPLEMENTED")
    assert assess(c) == {}                                     # it is not kept in AssuranceMesh
    c.conclusions = {OE: {"conclusion": "EFFECTIVE", "assessed_on": RECENT}}
    assert assess(c)["factor"] == 1.0 and assess(c, max_age_days=30)["state"] == "stale"
    c.implementation_status = "PLANNED"
    assert assess(c) == {}                                     # a plan is valued by what it is expected to do


@pytest.mark.parametrize("effect", [
    {"frequency_reduction": 0.37}, {"impact_reduction": 0.6}, {"frequency_reduction": 0.3, "impact_reduction": 0.45},
    {"impact_reduction": 0.5, "failure_rate": 0.2}, {"frequency_reduction": 0.6, "in_place": 0.5}])
def test_out_and_in_again_gives_exactly_what_was_there(svc, effect):  # noqa: F811
    loss, _ = built(svc, **effect)
    rid = control(svc).risk_ids[0]
    there = svc.repo.get(Risk, rid).to_dict()
    for _ in range(3):
        _sync(svc, am=said())
        assert loss() == pytest.approx(svc._own_eal({**there, "residual_frequency": None, "residual_impact": None}))
        _sync(svc)
        now = svc.repo.get(Risk, rid).to_dict()
        assert {k: now[k] for k in now if k != "updated_at"} == {k: there[k] for k in there if k != "updated_at"}


def test_a_chance_that_cannot_be_above_one_comes_back_too(svc):  # noqa: F811
    _sync(svc)
    risk = svc.create_risk(svc.unit.id, "Outage", {"type": "bernoulli", "p": 0.9}, {"dist": "fixed", "value": 1000})
    svc.update_control(CTL, risk_ids=[risk.id], frequency_reduction=0.5)
    svc.implement_control(CTL)
    svc.update_risk(risk.id, residual_frequency={"type": "bernoulli", "p": 0.8})    # by hand, with it in place
    _sync(svc, am=said())
    assert svc.repo.get(Risk, risk.id).residual_frequency["p"] == 1.0
    _sync(svc)
    assert svc.repo.get(Risk, risk.id).residual_frequency["p"] == 0.8 and "as_it_was" not in control(svc).built_in


def test_a_risk_with_events_and_one_assessed_with_a_method_follow(svc):  # noqa: F811
    _sync(svc)
    events = [{"id": f"e{n}", "name": f"Event {n}", "frequency": {"type": "poisson", "rate": 0.4 * n},
               "impact": {"dist": "lognorm_p10_p90", "p10": 1000, "p90": 90_000}} for n in (1, 2)]
    a = svc.create_risk(svc.unit.id, "With events", events=events)
    b = svc.create_risk(svc.unit.id, "With a method", method="iso27005",
                        method_inputs={"likelihood": 3, "consequence": 4})
    svc.update_control(CTL, risk_ids=[a.id, b.id], frequency_reduction=0.25, impact_reduction=0.4)

    def losses():
        return [svc._own_eal(svc.repo.get(Risk, r.id).to_dict()) for r in (a, b)]
    before = losses()
    svc.implement_control(CTL)
    counted = losses()
    assert all(x < 0.5 * y for x, y in zip(counted, before))
    _sync(svc, am=said())
    assert losses() == pytest.approx(before)
    _sync(svc)
    assert losses() == pytest.approx(counted)


def test_an_effect_built_in_while_it_does_not_count_comes_in_when_it_does(svc):  # noqa: F811
    _sync(svc, am=said("NOT_ASSESSED"))
    loss = _risk_with_effect(svc)
    before = loss()
    svc.implement_control(CTL)
    assert loss() == before and svc.effects_left() == [] and svc.uncounted_controls() == []
    _sync(svc)
    assert loss() == pytest.approx(before / 2) and svc.verify_audit()["ok"]


def test_the_failure_rate_says_how_much_a_partly_effective_control_works(svc):  # noqa: F811
    loss, before = built(svc)
    _sync(svc, am=said("PARTIALLY_EFFECTIVE"))
    assert loss() == pytest.approx(before)
    svc.update_control(CTL, failure_rate=0.4)
    assert loss() == pytest.approx(before * 0.7)
    assert control(svc).assurance["effective_factor_source"] == "manual_failure_rate"
    svc.update_control(CTL, failure_rate=None)
    assert loss() == pytest.approx(before)
    _sync(svc, am=said())
    svc.update_control(CTL, failure_rate=0.4)                  # nothing helps one concluded ineffective
    assert loss() == pytest.approx(before)


def test_several_controls_on_a_risk_that_is_said_to_be_from_before_them(svc):  # noqa: F811
    _sync(svc, am=said())
    first = _risk_with_effect(svc)
    a = control(svc).risk_ids[0]
    b = svc.create_risk(svc.unit.id, "Second", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 1000}).id
    svc.update_control(CTL, risk_ids=[a, b])
    start = first()
    for rid in (a, b):
        svc.count_controls(rid)                                # at 0% for now
    assert control(svc).built_in["risk_ids"] == [a, b] and first() == start
    _sync(svc)
    assert first() == pytest.approx(start / 2)
    assert svc._own_eal(svc.repo.get(Risk, b).to_dict()) == pytest.approx(500)


# -- the sync --------------------------------------------------------------------------------------

def test_the_sync_keeps_what_was_concluded_and_only_the_sync_changes_it(svc):  # noqa: F811
    am = said("PARTIALLY_EFFECTIVE", places=("Data centre A", "Data centre B"), implementation_id="i-1",
              failed_tests_since=2, on_current_version=False, weak_basis=["NO_PERIOD"], not_assessed_in=["Data centre A"])
    _sync(svc, am=am)
    c = control(svc)
    assert c.conclusions["DESIGN"] == {"conclusion": "EFFECTIVE", "assessment_id": "a-1", "assessed_on": RECENT,
                                       "period_start": "2026-01-01", "period_end": "2026-03-31"}
    assert c.conclusions[OE] == {
        "conclusion": "PARTIALLY_EFFECTIVE", "assessment_id": "a-1", "assessed_on": RECENT, "period_start": "2026-01-01",
        "period_end": "2026-03-31", "place": "Data centre B", "not_assessed_in": ["Data centre A"],
        "doubts": ["FAILED_SINCE", "OLD_VERSION", "NO_PERIOD"]}
    assert c.assurance == {"state": "stale", "why": ["FAILED_SINCE", "OLD_VERSION"], "factor": 0.0, "as_of": RECENT,
                           "effective_factor_source": "assurance_conclusion", "assessment_ids": ["a-1"] * 3}
    with pytest.raises(ConflictError, match="Kept in AssuranceMesh: the conclusions of Control"):
        svc.update_control(CTL, conclusions={})
    assert _sync(svc, am=am)["AssuranceMesh"] == {"created": 0, "updated": 0}
    assert svc.verify_audit()["ok"]


def test_an_assurancemesh_without_the_conclusions_moves_nothing_and_says_so(svc):  # noqa: F811
    old = assurancemesh()
    del old.routes["/api/v1/controls/status"]
    (note,) = _sync(svc, am=old)["AssuranceMesh"]["notes"]
    assert "does not say what it has concluded" in note and control(svc).conclusions == {}
    loss = _risk_with_effect(svc)
    before = loss()
    svc.implement_control(CTL)
    assert loss() == pytest.approx(before / 2) and svc.unproven_effects()["not_known"] == [NAME]
    _sync(svc, am=said())
    assert loss() == pytest.approx(before) and svc.unproven_effects()["not_known"] == []
    _sync(svc, am=old)                                         # what was read before is not forgotten
    assert control(svc).conclusions[OE]["conclusion"] == "INEFFECTIVE" and loss() == pytest.approx(before)


def test_only_a_missing_address_is_taken_as_an_earlier_version(svc):  # noqa: F811
    am = assurancemesh()
    get = am.get
    am.get = lambda path: Answer(None, 500) if path.endswith("/controls/status") else get(path)
    with pytest.raises(ValidationError, match="answered 500"):
        _sync(svc, am=am)


def test_a_preview_changes_nothing_and_says_the_same(svc):  # noqa: F811
    loss, before = built(svc)
    entries, held = len(svc.list_audit(limit=10_000)), control(svc).to_dict()
    apps = {"ContractMesh": contractmesh(supplier_name="Another Hosting A/S"), "AssuranceMesh": said()}
    shown = sync(svc, "https://c.example.test", "https://a.example.test", clients=apps, preview=True)
    assert loss() == pytest.approx(before / 2) and control(svc).to_dict() == held
    assert len(svc.list_audit(limit=10_000)) == entries and svc.verify_audit()["ok"]
    assert sync(svc, "https://c.example.test", "https://a.example.test", clients=apps) == shown
    assert shown["AssuranceMesh"]["moved"][0]["after"] == pytest.approx(before) == loss()
    entry = next(e for e in svc.list_audit(limit=10_000) if e.action == "SYNC" and "controls" in (e.changes or {}))
    assert entry.changes["controls"][1][0]["state"] == "ineffective" and len(entry.changes["expected_loss"][1]) == 1


# -- an override -----------------------------------------------------------------------------------

def test_an_override_counts_until_its_last_day(svc, monkeypatch):  # noqa: F811
    loss, before = built(svc)
    _sync(svc, am=said("NOT_ASSESSED"))
    for reason, until, error in (("", LATER, "Say why"), ("Known", "soon", "as a date"),
                                 ("Known", date.today().isoformat(), "after today")):
        with pytest.raises(ValidationError, match=error):
            svc.set_assurance_override(CTL, reason, until)
    svc.set_assurance_override(CTL, "To be assessed next month", LATER)
    assert loss() == pytest.approx(before / 2)
    c = control(svc)
    assert c.assurance["effective_factor_source"] == "override_note" and c.assurance_override["by"] == svc.actor
    (row,) = svc.unproven_effects()["controls"]
    assert row["counts"] and row["override"]["expires"] == LATER and row["risks"][0]["eal_without"] == pytest.approx(before)
    _sync(svc, am=said("NOT_ASSESSED"))
    assert loss() == pytest.approx(before / 2) and svc.assurance_due() == []

    class Then(date):
        @classmethod
        def today(cls):
            return date.fromisoformat(LATER) + timedelta(days=days)
    monkeypatch.setattr(effectiveness, "date", Then)
    days = 0
    assert svc.assurance_due() == []                           # its last day
    days = 1
    assert [x["name"] for x in svc.assurance_due()] == [NAME] and loss() == pytest.approx(before / 2)
    assert [x["factor"] for x in svc.follow_assurance()] == [0.0]
    assert loss() == pytest.approx(before) and svc.assurance_due() == [] and svc.verify_audit()["ok"]


def test_an_override_ends_when_the_conclusion_changes_or_it_is_withdrawn(svc):  # noqa: F811
    loss, before = built(svc)
    _sync(svc, am=said("EFFECTIVE", on_current_version=False))
    svc.set_assurance_override(CTL, "Only the wording changed", LATER)
    assert loss() == pytest.approx(before / 2)
    _sync(svc, am=said("EFFECTIVE", on_current_version=False, failed_tests_since=1))
    assert loss() == pytest.approx(before)                     # it was not given on a failed test
    svc.set_assurance_override(CTL, "The test was wrong", LATER)
    svc.withdraw_assurance_override(CTL)
    assert loss() == pytest.approx(before) and control(svc).assurance_override == {}
    with pytest.raises(ValidationError, match="has no override"):
        svc.withdraw_assurance_override(CTL)


def test_a_control_concluded_ineffective_cannot_be_overridden(svc):  # noqa: F811
    loss, before = built(svc)
    with pytest.raises(ValidationError, match="counts already"):
        svc.set_assurance_override(CTL, "Why not", LATER)
    _sync(svc, am=said("NOT_ASSESSED"))
    svc.set_assurance_override(CTL, "To be assessed", LATER)
    _sync(svc, am=said())
    assert loss() == pytest.approx(before)
    with pytest.raises(ValidationError, match="cannot be overridden"):
        svc.set_assurance_override(CTL, "It works for us", LATER)
    alone = RiskService(MemoryRepository())
    own = alone.create_control(alone.create_business_unit("IT").id, "Backup", implementation_status="IMPLEMENTED")
    with pytest.raises(ValidationError, match="does not depend on a conclusion"):
        alone.set_assurance_override(own.id, "Why not", LATER)


# -- drivers ---------------------------------------------------------------------------------------

def _driver(svc, level=2.0, reduction=0.35):  # noqa: F811
    d = svc.create_driver("Phishing", level=level)
    risk = svc.create_risk(svc.unit.id, "Fraud", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 1000})
    svc.create_driver_effect(d.id, risk.id)
    svc.update_control(CTL, driver_id=d.id, driver_reduction=reduction)
    return d.id, lambda: svc.repo.get(Driver, d.id).level


def test_the_move_of_a_driver_is_taken_back_and_made_again(svc):  # noqa: F811
    _sync(svc)
    _, level = _driver(svc)
    svc.implement_control(CTL)
    assert level() == pytest.approx(1.3)
    report = _sync(svc, am=said())["AssuranceMesh"]
    assert level() == 2.0 and [r["risk"] for r in report["moved"]] == ["Fraud"]
    assert svc.unproven_effects()["controls"][0]["driver_taken_back"] == "Phishing"
    entries = len(svc.list_audit(limit=10_000))
    svc.follow_assurance()
    assert len(svc.list_audit(limit=10_000)) == entries        # nothing more to do
    _sync(svc)
    assert level() == pytest.approx(1.3)
    _sync(svc, am=assurancemesh(state="RETIRED"))
    assert level() == 2.0 and control(svc).built_in == {}


def test_a_driver_that_was_set_since_is_left_and_named(svc):  # noqa: F811
    _sync(svc)
    did, level = _driver(svc, reduction=0.5)
    svc.implement_control(CTL)
    svc.update_driver(did, name="Phishing mail")               # not the level
    assert svc.repo.get(Driver, did).moved_by == {CTL: 0.5}
    svc.update_driver(did, level=0.8)
    for _ in range(2):
        _sync(svc, am=said())
        assert level() == 0.8
    (row,) = svc.unproven_effects()["controls"]
    assert row["driver"]["name"] == "Phishing mail" and row["risks"][0]["eal_without"] == pytest.approx(
        2 * row["risks"][0]["eal"])
    _sync(svc)
    assert level() == 0.8                                      # and not lowered twice


def test_a_driver_is_not_moved_while_the_control_does_not_count(svc):  # noqa: F811
    _sync(svc, am=said("NOT_ASSESSED"))
    _, level = _driver(svc, reduction=0.5)
    svc.implement_control(CTL)
    assert level() == 2.0
    _sync(svc)
    assert level() == 1.0


# -- estimates that somebody entered ---------------------------------------------------------------

def test_an_estimate_after_controls_entered_by_hand_is_named(svc):  # noqa: F811
    _sync(svc)
    risk = svc.create_risk(svc.unit.id, "Outage", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 1000},
                           residual_frequency={"type": "poisson", "rate": 0.2})
    svc.update_control(CTL, risk_ids=[risk.id], frequency_reduction=0.8)
    assert svc.residual_consistency() == []
    _sync(svc, am=said())
    assert svc.repo.get(Risk, risk.id).residual_frequency["rate"] == 0.2           # nobody knows what else is in it
    (row,) = svc.residual_consistency()
    assert (row["verdict"], row["unverified"]) == ("lower", [NAME]) and row["implied_by_controls"] == 1000
    assert "lower than the verified controls support" in row["explanation"]
    (listed,) = svc.unproven_effects()["controls"]
    assert not listed["counts"] and listed["risks"][0]["eal_without"] == pytest.approx(1000)
    svc.explain_residual(risk.id, "Another control does the same")
    assert svc.contradicted_residuals() == {}


def test_an_estimate_made_with_the_controls_in_place_is_named_too(svc):  # noqa: F811
    _sync(svc)
    risk = svc.create_risk(svc.unit.id, "Outage", events=[
        {"id": "e1", "name": "Down", "frequency": {"type": "poisson", "rate": 0.2}, "impact": {"dist": "fixed", "value": 1000}}],
        estimates_after_controls=True)
    svc.update_control(CTL, risk_ids=[risk.id], frequency_reduction=0.8)
    _sync(svc, am=said())
    now = svc.repo.get(Risk, risk.id)
    assert now.residual_frequency["rate"] == pytest.approx(0.2) == now.frequency["rate"]   # nothing to add back
    (row,) = svc.residual_consistency()
    assert row["verdict"] == "lower" and row["implied_by_controls"] == pytest.approx(1000) and row["unverified"] == [NAME]
    assert svc.unproven_effects()["controls"][0]["risks"][0]["eal_without"] == pytest.approx(1000)
    _sync(svc)
    assert svc.residual_consistency() == [] and svc.repo.get(Risk, risk.id).frequency["rate"] == pytest.approx(1.0)


def test_an_effect_that_is_not_in_the_figures_is_not_listed(svc):  # noqa: F811
    _sync(svc, am=said())
    _risk_with_effect(svc)                                     # one estimate, and nobody has said which
    assert svc.unproven_effects()["controls"] == []
    (row,) = svc.uncounted_controls()
    svc.controls_in_estimate(row["risk_id"])
    (listed,) = svc.unproven_effects()["controls"]             # now it is said that the control is in it
    assert listed["risks"][0]["eal_without"] == pytest.approx(2 * listed["risks"][0]["eal"])


# -- where else it counts --------------------------------------------------------------------------

def test_nothing_else_counts_it_either(svc):  # noqa: F811
    loss, before = built(svc)
    worth = next(c for c in svc.control_values()["controls"] if c["id"] == CTL)["benefit"]
    assert worth == pytest.approx(before / 2, rel=0.01)
    svc.update_control(CTL, detection_hours=1.0, response_hours=1.0)
    rid = control(svc).risk_ids[0]
    svc.update_risk(rid, outage_hours={"dist": "fixed", "value": 20})
    with_it = svc.response_times()[0]
    _sync(svc, am=said())
    assert next(c for c in svc.control_values()["controls"] if c["id"] == CTL)["benefit"] == pytest.approx(0)
    without = svc.response_times()[0]
    assert with_it["outage_hours_implied"] == pytest.approx(2) and without["outage_hours_implied"] == pytest.approx(20)


def test_a_conclusion_on_a_weak_basis_counts_and_is_named(svc):  # noqa: F811
    loss, before = built(svc)
    _sync(svc, am=said("EFFECTIVE", weak_basis=["EVIDENCE_EXPIRED"], not_assessed_in=["Data centre B"]))
    found = svc.unproven_effects()
    assert loss() == pytest.approx(before / 2) and found["controls"] == [] and found["total"] is None
    assert [(c["name"], c["doubts"], c["not_assessed_in"]) for c in found["in_doubt"]] == [
        (NAME, ["EVIDENCE_EXPIRED"], ["Data centre B"])]


def test_only_the_risks_of_the_unit(svc):  # noqa: F811
    built(svc)
    _sync(svc, am=said())
    other = svc.create_business_unit("Sales")
    assert svc.unproven_effects(other.id)["controls"] == [] and svc.unproven_effects(svc.unit.id)["controls"]


def test_a_riskmesh_alone_is_as_before():
    alone = RiskService(MemoryRepository())
    unit = alone.create_business_unit("IT")
    risk = alone.create_risk(unit.id, "Outage", {"type": "poisson", "rate": 1}, {"dist": "fixed", "value": 1000})
    driver = alone.create_driver("Phishing", level=2.0)
    c = alone.create_control(unit.id, "Backup", risk_ids=[risk.id], frequency_reduction=0.5, driver_id=driver.id,
                             driver_reduction=0.5)
    alone.implement_control(c.id)
    assert alone.repo.get(Driver, driver.id).level == 1.0 and alone.repo.get(Driver, driver.id).moved_by == {}
    assert alone.follow_assurance() == [] and alone.repo.get(Control, c.id).assurance == {}
    found = alone.unproven_effects()
    assert [found[k] for k in ("controls", "in_doubt", "not_known", "due", "total")] == [[], [], [], [], None]
    alone.update_control(c.id, implementation_status="RETIRED")
    assert alone.repo.get(Driver, driver.id).level == 1.0      # the state of things today


def test_a_sandbox_can_try_a_planned_control_that_is_kept_elsewhere(svc):  # noqa: F811
    _sync(svc, am=assurancemesh(implementation="PLANNED", status=control_status("NOT_ASSESSED")))
    _risk_with_effect(svc)
    copy = RiskService(MemoryRepository())
    copy.import_data(json.loads(json.dumps(svc.export_data())))
    rid = control(copy).risk_ids[0]
    before = copy._own_eal(copy.repo.get(Risk, rid).to_dict())
    copy.implement_control(CTL)                                # what if it is there, and works
    assert copy._own_eal(copy.repo.get(Risk, rid).to_dict()) == pytest.approx(before / 2)


def test_a_period_is_not_closed_on_an_override_that_ran_out_without_a_reason(svc, monkeypatch):  # noqa: F811
    built(svc)
    monkeypatch.setattr(svc, "conclusion_max_age_days", 30)
    with pytest.raises(ValidationError, match="has run out since the last sync"):
        svc._check_sources("2026-Q4", None)
    assert any("has run out" in x for x in svc._check_sources("2026-Q4", "Known"))


# -- exports, reports and the interfaces -----------------------------------------------------------

def test_earlier_exports_can_be_read_and_new_ones_keep_the_state(svc):  # noqa: F811
    loss, before = built(svc)
    _sync(svc, am=said("NOT_ASSESSED", places=("Secret Street 7",)))
    svc.set_assurance_override(CTL, "Said by Bob Example", LATER)
    data = json.loads(json.dumps(svc.export_data()))
    there = RiskService(MemoryRepository())
    there.import_data(data)
    assert control(there).to_dict() == control(svc).to_dict()
    there.withdraw_assurance_override(CTL)
    assert there._own_eal(there.list_risks()[0].to_dict()) == pytest.approx(before)
    hidden = json.dumps(anonymise_export(data, 1.0))
    assert "Secret Street" not in hidden and "Bob Example" not in hidden
    for c in data["controls"]:
        for f in ("conclusions", "assurance", "assurance_override"):
            del c[f]                                           # as RiskMesh 1.0 wrote it
    old = RiskService(MemoryRepository())
    old.import_data(data)
    assert old._own_eal(old.list_risks()[0].to_dict()) == pytest.approx(before / 2) and old.verify_audit()["ok"]
    assert old.unproven_effects()["controls"] == [] and old.follow_assurance() == []


def test_the_management_report_says_so(svc):  # noqa: F811
    built(svc)
    _sync(svc, am=said("NOT_ASSESSED"))
    d = svc.management_report(language="da")
    assert d["unproven"][0]["name"] == NAME and not d["unproven"][0]["still_in"]
    told, = [s for s in d["summary"] if "er ikke vurderet endnu og tæller derfor 0 %" in s]
    assert "manglende bevis, ikke en ny risiko" in told and not any("ikke er konkluderet effektive: " in s for s in d["summary"])
    assert any(x["what"].startswith("Kontrol er ikke vurderet endnu") and x["name"] == NAME for x in d["decisions"])
    with zipfile.ZipFile(io.BytesIO(svc.management_report_docx(language="da"))) as z:
        assert "(ikke vurderet)" in z.read("word/document.xml").decode("utf-8")
    assert svc.management_report_pptx(language="da")[:2] == b"PK"
    _sync(svc, am=said("INEFFECTIVE"))
    d = svc.management_report(language="da")
    assert any("tæller 0 %, fordi de ikke er konkluderet effektive" in s for s in d["summary"])
    assert any(x["what"].endswith("dens virkning tæller 0 %") and x["name"] == NAME for x in d["decisions"])
    _sync(svc, am=said("NOT_ASSESSED"))
    svc.set_assurance_override(CTL, "Vurderes i næste måned", LATER)
    d = svc.management_report(language="da")
    assert any("er alligevel med i tallene" in s for s in d["summary"])
    assert any(x["what"].startswith("Kontrol, der ikke er konkluderet") and x["due"] == LATER for x in d["decisions"])
    with zipfile.ZipFile(io.BytesIO(svc.management_report_docx(language="da"))) as z:
        text = z.read("word/document.xml").decode("utf-8")
    assert "Ikke vurderet" in text and "Uden virkningen" in text and f"Undtagelse til {LATER}" in text
    assert svc.management_report_pptx(language="en")[:2] == b"PK"


def test_the_api_and_the_command_line(tmp_path, capsys):
    from fastapi.testclient import TestClient

    from riskmesh.bootstrap import make_service
    from riskmesh.presentation.api import create_app
    from riskmesh.presentation.cli import main
    from riskmesh.services.integration import owned_elsewhere
    local = make_service(Settings(backend="json", json_path=str(tmp_path / "data.json"), user_name="tester"))
    local.unit = local.create_business_unit("IT operations")
    local.owned = owned_elsewhere("https://contractmesh.example.test", "https://assurancemesh.example.test")
    _sync(local, am=said("NOT_ASSESSED"))
    _risk_with_effect(local)
    with TestClient(create_app(local)) as client:
        done = client.post(f"/api/controls/{CTL}/implement")
        assert done.status_code == 200 and done.json()["assurance"]["factor"] == 0
        for field in ("conclusions", "assurance", "assurance_override"):
            assert client.patch(f"/api/controls/{CTL}", json={field: {}}).status_code == 422
        where = f"/api/controls/{CTL}/assurance-override"
        assert client.put(where, json={"reason": "Tested by hand"}).status_code == 422
        done = client.put(where, json={"reason": "Tested by hand", "expires": LATER})
        assert done.status_code == 200 and done.json()["assurance"]["effective_factor_source"] == "override_note"
        assert client.get("/api/unproven-effects").json()["controls"][0]["override"]["reason"] == "Tested by hand"
        assert client.delete(where).json()["assurance"]["factor"] == 0
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "data.json").as_posix()}"\n', encoding="utf-8")

    def cli(*args):
        assert main(["--config", str(cfg), "unproven-effects", *args]) == 0
        return capsys.readouterr().out
    out = cli()
    assert f"{NAME}: not assessed" in out and "counts 0%" in out and "taken out of: Loss of customer data" in out
    assert "counts until" in cli("--override", NAME, "--reason", "Tested by hand", "--until", LATER)
    assert "Tested by hand" in cli() and json.loads(cli("--json"))["total"]["eal_without"] > 0
    assert "counts 0% again" in cli("--withdraw", CTL)
    cli("--apply")


@pytest.mark.parametrize("effect", [
    {"frequency_reduction": 0.37}, {"impact_reduction": 0.6}, {"impact_reduction": 0.5, "failure_rate": 0.2},
    {"frequency_reduction": 0.6, "in_place": 0.5}])
def test_what_a_control_that_is_not_assessed_would_be_worth_if_it_works(svc, effect):  # noqa: F811
    """The same as the figures fall by when it is assessed and found to work."""
    loss, _ = built(svc, **effect)
    works = loss()
    _sync(svc, am=said("NOT_ASSESSED"))
    unproven, before = svc.unproven_effects(), loss()
    row, = unproven["if_they_work"]["by_state"]
    assert (row["state"], row["controls"]) == ("unassessed", [NAME])
    assert row["lower"] == pytest.approx(before - works) and unproven["if_they_work"]["lower"] == pytest.approx(before - works)
    assert loss() == before and unproven["total"] is None                       # it only says so
    _sync(svc)
    assert loss() == pytest.approx(works) and svc.unproven_effects()["if_they_work"] is None


def test_the_driver_a_control_moved_is_in_what_it_would_be_worth(svc):  # noqa: F811
    _sync(svc)
    _risk_with_effect(svc)
    d, _ = _driver(svc)
    svc.update_control(CTL, frequency_reduction=0, impact_reduction=0)
    r, = [x for x in svc.list_risks() if x.name == "Loss of customer data"]
    svc.create_driver_effect(d, r.id, frequency_sensitivity=1.0)
    svc.implement_control(CTL)

    def expected():
        return svc.simulation_report(engine="analytic")["total"]["mean"]
    works = expected()
    _sync(svc, am=said("NOT_ASSESSED"))
    assert expected() > works * 1.2
    assert svc.unproven_effects()["if_they_work"]["lower"] == pytest.approx(expected() - works, rel=1e-3)


def test_how_recent_the_proof_must_be_is_set_in_the_configuration(tmp_path):
    from riskmesh.bootstrap import make_service
    from riskmesh.config import load_settings
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "memory"\n[integration.max_proof_age_days]\nDAILY = 30\nMONTHLY = 0\n', encoding="utf-8")
    made = make_service(load_settings(str(cfg)))
    assert made.proof_max_age_days == {**effectiveness.MAX_PROOF_AGE_DAYS, "DAILY": 30, "MONTHLY": 0}
    assert made.effective_settings["max_proof_age_days"]["DAILY"] == 30
    about = {OE: {"conclusion": "EFFECTIVE", "assessed_on": RECENT, "proven_until": ago(300)}}

    def state(how_often):
        return state_of({OE: {**about[OE], "frequency": how_often}}, date.today(), 365, made.proof_max_age_days)["state"]
    assert (state("DAILY"), state("MONTHLY"), state("WEEKLY")) == ("stale", "effective", "stale")
    for wrong, what in (("DAILY = -1", "whole number of days"), ("HOURLY = 1", "HOURLY")):
        cfg.write_text(f"[integration.max_proof_age_days]\n{wrong}\n", encoding="utf-8")
        with pytest.raises(ValueError, match=what):
            load_settings(str(cfg))


def test_an_override_can_be_given_when_the_proof_is_old(svc):  # noqa: F811
    built(svc)
    _sync(svc, am=said("EFFECTIVE", frequency="DAILY", proven_until=ago(120)))
    row, = svc.unproven_effects()["controls"]
    assert row["proven_until"] == ago(120) and "PROOF_OLD" in row["why"]
    assert svc.set_assurance_override(CTL, "The report is late", LATER).assurance["factor"] == 1
    assert svc.verify_audit()["ok"]


def test_the_age_of_a_conclusion_is_set_in_the_configuration(tmp_path):
    from riskmesh.bootstrap import make_service
    from riskmesh.config import load_settings
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "memory"\n[integration]\nmax_conclusion_age_days = 90\n', encoding="utf-8")
    assert make_service(load_settings(str(cfg))).conclusion_max_age_days == 90
    cfg.write_text('[integration]\nmax_conclusion_age_days = 0\n', encoding="utf-8")
    with pytest.raises(ValueError, match="whole number of days"):
        load_settings(str(cfg))
