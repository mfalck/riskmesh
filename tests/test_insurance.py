"""Risk transfer: insurance policies, gross and net in both engines, decisions, API, CLI, Excel, audit and backup.
Invented data only. The figures with known answers are in tests/test_known_answers.py (section 8)."""

import re

import numpy as np
import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import analytic, insurance, risk_model
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

RANSOMWARE = ({"type": "poisson", "rate": 0.8}, {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 5_000_000})
FRAUD = ({"type": "poisson", "rate": 3.0}, {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 400_000})
OUTAGE = ({"type": "bernoulli", "p": 0.2}, {"dist": "pert", "min": 50_000, "mode": 300_000, "max": 3_000_000})


def service():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Group")
    ids = [svc.create_risk(unit.id, name, frequency=f, impact=i).id
           for name, (f, i) in (("Ransomware", RANSOMWARE), ("Fraud", FRAUD), ("Outage", OUTAGE))]
    return svc, unit, ids


# -- the terms ---------------------------------------------------------------------------------------------

def test_what_the_insurer_pays_per_event_and_per_year():
    terms = insurance.check_terms(deductible=100, limit=1000, aggregate_deductible=500, aggregate_limit=1500)
    assert insurance.recovered_per_event([50, 100, 600, 1100, 5000], terms).tolist() == [0, 0, 500, 1000, 1000]
    assert insurance.paid_per_year([0, 500, 900, 2000, 9000], terms).tolist() == [0, 0, 400, 1500, 1500]
    unlimited = insurance.check_terms(deductible=0)
    assert insurance.recovered_per_event([7.5], unlimited).tolist() == [7.5]
    assert not insurance.per_event(unlimited) and not insurance.aggregate(unlimited)
    assert insurance.describe(terms) == ("deductible 100 per event, limit 1,000 per event, annual aggregate "
                                         "deductible 500, annual aggregate limit 1,500")
    assert insurance.describe(unlimited) == "everything covered"


@pytest.mark.parametrize("terms, match", [
    ({"deductible": -1}, "deductible per event must be at least 0"),
    ({"limit": 0}, "limit per event must be above 0"),
    ({"aggregate_limit": float("inf")}, "must be a number"),
    ({"premium": True}, "premium must be a number"),
])
def test_terms_are_checked(terms, match):
    with pytest.raises(ValidationError, match=match):
        insurance.check_terms(**terms)


def test_a_risk_is_covered_by_one_policy_in_force():
    svc, _, (a, b, c) = service()
    first = svc.create_policy("Cyber", [a, b], deductible=100_000)
    with pytest.raises(ValidationError, match="already covered by the policy in force 'Cyber'"):
        svc.create_policy("Second", [b, c])
    proposed = svc.create_policy("Alternative", [b, c], status="PROPOSED")   # an alternative may overlap
    with pytest.raises(ValidationError, match="already covered"):
        svc.update_policy(proposed.id, status="IN_FORCE")
    svc.update_policy(first.id, risk_ids=[a])
    assert svc.update_policy(proposed.id, status="IN_FORCE").status == "IN_FORCE"
    with pytest.raises(ValidationError, match="at least one risk"):
        svc.create_policy("Empty", [])
    with pytest.raises(ValidationError, match="status must be one of"):
        svc.create_policy("Odd", [a], status="LAPSED")


def test_a_deleted_risk_leaves_its_policy():
    svc, _, (a, b, _c) = service()
    p = svc.create_policy("Cyber", [a, b], deductible=100_000)
    svc.delete_risk(a)
    assert svc.get_policy(p.id).risk_ids == [b]
    svc.delete_risk(b)
    assert svc.policy_specs() == [] and "insurance" not in svc.simulation_report(engine="analytic")


# -- the engines -------------------------------------------------------------------------------------------

def figures(block, *keys):
    return {k: block["total"]["net"][k] for k in keys}


@pytest.mark.parametrize("terms", [
    {"deductible": 250_000, "limit": 3_000_000},
    {"aggregate_deductible": 1_000_000, "aggregate_limit": 5_000_000},
    {"deductible": 50_000},
    {"deductible": 250_000, "limit": 3_000_000, "aggregate_deductible": 500_000, "aggregate_limit": 4_000_000},
    {},
], ids=["per event", "per year", "deductible only", "both", "everything"])
def test_the_engines_agree(terms):
    """The analytic engine (exact) and Monte Carlo (within its sampling error) give the same net figures."""
    svc, _, (a, b, _c) = service()
    svc.create_policy("Cover", [a, b], premium=150_000, **terms)
    exact = svc.simulation_report(engine="analytic")["insurance"]
    simulated = svc.simulation_report(400_000, 7, engine="monte_carlo")["insurance"]
    assert exact["engine"] == "analytic" and simulated["engine"] == "monte_carlo"
    errors = simulated["net_std_errors"]
    for key in ("mean", "p90", "p99", "tvar99"):
        x, y = exact["total"]["net"][key], simulated["total"]["net"][key]
        # the standard error of the TVaR is itself estimated from the few years beyond P99, and the simulation
        # follows the risks' random ids: 2% leaves room for that, 1% failed now and then
        share = 0.02 if key == "tvar99" else 0.01
        assert abs(x - y) <= max(5 * (errors[key] or 0), share * x), key
        assert exact["policies"][0]["recovered"]["mean"] == pytest.approx(
            simulated["policies"][0]["recovered"]["mean"], rel=0.02)
    # gross equals the report's own total, and gross = net + recovered on average
    report = svc.simulation_report(engine="analytic")
    assert exact["total"]["gross"]["mean"] == pytest.approx(report["total"]["mean"])
    assert exact["total"]["recovered_mean"] == pytest.approx(exact["policies"][0]["recovered"]["mean"], rel=1e-6)
    assert exact["total"]["net_with_premium"]["p99"] == pytest.approx(exact["total"]["net"]["p99"] + 150_000)
    assert exact["policies"][0]["cost_of_transfer"] == pytest.approx(
        150_000 - exact["policies"][0]["recovered"]["mean"])


@pytest.mark.parametrize("risks", ["poisson and bernoulli", "negative binomial"])
def test_terms_per_event_and_per_year_together_are_exact(risks):
    """
    Risks under one policy with both kinds of terms: the analytic engine counts the events in the layer
    and through it (insurance.joint_net) and agrees with Monte Carlo.
    """
    svc, unit, (a, b, c) = service()
    if risks == "negative binomial":
        covered = [svc.create_risk(unit.id, "Supplier failure", frequency={"type": "negbin", "rate": 0.1, "shape": 2},
                                   impact={"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 2_000_000}).id]
    else:
        covered = [a, b, c]
    svc.create_policy("Cyber", covered, deductible=250_000, limit=2_000_000, aggregate_deductible=300_000,
                      aggregate_limit=3_000_000, premium=150_000)
    exact = svc.simulation_report(engine="analytic")["insurance"]
    assert exact["engine"] == "analytic", exact.get("note")
    simulated = svc.simulation_report(400_000, 7, engine="monte_carlo")["insurance"]
    errors = simulated["net_std_errors"]
    for key in ("mean", "p50", "p90", "p99", "tvar99"):
        x, y = exact["total"]["net"][key], simulated["total"]["net"][key]
        share = 0.02 if key == "tvar99" else 0.01     # as in test_the_engines_agree
        assert abs(x - y) <= max(5 * (errors[key] or 0), share * x), key
    paid, sampled = exact["policies"][0]["recovered"], simulated["policies"][0]["recovered"]
    assert paid["mean"] == pytest.approx(sampled["mean"], rel=0.03)
    assert paid["p99"] == pytest.approx(sampled["p99"], rel=0.03)
    assert paid["max"] <= 3_000_000
    # the mean is exact: gross less what the insurer pays
    assert exact["total"]["net"]["mean"] == pytest.approx(exact["total"]["gross"]["mean"] - paid["mean"], rel=1e-9)


def test_too_many_events_above_the_deductible_are_simulated():
    svc, unit, (a, b, c) = service()
    d = svc.create_risk(unit.id, "Supplier failure", frequency={"type": "negbin", "rate": 0.6, "shape": 1.5},
                        impact={"dist": "lognorm_p10_p90", "p10": 200_000, "p90": 2_000_000}).id
    svc.create_policy("Cyber", [a, b, c, d], deductible=250_000, limit=2_000_000, aggregate_deductible=300_000,
                      aggregate_limit=3_000_000)
    block = svc.simulation_report(engine="analytic")["insurance"]
    assert block["engine"] == "monte_carlo" and "too many events above the deductible" in block["note"]
    with pytest.raises(insurance.NeedsSimulation):
        specs = {rid: analytic._specs(r, True) for rid, r in svc.engine_risks(svc.list_risks()).items()}
        insurance.analytic_policy(specs, svc.policy_specs()[0], analytic.annual_loss)


def test_insurance_does_not_change_the_simulated_years():
    """The gross losses are drawn with the same random numbers, with or without a policy."""
    svc, _, (a, b, _c) = service()
    before = svc.simulation_report(20_000, 3, engine="monte_carlo")
    svc.create_policy("Cyber", [a, b], deductible=250_000, limit=3_000_000)
    after = svc.simulation_report(20_000, 3, engine="monte_carlo")
    assert after["total"] == before["total"] and after["risks"] == before["risks"]
    assert after["insurance"]["total"]["gross"] == after["total"]


def test_the_recovery_follows_the_losses_when_risks_are_correlated():
    svc, _, (a, b, _c) = service()
    svc.create_correlation(a, b, 0.7)
    svc.create_policy("Cyber", [a, b], deductible=100_000)
    result = svc.simulate(20_000, 5)
    for rid in (a, b):
        losses, recovered = result.risk_losses[rid], result.recovered[rid]
        assert np.all(recovered <= losses + 1e-6) and np.all((losses > 0) | (recovered == 0))
        assert np.corrcoef(losses, recovered)[0, 1] > 0.9
    # a report with the dependence is simulated, and says so
    block = svc.simulation_report(engine="analytic", vary_drivers=True)["insurance"]
    assert block["engine"] == "monte_carlo" and "dependence" in block["note"]


def test_consequences_and_events_are_insured_per_event():
    """A risk with an outage (consequences per hour) and one with several kinds of events."""
    svc, unit, (a, b, _c) = service()
    service_ = svc.create_service(unit.id, "Portal", outage_cost_per_hour=20_000)
    svc.update_risk(a, service_ids=[service_.id], outage_hours={"dist": "lognorm_p10_p90", "p10": 2, "p90": 48})
    events = svc.create_risk(unit.id, "Access", events=[
        {"name": "Phishing", "frequency": {"type": "poisson", "rate": 2},
         "impact": {"dist": "lognorm_p10_p90", "p10": 5_000, "p90": 500_000}},
        {"name": "Insider", "frequency": {"type": "poisson", "rate": 0.05},
         "impact": {"dist": "fixed", "value": 1_000_000}}]).id
    svc.create_policy("Cyber", [a, b, events], deductible=200_000, limit=2_000_000)
    exact = svc.simulation_report(engine="analytic")["insurance"]
    # the ids are new each time, so the seed does not fix the draws: P99 varies by 1.3% with 300,000 years
    simulated = svc.simulation_report(1_000_000, 11, engine="monte_carlo")["insurance"]
    for key in ("mean", "p90", "p99"):
        assert exact["total"]["net"][key] == pytest.approx(simulated["total"]["net"][key], rel=0.03), key


def test_the_analytic_split_keeps_the_mean():
    """Kept plus recovered is the loss of an event, so their means add up to the gross mean."""
    freq, impact = FRAUD
    terms = insurance.check_terms(deductible=50_000, limit=200_000)
    net, paid = insurance.annual_split((freq, impact), terms)
    gross = analytic.annual_loss((freq, impact))
    assert net.mean + paid.mean == pytest.approx(gross.mean, rel=1e-4)
    assert paid.quantile(1 - 1e-9) <= 200_000 * 40   # at most the limit per event
    assert 0 < paid.prob_no_event < 1 and net.prob_no_event == pytest.approx(gross.prob_no_event)


def test_a_stop_loss_maps_the_annual_loss():
    gross = analytic.annual_loss(FRAUD)
    terms = insurance.check_terms(aggregate_deductible=500_000, aggregate_limit=1_000_000)
    net, paid = insurance.stop_loss(gross, terms)
    assert net.mean + paid.mean == pytest.approx(gross.mean, rel=1e-6)
    assert paid.quantile(0.999) == pytest.approx(1_000_000)
    assert paid.prob_exceed(0) == pytest.approx(gross.prob_exceed(500_000), abs=1e-3)
    q = gross.quantile(0.99)
    assert net.quantile(0.99) == pytest.approx(q - min(max(q - 500_000, 0), 1_000_000), rel=1e-3)


def test_simulated_block_from_arrays():
    losses = {"a": np.array([0.0, 100.0, 300.0, 1000.0]), "b": np.array([50.0, 0.0, 0.0, 0.0])}
    recovered = {"a": np.array([0.0, 0.0, 200.0, 400.0])}
    policy = {"id": "p", "name": "P", "risk_ids": ["a"], **insurance.check_terms(aggregate_deductible=100,
                                                                               aggregate_limit=250, premium=10)}
    block = insurance.simulated_block([policy], losses, recovered, percentiles=(50,))
    assert block["policies"][0]["recovered"]["mean"] == pytest.approx((0 + 0 + 100 + 250) / 4)
    assert block["total"]["net"]["mean"] == pytest.approx((50 + 100 + 200 + 750) / 4)
    assert block["total"]["premium"] == 10


# -- the service: scope, runs, audit, backup, Excel ----------------------------------------------------------

def test_scope_runs_and_audit():
    svc, unit, (a, b, c) = service()
    other = svc.create_business_unit(name="Branch")
    d = svc.create_risk(other.id, "Branch fraud", frequency=FRAUD[0], impact=FRAUD[1]).id
    run = svc.run_analysis("single")
    p = svc.create_policy("Group cover", [a, d], aggregate_deductible=1_000_000, premium=90_000,
                          insurer="Invented Insurance A/S")
    again = svc.run_analysis("single")
    assert again["run"]["id"] != run["run"]["id"] and "insurance" in again   # a policy changes the inputs
    assert svc.run_analysis("single")["run"]["cached"]
    assert svc.list_runs()[-1]["stale"]                                        # the run before the policy
    scoped = svc.simulation_report(engine="analytic", unit_id=other.id)["insurance"]
    assert scoped["policies"][0]["risk_ids"] == [d] and "in this scope only" in scoped["note"]
    assert svc._insurance_inputs([a])["policies"][0]["risk_ids"] == [a] and svc._insurance_inputs([c]) is None
    svc.update_policy(p.id, premium=95_000)
    svc.delete_policy(p.id)
    actions = [e.action for e in svc.list_audit(entity_type="insurance_policy")]
    assert sorted(actions) == ["CREATE", "DELETE", "UPDATE"]
    assert svc.verify_audit()["ok"]


def test_backup_restore_and_excel(svc):
    """The policies are in a backup (every storage backend) and in the workbook, both ways."""
    unit = svc.create_business_unit(name="Group")
    rid = svc.create_risk(unit.id, "Ransomware", frequency=RANSOMWARE[0], impact=RANSOMWARE[1]).id
    svc.create_policy("Cyber", [rid], deductible=250_000, limit=3_000_000, premium=150_000, renewal_date="2027-04-01")
    svc.create_policy("Stop loss", [rid], status="PROPOSED", aggregate_limit=2_000_000, premium=60_000)
    backup = svc.backup_data()
    assert len(backup["content"]["insurance_policy"]) == 2
    target = RiskService(MemoryRepository())
    assert target.restore_data(backup)["verification"]["ok"]
    assert {(p.name, p.status, p.limit) for p in target.list_policies()} == {
        ("Cyber", "IN_FORCE", 3_000_000), ("Stop loss", "PROPOSED", None)}
    book = RiskService(MemoryRepository())
    book.import_excel(svc.export_excel())
    p = next(p for p in book.list_policies() if p.name == "Cyber")
    assert (p.deductible, p.limit, p.aggregate_limit, p.premium, p.renewal_date) == (
        250_000, 3_000_000, None, 150_000, "2027-04-01")
    assert book.get_risk(p.risk_ids[0]).name == "Ransomware"


# -- decisions: insurance as an alternative to a control -----------------------------------------------------

def test_policies_are_valued_like_controls():
    svc, unit, (a, b, c) = service()
    svc.create_control(unit.id, "Backups", risk_ids=[a], impact_reduction=0.5, annual_cost=200_000,
                       implementation_status="PLANNED")
    svc.create_policy("Cyber", [a, b], deductible=250_000, limit=3_000_000, premium=500_000)
    svc.create_policy("Bigger", [a], deductible=100_000, limit=10_000_000, premium=900_000, status="PROPOSED")
    v = svc.control_values()
    control = v["controls"][0]
    assert control["cost_per_p99_reduction"] is None or control["cost_per_p99_reduction"] >= 0
    rows = {p["name"]: p for p in v["insurance"]["policies"]}
    cyber, bigger = rows["Cyber"], rows["Bigger"]
    assert cyber["status"] == "IN_FORCE" and cyber["p99_reduction"] > 0 and cyber["replaces"] == []
    assert cyber["expected_recovery"] == pytest.approx(cyber["net_loss_reduction"], rel=1e-6)
    assert cyber["net_benefit"] == pytest.approx(cyber["expected_recovery"] - 500_000)
    assert bigger["replaces"] == ["Cyber"] and bigger["premium_change"] == pytest.approx(400_000)
    assert bigger["expected_loss_ratio"] == pytest.approx(bigger["expected_recovery"] / 900_000)
    plan = svc.investment_plan(1_000_000)
    assert plan["insurance"]["premium"] == 500_000
    assert plan["insurance"]["after"]["net"]["mean"] < plan["insurance"]["after"]["gross"]["mean"]
    assert [x["name"] for x in plan["insurance"]["alternatives"]] == ["Bigger"]


# -- API and command line ------------------------------------------------------------------------------------

def test_the_api():
    svc, _, (a, b, _c) = service()
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as client:
        r = client.post("/api/policies", json={"name": "Cyber", "risk_ids": [a, b], "deductible": 250_000,
                                               "limit": 3_000_000, "premium": 150_000})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert client.post("/api/policies", json={"name": "Twice", "risk_ids": [a]}).status_code == 422
        assert client.post("/api/policies", json={"name": "Bad", "risk_ids": [a], "limit": 0}).status_code == 422
        assert client.patch(f"/api/policies/{pid}", json={"premium": 160_000}).json()["premium"] == 160_000
        assert [p["name"] for p in client.get("/api/policies", params={"risk_id": a}).json()] == ["Cyber"]
        report = client.post("/api/simulations", json={"engine": "analytic"}).json()
        assert report["insurance"]["total"]["premium"] == 160_000
        values = client.get("/api/decisions/insurance").json()
        assert values["policies"][0]["name"] == "Cyber"
        assert "IN_FORCE" in client.get("/api/meta").json()["policy_statuses"]
        assert client.delete(f"/api/policies/{pid}").status_code == 204
        assert client.get(f"/api/policies/{pid}").status_code == 404


def test_the_command_line(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "data.json").as_posix()}"\n',
                   encoding="utf-8")
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    unit = svc.create_business_unit(name="Group")
    for name, (f, i) in (("Ransomware", RANSOMWARE), ("Fraud", FRAUD)):
        svc.create_risk(unit.id, name, frequency=f, impact=i)
    svc.repo.close()
    run = ["--config", str(cfg), "insurance"]
    assert main([*run, "add", "Cyber", "--risks", "Ransomware", "Fraud", "--deductible", "250000",
                 "--limit", "3000000", "--premium", "150000", "--insurer", "Invented A/S"]) == 0
    assert re.search(r"deductible 250,000( [A-Z]{3})? per event", capsys.readouterr().out)
    assert main([*run, "add", "Stop loss", "--risks", "Fraud", "--aggregate-limit", "1000000",
                 "--status", "proposed"]) == 0
    assert main([*run, "list"]) == 0
    out = capsys.readouterr().out
    assert "Gross (before insurance)" in out and "Net plus premium" in out and "Invented A/S" in out
    assert main([*run, "values"]) == 0
    assert "replaces Cyber" in capsys.readouterr().out
    assert main([*run, "update", "Cyber", "--limit", "0"]) == 0          # 0: no limit
    assert "limit" not in capsys.readouterr().out.split(";")[0].replace("deductible", "")
    assert main([*run, "add", "Other", "--risks", "Nope"]) == 1
    assert main([*run, "remove", "Nope"]) == 1
    assert main(["--config", str(cfg), "simulate", "--engine", "analytic"]) == 0
    assert "Net (after insurance)" in capsys.readouterr().out
    assert main(["--config", str(cfg), "decisions"]) == 0
    assert "Cost/P99" in capsys.readouterr().out
    assert main([*run, "remove", "Stop loss"]) == 0
    stored = RiskService(JsonRepository(str(tmp_path / "data.json")))
    assert [p.name for p in stored.list_policies()] == ["Cyber"] and stored.list_policies()[0].limit is None
    stored.repo.close()


def test_the_report_block_without_insurance_is_absent():
    svc, _, _ = service()
    assert "insurance" not in svc.simulation_report(engine="analytic")
    assert "insurance" not in svc.simulation_report(5_000, 1, engine="monte_carlo")
    assert "insurance" not in svc.control_values()
    result = risk_model.run_simulation(svc.engine_risks(svc.list_risks()), {}, 1_000, 1, policies=[])
    assert result.recovered == {} and result.policies == []


def test_anonymised_policies_keep_their_shape():
    from riskmesh.services import anonymize
    svc, _, (a, _b, _c) = service()
    svc.create_policy("Cyber", [a], deductible=250_000, aggregate_limit=2_000_000, premium=150_000,
                      insurer="Invented Insurance A/S", policy_number="POL-2026-0042")
    data = anonymize.anonymise_export(svc.export_data(), 2.0)
    (p,) = data["insurance_policies"]
    assert p["name"].startswith("Policy") and "Invented" not in json_text(p) and "0042" not in p["policy_number"]
    assert (p["deductible"], p["aggregate_limit"], p["premium"]) == (500_000, 4_000_000, 300_000)
    assert p["status"] == "IN_FORCE" and p["risk_ids"] == [a]


def json_text(value):
    import json
    return json.dumps(value)
