"""Five further questions: reverse stress test, weak links, late vulnerabilities, common causes and expert weights."""

import datetime as dt
import math

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy.stats import norm

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import causes, cooke, late, network, reverse_stress
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import Vulnerability

LOSS = {"dist": "lognorm_percentiles", "min": 0, "p_low": 5, "low": 100_000, "p_high": 95, "high": 1_000_000}


def service():
    return make_service(Settings(backend="memory", user_name="tester"))


# -- reverse stress test --------------------------------------------------------------------------------------

def test_the_ways_to_the_limit_are_counted_by_the_fewest_risks_that_reach_it():
    years = {"a": np.array([10.0, 6, 0, 0, 1, 0, 0, 0, 0, 0]), "b": np.array([0.0, 5, 0, 0, 1, 0, 0, 0, 0, 0]),
             "c": np.array([3.0, 1, 0, 0, 0, 0, 0, 0, 0, 0])}
    o = reverse_stress.analyse(years, 10, 0.3)
    assert (o["broken"], o["chance_a_year"], o["worst"]) == (2, 0.2, 13)
    assert [(s["risk_ids"], s["years"]) for s in o["stories"]] == [(["a"], 1), (["a", "b"], 1)]
    assert o["alone"] == 0.5
    a, b, c = (next(r for r in o["risks"] if r["id"] == i) for i in "abc")
    assert (a["chance_alone"], a["decisive"], b["decisive"], c["decisive"]) == (0.1, 1.0, 0.5, 0.0)
    # 3 of 10 years: the fifth year's total of 2 must become 10; a alone 9 times, b alone 9 times, c never
    assert (o["factor"], a["factor"], b["factor"], c["factor"]) == (5, 9, 9, None)


def test_a_limit_broken_often_enough_already_needs_no_factor():
    o = reverse_stress.analyse({"a": np.array([10.0, 10, 0, 0])}, 10, 0.25)
    assert o["factor"] == 1 and o["risks"][0]["factor"] == 1
    for wrong in ((0, 0.1), (10, 0), (10, 1)):
        with pytest.raises(ValueError):
            reverse_stress.analyse({"a": np.ones(4)}, *wrong)


def test_the_factor_of_one_risk_is_what_the_formula_gives():
    svc = service()
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "Outage", frequency={"type": "bernoulli", "p": 0.2}, impact=LOSS)
    # a loss is over the limit in 5% of the events, so in 1% of the years, at its own 95% point
    o = svc.reverse_stress_test(limit=2_000_000, chance=0.01)
    assert o["factor"] == pytest.approx(2, rel=0.03)
    assert o["chance_a_year"] < 0.01 and not o["exceeded"] and "times as large" in " ".join(o["said"])
    assert o == svc.reverse_stress_test(limit=2_000_000, chance=0.01)


def test_the_limit_is_taken_from_the_organisations_own_appetite():
    svc = service()
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "Outage", frequency={"type": "poisson", "rate": 1}, impact=LOSS)
    with pytest.raises(ValidationError, match="Give a limit"):
        svc.reverse_stress_test()
    svc.create_appetite("The unit's", [{"loss": 9_000_000, "probability": 0.2}], business_unit_id=unit.id)
    svc.create_appetite("Ours", [{"loss": 500_000, "probability": 0.5}, {"loss": 1_500_000, "probability": 0.02}])
    o = svc.reverse_stress_test()
    assert (o["limit"], o["chance"], o["appetite"]) == (1_500_000, 0.02, "Ours") and o["exceeded"]
    for wrong in ({"limit": 0}, {"limit": True}, {"limit": float("nan")}, {"limit": 1, "chance": 0.9}):
        with pytest.raises(ValidationError):
            svc.reverse_stress_test(**wrong)


# -- weak links -----------------------------------------------------------------------------------------------

def test_betweenness_of_a_star_a_line_and_two_equal_ways():
    star = {"a": ["m"], "b": ["m"], "m": ["x", "y"]}
    assert network.betweenness(star, ["a", "b"], ["x", "y"])["m"] == 1
    line = network.betweenness({"a": ["b"], "b": ["c"], "c": ["d"]}, ["a", "b", "c"], ["d"])
    assert line["b"] == pytest.approx(1 / 3) and line["c"] == pytest.approx(2 / 3) and line["d"] == 0
    two = network.betweenness({"a": ["m", "n"], "m": ["x"], "n": ["x"]}, ["a"], ["x"])
    assert two["m"] == two["n"] == 0.5
    assert network.betweenness({"a": ["b"], "b": ["a"]}, ["a"], ["x"]) == {}


def supply_chain():
    svc = service()
    unit = svc.create_business_unit("IT")
    shared = svc.create_supplier("Shared data centre")
    first = svc.create_supplier("Host one", subcontractor_ids=[shared.id])
    second = svc.create_supplier("Host two")
    network_ = svc.create_supplier("Network")
    safe = svc.create_service(unit.id, "Payroll", supplier_ids=[first.id, second.id], criticality="CRITICAL",
                              redundant_supplier_ids=[first.id, second.id])
    plain = svc.create_service(unit.id, "Portal", supplier_ids=[first.id])
    svc.create_service(unit.id, "Archive")
    svc.create_customer("Customer", service_ids=[safe.id, plain.id])
    return svc, {"shared": shared, "first": first, "second": second, "network": network_}


def test_a_hidden_subcontractor_a_backup_and_the_pair_that_defeats_it():
    svc, s = supply_chain()
    o = svc.weak_links()
    row = {r["name"]: r for r in o["rows"]}
    hidden = row["Shared data centre"]
    assert (hidden["services"], hidden["through_others"], hidden["backed_up"], hidden["hidden"]) == (1, 1, 1, True)
    assert not row["Host one"]["hidden"] and row["Host two"]["services"] == 0 and row["Network"]["services"] == 0
    assert hidden["service_names"] == ["Portal"] and hidden["customers"] == 1
    assert [p["names"] for p in o["pairs"]] and all("Host two" in p["names"] for p in o["pairs"])
    assert {n for p in o["pairs"] for n in p["names"]} == {"Shared data centre", "Host one", "Host two"}
    assert all(p["service_names"] == ["Payroll"] and p["critical_services"] == 1 for p in o["pairs"])
    assert o["without_supplier"] == ["Archive"]
    assert next(b for b in o["between"] if b["name"] == "Host one")["share"] == pytest.approx(1 / 3)
    assert "Not a direct supplier" in " ".join(o["said"])


def test_what_takes_down_agrees_with_the_supplier_page():
    svc, s = supply_chain()
    theirs = {r["name"]: len(r["services_hit"]) for r in svc.supplier_concentration()["suppliers"]}
    assert theirs == {r["name"]: r["services"] for r in svc.weak_links()["rows"]}


def test_weak_links_without_anything_registered():
    assert "no services" in service().weak_links()["said"][0]


# -- vulnerabilities that will be late ------------------------------------------------------------------------

def test_the_regression_finds_the_coefficients_it_was_drawn_from():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(20_000, 2))
    y = (rng.random(20_000) < 1 / (1 + np.exp(-(-1 + 0.8 * x[:, 0] - 0.4 * x[:, 1])))).astype(float)
    m = late.Logistic(x, y)
    assert m.coefficients == pytest.approx([-1, 0.8, -0.4], abs=0.06)
    # with only a constant the answer is the share itself
    assert late.Logistic(np.zeros((10, 1)), np.array([1.0] * 3 + [0.0] * 7)).predict(np.zeros((1, 1)))[0] == pytest.approx(0.3)
    apart = late.Logistic(np.array([[0.0], [1.0]] * 20), np.array([0.0, 1.0] * 20))    # split perfectly: still finite
    assert np.isfinite(apart.coefficients).all()


def scans(seed, signal, n=600, weeks=60):
    """Weekly scans; on half of the hosts (the slow ones) more is late when there is a signal."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        seen = int(rng.integers(0, weeks)) * 7
        host = int(rng.integers(0, 20))
        p = (0.85 if host < 10 else 0.15) if signal else 0.4
        lasts = int(rng.integers(5, 12)) * 7 if rng.random() < p else int(rng.integers(1, 5)) * 7
        end = min(seen + lasts, weeks * 7)
        rows.append({"key": str(i), "host": f"h{host}", "same": str(int(rng.integers(0, 40))),
                     "severity": float(rng.integers(1, 5)), "seen": seen, "end": end, "fixed": seen + lasts <= weeks * 7})
    return rows, weeks * 7


def test_a_real_pattern_is_found_and_noise_is_not():
    rows, now = scans(1, True)
    o = late.analyse(rows, 30, now)
    assert o["enough"] and o["better"] and o["error"] < o["error_simple"]
    odds = {w["what"]: w["odds"] for w in o["weights"]}
    assert odds["host_late"] == max(odds.values()) > 1.5
    host = {r["key"]: int(r["host"][1:]) for r in rows}
    slow, quick = ([v["chance"] for v in o["open"] if (host[v["key"]] < 10) == want] for want in (True, False))
    assert np.mean(slow) > np.mean(quick) + 0.3
    assert all(0 <= v["chance"] <= 1 and v["days_open"] + v["days_left"] == 30 for v in o["open"])
    assert sum(late.analyse(*_split(scans(s, False)))["better"] for s in range(12)) <= 2


def _split(found):
    return found[0], 30, found[1]


def test_nothing_that_was_not_known_yet_is_used():
    rows, now = scans(2, True, n=200)
    rows.sort(key=lambda r: (r["seen"], r["host"], r["same"]))
    full = late.features(rows, 30)
    day = rows[120]["seen"]
    # what happened later is changed: what was known that day must be the same
    changed = [{**r, "end": r["seen"] + 200, "fixed": False} if r["seen"] + 30 >= day and r["end"] > day else r for r in rows]
    upto = [i for i, r in enumerate(rows) if r["seen"] <= day]
    assert late.features(changed, 30)[upto] == pytest.approx(full[upto])


def test_the_quick_ones_of_the_last_weeks_do_not_count_before_the_slow_ones_can():
    rows = [{"key": "a", "host": "h", "same": "s", "severity": 2.0, "seen": 90, "end": 95, "fixed": True}]
    assert late.analyse(rows, 30, 100)["known"] == 0 and late.analyse(rows, 30, 121)["known"] == 1


def test_too_little_and_the_open_ones_from_the_register():
    svc = service()
    assert svc.late_vulnerabilities()["known"] == 0
    rows, now = scans(1, True)
    start = dt.date(2026, 1, 1)
    for r in rows:
        svc.repo.save(Vulnerability(
            key=r["key"], host=r["host"], title=f"Weakness {r['same']}", severity="HIGH", plugin_id=r["same"],
            first_found=(start + dt.timedelta(r["seen"])).isoformat(), entered_at=(start + dt.timedelta(r["seen"])).isoformat(),
            last_found=(start + dt.timedelta(r["end"])).isoformat(), status="FIXED" if r["fixed"] else "OPEN",
            fixed_at=(start + dt.timedelta(r["end"])).isoformat() if r["fixed"] else None))
    o = svc.late_vulnerabilities(30, 5)
    assert o["better"] and len(o["open"]) == min(5, o["open_total"]) and o["open"][0]["title"].startswith("Weakness")
    assert o["shares"] == [{"severity": "HIGH", "known": o["known"], "late": o["late"], "share": o["late"] / o["known"]}]
    for wrong in ({"days": 0}, {"days": 1.5}, {"limit": 0}):
        with pytest.raises(ValidationError):
            svc.late_vulnerabilities(**wrong)


# -- common causes --------------------------------------------------------------------------------------------

def two(sigma=0.8, p=0.2):
    link = {"id": "d", "sigma": sigma, "f": 1.0, "i": 0.0}
    return {r: {"frequency": {"type": "poisson", "rate": -math.log(1 - p)}, "mean": 100.0, "links": [link]} for r in "ab"}


def test_one_cause_of_two_risks_is_what_the_integral_gives():
    rate, s = -math.log(0.8), 0.8
    z = np.linspace(-9, 9, 200_001)
    w = norm.pdf(z) * (z[1] - z[0])
    p = 1 - np.exp(-rate * np.exp(s * z - s * s / 2))
    o = causes.analyse(two(), {"a": "HAPPENED"})
    a, b = sorted(o["risks"], key=lambda r: r["id"])
    assert b["before"] == pytest.approx(p @ w, rel=1e-3) and a["after"] is None
    assert b["after"] == pytest.approx((p * p) @ w / (p @ w), rel=2e-3)
    m = np.exp(s * z - s * s / 2)
    assert b["loss_after"] == pytest.approx(100 * (m * p) @ w / (p @ w), rel=3e-3)
    assert o["drivers"][0]["before"] == pytest.approx(0.1, abs=1e-9)
    assert o["drivers"][0]["after"] == pytest.approx((p * (z > causes.Z90)) @ w / (p @ w), rel=5e-3)
    assert o["together"] == [{"risks": 2, "chance": pytest.approx((p * p) @ w, rel=2e-3),
                              "independent": pytest.approx((p @ w) ** 2, rel=2e-3)}]


def test_what_did_not_happen_and_a_known_year_pull_the_other_way():
    quiet = causes.analyse(two(), {"a": "NOT_HAPPENED"})["risks"][1]
    assert quiet["after"] < quiet["before"]
    bad = causes.analyse(two(), None, {"d": "BAD"})
    assert bad["drivers"][0]["after"] == pytest.approx(1) and bad["risks"][0]["after"] > 2 * bad["risks"][0]["before"]
    # the cause is known to be good: what happened at one says less about the other
    both = causes.analyse(two(), {"a": "HAPPENED"}, {"d": "GOOD"})
    assert both["risks"][1]["after"] < causes.analyse(two(), {"a": "HAPPENED"})["risks"][1]["after"]


def test_risks_without_a_common_cause_do_not_move_each_other():
    r = {**two(), "c": {"frequency": {"type": "bernoulli", "p": 0.3}, "mean": 5.0, "links": []}}
    o = causes.analyse(r, {"a": "HAPPENED"})
    c = next(x for x in o["risks"] if x["id"] == "c")
    assert c["after"] == pytest.approx(c["before"]) == pytest.approx(0.3) and c["loss_after"] == pytest.approx(5)


def test_explaining_away_and_the_drawn_years_agree_with_the_grid():
    def risk(*drivers):
        return {"frequency": {"type": "negbin", "rate": 0.3, "shape": 2.0}, "mean": 1.0,
                "links": [{"id": d, "sigma": 0.7, "f": 1.0, "i": 0.3} for d in drivers]}
    model = {"x": risk("d1", "d2"), "y": risk("d2", "d3"), "z": risk("d3")}
    one = causes.analyse(model, {"x": "HAPPENED"})
    other = causes.analyse(model, {"x": "HAPPENED"}, {"d1": "BAD"})
    bad = [next(d for d in o["drivers"] if d["id"] == "d2")["after"] for o in (one, other)]
    assert bad[1] < bad[0]      # the first cause explains it, so the second is less likely
    # d4 and d5 pull at nothing, but make the group too large for the grid
    wide = {**model, "z": {**risk("d3"), "links": [*risk("d3")["links"], *[{"id": d, "sigma": 0.7, "f": 0.0, "i": 0.0}
                                                                           for d in ("d4", "d5")]]}}
    drawn = causes.analyse(wide, {"x": "HAPPENED"})
    assert drawn["sampled"] and not one["sampled"]
    for a, b in zip(sorted(one["risks"], key=lambda r: r["id"]), sorted(drawn["risks"], key=lambda r: r["id"])):
        assert a["before"] == pytest.approx(b["before"], rel=0.02)
        assert (a["after"] is None) == (b["after"] is None) and (a["after"] is None or a["after"] == pytest.approx(b["after"], rel=0.03))


def driven():
    svc = service()
    unit = svc.create_business_unit("IT")
    a = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.2}, impact=LOSS)
    b = svc.create_risk(unit.id, "Data breach", frequency={"type": "poisson", "rate": 0.1}, impact=LOSS)
    c = svc.create_risk(unit.id, "Fire", frequency={"type": "bernoulli", "p": 0.01}, impact=LOSS)
    d = svc.create_driver("Patching", uncertainty=2.5)
    svc.create_driver("Steady")
    for r in (a, b):
        svc.create_driver_effect(d.id, r.id, frequency_sensitivity=1)
    return svc, a, b, c, d


def test_the_network_is_the_model_that_is_simulated():
    svc, a, b, c, d = driven()
    o = svc.common_causes(happened=[a.id])
    losses = svc.simulate(400_000, 7).risk_losses
    hit = losses[a.id] > 0
    rows = {r["name"]: r for r in o["risks"]}
    assert rows["Data breach"]["before"] == pytest.approx((losses[b.id] > 0).mean(), rel=0.02)
    assert rows["Data breach"]["after"] == pytest.approx((losses[b.id][hit] > 0).mean(), rel=0.04)
    assert rows["Data breach"]["loss_after"] == pytest.approx(losses[b.id][hit].mean(), rel=0.06)
    assert rows["Fire"]["after"] == pytest.approx(0.01)
    assert o["steady_drivers"] == ["Steady"] and rows["Data breach"]["driver_names"] == ["Patching"]
    for wrong in ({"happened": ["x"]}, {"happened": [a.id], "not_happened": [a.id]}, {"bad_years": ["x"]}):
        with pytest.raises(ValidationError):
            svc.common_causes(**wrong)


# -- expert weights -------------------------------------------------------------------------------------------

def test_calibration_is_cookes_formula():
    # 20 answers that fall exactly as they should: a perfect score
    assert cooke.calibration(np.array([0] + [1] * 9 + [2] * 9 + [3])) == pytest.approx(1)
    # 10 of 10 below: 2 x 10 x ln(1/0.05) = 59.9 on 3 degrees of freedom
    from scipy.stats import chi2
    assert cooke.calibration(np.zeros(10, int)) == pytest.approx(chi2.sf(20 * math.log(20), 3))


def test_information_is_nothing_for_an_even_spread_and_more_for_a_narrow_one():
    low, high = np.array([0.0]), np.array([100.0])
    assert cooke._information(np.array([[5.0, 50, 95]]), low, high)[0] == pytest.approx(0)
    assert cooke._information(np.array([[45.0, 50, 55]]), low, high)[0] > 1


def sheet(experts, truth, log=False, target=True):
    lines = ["expert;question;low;middle;high;answer;scale"]
    for name, (off, width) in experts.items():
        for i, t in enumerate(truth):
            m = t[0] + off
            lines.append(f"{name};Q{i};{m - width:.4f};{m:.4f};{m + width:.4f};{t[0] + t[1]:.4f};")
        if target:
            lines.append(f"{name};Target;{50 + off - width};{50 + off};{50 + off + width};;")
    return "\n".join(lines).encode()


def test_the_expert_whose_ranges_hold_weighs_most():
    svc = service()
    rng = np.random.default_rng(3)
    truth = [(100 * i + 100, float(e)) for i, e in enumerate(rng.normal(0, 6, 20))]
    o = svc.expert_weights(sheet({"Good": (0, 10), "Too sure": (15, 1)}, truth))
    assert [e["name"] for e in o["experts"]] == ["Good", "Too sure"] and o["experts"][0]["weight"] > 0.99
    target = o["questions"][-1]
    assert target["answer"] is None and target["combined"][1] == pytest.approx(50, abs=0.5)
    assert target["even"][1] > 51 and o["known"] == 20
    assert o["score"]["score"] >= o["score_even"]["score"]


def test_the_combined_answer_of_equal_experts_is_the_mixture():
    values = np.array([[[10.0, 20, 30]], [[10.0, 20, 30]]])
    curves = cooke._curves(values, np.array([0.0]), np.array([40.0]))
    assert cooke._combine(curves, np.array([1.0, 3.0]))[0] == pytest.approx([10, 20, 30])


@pytest.mark.parametrize("line, says", [
    ("A;Q;3;2;4;;", "must rise"), ("A;Q;1;2;1.000;;", "plain number"), ("A;Q;1;2;x;;", "plain number"),
    (";Q;1;2;3;;", "missing"), ("A;Q;0;2;3;;log", "above 0"), ("A;Q;1;2;3;;odd", "linear or log"),
    ("A;Q;1;2;3;;", "at least 2 experts"), ("A;Q;1;2;3;;\nA;Q;1;2;3;;", "already"),
    ("A;Q;1;2;3;;\nB;R;1;2;3;;", "not answered by"), ("A;Q;1;2;3;5;\nB;Q;1;2;3;6;", "more than one")])
def test_a_file_that_cannot_be_used_says_why(line, says):
    with pytest.raises(ValidationError, match=says):
        service().expert_weights(f"expert;question;low;middle;high;answer;scale\n{line}\n".encode())


def test_the_template_can_be_read_back():
    svc = service()
    with pytest.raises(ValidationError, match="There are 2 and 1"):
        svc.expert_weights(svc.expert_template().encode("utf-8"))
    with pytest.raises(ValidationError, match="cannot be used"):
        svc.expert_weights(b"nothing;here\n1;2\n")


# -- everywhere they are shown --------------------------------------------------------------------------------

def test_the_api():
    from riskmesh.presentation.api import create_app
    svc, a, b, c, d = driven()
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as client:
        stress = client.post("/api/simulations/reverse-stress?limit=1000000&chance=0.05").json()
        assert stress["years"] == 100_000 and stress["risks"]
        assert client.post("/api/simulations/reverse-stress").status_code in (400, 422)
        seen = client.post("/api/common-causes", json={"happened": [a.id]}).json()
        assert seen["risks"][0]["seen"] == "HAPPENED"
        assert client.get("/api/weak-links").json()["rows"] == []
        assert client.get("/api/late-vulnerabilities").json()["enough"] is False
        good = client.post("/api/expert-weights", content=sheet({"A": (0, 10), "B": (1, 9)}, [(i, 1.0) for i in range(12)]))
        assert len(good.json()["experts"]) == 2
        assert client.post("/api/expert-weights", content=b"x").status_code in (400, 422)


def test_the_commands(capsys, tmp_path):
    from riskmesh.presentation import cli
    svc, a, b, c, d = driven()
    parser = cli.build_parser()

    def run(*words):
        assert cli._question(svc, parser.parse_args(list(words))) == 0
        return capsys.readouterr().out
    assert "Ransomware" in run("reverse-stress", "--limit", "1000000")
    assert "no services" in run("weak-links")
    assert "Too little" in run("late-fixes")
    out = run("common-causes", "--happened", "ransomware", "--json", str(tmp_path / "o.json"))
    assert "happened" in out and "Patching" in out and (tmp_path / "o.json").exists()
    with pytest.raises(ValidationError, match="no risk 'x'"):
        run("common-causes", "--happened", "x")
    run("expert-weights", "--template", str(tmp_path / "t.csv"))
    (tmp_path / "a.csv").write_bytes(sheet({"A": (0, 10), "B": (1, 9)}, [(i, 1.0) for i in range(12)]))
    assert "Target" in run("expert-weights", str(tmp_path / "a.csv"))


def test_the_pages(tmp_path):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.gui import questions as q
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    svc, a, b, c, d = driven()
    svc.create_appetite("Ours", [{"loss": 1_500_000, "probability": 0.02}])
    chain = supply_chain()[0]
    pages = [q.ReverseStressPage(svc, lambda: None), q.WeakLinksPage(chain, lambda: None), q.LateFixesPage(svc, lambda: None),
             q.CommonCausesPage(svc, lambda: None), q.ExpertWeightsPage(svc, lambda: None)]
    for p in pages:
        p.refresh()
    stress, links, late_, common, experts = pages
    stress.calculate()
    assert stress.ways.rowCount() and stress.risks.rowCount() == 3 and "Ours" in stress.said.text()
    assert links.pairs.rowCount() == 2 and links.table.rowCount() == 4
    assert "Too little" in late_.said.text()
    common.what.setCurrentIndex(next(i for i in range(common.what.count()) if common.what.itemText(i) == "Ransomware"))
    common.add()
    assert common.given == {"happened": [a.id]} and common.table.item(0, 2).text() == "happened"
    common.answer.setCurrentIndex(1)       # the latest word counts
    common.add()
    assert common.given["not_happened"] == [a.id] and not common.given["happened"]
    common.start_over()
    assert common.table.item(0, 2).text() == ""
    (tmp_path / "a.csv").write_bytes(sheet({"A": (0, 10), "B": (1, 9)}, [(i, 1.0) for i in range(12)]))
    experts.read(str(tmp_path / "a.csv"))
    assert experts.table.rowCount() == 2 and experts.answers.item(0, 0).text() == "Target"
    for p in pages:
        p.close()
    app.processEvents()
