"""A KRI's trend and forecast, whether incidents follow it, and unusual months: on series whose answer is known."""
from datetime import date

import numpy as np
import pytest
from fastapi.testclient import TestClient

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import forecast as fc
from riskmesh.domain.errors import NotFoundError, ValidationError
from riskmesh.domain.trees import Boosting, Forest, isolation_scores

DAY = "2026-12-31"
END = fc.month_number(DAY)


def test_measurements_get_even_steps():
    months, values, step, filled = fc.even_series({10: 1.0, 11: 2.0, 13: 4.0, 14: 5.0})
    assert (months, values, step, filled) == ([10, 11, 12, 13, 14], [1, 2, 3, 4, 5], 1, 1)
    months, values, step, filled = fc.even_series({m: float(m) for m in range(0, 40, 3)})
    assert step == 3 and filled == 0 and len(values) == 14 and values[-1] == 39
    assert fc.even_series({}) == ([], [], 1, 0)


def test_the_trend_is_the_line_and_its_interval_holds_it():
    t = fc.trend([5 + 0.5 * i for i in range(20)])
    assert t["a_month"] == pytest.approx(0.5) and t["clear"]
    assert not fc.trend([3.0] * 20)["clear"]
    assert fc.trend([1.0] * 11) is None
    rng = np.random.default_rng(1)
    held = clear = 0
    for _ in range(300):
        t = fc.trend(0.2 * np.arange(30) + rng.normal(size=30))
        held += t["low"] <= 0.2 <= t["high"]
        clear += fc.trend(rng.normal(size=30))["clear"]
    assert held > 0.85 * 300 and clear < 0.15 * 300


def test_a_quarterly_trend_is_said_a_month():
    assert fc.trend([3.0 * i for i in range(12)], 3)["a_month"] == pytest.approx(1.0)


def test_the_simple_guess_stands_when_nothing_beats_it():
    rng = np.random.default_rng(2)
    chosen = [fc.forecast(np.cumsum(rng.normal(size=30)))["chosen"] for _ in range(40)]
    assert chosen.count("simple") >= 34


def test_a_line_gets_a_method_that_follows_it_and_the_month_it_turns_red():
    rng = np.random.default_rng(3)
    y = 10 + np.arange(30) + rng.normal(size=30) * 0.8
    f = fc.forecast(y, red=43.0)
    assert f["chosen"] in ("linear", "drift") and next(m for m in f["methods"] if m["method"] == "linear")["gain"] > 0.2
    assert f["points"][-1]["value"] == pytest.approx(45, abs=2) and f["red_in_months"] in (3, 4, 5)
    chances = [p["chance_red"] for p in f["points"]]
    assert chances[0] < 0.1 and chances[-1] > 0.6 and chances == sorted(chances)
    down = fc.forecast(100 - y, red=57.0, higher_is_better=True)   # the same the other way round
    assert down["red_in_months"] == f["red_in_months"]
    assert down["points"][-1]["chance_red"] == pytest.approx(chances[-1])


def test_the_interval_holds_about_as_often_as_it_says():
    rng = np.random.default_rng(4)
    held = []
    for _ in range(80):
        y = np.cumsum(rng.normal(size=30))
        held += [p["low"] <= v <= p["high"] for p, v in zip(fc.forecast(y[:24])["points"], y[24:], strict=True)]
    assert 0.68 < np.mean(held) < 0.92


def test_a_share_stays_between_0_and_100():
    y = np.array([60, 65, 71, 74, 80, 84, 88, 91, 94, 96, 98, 99, 100, 100], dtype=float)
    points = fc.forecast(y, least=0.0, most=100.0)["points"]
    assert all(0 <= p["low"] <= p["value"] <= p["high"] <= 100 for p in points)


def test_a_trial_never_sees_what_came_later():
    y = np.random.default_rng(5).normal(size=30)
    changed = y.copy()
    changed[-1] += 1000
    for m in ("drift", "smoothing", "linear", "forest"):
        a, b = (fc._tried(m, v, 3, None, None) for v in (y, changed))
        assert np.allclose(a[:-3], b[:-3], equal_nan=True)


def test_the_trees_find_what_a_line_cannot():
    rng = np.random.default_rng(6)
    x = rng.uniform(-1, 1, size=(200, 3))
    y = np.where(x[:, 0] * x[:, 1] > 0, 1.0, -1.0) + rng.normal(size=200) * 0.1
    new = rng.uniform(-1, 1, size=(100, 3))
    truth = np.where(new[:, 0] * new[:, 1] > 0, 1.0, -1.0)
    for model in (Forest(x, y), Boosting(x, y, trees=150, depth=3)):
        assert np.mean(np.sign([model.predict(r) for r in new]) == truth) > 0.85
    assert Forest(x, y).predict(new[0]) == Forest(x, y).predict(new[0])


def test_the_trees_are_tried_only_with_enough_months():
    y = np.random.default_rng(7).normal(size=36)
    rows = {m["method"]: m for m in fc.forecast(y)["methods"]}
    assert rows["forest"]["tried"] and not rows["boosting"]["tried"] and rows["boosting"]["needs"] == 48


def test_an_outlier_is_set_apart_first():
    x = np.random.default_rng(8).normal(size=(60, 2))
    x[17] = (6, -6)
    scores = isolation_scores(x)
    assert int(np.argmax(scores)) == 17 and scores[17] > 0.65 and np.median(scores) < 0.55


def test_an_unusual_combination_of_ordinary_values():
    rng = np.random.default_rng(9)
    a = rng.normal(size=48)
    series = {n: dict(enumerate(s * a + rng.normal(size=48) * 0.1)) for n, s in (("a", 1), ("b", 1), ("c", -1))}
    series["a"][20], series["b"][20], series["c"][20] = 2.0, -2.0, 2.0
    r = fc.unusual_months(series)
    assert fc.month_name(20) in [f["month"] for f in r["found"]] and len(r["found"]) <= 3
    assert not fc.unusual_months({"a": series["a"]})["enough"]


def test_incidents_that_follow_and_that_do_not():
    rng = np.random.default_rng(10)
    found = {0.0: 0, 0.8: 0}
    for _ in range(25):
        z = rng.normal(size=48)
        kri = dict(enumerate(20 + 5 * z))
        for effect in found:
            events = {m + 1: int(rng.poisson(np.exp(0.2 + effect * v))) for m, v in enumerate(z)}
            r = fc.follows(kri, events, 1, 48)
            found[effect] += r["follows"]
            if effect:
                assert r["ratio"] > 1.3 and r["low"] < r["ratio"] < r["high"]
    assert found[0.0] <= 2 and found[0.8] >= 22


def test_two_things_that_only_grow_together_do_not_follow():
    # both rise with time, and are otherwise unrelated: clear on its own, not when time is in the model
    rng = np.random.default_rng(11)
    said = clear = 0
    for _ in range(25):
        t = np.arange(48)
        kri = dict(enumerate(t + rng.normal(size=48) * 3))
        events = {int(m) + 1: int(rng.poisson(np.exp(-0.5 + 0.05 * m))) for m in t}
        r = fc.follows(kri, events, 1, 48)
        said += r["follows"]
        clear += r["clear"]
    assert clear >= 23 and said <= 3


def make(values, **kri):
    svc = make_service(Settings(backend="memory", user_name="tester"))
    x = svc.create_kri("Days to patch", green=10, red=30, **kri)
    for i, v in enumerate(values):
        m = END - len(values) + 1 + i
        svc.create_kri_reading(x.id, f"{fc.month_name(m)}-15", float(v))
    return svc, x


def test_the_outlook_of_a_kri_measured_by_hand():
    svc, x = make([12 + 0.7 * i + (-1) ** i * 0.5 for i in range(24)])
    before = svc.kri_overview(DAY)
    o = svc.kri_outlook(x.id, DAY)
    assert len(o["history"]) == 24 and o["history"][-1]["month"] == "2026-12" and o["months_old"] == 0
    assert o["trend"]["a_month"] == pytest.approx(0.7, abs=0.05) and o["trend"]["clear"]
    assert o["forecast"]["points"][0]["month"] == "2027-01" and o["forecast"]["red_in_months"]
    text = " ".join(o["said"])
    assert "Rises by" in text and "turns red in about" in text
    assert o["events"] is None   # nothing is recorded: not the same as no incidents
    assert svc.kri_outlook(x.id, DAY) == o and svc.kri_overview(DAY) == before


def test_a_month_without_a_reading_is_filled_in_and_said_not_carried_on():
    svc, x = make([10.0 + i for i in range(14)])
    gone = svc.list_kri_readings(x.id)[5]
    svc.delete_kri_reading(gone.id)
    o = svc.kri_outlook(x.id, DAY)
    assert o["filled"] == 1 and o["history"][5]["value"] == pytest.approx(15) and any("filled in" in s for s in o["said"])
    old = svc.kri_outlook(x.id, "2027-06-30")
    assert old["months_old"] == 6 and any("6 months old" in s for s in old["said"])


def test_too_little_is_said():
    svc, x = make([1.0] * 5)
    o = svc.kri_outlook(x.id, DAY)
    assert o["said"] == ["There are 5 measurements. A trend and a forecast need at least 12."] and o["trend"] is None
    assert "at least 2 KRIs" in svc.unusual_kri_months(DAY)["said"][0]
    empty = make([])
    assert empty[0].kri_outlook(empty[1].id, DAY)["history"] == []
    with pytest.raises(NotFoundError):
        svc.kri_outlook("nothing", DAY)
    with pytest.raises(ValidationError):
        svc.kri_outlook(x.id, "yesterday")


def test_incidents_of_the_drivers_risks_count_once():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    unit = svc.create_business_unit("IT")
    loss = {"dist": "fixed", "value": 1000}
    inside, outside = (svc.create_risk(unit.id, n, frequency={"type": "poisson", "rate": 1}, impact=loss) for n in "ab")
    d = svc.create_driver("Hygiene")
    svc.create_driver_effect(d.id, inside.id, frequency_sensitivity=1.0)
    x = svc.create_kri("K", driver_id=d.id)
    for r in (inside, outside):
        svc.create_risk_event(r.id, "Phish", "2026-03-04")
    svc.create_incident("Phish", "2026-03-04T10:00", risk_id=inside.id)      # the same one, in the other register
    svc.create_incident("Another", "2026-04-04T10:00", risk_id=inside.id)
    counts, start, about = svc._kri_events(x)
    assert counts == {fc.month_number("2026-03-04"): 1, fc.month_number("2026-04-04"): 1}
    assert start == fc.month_number("2026-03-04") and "Hygiene" in about


def test_a_computed_kri_starts_with_its_data_and_ends_with_a_full_month():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    svc.create_finding("F", "2025-10-10", severity="HIGH")
    x = svc.create_kri("Open", "open_findings")
    o = svc.kri_outlook(x.id, "2026-12-20")
    assert (o["history"][0]["month"], o["history"][-1]["month"]) == ("2025-10", "2026-11")
    assert fc.last_full_month("2026-11-30") == fc.month_number("2026-11-01")


def test_the_api_and_the_command_line(capsys):
    from riskmesh.presentation.api import create_app
    from riskmesh.presentation.cli import print_kri_outlook
    svc, x = make([12 + i for i in range(14)])
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as client:
        assert client.get(f"/api/kris/{x.id}/outlook").json()["forecast"]["enough"]
        assert client.get("/api/kris/unusual-months").json()["enough"] is False
        assert client.get("/api/kris/nothing/outlook").status_code == 404
    print_kri_outlook(svc.kri_outlook(x.id), methods=True)
    out = capsys.readouterr().out
    assert "Days to patch" in out and "Linear regression" in out and "needs 36 measurements" in out


def test_the_window_shows_the_forecast():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from riskmesh.gui.dialogs import KriOutlookDialog
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    today = date.today()
    svc, x = make([12 + i for i in range(14)])
    d = KriOutlookDialog(svc, x.id)
    assert d.methods.rowCount() == 6 and "months about" in d.said.text() and today.year >= 2026
    assert len(d.chart.chart().series()) == 5   # the band, the past, the forecast and two thresholds
    d.close()
    app.processEvents()
