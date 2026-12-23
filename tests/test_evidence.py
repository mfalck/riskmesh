"""Observed events, public benchmarks and calibration of estimates (all backends for the service parts)."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import calibration as cal
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

TODAY = date(2026, 12, 31)
LOGNORM = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 1_000_000}


def build(svc):
    group = svc.create_business_unit("Group")
    it = svc.create_business_unit("IT", parent_id=group.id)
    dev = svc.create_business_unit("Dev", parent_id=it.id)
    sales = svc.create_business_unit("Sales", parent_id=group.id)
    dc = svc.create_supplier("DC")
    cloud = svc.create_supplier("Cloud", subcontractor_ids=[dc.id])
    breach = svc.create_risk(it.id, "Breach", {"type": "poisson", "rate": 0.1}, LOGNORM,
                             evidence_categories=["data breach"])
    outage = svc.create_risk(it.id, "Outage", {"type": "poisson", "rate": 1.0}, LOGNORM, supplier_ids=[cloud.id],
                             evidence_categories=["hosting outage"])
    fraud = svc.create_risk(group.id, "Fraud", {"type": "bernoulli", "p": 0.2}, LOGNORM, category="fraud")
    return dict(group=group, it=it, dev=dev, sales=sales, dc=dc, cloud=cloud, breach=breach, outage=outage, fraud=fraud)


def test_levels_decide_which_risks_an_observation_counts_for(svc):
    x = build(svc)
    o_dev = svc.create_observation("2025-01-01", "data breach", business_unit_id=x["dev"].id, source="log")
    svc.create_observation("2025-06-01", "data breach", business_unit_id=x["sales"].id, source="log")  # other branch
    svc.create_observation("2025-07-01", "data breach", source="log")          # group level: not an IT risk
    o_dc = svc.create_observation("2025-08-01", "hosting outage", supplier_id=x["dc"].id, count=3, source="log")
    o_named = svc.create_observation("2025-09-01", "something else", risk_id=x["breach"].id, source="log")
    o_fraud = svc.create_observation("2025-10-01", "Fraud", source="claims")   # group level, risk's own category
    ids = lambda c: {o["id"] for o in c["observations"]}
    assert ids(svc.calibrate_risk(x["breach"].id, today=TODAY)) == {o_dev.id, o_named.id}
    assert ids(svc.calibrate_risk(x["outage"].id, today=TODAY)) == {o_dc.id}  # fourth party counts
    assert ids(svc.calibrate_risk(x["fraud"].id, today=TODAY)) == {o_fraud.id}


def test_period_starts_with_the_source(svc):
    x = build(svc)
    svc.create_observation("2025-01-01", "phishing", business_unit_id=x["it"].id, source="log")
    svc.create_observation("2026-06-01", "data breach", business_unit_id=x["it"].id, source="log")
    c = svc.calibrate_risk(x["breach"].id, today=TODAY)
    assert c["since"] == "2025-01-01" and c["years"] == pytest.approx(2.0, abs=0.01)
    assert svc.calibrate_risk(x["breach"].id, since="2026-01-01", today=TODAY)["years"] == pytest.approx(1.0, abs=0.01)


def test_frequency_moves_with_data_and_benchmarks():
    f = cal.calibrate_frequency({"type": "poisson", "rate": 1.0}, events=0, years=0, benchmarks=[])
    assert f["calibrated_rate"] == pytest.approx(1.0)
    little = cal.calibrate_frequency({"type": "poisson", "rate": 1.0}, 3, 1, [])["calibrated_rate"]
    lots = cal.calibrate_frequency({"type": "poisson", "rate": 1.0}, 30, 10, [])["calibrated_rate"]
    assert 1.0 < little < lots < 3.0 and little == pytest.approx(5 / 3)
    with_bm = cal.calibrate_frequency({"type": "poisson", "rate": 1.0}, 0, 0, [(0.2, 2.0)])
    assert with_bm["calibrated_rate"] == pytest.approx((2 + 0.4) / 4)
    lo, hi = with_bm["interval"]
    assert lo < with_bm["calibrated_rate"] < hi
    b = cal.calibrate_frequency({"type": "bernoulli", "p": 0.2}, 2, 2, [])
    assert b["suggested"]["type"] == "bernoulli" and 0.2 < b["suggested"]["p"] < 1


def test_impact_credibility_weighting():
    same = cal.calibrate_impact(LOGNORM, [], [])
    assert same["suggested"]["p10"] == pytest.approx(10_000, rel=1e-6)
    up = cal.calibrate_impact(LOGNORM, [1_000_000] * 5, [])
    assert up["change_median"] > 0 and up["suggested"]["p90"] > 1_000_000
    assert cal.calibrate_impact({"dist": "pert", "min": 1, "mode": 2, "max": 3}, [5], []) is None


def test_calibrate_uses_residual_fields_and_apply_records_basis(svc):
    x = build(svc)
    svc.update_risk(x["outage"].id, residual_frequency={"type": "poisson", "rate": 0.5})
    for d in ("2025-01-10", "2025-05-10", "2025-09-10", "2026-01-10", "2026-05-10", "2026-09-10"):
        svc.create_observation(d, "hosting outage", supplier_id=x["cloud"].id, loss=200_000, source="log")
    c = svc.calibrate_risk(x["outage"].id)
    assert c["frequency_field"] == "residual_frequency" and c["impact_field"] == "impact"
    assert c["frequency"]["calibrated_rate"] > 0.5
    with svc.context(reason="quarterly review"):
        risk = svc.apply_calibration(x["outage"].id)
    assert risk.residual_frequency["rate"] == pytest.approx(c["frequency"]["calibrated_rate"], rel=1e-4)
    assert risk.impact == c["impact"]["suggested"] and risk.frequency == {"type": "poisson", "rate": 1.0}
    entry = svc.list_audit(entity_type="risk")[0]
    # the first event only marks when the log began, so 5 of the 6 count, over the time since it
    assert "quarterly review" in entry.reason and "5 observed events" in entry.reason
    assert "1 event(s) on 2025-01-10 only mark when recording began" in entry.reason
    stated = svc.calibrate_risk(x["outage"].id, since="2025-01-01")
    assert stated["frequency"]["events"] == 6 and not stated["not_counted_at_start"]


def test_overview_only_lists_risks_with_evidence(svc):
    build(svc)
    assert svc.calibration_overview() == []
    svc.create_benchmark("Public stats", "data breach", events_per_year=0.3, weight=2)
    rows = svc.calibration_overview()
    assert [r["name"] for r in rows] == ["Breach"] and rows[0]["calibrated_rate"] > 0.1


def test_validation(svc):
    x = build(svc)
    with pytest.raises(ValidationError):
        svc.create_observation("2025-13-01", "x")
    with pytest.raises(ValidationError):
        svc.create_observation("2025-01-01", " ")
    with pytest.raises(ValidationError):
        svc.create_observation("2025-01-01", "x", business_unit_id=x["it"].id, supplier_id=x["dc"].id)
    with pytest.raises(ValidationError):
        svc.create_observation("2025-01-01", "x", count=1.5)
    for bad in ({}, {"loss_p10": 10}, {"loss_p10": 10, "loss_p90": 5}, {"events_per_year": 1, "weight": 0}):
        with pytest.raises(ValidationError):
            svc.create_benchmark("B", "x", **bad)


def test_observations_go_with_their_unit_or_supplier(svc):
    x = build(svc)
    svc.create_observation("2025-01-01", "x", business_unit_id=x["dev"].id)
    svc.create_observation("2025-01-01", "x", supplier_id=x["dc"].id)
    keep = svc.create_observation("2025-01-01", "x")
    svc.delete_business_unit(x["dev"].id)
    svc.delete_supplier(x["dc"].id)
    assert [o.id for o in svc.list_observations()] == [keep.id]  # none became group-level


def test_excel_round_trip_and_hand_made_rows(svc):
    x = build(svc)
    svc.create_observation("2025-01-01", "data breach", business_unit_id=x["it"].id, loss=5_000, count=2)
    svc.create_benchmark("Stats", "data breach", events_per_year=0.2, loss_p10=1_000, loss_p90=90_000, weight=3)
    content = svc.export_excel()
    preview = svc.import_excel(content, dry_run=True)
    assert preview["changes"]["observation"]["unchanged"] == 1 and preview["changes"]["benchmark"]["unchanged"] == 1
    import io

    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(content))
    ws = wb["Observations"]
    headers = [c.value.rstrip(" *") for c in ws[1]]
    row = [None] * len(headers)
    row[headers.index("Date")], row[headers.index("Category")] = "2026-02-01", "data breach"
    row[headers.index("Organisation")] = "Dev"
    ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    result = svc.import_excel(buf.getvalue())
    assert result["changes"]["observation"]["created"] == 1
    new = next(o for o in svc.list_observations() if o.date == "2026-02-01")
    assert new.count == 1 and new.business_unit_id == x["dev"].id


def test_api():
    svc = RiskService(MemoryRepository())
    x = build(svc)
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    r = client.post("/api/observations", json={"date": "2025-03-01", "category": "data breach",
                                               "business_unit_id": x["it"].id, "loss": 50_000, "source": "log"})
    assert r.status_code == 201, r.text
    r = client.post("/api/benchmarks", json={"name": "Stats", "category": "data breach", "events_per_year": 0.3})
    assert r.status_code == 201, r.text
    assert client.get("/api/evidence/categories").json() == ["data breach", "hosting outage"]
    rows = client.get("/api/calibration").json()
    assert rows[0]["name"] == "Breach"
    c = client.get(f"/api/risks/{x['breach'].id}/calibration").json()
    assert c["frequency"]["events"] == 0 and c["not_counted_at_start"] == 1 and len(c["benchmarks"]) == 1
    r = client.post(f"/api/risks/{x['breach'].id}/calibration/apply", json={"impact": False})
    assert r.status_code == 200 and r.json()["frequency"]["rate"] != 0.1 and r.json()["impact"] == LOGNORM



def test_the_first_event_does_not_start_the_clock_and_count_too():
    """One event 2.5 months ago against an estimate of 0.2 a year: counting it gave 0.63 (x3.2)."""
    from datetime import date

    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    r = svc.create_risk(bu.id, "R", {"type": "poisson", "rate": 0.2}, {"dist": "lognorm_p10_p90", "p10": 1e4,
                                                                      "p90": 1e6}, category="x")
    svc.create_observation(date="2026-10-01", category="x", count=1, source="log")
    c = svc.calibrate_risk(r.id, today=date(2026, 12, 16))
    assert c["frequency"]["calibrated_rate"] == pytest.approx(0.4 / (2 + c["frequency"]["years"]))     # no event counted
    assert c["since_inferred"] and "only mark the start" in c["window_note"]
    stated = svc.calibrate_risk(r.id, since="2022-01-01", today=date(2026, 12, 16))
    assert stated["frequency"]["calibrated_rate"] == pytest.approx((0.4 + 1) / (2 + stated["frequency"]["years"]))


def test_a_negative_binomial_is_its_own_prior():
    """The expert's rate 0.2 with P90 0.25 is Gamma(27.7, 138.5): one event moves it a little, not x3."""
    f = cal.calibrate_frequency({"type": "negbin", "rate": 0.2, "shape": 27.7}, events=1, years=0.21, benchmarks=[])
    assert f["calibrated_rate"] == pytest.approx(28.7 / (138.5 + 0.21))
    assert f["weights"]["expert_years"] == pytest.approx(138.5) and f["prior"] == "the expert's own uncertainty"
    assert f["shares"]["expert"] == pytest.approx(27.7 / 28.7)
    poisson = cal.calibrate_frequency({"type": "poisson", "rate": 0.2}, events=1, years=0.21, benchmarks=[])
    assert poisson["weights"]["expert_years"] == 2.0 and poisson["shares"]["data"] == pytest.approx(1 / 1.4)


def outage_case(svc):
    """A portal on a cloud supplier: 1,000 an hour for us, a customer's penalty of 500 an hour after 2 hours."""
    it = svc.create_business_unit("IT")
    cloud = svc.create_supplier("Cloud")
    portal = svc.create_service(it.id, "Portal", supplier_ids=[cloud.id], outage_cost_per_hour=1_000)
    svc.create_customer("Customer", service_ids=[portal.id], penalty_per_hour=500, penalty_grace_hours=2)
    risk = svc.create_risk(it.id, "Cloud down", {"type": "poisson", "rate": 2.0}, {"dist": "fixed", "value": 3_000},
                           supplier_ids=[cloud.id], evidence_categories=["hosting outage"],
                           outage_hours={"dist": "lognorm_p10_p90", "p10": 1, "p90": 24})
    return risk, cloud


def test_observed_outages_backtest_the_cost_of_an_outage(svc):
    risk, cloud = outage_case(svc)
    for d, hours, loss, paid in (("2025-01-10", 1.0, 3_500, 0), ("2025-06-01", 4.0, 9_000, 1_000),
                                 ("2026-03-01", 6.0, 12_000, 2_000)):
        svc.create_observation(d, "hosting outage", supplier_id=cloud.id, loss=loss, outage_hours=hours,
                               penalties_paid=paid, source="log")
    o = svc.calibrate_risk(risk.id, today=TODAY)["outage"]
    rows = {r["hours"]: r for r in o["outages"]}
    # 3,000 ordinary + 1,000 an hour + 500 an hour beyond 2 hours
    assert rows[1.0]["predicted"] == pytest.approx(4_000) and rows[1.0]["predicted_penalties"] == 0
    assert rows[4.0]["predicted"] == pytest.approx(3_000 + 4_000 + 1_000)
    assert rows[6.0]["predicted_penalties"] == pytest.approx(2_000)
    bt = o["backtest"]
    assert bt["predicted"] == pytest.approx(4_000 + 8_000 + 11_000) and bt["observed"] == 24_500
    assert bt["penalties_paid"] == 3_000 and bt["predicted_penalties"] == pytest.approx(3_000)
    assert bt["note"] is None                       # within a factor of 2: it fits
    # the duration is calibrated from the observed hours, with the estimate as a prior
    assert o["duration"]["observed"]["count"] == 3
    assert o["duration"]["suggested"]["p90"] < 24
    svc.apply_calibration(risk.id, frequency=False, impact=False, outage=True, reason="observed outages")
    assert svc.get_risk(risk.id).outage_hours == o["duration"]["suggested"]


def test_an_outage_model_far_from_the_observed_cost_is_flagged(svc):
    risk, cloud = outage_case(svc)
    svc.update_risk(risk.id, impact={"dist": "fixed", "value": 50_000})
    for d in ("2025-01-10", "2025-06-01", "2026-03-01"):
        svc.create_observation(d, "hosting outage", supplier_id=cloud.id, loss=5_000, outage_hours=2, source="log")
    check = svc.calibration_check(risk.id, today=TODAY)
    assert check["outage"]["backtest"]["ratio"] == pytest.approx(52_000 / 5_000)
    assert "outage_cost" in {r["kind"] for r in check["reasons"]} and check["needs_review"]
    # an observation without its hours cannot tell the outage's cost from the ordinary loss: left out
    svc.create_observation("2026-05-01", "hosting outage", supplier_id=cloud.id, loss=1_000_000, source="log")
    c = svc.calibrate_risk(risk.id, today=TODAY)
    assert len(c["outage"]["outages"]) == 3 and c["impact"] is None      # the loss is a fixed value: by hand
    with pytest.raises(ValidationError, match="outage_hours"):
        svc.create_observation("2026-05-02", "hosting outage", outage_hours=-1)
    with pytest.raises(ValidationError, match="penalties_paid"):
        svc.create_observation("2026-05-02", "hosting outage", loss=100, penalties_paid=200)


def test_a_risk_without_outage_hours_has_no_outage_backtest(svc):
    x = build(svc)
    assert svc.calibrate_risk(x["breach"].id, today=TODAY)["outage"] is None
    with pytest.raises(ValidationError, match="no calibrated outage duration"):
        svc.apply_calibration(x["breach"].id, outage=True, reason="x")


def test_calibrating_again_without_new_data_changes_nothing():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    risk = svc.create_risk(unit.id, "Payment fraud", category="Fraud", frequency={"type": "poisson", "rate": 1.0},
                           impact={"dist": "lognorm_p10_p90", "p10": 30_000, "p90": 400_000})
    year = date.today().year
    for y in range(year - 9, year - 7):
        svc.create_observation(f"{y}-06-01", "Fraud", loss=60_000, source="log")
    svc.create_observation(f"{year - 10}-01-01", "Other", source="log")          # recording began here
    svc.apply_calibration(risk.id, uncertain=True)
    once = svc.get_risk(risk.id)
    for _ in range(5):
        svc.apply_calibration(risk.id, uncertain=True)
    again = svc.get_risk(risk.id)
    assert (again.frequency, again.impact) == (once.frequency, once.impact)
    c = svc.calibrate_risk(risk.id)
    assert c["frequency"]["prior_rate"] == 1.0 and c["frequency"]["change"] == pytest.approx(0, abs=1e-5)
    svc.keep_estimate(risk.id, "seen")
    assert svc.calibrate_risk(risk.id)["frequency"]["prior_rate"] == 1.0
    # new data counts, together with all the old, from the same start
    svc.create_observation(f"{year - 1}-06-01", "Fraud", loss=60_000, source="log")
    assert svc.calibrate_risk(risk.id)["frequency"]["events"] == 3
    # a control moves the estimate and where it started; an estimate typed in is a new start
    control = svc.create_control(unit.id, "Four eyes", risk_ids=[risk.id], frequency_reduction=0.5)
    svc.implement_control(control.id)
    assert svc.calibrate_risk(risk.id)["frequency"]["prior_rate"] == pytest.approx(0.5)
    svc.update_risk(risk.id, residual_frequency={"type": "poisson", "rate": 0.3})
    assert svc.calibrate_risk(risk.id)["frequency"]["prior_rate"] == pytest.approx(0.3)
