"""The quantitative heat map: risks by events a year and loss per event, lines of equal expected annual loss."""
import json
import math
import xml.etree.ElementTree as ET

import pytest

from riskmesh.domain import heatmap, risk_model
from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

FIXED = {"dist": "fixed", "value": 1000}


def engine(**risks):
    return {rid: {"name": rid, "category": None, "business_unit_id": "u", **r} for rid, r in risks.items()}


def test_by_hand():
    out = heatmap.build(engine(
        a={"frequency": {"type": "poisson", "rate": 2}, "impact": FIXED},
        b={"frequency": {"type": "bernoulli", "p": 0.1}, "impact": {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6}},
    ), unit_names={"u": "Unit"})
    a, b = sorted(out["points"], key=lambda p: p["id"])
    assert (a["events_per_year"], a["typical_event_loss"], a["mean_event_loss"], a["expected_annual_loss"]) == (
        2, 1000, 1000, 2000)
    assert a["annual_probability"] == pytest.approx(1 - math.exp(-2)) and a["business_unit"] == "Unit"
    assert b["events_per_year"] == 0.1 and b["typical_event_loss"] == pytest.approx(1e5)
    assert b["mean_event_loss"] > b["typical_event_loss"]  # the lognormal's mean is above its median
    assert b["expected_annual_loss"] == pytest.approx(0.1 * b["mean_event_loss"])
    assert [p["id"] for p in out["points"]] == ["b", "a"]  # largest expected annual loss first
    assert out["x_range"] == (0.1, 10) and out["y_range"] == (1000, 1e6)


def test_the_same_score_a_hundredfold_apart():
    risks = engine(rare={"frequency": {"type": "poisson", "rate": 2}, "impact": {"dist": "fixed", "value": 5e6}},
                   often={"frequency": {"type": "poisson", "rate": 200}, "impact": {"dist": "fixed", "value": 5e6}})
    scores = [risk_model.risk_scores(r["frequency"], r["impact"]) for r in risks.values()]
    assert scores[0]["score"] == scores[1]["score"] == 25
    points = {p["id"]: p for p in heatmap.build(risks)["points"]}
    assert points["often"]["expected_annual_loss"] == pytest.approx(100 * points["rare"]["expected_annual_loss"])


def test_iso_lines_are_the_decades_inside_the_box():
    lines = heatmap.iso_lines((0.01, 100), (1e3, 1e7))
    assert [line["value"] for line in lines] == [10.0 ** k for k in range(2, 9)]  # 10 to 1e9 touch only corners
    for line in lines:
        for x, y in (line["from"], line["to"]):
            assert x * y == pytest.approx(line["value"])
            assert 0.01 * (1 - 1e-9) <= x <= 100 * (1 + 1e-9) and 1e3 * (1 - 1e-9) <= y <= 1e7 * (1 + 1e-9)
        assert line["from"][0] < line["to"][0]


def test_residual_by_default_and_inherent_on_request():
    risks = engine(a={"frequency": {"type": "poisson", "rate": 4}, "impact": FIXED,
                      "residual_frequency": {"type": "poisson", "rate": 1}, "residual_impact": {"dist": "fixed", "value": 500}})
    assert heatmap.build(risks)["points"][0]["expected_annual_loss"] == 500
    assert heatmap.build(risks, residual=False)["points"][0]["expected_annual_loss"] == 4000


def test_any_impact_distribution():
    mixture = {"dist": "mixture", "parts": [{"weight": 1, "impact": {"dist": "fixed", "value": 100}},
                                            {"weight": 1, "impact": {"dist": "pert", "min": 1e3, "mode": 2e3, "max": 1e4}}]}
    p = heatmap.build(engine(a={"frequency": {"type": "negbin", "rate": 3, "shape": 2}, "impact": mixture}))["points"][0]
    pert_mean = (1e3 + 4 * 2e3 + 1e4) / 6
    assert p["mean_event_loss"] == pytest.approx((100 + pert_mean) / 2)
    assert p["expected_annual_loss"] == pytest.approx(3 * p["mean_event_loss"]) and p["typical_event_loss"] > 0
    assert p["on_map"]


def test_risks_that_cannot_be_on_a_log_scale():
    out = heatmap.build(engine(none={"frequency": {"type": "poisson", "rate": 0}, "impact": FIXED},
                               free={"frequency": {"type": "poisson", "rate": 1}, "impact": {"dist": "fixed", "value": 0}}))
    assert not any(p["on_map"] for p in out["points"])
    assert out["x_range"] is None and out["iso_lines"] == []
    svg = heatmap.to_svg(out)
    ET.fromstring(svg)
    assert "No risk has both events and a loss" in svg
    assert heatmap.build({})["points"] == []


def test_user_text_is_escaped_in_the_svg():
    nasty = '<script>alert("x")</script> & \x01\x00 \'quoted\''
    out = heatmap.build({"r": {"name": nasty, "category": "<b>cat</b>", "business_unit_id": None,
                               "frequency": {"type": "poisson", "rate": 0.5}, "impact": FIXED}})
    svg = heatmap.to_svg(out, title=nasty)
    root = ET.fromstring(svg)  # well-formed, also with control characters in the name
    assert "<script" not in svg and "<b>" not in svg and "\x01" not in svg
    texts = ["".join(t.itertext()) for t in root.iter("{http://www.w3.org/2000/svg}text")]
    assert any(t.startswith('<script>alert("x")') for t in texts)
    assert "<b>cat</b>" in texts
    assert root.iter("{http://www.w3.org/2000/svg}circle")


def test_short_amounts():
    assert [heatmap.short_amount(v) for v in (0.05, 1, 1500, 2e6, 3e9)] == ["0.05", "1", "1.5k", "2M", "3bn"]


def two_kinds():
    svc = RiskService(MemoryRepository())
    top = svc.create_business_unit("Group")
    it = svc.create_business_unit("IT", parent_id=top.id)
    svc.create_risk(it.id, "Frequent", category="operational", frequency={"type": "poisson", "rate": 20},
                    impact={"dist": "fixed", "value": 10_000})
    svc.create_risk(top.id, "Rare", category="hazard", frequency={"type": "bernoulli", "p": 0.02},
                    impact={"dist": "fixed", "value": 5_000_000})
    return svc, top, it


def test_the_service_and_the_tail_version():
    svc, top, it = two_kinds()
    out = svc.heatmap()
    assert out["residual"] and "tail" not in out
    rows = {p["name"]: p for p in out["points"]}
    assert rows["Frequent"]["expected_annual_loss"] == 200_000 and rows["Frequent"]["business_unit"] == "IT"
    assert rows["Rare"]["expected_annual_loss"] == pytest.approx(100_000)
    assert [p["name"] for p in svc.heatmap(unit_id=it.id)["points"]] == ["Frequent"]
    tail = svc.heatmap(tail_level=99, n_trials=20_000, seed=7)
    rows = {p["name"]: p for p in tail["points"]}
    assert rows["Rare"]["tail_contribution"] > 10 * rows["Frequent"]["tail_contribution"]  # the rare one is the tail
    assert sum(p["tail_contribution"] for p in tail["points"]) == pytest.approx(tail["tail"]["tvar"])
    assert tail["tail"]["level"] == 99 and tail["tail"]["engine"] == "analytic" and tail["tail"]["y_range"]
    assert rows["Rare"]["tail_contribution"] == pytest.approx(5_000_000) and rows["Rare"]["tail_std_error"] is None
    simulated = svc.heatmap(tail_level=99, n_trials=20_000, seed=7, tail_engine="monte_carlo")
    assert simulated["tail"]["n_trials"] == 20_000 and simulated["points"][0]["tail_std_error"] is not None
    svg = heatmap.to_svg(tail, tail=True)
    ET.fromstring(svg)
    assert "TVaR 99" in svg and "stroke-dasharray" not in svg
    assert "stroke-dasharray" in heatmap.to_svg(tail)
    json.dumps(tail)  # the API can send it


def test_the_endpoint():
    pytest.importorskip("fastapi")
    from tests.test_security import Api
    api = Api()
    unit = api.svc.create_business_unit("Unit")
    api.svc.create_risk(unit.id, "Invented risk", frequency={"type": "poisson", "rate": 0.5}, impact=FIXED)
    r = api.call("viewer", "GET", "/api/heatmap?residual=false")
    assert r.status_code == 200
    body = r.json()
    assert not body["residual"] and body["points"][0]["expected_annual_loss"] == 500
    assert api.client.get("/api/heatmap").status_code == 401


def test_the_command_line(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    unit = svc.create_business_unit("Unit")
    svc.create_risk(unit.id, "Invented <risk>", category="ops", frequency={"type": "poisson", "rate": 3}, impact=FIXED)
    svc.create_risk(unit.id, "Another", frequency={"type": "bernoulli", "p": 0.05},
                    impact={"dist": "fixed", "value": 2e6})
    svc.repo.close()
    picture = tmp_path / "map.svg"
    assert main(["--config", str(cfg), "heatmap", "--svg", str(picture), "--tail", "99", "--trials", "2000",
                 "--json", str(tmp_path / "map.json")]) == 0
    text = capsys.readouterr().out
    assert "Quantitative heat map (after controls), 2 risks" in text and "Invented <risk>" in text
    assert "Lines of equal expected annual loss" in text and "TVaR 99 of the total" in text
    for name in ("map.svg", "map-tail.svg"):
        ET.fromstring((tmp_path / name).read_text(encoding="utf-8"))
    assert "Invented &lt;risk&gt;" in picture.read_text(encoding="utf-8")
    assert len(json.loads((tmp_path / "map.json").read_text(encoding="utf-8"))["points"]) == 2
    assert main(["--config", str(cfg), "heatmap", "--tail", "99", "--trials", "10"]) == 1
