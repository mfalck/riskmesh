"""Losses of the past: robust measures, large losses that stay, changes of level, and months nobody reported."""
from datetime import date

import numpy as np
import pytest
from eval_makers import AS_OF, read

from mesh_erm_eval.contracts import Coverage, LossEvent, Source
from mesh_erm_eval.eval import historical_robust as h

SRC = Source("f", "0", "s", 1)


def loss(day, amount=100.0, unit="Drift", **more):
    return LossEvent(unit, day, amount, SRC, **more)


def monthly(counts, start=2022, amount=100.0):
    return [loss(date(start + i // 12, i % 12 + 1, 1 + k), amount + i + k) for i, n in enumerate(counts) for k in range(n)]


def covered(a, b, ok=True):
    return Coverage("Drift", a, b, ok, SRC)


def test_the_measures_against_figures_worked_out_by_hand():
    m = h.measures([1, 2, 3, 4, 5, 6, 7, 8, 9, 1000])
    assert (m["median"], m["mad"], m["iqr"], m["mean"], m["max"]) == (5.5, 2.5, 4.5, 104.5, 1000)
    assert m["trimmed_mean"] == pytest.approx(5.5) and m["largest_share"] == pytest.approx(1000 / 1045)
    assert h.measures([]) == {"n": 0} and h.measures([5])["trimmed_mean"] is None


def test_a_large_loss_is_named_and_stays():
    events = [loss(date(2026, 1, 1 + i), 100 + i) for i in range(12)] + [loss(date(2026, 2, 1), 5e6)]
    found = h.history(events, [], AS_OF)
    assert [f["amount"] for f in found["far_out"]] == [5e6]
    assert found["n"] == 13 and found["max"] == 5e6


def test_possible_duplicates_are_named_and_both_count():
    events = [loss(date(2026, 1, 1)), loss(date(2026, 1, 1), unit=" drift"), loss(date(2026, 1, 2))]
    assert [len(g) for g in h.possible_duplicates(events)] == [2]
    assert h.history(events, [], AS_OF)["n"] == 3


def test_a_change_in_how_often_is_found_and_dated():
    rng = np.random.default_rng(5)
    counts = [*rng.poisson(1, 30), *rng.poisson(7, 30)]
    change, = h.history(monthly(counts), [], AS_OF)["changes"]["losses_a_month"]
    assert change["earliest"] <= "2024-07" <= change["latest"] and change["after"] > 3 * change["before"]


def test_a_change_in_what_a_loss_costs():
    rng = np.random.default_rng(6)
    x = np.exp(np.r_[rng.normal(5, .5, 40), rng.normal(8, .5, 40)])
    events = [loss(date(2020 + i // 12, i % 12 + 1, 1), a) for i, a in enumerate(x)]
    change, = h.history(events, [], date(2027, 1, 1))["changes"]["typical_loss"]
    assert change["after"] > 10 * change["before"] and change["earliest"] <= date(2023, 5, 1) <= change["latest"]


def test_even_months_have_no_change_and_short_series_are_not_tested():
    assert h.history(monthly([2] * 40), [], AS_OF)["changes"]["losses_a_month"] == []
    assert h.history(monthly([1, 9, 1]), [], AS_OF)["changes"]["tested"] == {"losses_a_month": False, "typical_loss": False}


def test_months_nobody_reported_are_not_months_without_losses():
    events = monthly([2] * 24) + [loss(date(2025, 1, 1))]        # nothing in 2024
    unsaid = h.history(events, [], AS_OF)
    assert unsaid["coverage_flag"] == "unknown" and unsaid["years"] == pytest.approx(37 / 12)
    gap = h.history(events, [covered(date(2022, 1, 1), date(2025, 1, 31)), covered(date(2024, 1, 1), date(2024, 12, 31), False)], AS_OF)
    assert gap["coverage_flag"] == "gaps" and len(gap["gaps"]) == 12
    assert gap["losses_a_year"] == pytest.approx(49 / 25 * 12)
    full = h.history(events, [covered(date(2022, 1, 1), date(2025, 12, 31))], AS_OF)
    assert full["coverage_flag"] == "full" and full["years"] == 4


def test_half_a_month_is_not_covered_but_two_halves_are():
    a, b = covered(date(2026, 1, 1), date(2026, 1, 15)), covered(date(2026, 1, 16), date(2026, 1, 31))
    assert set(h.months([], [a], AS_OF).values()) == {"gap"}
    assert set(h.months([], [a, b], AS_OF).values()) == {"covered"}


def test_per_unit_and_per_risk():
    data = read({"Tab": [["Enhed", "Dato", "Beløb", "Valuta", "Risiko"], ["Drift", "2026-01-01", 5, "DKK", "R1"],
                         ["drift", "2026-02-01", 7, "DKK", None]],
                 "Dækning": [["Enhed", "Start", "Slut", "Dækket"], ["Drift", "2026-01-01", "2026-12-31", "ja"]]})
    out = h.evaluate(data)
    assert out["units"]["Drift"]["n"] == 2 and out["units"]["Drift"]["losses_a_year"] == 2
    assert out["risks"]["R1"]["n"] == 1 and out["risks"]["R1"]["coverage_flag"] == "full"
