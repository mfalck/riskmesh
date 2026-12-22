"""Closed periods net of insurance (closing-4): the same years as the gross figures, frozen with them. Invented data."""

import numpy as np
import pytest

from riskmesh.domain import closing, insurance, risk_model
from riskmesh.domain.models import AnalysisRun, PeriodFact
from riskmesh.services import RiskService
from riskmesh.services.reporting import _facts_hash, facts_to_csv
from riskmesh.storage import MemoryRepository
from riskmesh.storage.sql_store import SqlRepository


def book(repo=None):
    """Two units under a group; a policy per event on one risk in each, an annual one across both, one risk uninsured."""
    svc = RiskService(repo or MemoryRepository(), actor="anna")
    group = svc.create_business_unit("Group")
    a = svc.create_business_unit("A", parent_id=group.id)
    b = svc.create_business_unit("B", parent_id=group.id)
    c = svc.create_business_unit("C", parent_id=group.id)

    def risk(unit, name, rate, p10, p90, **extra):
        return svc.create_risk(unit.id, name, {"type": "poisson", "rate": rate},
                               {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}, **extra).id
    ids = dict(ransom=risk(a, "Ransomware", 0.8, 1e5, 5e6), fraud=risk(b, "Fraud", 3.0, 1e4, 4e5),
               outage=risk(a, "Outage", 1.5, 2e4, 6e5), theft=risk(b, "Theft", 2.0, 1e4, 1e5),
               fire=risk(c, "Fire", 0.1, 1e5, 1e6))
    cyber = svc.create_policy("Cyber", [ids["ransom"], ids["fraud"]], deductible=100_000, limit=3_000_000,
                              aggregate_limit=5_000_000, premium=400_000)
    stop = svc.create_policy("Stop loss", [ids["outage"], ids["theft"]], aggregate_deductible=500_000, premium=100_000)
    return svc, dict(group=group, a=a, b=b, c=c), ids, (cyber, stop)


def one_block(svc):
    """The closing's first block, and the ordinary simulation of the same years."""
    inputs = svc.closing_inputs()
    pairs = [tuple(p) for p in inputs["correlations"]]
    sim = closing.Simulation(inputs["risks"], inputs["units"], True, pairs, inputs["policies"])
    sim.add_block(lambda: None)
    other = risk_model.run_simulation(inputs["risks"], inputs["units"], closing.BLOCK_YEARS, 1, True, pairs,
                                      stratify=False, policies=inputs["policies"])
    return sim, insurance.simulated_block(inputs["policies"], other.risk_losses, other.recovered)


def test_the_net_figures_are_those_of_the_same_years():
    svc, units, ids, _ = book()
    svc.create_correlation(ids["ransom"], ids["outage"], 0.5)
    sim, expected = one_block(svc)
    net = sim.net_total.figures()
    assert net["mean"] == pytest.approx(expected["total"]["net"]["mean"], rel=1e-9)
    assert net["max"] == pytest.approx(expected["total"]["net"]["max"], rel=1e-9)
    assert net["std"] == pytest.approx(expected["total"]["net"]["std"], rel=1e-9)
    assert [np.mean(p) for p in sim.paid] == pytest.approx([r["recovered"]["mean"] for r in expected["policies"]])
    # the units add up to the total, and what is not insured is left as it was
    part = {k: sim.net_paid[units[k].id][0] for k in ("group", "a", "b")}
    assert part["a"] + part["b"] == pytest.approx(part["group"]) == pytest.approx(sum(p[0] for p in sim.paid))
    assert units["c"].id not in sim.net_units


def test_the_customers_annual_caps_are_taken_off_before_an_annual_policy():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    service = svc.create_service(unit.id, "Payments")
    svc.create_customer("Bank", service_ids=[service.id], penalty_per_hour=10_000, penalty_annual_cap=150_000)
    ids = [svc.create_risk(unit.id, name, {"type": "poisson", "rate": 2.0}, {"dist": "uniform", "min": 1e4, "max": 5e4},
                           outage_hours={"dist": "uniform", "min": 1, "max": 20}, service_ids=[service.id]).id
           for name in ("Power", "Network")]
    svc.create_policy("Stop loss", ids, aggregate_deductible=100_000, premium=1)
    sim, expected = one_block(svc)
    assert sim.total.figures()["mean"] == pytest.approx(expected["total"]["gross"]["mean"], rel=1e-9)
    assert sim.net_total.figures()["mean"] == pytest.approx(expected["total"]["net"]["mean"], rel=1e-9)
    assert 0 < sim.net_total.figures()["mean"] < sim.total.figures()["mean"] < 2 * 150_000


def test_insurance_does_not_change_the_gross_figures():
    svc, _, _, policies = book()
    with_ = svc.calculate_closing()
    for p in policies:
        svc.delete_policy(p.id)
    without = svc.calculate_closing()
    assert "net_of_insurance" not in without["residual"] and "net_of_insurance" not in with_["inherent"]
    net = with_["residual"].pop("net_of_insurance")
    assert with_["residual"] == without["residual"] and with_["inherent"] == without["inherent"]
    assert net["premium"] == 500_000 and net["total"]["mean"] < without["residual"]["total"]["mean"]


def test_a_closed_period_keeps_the_figures_after_insurance():
    svc, units, ids, policies = book()
    svc.close_period("2026-01")
    facts = {(f.level, f.name): f for f in svc.period_facts("2026-01")}
    total, group, a, c = (facts[k] for k in (("total", "Total"), ("unit", "Group"), ("unit", "A"), ("unit", "C")))
    assert total.eal_net < total.eal_residual and total.p99_net < total.p99 and total.tvar99_net < total.tvar99
    assert total.premium == 500_000 and group.premium is None
    assert group.eal_net == pytest.approx(total.eal_net)
    assert a.eal_net + facts["unit", "B"].eal_net + c.eal_net == pytest.approx(total.eal_net)
    assert (c.eal_net, c.p99_net) == (c.eal_residual, c.p99)                       # nothing of it is insured
    assert facts["risk", "Ransomware"].eal_net is None
    # the policy changes afterwards: what was reported does not
    svc.update_policy(policies[0].id, deductible=2_000_000, premium=100_000)
    svc.close_period("2026-02")
    c = svc.compare_periods("2026-01", "2026-02")["total"]
    assert c["eal_net"]["change"] > 0 and c["eal_residual"]["change"] == 0 and c["premium"]["change"] == -300_000
    rows = svc.trend("p99_net")
    assert [r["value"] for r in rows] == [total.p99_net, c["p99_net"]["b"]]
    assert rows[0]["interval"][0] <= rows[0]["value"] <= rows[0]["interval"][1] and rows[0]["uncertain"] in (True, False)
    assert svc.verify_audit()["ok"]


def test_a_run_can_be_recalculated_after_the_policy_changed():
    svc, _, _, policies = book()
    run = svc.prepare_closing()
    svc.update_policy(policies[0].id, deductible=2_000_000)
    assert svc.reproduce_closing_run(run.id)["reproducible"] is True


def test_periods_closed_before_have_no_net_figures_and_still_verify():
    svc, _, _, _ = book()
    svc.close_period("2026-01")
    period = svc.get_period("2026-01")
    facts = svc.period_facts("2026-01")
    old = [PeriodFact.from_dict({k: v for k, v in f.to_dict().items()
                                 if k not in ("eal_net", "p99_net", "tvar99_net", "premium")}) for f in facts]
    # the hash an earlier version gave is over the fields it had: absent and empty net fields count alike
    from riskmesh.domain import audit
    rows = sorted(({k: v for k, v in f.to_dict().items() if k not in (
        "id", "created_at", "updated_at", "superseded", "eal_net", "p99_net", "tvar99_net", "premium")} for f in old),
        key=lambda d: (d["level"], d["entity_id"] or ""))
    assert _facts_hash(old) == audit.sha256(rows) != period.facts_hash
    # as closed with closing-3
    for f in old:
        svc.repo.save(f)
    run = svc.repo.get(AnalysisRun, period.run_id)
    run.params["method"] = "closing-3"
    run.report["residual"].pop("net_of_insurance")
    svc.repo.save(run)
    svc.close_period("2026-02")
    c = svc.compare_periods("2026-01", "2026-02")
    assert c["method"]["changed"] is False and c["total"]["p99_net"]["change"] is None      # the gross is the same
    first = svc.trend("p99_net")[0]
    assert (first["value"], first["uncertain"], first["interval"]) == (None, None, None)


def test_the_net_figures_are_in_the_views_the_file_and_the_lists(tmp_path):
    from sqlalchemy import text
    svc, units, _, _ = book(SqlRepository(f"sqlite:///{(tmp_path / 'r.db').as_posix()}"))
    svc.close_period("2026-01")
    total = svc.period_facts("2026-01", "total")[0]
    with svc.repo.engine.connect() as conn:
        row = conn.execute(text("SELECT eal_net, p99_net, premium FROM v_period_total")).one()
        assert tuple(row) == (total.eal_net, total.p99_net, 500_000)
        assert conn.execute(text("SELECT eal_net FROM v_period_unit WHERE unit = 'C'")).scalar() is not None
    facts = svc.period_facts()
    header = facts_to_csv(facts, svc.period_details(), svc.facts_certainty(facts)).splitlines()[0]
    assert "eal_net" in header and "p99_net_uncertain" in header
    svc.repo.close()
