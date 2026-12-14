"""Dependence in the matrix: a dimension's figures from the same simulated years, with the correlations
and the drivers' variation. Invented data only."""

import argparse

import pytest

from riskmesh.config import Settings
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 2_000_000}


@pytest.fixture
def world():
    svc = RiskService(MemoryRepository())
    company = svc.create_business_unit("Company")
    north = svc.create_business_unit("North", parent_id=company.id)
    south = svc.create_business_unit("South", parent_id=company.id)
    product = svc.create_org_dimension("Product")
    cloud = svc.create_org_node(product.id, "Cloud")
    web = svc.create_org_node(product.id, "Web shop", parent_id=cloud.id)
    app = svc.create_org_node(product.id, "App", parent_id=cloud.id)
    svc.update_business_unit(north.id, dimension_node_ids=[web.id])
    svc.update_business_unit(south.id, dimension_node_ids=[app.id])
    a = svc.create_risk(north.id, "Outage north", frequency={"type": "poisson", "rate": 0.3}, impact=LOSS)
    b = svc.create_risk(south.id, "Outage south", frequency={"type": "poisson", "rate": 0.3}, impact=LOSS)
    return svc, product, a, b


def rows(o):
    return {n["name"]: n for n in o["nodes"]}


def test_without_dependence_the_figures_are_exact_and_independent(world):
    svc, product, a, b = world
    o = svc.dimension_overview(product.id)
    assert not o["dependence"]["simulated"] and "no correlations" in o["note"]


def test_correlated_risks_have_their_bad_years_together_in_the_roll_up(world):
    svc, product, a, b = world
    independent = svc.dimension_overview(product.id, dependence="independent")
    svc.create_correlation(a.id, b.id, 0.9)
    together = svc.dimension_overview(product.id)
    assert together["dependence"] == {"simulated": True, "correlations": 1, "driven_risks": 0,
                                      "n_trials": 50_000, "seed": 42}
    up, ind = rows(together)["Cloud"]["rolled_up"], rows(independent)["Cloud"]["rolled_up"]
    assert up["mean"] == pytest.approx(ind["mean"], rel=0.05)   # the expected loss does not depend on it
    assert up["p99"] > ind["p99"] * 1.05                       # the bad years come together
    alone = rows(together)["Web shop"]["rolled_up"]
    assert alone["p99"] == pytest.approx(rows(independent)["Web shop"]["rolled_up"]["p99"], rel=0.1)
    assert together["total"]["p99"] == up["p99"]               # the same simulated years everywhere
    assert svc.dimension_overview(product.id)["total"] == together["total"]   # the same seed, the same figures
    assert "independent" in svc.dimension_overview(product.id, dependence="independent")["note"]
    assert "dependence='simulated'" in svc.dimension_overview(product.id, dependence="independent")["note"]


def test_varying_drivers_count_too(world):
    svc, product, a, b = world
    economy = svc.create_driver("Economy", uncertainty=1.6)
    for r in (a, b):
        svc.create_driver_effect(economy.id, r.id, frequency_sensitivity=1.5)
    o = svc.dimension_overview(product.id)
    assert o["dependence"]["simulated"] and o["dependence"]["driven_risks"] == 2


def test_bad_choices_are_refused(world):
    svc, product, *_ = world
    with pytest.raises(ValidationError, match="dependence"):
        svc.dimension_overview(product.id, dependence="maybe")
    with pytest.raises(ValidationError, match="n_trials"):
        svc.dimension_overview(product.id, dependence="simulated", n_trials=10)


def test_the_api_and_the_command_line(world, monkeypatch, capsys):
    from fastapi.testclient import TestClient

    from riskmesh.presentation import host_check
    from riskmesh.presentation.api import create_app
    from riskmesh.presentation.cli import run
    svc, product, a, b = world
    svc.create_correlation(a.id, b.id, 0.9)
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        o = c.get(f"/api/org-dimensions/{product.id}/overview").json()
        assert o["dependence"]["simulated"]
        o = c.get(f"/api/org-dimensions/{product.id}/overview", params={"dependence": "independent"}).json()
        assert not o["dependence"]["simulated"]
        assert c.get(f"/api/org-dimensions/{product.id}/overview", params={"dependence": "x"}).status_code == 422
    assert run(argparse.Namespace(command="org", org_command="matrix", dimension="Product", dependence="auto"),
               svc) == 0
    text = capsys.readouterr().out
    assert "P99" in text and "Simulated 50,000 years with the correlations (1)" in text
