"""Time to close, changes of level, comparing suppliers and the best sets of controls: where the answer is known."""
from datetime import date, timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import sharing
from riskmesh.domain import survival as sv
from riskmesh.domain.changes import changes
from riskmesh.domain.errors import ValidationError

TODAY = date.today()


@pytest.fixture
def svc():
    return make_service(Settings(backend="memory", user_name="tester"))


def ago(days):
    return (TODAY - timedelta(days=int(days))).isoformat()


# Freireich and others 1963, the example of most textbooks: weeks in remission, and whether it ended
TREATED = [(6, 1), (6, 1), (6, 1), (6, 0), (7, 1), (9, 0), (10, 1), (10, 0), (11, 0), (13, 1), (16, 1), (17, 0), (19, 0),
           (20, 0), (22, 1), (23, 1), (25, 0), (32, 0), (32, 0), (34, 0), (35, 0)]
PLACEBO = [(x, 1) for x in (1, 1, 2, 2, 3, 4, 4, 5, 5, 8, 8, 8, 8, 11, 11, 12, 12, 15, 17, 22, 23)]


def test_the_textbook_example():
    steps = sv.curve(TREATED)
    assert [round(1 - s["closed"], 3) for s in steps] == [.857, .807, .753, .690, .627, .538, .448]
    assert sv.median(steps) == 23 and sv.median(sv.curve(PLACEBO)) == 8
    assert sv.log_rank(TREATED, PLACEBO) == pytest.approx(4.17e-5, rel=0.01)     # chi-square 16.79


def test_without_open_ones_it_is_the_plain_share():
    items = [(d, True) for d in range(1, 41)]
    x = sv.share_closed(items, 14)
    assert x["closed"] == pytest.approx(14 / 40) and x["low"] < 14 / 40 < x["high"]
    assert sv.share_closed(items, 60)["closed"] == 1          # all are closed: known although nobody is followed so long


def test_nothing_is_said_beyond_what_was_seen():
    items = [(10, True)] * 15 + [(20, False)] * 15
    assert sv.share_closed(items, 14)["closed"] == pytest.approx(.5)
    assert sv.share_closed(items, 30)["closed"] is None
    none = sv.share_closed([(20, False)] * 30, 14)
    assert none["closed"] == 0 and 0 < none["high"] < .12


def test_open_findings_count_and_the_average_of_the_closed_misleads(svc):
    for i in range(30):
        svc.create_finding(f"Quick {i}", ago(200), severity="HIGH", status="CLOSED", closed_at=ago(190))
        svc.create_finding(f"Slow {i}", ago(200), severity="HIGH")
    svc.create_finding("Accepted", ago(100), severity="LOW", status="ACCEPTED", accepted_on=ago(95), accepted_by="Ida",
                       accepted_until=(TODAY + timedelta(days=90)).isoformat())
    o = svc.time_to_close("findings")
    high = next(g for g in o["groups"] if g["name"] == "HIGH")
    assert [w["closed"] for w in high["within"]] == [.5, .5, .5] and high["closed_average"] == 10 and high["open"] == 30
    assert o["groups"][0]["items"] == 61 and o["groups"][0]["open"] == 31
    low = next(g for g in o["groups"] if g["name"] == "LOW")
    assert not low["enough"] and low["within"] == []
    assert any("took 10 days on average, but 31 are still open" in s for s in o["said"]) and o["backlog"] == 60


def test_faster_than_before(svc):
    rng = np.random.default_rng(1)
    for i in range(60):
        for start, mean in ((700, 60), (150, 10)):
            found, took = start - i, int(rng.exponential(mean)) + 1
            closed = took < found
            svc.create_finding(f"F{start}-{i}", ago(found), status="CLOSED" if closed else "OPEN",
                               closed_at=ago(found - took) if closed else None)
    late = svc.time_to_close("findings")["lately"]
    assert late["faster"] and late["chance"] < .01 and (late["new"]["items"], late["earlier"]["items"]) == (60, 60)
    for bad in (dict(kind="risks"), dict(days=[]), dict(days=[0]), dict(days=[1e9])):
        with pytest.raises(ValidationError):
            svc.time_to_close(**bad)


def test_a_change_of_level_is_found_where_it_was():
    rng = np.random.default_rng(2)
    y = rng.normal(size=48) + 4 * (np.arange(48) >= 30)
    (c,) = changes(y)
    assert c["earliest"] <= 30 <= c["latest"] and abs(c["at"] - 30) <= 1 and c["after"] - c["before"] == pytest.approx(4, abs=.8)
    two = changes(y + 6 * (np.arange(48) < 14))
    assert [round(c["at"] / 2) for c in two] == [7, 15]


def test_something_that_lasted_a_while_and_went_back():
    y = np.random.default_rng(7).normal(size=36) + 4 * ((np.arange(36) >= 12) & (np.arange(36) < 24))
    assert [abs(c["at"] - at) <= 1 for c, at in zip(changes(y), (12, 24), strict=True)] == [True, True]


def test_a_rise_noise_and_a_constant_are_no_change():
    rng = np.random.default_rng(3)
    said = [len(changes(0.3 * np.arange(36) * (i % 2) + rng.normal(size=36))) for i in range(60)]
    assert sum(said) <= 3
    assert changes([5.0] * 40) == [] and changes([0.0] * 10 + [9.0] * 10) == []     # too short


def test_a_kri_says_when_it_changed(svc):
    x = svc.create_kri("Downtime")
    end = TODAY.year * 12 + TODAY.month - 2
    for i in range(30):
        m = end - 29 + i
        svc.create_kri_reading(x.id, f"{m // 12}-{m % 12 + 1:02d}-15", 5 + (i % 3) + (10 if i >= 18 else 0))
    o = svc.kri_outlook(x.id)
    at = end - 29 + 18
    assert [c["month"] for c in o["changes"]] == [f"{at // 12}-{at % 12 + 1:02d}"]
    assert any(s.startswith("It changed level about") for s in o["said"])


def test_rates_are_drawn_to_the_others_and_are_closer_to_the_truth():
    rng = np.random.default_rng(4)
    own, shared = [], []
    for _ in range(12):
        rate, years = rng.gamma(4, .2, 12), rng.uniform(.5, 4, 12)
        groups = [(str(i), int(rng.poisson(r * t)), float(t)) for i, (r, t) in enumerate(zip(rate, years, strict=True))]
        for r in sharing.shared_rates(groups)["rows"]:
            assert r["low"] < r["shared"] < r["high"]
            own.append((r["own"] - rate[int(r["name"])]) ** 2)
            shared.append((r["shared"] - rate[int(r["name"])]) ** 2)
    assert np.mean(shared) < .7 * np.mean(own)


def test_long_followed_ones_keep_their_own_rate():
    rows = sharing.shared_rates([("a", 500, 100), ("b", 100, 100), ("c", 10, 100), ("d", 200, 100), ("e", 50, 100)])
    assert rows["chance"] < .01
    for r in rows["rows"]:
        assert r["shared"] == pytest.approx(r["own"], rel=.1) and r["own_weight"] > .9


def test_equal_ones_are_rarely_said_to_differ():
    rng = np.random.default_rng(6)
    said = [sharing._chance(rng.poisson(1.5, 8).astype(float), np.full(8, 1.5)) < .05 for _ in range(100)]
    assert sum(said) <= 10


def test_a_supplier_without_events_is_not_free_of_them(svc):
    ids = [svc.create_supplier(f"Supplier {i}").id for i in range(6)]
    late = svc.create_supplier("New one", contract_start=ago(180)).id
    for i in ids[:5]:
        for d in (900, 500, 100):
            svc.create_observation(ago(d), "outage", supplier_id=i)
    svc.create_observation(ago(300), "fraud", supplier_id=ids[0])
    o = svc.compare_rates("supplier", "Outage", since=ago(1000))
    rows = {r["id"]: r for r in o["rows"]}
    assert len(rows) == 7 and o["events"] == 15 and rows[late]["years"] == pytest.approx(.5, abs=.01)
    assert rows[ids[5]]["own"] == 0 < rows[ids[5]]["shared"] < rows[ids[0]]["shared"]
    assert rows[late]["own_weight"] < rows[ids[0]]["own_weight"]
    assert rows[late]["others"]["rate"] == pytest.approx(1, abs=.25) and .5 < rows[late]["others"]["years"] < 20
    assert any("State when it began" in s for s in svc.compare_rates()["said"])
    assert svc.compare_rates("unit")["enough"] is False
    with pytest.raises(ValidationError):
        svc.compare_rates("customer")


def controls(svc, n, seed=5):
    rng = np.random.default_rng(seed)
    unit = svc.create_business_unit("IT")
    risks = [svc.create_risk(unit.id, f"R{i}", frequency={"type": "poisson", "rate": 1.0},
                             impact={"dist": "fixed", "value": 1_000_000}) for i in range(3)]
    for i in range(n):
        svc.create_control(unit.id, f"C{i}", implementation_status="PLANNED", risk_ids=[risks[i % 3].id],
                           frequency_reduction=float(rng.uniform(.05, .5)), lifetime_years=5,
                           implementation_cost=float(rng.integers(5, 60)) * 10_000)


def test_no_plan_beats_the_best_sets(svc):
    controls(svc, 6)
    o = svc.best_sets()
    costs, nets = ([s[k] for s in o["sets"]] for k in ("first_year_cost", "net_benefit"))
    assert o["complete"] and costs == sorted(costs) and nets == sorted(nets) and o["sets"][0]["names"] == []
    for budget in (100_000, 300_000, 600_000, 2_000_000):
        plan = svc.investment_plan(budget)
        best = max(n for c, n in zip(costs, nets, strict=True) if c <= budget)
        assert sum(s["net_benefit"] for s in plan["chosen"]) <= best + 1
    # each set is worth what choosing exactly its controls is worth
    last = o["sets"][-1]
    assert svc.investment_plan(last["first_year_cost"] + 1)["spent"] <= last["first_year_cost"] + 1
    assert all(0 < s["break_even"] < 1 for s in o["sets"][1:])


def test_many_controls_are_searched_and_it_says_so(svc, monkeypatch):
    from riskmesh.services import decisions
    controls(svc, 8)
    exact = svc.best_sets()
    monkeypatch.setattr(decisions, "SEARCH_ITEMS", 4)
    found = svc.best_sets()
    assert exact["complete"] and not found["complete"]

    def best(o, budget):
        return max(s["net_benefit"] for s in o["sets"] if s["first_year_cost"] <= budget)
    for budget in (200_000, 500_000, 1_000_000, 5_000_000):
        assert .97 * best(exact, budget) <= best(found, budget) <= best(exact, budget) + 1


def test_the_api_and_the_command_line(svc, capsys):
    from riskmesh.presentation import cli
    from riskmesh.presentation.api import create_app
    controls(svc, 2)
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        assert c.get("/api/time-to-close", params={"kind": "findings", "days": [7, 14]}).json()["days"] == [7, 14]
        assert c.get("/api/time-to-close", params={"kind": "x"}).status_code == 422
        assert c.get("/api/evidence/compare", params={"by": "unit"}).json()["by"] == "unit"
        assert len(c.get("/api/decisions/best-sets").json()["sets"]) >= 2
    cli.print_time_to_close(svc.time_to_close())
    cli.print_compare_rates(svc.compare_rates())
    cli.print_best_sets(svc.best_sets())
    out = capsys.readouterr().out
    assert "It takes at least 20" in out and "It takes at least 5" in out and "In how many of these sets" in out


def test_the_windows(svc):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.gui.dialogs import BestSetsDialog, CompareRatesDialog, TimeToCloseDialog
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    controls(svc, 3)
    best = BestSetsDialog(svc)
    assert best.table.rowCount() == len(svc.best_sets()["sets"]) - 1 and "The largest step" in best.said.text()
    times = TimeToCloseDialog(svc, "findings")
    assert times.choice.currentData() == "findings" and "It takes at least 20" in times.said.text()
    CompareRatesDialog(svc, "unit").close()
    app.processEvents()
