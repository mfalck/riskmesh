"""How concentrated the bad years and the expected loss are."""

import pytest

from riskmesh.domain import concentration
from riskmesh.presentation.cli import print_tail
from riskmesh.services.demo import seed_demo


def test_equal_parts_and_one_part():
    even = concentration.measure([5.0] * 4)
    assert even["hhi"] == pytest.approx(0.25) and even["effective_number"] == pytest.approx(4)
    assert (even["largest_share"], even["top3_share"], even["half_count"]) == (0.25, 0.75, 2)
    one = concentration.measure([0.0, 7.0, -1.0])
    assert one == {"count": 1, "hhi": 1.0, "effective_number": 1.0, "largest_share": 1.0, "top3_share": 1.0,
                   "half_count": 1}
    assert concentration.measure([]) is None and concentration.measure([0.0, -2.0]) is None


def test_shares_in_any_order():
    m = concentration.measure([10.0, 60.0, 30.0])
    assert m["hhi"] == pytest.approx(0.36 + 0.09 + 0.01) and m["largest_share"] == pytest.approx(0.6)
    assert m["half_count"] == 1 and m["count"] == 3


def test_tail_contributions_have_the_concentration(svc, capsys):
    seed_demo(svc)
    result = svc.tail_contributions(n_trials=2_000, engine="monte_carlo")
    c = result["concentration"]
    risks = c["tail"]["risks"]
    shares = [r["contribution"] / result["tvar"] for r in result["risks"] if r["contribution"] > 0]
    assert risks["hhi"] == pytest.approx(sum(s * s for s in shares))
    assert risks["count"] == len(shares)
    assert c["expected_loss"]["risks"]["hhi"] == pytest.approx(
        sum((r["mean"] / sum(x["mean"] for x in result["risks"])) ** 2 for r in result["risks"]))
    for kind in ("tail", "expected_loss"):
        assert 1 <= c[kind]["categories"]["effective_number"] <= c[kind]["categories"]["count"]
    print_tail(result)
    assert "Effective" in capsys.readouterr().out
