"""The fixed method for closing periods: the simulation in blocks and its uncertainty."""

import numpy as np
import pytest
from scipy import stats

from riskmesh.domain import analytic, closing, dependence, pooled, risk_model
from riskmesh.domain.compound import AccuracyError
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

REAL_CLOSING = True  # see conftest.py

LOGNORMAL = {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6}
TERM = {"key": "service:s", "kind": "service", "id": "s", "name": "S", "per_hour": 100.0, "grace": 0.0, "cap": None}


def poisson(rate):
    return {"type": "poisson", "rate": rate}


def risk(frequency, impact, name="R", unit="u", **more):
    return {"name": name, "business_unit_id": unit, "frequency": frequency, "impact": impact, **more}


UNITS = {"u": {"name": "Unit", "parent_id": None}}


@pytest.fixture
def small(monkeypatch):
    """Small blocks: for what does not depend on their size."""
    monkeypatch.setattr(closing, "BLOCK_YEARS", 2_000)
    monkeypatch.setattr(closing, "STAGES", (3, 5, 8))


# -- risks with many events ------------------------------------------------------------------------

def test_other_simulations_give_exactly_the_same_losses_as_before():
    """Each risk is still one call with its own random numbers (unstratified, as a closing draws them)."""
    link = {"id": "d", "sigma": 0.3, "f": 1.0, "i": 0.5}
    outage = {"outage_hours": {"dist": "fixed", "value": 3.0}, "consequences": {"terms": [TERM]}}
    risks = {"plain": risk(poisson(2), LOGNORMAL), "driven": risk(poisson(1), LOGNORMAL, drivers=[link]),
             "outage": risk({"type": "bernoulli", "p": 0.5}, LOGNORMAL, **outage),
             "both": risk(poisson(1), LOGNORMAL, drivers=[link], **outage)}

    def rng(key):
        return np.random.default_rng([11, risk_model._stable_key(key)])

    multipliers = risk_model.driver_multipliers([link], {"d": rng("driver:d").standard_normal(500)}, 500)
    severity = {k: risk_model.term_index({k: r}, True)[0][k] for k, r in risks.items()}
    want = {
        "plain": risk_model.simulate_annual_loss(poisson(2), LOGNORMAL, 500, rng("plain")),
        "driven": risk_model.simulate_driven(poisson(1), LOGNORMAL, 500, rng("driven"), *multipliers)[0],
        "outage": risk_model.simulate_with_consequences(risks["outage"]["frequency"], severity["outage"], 500,
                                                        rng("outage"))[0],
        "both": risk_model.simulate_driven(poisson(1), severity["both"], 500, rng("both"), *multipliers)[0],
    }
    result = risk_model.run_simulation(risks, UNITS, 500, seed=11, stratify=False)
    assert list(result.risk_losses) == list(risks)
    assert all(np.array_equal(result.risk_losses[k], want[k]) for k in risks)
    each = {}
    risk_model.simulate_each(risks, 500, 11, True, None, lambda k, x, parts: each.update({k: x}), split=True)
    assert all(np.array_equal(each[k], want[k]) for k in risks)
    assert risk_model.ENGINE_VERSION == "monte_carlo-4"   # 4: tail dependence; the same draws as 3 with the Gaussian copula


def simulate_split(risks, years, seed, correlations=None, tick=None):
    losses, terms = {}, {}

    def use(key, x, parts):
        losses[key] = x
        terms.update(parts)

    done = risk_model.simulate_each(risks, years, seed, True, correlations, use, split=True, tick=tick)
    return losses, terms, done


def test_correlated_risks_come_last_and_are_the_same():
    risks = {k: risk(poisson(1), LOGNORMAL, k) for k in "abcd"}
    pairs = [("a", "c", 0.6)]
    whole = risk_model.run_simulation(risks, UNITS, 2_000, seed=4, correlations=pairs, stratify=False)
    order = []
    losses, _, done = simulate_split(risks, 2_000, 4, pairs)
    risk_model.simulate_each(risks, 2_000, 4, True, pairs, lambda k, x, parts: order.append(k), split=True)
    assert order == ["b", "d", "a", "c"] and done == whole.correlation
    assert all(np.array_equal(losses[k], whole.risk_losses[k]) for k in risks)


def test_a_busy_risk_is_simulated_a_few_years_at_a_time(monkeypatch):
    monkeypatch.setattr(risk_model, "PIECE_EVENTS", 2_500)
    most, ticks = [], []
    real = risk_model.sample_frequency

    def watched(*args):
        counts = real(*args)
        most.append(int(counts.sum()))
        return counts

    monkeypatch.setattr(risk_model, "sample_frequency", watched)
    frequency = {"type": "negbin", "rate": 50.0, "shape": 4.0}
    busy = {"r": risk(frequency, {"dist": "expon", "params": {"scale": 10.0}},
                      outage_hours={"dist": "fixed", "value": 2.0}, consequences={"terms": [TERM]})}
    found, terms, _ = simulate_split(busy, 4_000, 1, tick=lambda: ticks.append(1))
    assert len(most) == 80 and max(most) < 10_000 and len(ticks) == 81  # a sign of life after each piece
    losses, outages = found["r"], terms["service:s"]
    n = stats.nbinom(4.0, 4.0 / 54.0)
    assert outages.mean() / 200 == pytest.approx(50, rel=0.05)
    assert np.percentile(outages / 200, 90) == pytest.approx(n.ppf(0.9), rel=0.08)
    assert (losses - outages).mean() == pytest.approx(500, rel=0.05)
    assert np.array_equal(losses, simulate_split(busy, 4_000, 1)[0]["r"])

    def stop():
        raise KeyboardInterrupt

    most.clear()
    with pytest.raises(KeyboardInterrupt):
        simulate_split(busy, 4_000, 1, tick=stop)
    assert len(most) == 1  # stopped after the first piece of the risk


def test_the_years_of_a_bad_driver_year_are_split_more(monkeypatch):
    """The pieces are by the events expected in their years, so the memory does not depend on the drivers."""
    monkeypatch.setattr(risk_model, "PIECE_EVENTS", 10_000)
    fm = np.ones(5_000)
    fm[2_000:2_100] = 40.0
    edges = risk_model._pieces(100.0 * 5_000, 5_000, fm)
    events = [100.0 * fm[a:b].sum() for a, b in zip(edges[:-1], edges[1:])]
    assert edges[0] == 0 and edges[-1] == 5_000 and max(events) <= 10_000 + 4_000 and len(events) >= 89
    plain = risk_model._pieces(100.0 * 5_000, 5_000, None)
    assert plain[0] == 0 and plain[-1] == 5_000 and max(np.diff(plain)) <= 101
    assert list(risk_model._pieces(1e9, 3, None)) == [0, 1, 2, 3]  # at most a piece for each year


def test_drivers_keep_their_years_when_a_risk_is_split(monkeypatch):
    """The busy risk and the quiet one have the same driver: bad years must still be the same years."""
    links = [{"id": "d", "sigma": 0.5, "f": 1.0, "i": 0.0}]
    one = {"dist": "fixed", "value": 1.0}
    risks = {"busy": risk(poisson(200), one, drivers=links), "quiet": risk(poisson(40), one, drivers=links)}
    monkeypatch.setattr(risk_model, "PIECE_EVENTS", 200_000)
    losses = simulate_split(risks, 4_000, 3)[0]
    assert np.corrcoef(losses["busy"], losses["quiet"])[0, 1] > 0.85


def test_the_limits_say_what_can_be_done():
    one = {"dist": "fixed", "value": 1.0}
    closing.check_size({"r": risk(poisson(20_000), one)})
    closing.check_size({str(i): risk(poisson(1), one) for i in range(1_000)})
    too_busy = {"a": risk(poisson(100), one, "Quiet", residual_frequency=poisson(1)),
                "b": risk(poisson(30_000), one, "Phishing", residual_frequency=poisson(5))}
    with pytest.raises(ValidationError, match=r"30,100 expected events a year before controls.*at most 20,000"
                                              r".*'Phishing' \(30,000\).*loss in a whole year") as e:
        closing.check_size(too_busy)
    assert "trials" not in str(e.value)
    with pytest.raises(ValidationError, match=r"at most 1,000 risks, and there are 1,001\. Combine"):
        closing.check_size({str(i): risk(poisson(1), one) for i in range(1_001)})
    # ordinary simulations still have their own limits
    with pytest.raises(ValidationError, match="fewer trials"):
        risk_model.check_simulation_size({"r": risk(poisson(1_000), one)}, 100_000, True)


def test_a_busy_portfolio_can_be_closed(monkeypatch):
    """10,000 events a year with the real block size would take minutes; the events are what matters."""
    monkeypatch.setattr(closing, "BLOCK_YEARS", 2_000)
    monkeypatch.setattr(closing, "STAGES", (3,))
    monkeypatch.setattr(closing, "CONTROL_BLOCKS", 3)
    monkeypatch.setattr(risk_model, "PIECE_EVENTS", 1_000_000)
    ticks = []
    impact = {"dist": "lognorm_p10_p90", "p10": 100, "p90": 2000}
    out = closing.calculate({"r": risk(poisson(10_000), impact, "Phishing")}, UNITS, [],
                            lambda blocks, what: ticks.append(blocks))
    exact = out["closing"]["control"]["analytic"]["residual"]["total"]
    assert out["residual"]["total"]["p99"] == pytest.approx(exact["p99"], rel=0.01)
    assert len(out["closing"]["control"]["checks"]) == 12  # nothing is left out because it is busy
    assert ticks.count(1) == 12 and ticks.count(0) > 12 * 20  # 20 pieces in each block


# -- blocks ------------------------------------------------------------------------------------------

def test_the_method_is_fixed_and_repeatable(small):
    risks = {"a": risk(poisson(1), LOGNORMAL, "A"), "b": risk(poisson(0.3), LOGNORMAL, "B")}
    first = closing.simulate(risks, UNITS, [("a", "b", 0.5)])
    assert first == closing.simulate(risks, UNITS, [("a", "b", 0.5)])
    # a risk that has not changed has the same figures when another risk is added
    more = closing.simulate({**risks, "c": risk(poisson(1), LOGNORMAL, "C")}, UNITS, [("a", "b", 0.5)])
    rows = [{r["id"]: r for r in report[0]["residual"]["risks"]} for report in (first, more)]
    assert rows[0]["a"] == rows[1]["a"] and rows[0]["b"] == rows[1]["b"]


def test_the_released_method():
    """Changing any of this changes the figures of every period: it needs a new METHOD."""
    assert (closing.METHOD, closing.BLOCK_YEARS, closing.STAGES, closing.TARGET) == \
        ("closing-3", 100_000, (10, 20, 50), 0.01)
    assert (closing.TVAR_TARGET, closing.TVAR_LARGEST, pooled.LEVEL, pooled.K) == (0.1, 0.05, 0.999, 7.0)
    assert (closing.CONTROL_BLOCKS, closing.CONTROL_LEVEL, risk_model.PIECE_EVENTS) == (10, 1e-4, 5_000_000)
    assert (dependence.STRATUM_YEARS, dependence.STRATUM_WIDTH) == (1_000, 0.02)
    assert set(closing.MUST_ACCEPT) == {(b, lv, "p99") for b in ("inherent", "residual") for lv in ("total", "unit")} \
        | {("residual", "total", "p50"), ("residual", "total", "p90")}


def test_figures_are_those_of_all_the_years(small, monkeypatch):
    monkeypatch.setattr(closing, "TARGET", 10.0)
    risks = {"a": risk(poisson(1), LOGNORMAL), "b": risk(poisson(1), LOGNORMAL, residual_frequency=poisson(0.2))}
    reports, _ = closing.simulate(risks, UNITS, [])
    for residual, basis in ((False, "inherent"), (True, "residual")):
        x = np.sort(np.concatenate([risk_model.run_simulation(risks, UNITS, 2_000, seed=s, residual=residual, stratify=False)
                                    .total_losses() for s in (1, 2, 3)]))
        report = reports[basis]
        total = report["total"]
        assert report["blocks"] == 3 and report["n_trials"] == len(x) == 6_000
        for p in closing.PERCENTILES:
            assert total[f"p{p}"] == pytest.approx(x[-(-p * 6_000 // 100) - 1], rel=1e-12)
            r, s = pooled.interval_ranks(p, 6_000, 1 - (1 - pooled.LEVEL) / 3)  # three stages
            assert total["interval"][f"p{p}"] == pytest.approx([x[r - 1], x[s - 1]], rel=1e-12)
        assert total["tvar99"] == pytest.approx(x[-60:].mean(), rel=1e-12)
        assert (total["mean"], total["std"]) == (pytest.approx(x.mean()), pytest.approx(x.std()))
        assert total["max"] == pytest.approx(x[-1]) and total["prob_any_loss"] == pytest.approx(np.mean(x > 0))
        assert report["business_units"][0]["rolled_up"] == total
        for point in report["loss_exceedance_curve"]:
            assert point["prob_exceed"] == pytest.approx(np.mean(x > point["loss"] * (1 + 1e-12)), abs=2e-4)


def test_more_blocks_only_when_they_are_needed(small):
    calm = {"r": risk(poisson(100), {"dist": "fixed", "value": 10.0})}
    reports, uncertain = closing.simulate(calm, UNITS, [])
    assert reports["residual"]["blocks"] == 3 and uncertain == []
    steps = []
    wild = {"r": risk(poisson(100), {"dist": "fixed", "value": 10.0},
                      residual_frequency=poisson(0.1), residual_impact={"dist": "lognorm_p10_p90", "p10": 1e3, "p90": 1e7})}
    reports, uncertain = closing.simulate(wild, UNITS, [], lambda n, what: steps.append(n))
    assert steps.count(0) >= 2 * 16  # signs of life during the blocks as well
    assert reports["inherent"]["blocks"] == reports["residual"]["blocks"] == 8 and sum(steps) == 16
    # about 90.5% of the years have no loss, so P90 is close to a jump as well
    assert {u["id"] for u in uncertain} == {"residual:total:p99", "residual:unit:u:p99", "residual:total:p90"}
    assert all(u["high"] - u["value"] > 0.036 * u["value"] for u in uncertain)


# -- jumps and flat parts: what closing-1 got wrong ---------------------------------------------------------

BIG = {"dist": "fixed", "value": 1e6}
WIDE = {"dist": "lognorm_p10_p90", "p10": 5e5, "p90": 2e6}


def bernoulli(p):
    return {"type": "bernoulli", "p": p}


def closed_total(*specs, seeds=""):
    risks = {f"r{i}{seeds}": risk(f, x, f"R{i}") for i, (f, x) in enumerate(specs)}
    reports, must = closing.simulate(risks, UNITS, [])
    return reports["residual"]["total"], must


@pytest.mark.parametrize("p, figure", [(0.5, "p50"), (0.2, "p80"), (0.1, "p90"), (0.05, "p95"), (0.01, "p99")])
def test_one_fixed_loss_is_never_a_loss_that_cannot_occur(p, figure):
    """In closing-1, P50 was 600,000 with a chance of 50% of 1,000,000, and that was not marked."""
    for seeds in ("", "x", "y"):
        total, must = closed_total((bernoulli(p), BIG), seeds=seeds)
        for f in (*(f"p{q}" for q in closing.PERCENTILES),):
            assert total[f] in (0.0, 1e6) and set(total["interval"][f]) <= {0.0, 1e6}
        assert figure in total["uncertain"] and total["interval"][figure] == [0.0, 1e6]
        assert [f for f in total["uncertain"] if f != figure] == []  # and nothing else is
        assert (figure in ("p50", "p90", "p99")) == any(u["id"] == f"residual:total:{figure}" for u in must)
        assert total["tvar99"] >= total["p99"] * 0.98 and total["tvar99"] == pytest.approx(min(1, p / 0.01) * 1e6, rel=0.02)


@pytest.mark.parametrize("specs, figure, both", [
    ([(bernoulli(0.1), BIG), (poisson(5), {"dist": "fixed", "value": 1000.0})], "p90", (30_000, 999_000)),
    ([(bernoulli(0.1), WIDE)], "p90", (0, 100_000)),
    ([(bernoulli(0.5), WIDE)], "p50", (0, 100_000)),
], ids=["flat part", "lognormal 10%", "lognormal 50%"])
def test_next_to_a_flat_part_the_interval_shows_both_sides(specs, figure, both):
    total, must = closed_total(*specs)
    low, high = total["interval"][figure]
    assert low <= both[0] and high >= both[1] and low <= total[figure] <= high
    assert figure in total["uncertain"] and f"residual:total:{figure}" in {u["id"] for u in must}
    exact = analytic.aggregate(specs).quantile(int(figure[1:]) / 100)
    assert low * 0.99 <= exact <= high * 1.01


@pytest.mark.parametrize("p, certain", [(0.0100, False), (0.0120, True), (0.0080, True)])
def test_a_p99_near_a_jump_is_only_certain_when_it_is_far_enough_away(p, certain):
    total, must = closed_total((bernoulli(p), BIG))
    assert ("p99" not in total["uncertain"]) is certain and (must == []) is certain
    if certain:
        assert total["p99"] == (1e6 if p > 0.01 else 0.0)


def test_identical_blocks_are_no_proof():
    """All blocks exactly alike, with 1.005% of the years with a loss: too close to 1% to be certain."""
    scope = closing._Scope(dependent=False)
    for _ in range(10):
        scope.add(np.where(np.arange(closing.BLOCK_YEARS) < 1_005, 1e6, 0.0))
    figures = scope.figures()
    assert figures["p99"] == 1e6 and figures["interval"]["p99"] == [0.0, 1e6] and "p99" in figures["uncertain"]
    zero = closing._Scope(dependent=False)
    for _ in range(10):
        zero.add(np.where(np.arange(closing.BLOCK_YEARS) < 995, 1e6, 0.0))
    figures = zero.figures()
    assert figures["p99"] == 0 and figures["interval"]["p99"] == [0.0, 1e6] and "p99" in figures["uncertain"]


def test_smooth_losses_are_as_before_within_the_error_and_not_marked():
    total, must = closed_total((poisson(4), LOGNORMAL), (bernoulli(0.3), WIDE))
    exact = analytic.aggregate([(poisson(4), LOGNORMAL), (bernoulli(0.3), WIDE)])
    for p in closing.PERCENTILES:
        low, high = total["interval"][f"p{p}"]
        assert low * 0.995 <= exact.quantile(p / 100) <= high * 1.005
    assert must == [] and "p50" not in total["uncertain"] and "p90" not in total["uncertain"]


def test_losses_and_gains_and_nothing_at_all():
    gains, _ = closed_total((bernoulli(1.0), {"dist": "norm", "params": {"loc": 0.0, "scale": 1e5}}))
    # P50 is at 0: its interval is small, but not compared with 0
    assert gains["interval"]["p50"][0] < 0 < gains["interval"]["p50"][1] and "p50" in gains["uncertain"]
    assert gains["p99"] == pytest.approx(stats.norm(0, 1e5).ppf(0.99), rel=0.01) and "p99" not in gains["uncertain"]
    nothing, must = closed_total((poisson(0), LOGNORMAL))
    assert must == [] and nothing["uncertain"] == []
    assert all(nothing[f] == 0 and nothing["interval"][f] == [0, 0] for f in ("p50", "p90", "p99", "tvar99"))


def test_a_very_heavy_tail_has_an_uncertain_tvar():
    """One year can be most of the tail (infinite variance): the interval itself is not to be trusted."""
    heavy = {"dist": "lomax", "params": {"c": 1.1, "scale": 1e4}}
    total, _ = closed_total((poisson(0.5), heavy))
    assert "tvar99" in total["uncertain"]


def test_risks_and_units_have_their_own_uncertainty():
    """P99 of a single risk was frozen without any check."""
    units = {"u": {"name": "Unit", "parent_id": None}, "v": {"name": "Below", "parent_id": "u"}}
    risks = {"jump": risk(bernoulli(0.01), BIG, "Jump", "v"), "smooth": risk(poisson(5), LOGNORMAL, "Smooth", "u")}
    reports, must = closing.simulate(risks, units, [])
    report = reports["residual"]
    rows = {r["id"]: r for r in report["risks"]}
    assert rows["jump"]["uncertain"] == ["p99"] and rows["smooth"]["uncertain"] == []
    below = next(u for u in report["business_units"] if u["id"] == "v")
    assert below["rolled_up"]["uncertain"] == ["p99"]
    assert {u["id"] for u in must} == {"residual:unit:v:p99", "inherent:unit:v:p99"}
    ids = {u["id"] for u in closing.all_uncertain(reports)}
    assert {"residual:risk:jump:p99", "inherent:risk:jump:p99", "residual:unit:v:p99"} <= ids


def test_only_sums_of_correlated_risks_use_the_blocks():
    units = {"u": {"name": "U", "parent_id": None}, "v": {"name": "V", "parent_id": "u"}, "w": {"name": "W", "parent_id": "u"}}
    risks = {"a": risk(poisson(1), LOGNORMAL, "A", "v"), "b": risk(poisson(1), LOGNORMAL, "B", "w"),
             "c": risk(poisson(1), LOGNORMAL, "C", "w")}
    s = closing.Simulation(risks, units, True, [("a", "b", -0.5), ("a", "missing", 0.5), ("c", "c", 0.5)])
    assert s.total.pool.dependent and s.rolled_up["u"].pool.dependent
    assert not s.rolled_up["v"].pool.dependent and not s.rolled_up["w"].pool.dependent
    assert not any(scope.pool.dependent for scope in s.by_risk.values())


def test_tvar_intervals_contain_the_exact_value(monkeypatch):
    """Approximate, so a 90% interval is only asked to be right in 85% of 300 closings (of 10 x 4,000 years)."""
    monkeypatch.setattr(pooled, "LEVEL", 0.90)
    d, hits = stats.lognorm(s=1.0, scale=1e5), 0
    monkeypatch.setattr(closing, "STAGES", (10,))
    exact = 1e5 * np.exp(0.5) * stats.norm.cdf(1.0 - stats.norm.ppf(0.99)) / 0.01
    for repetition in range(300):
        rng = np.random.default_rng([5, repetition])
        scope = closing._Scope(dependent=False)
        for _ in range(10):
            scope.add(d.rvs(4_000, random_state=rng))
        low, high = scope.interval("tvar99")
        hits += low <= exact <= high
    assert hits / 300 >= 0.85


# -- what the control against the analytic engine cannot check ---------------------------------------------

def test_correlation_against_the_exact_bivariate_normal_copula():
    """
    Two continuous risks with exactly one event a year. The share of years where both are in their
    worst 10% (or 1%) is known for a Gaussian copula: the bivariate normal distribution.
    """
    risks = {k: risk({"type": "bernoulli", "p": 1.0}, LOGNORMAL, k) for k in "ab"}
    for rho in (-0.4, 0.3, 0.8):
        together = {0.1: [], 0.01: []}
        for block in range(10):
            result = risk_model.run_simulation(risks, UNITS, 100_000, seed=block + 1, correlations=[("a", "b", rho)])
            a, b = (result.risk_losses[k] for k in "ab")
            for tail, found in together.items():
                found.append(np.mean((a > np.quantile(a, 1 - tail)) & (b > np.quantile(b, 1 - tail))))
        for tail, found in together.items():
            h = stats.norm.ppf(tail)
            exact = stats.multivariate_normal([0, 0], [[1, rho], [rho, 1]]).cdf([h, h])
            assert np.mean(found) == pytest.approx(exact, abs=4 * np.sqrt(exact / 1e6) + 2e-6), (rho, tail)


def test_driver_variation_against_the_exact_moments():
    """
    A Poisson risk with the rate 5 and fixed losses, whose yearly frequency multiplier M is lognormal
    with the mean 1: Var N = 5 + 25 Var M, and two risks with the same driver have Cov = 5 * 5 * Var M.
    """
    sigma = 0.4
    links = [{"id": "d", "sigma": sigma, "f": 1.0, "i": 0.0}]
    risks = {k: risk(poisson(5), {"dist": "fixed", "value": 1.0}, k, drivers=links) for k in "ab"}
    variance = np.exp(sigma ** 2) - 1
    moments = []
    for block in range(10):
        result = risk_model.run_simulation(risks, UNITS, 100_000, seed=block + 1)
        a, b = (result.risk_losses[k] for k in "ab")
        moments.append([a.mean(), a.var(), np.cov(a, b)[0, 1]])
    found, error = np.mean(moments, axis=0), np.std(moments, axis=0, ddof=1) / 10 ** 0.5
    for value, exact, e in zip(found, (5, 5 + 25 * variance, 25 * variance), error):
        assert abs(value - exact) < 5 * e


def test_the_demo_reaches_the_target_with_the_released_method():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    risks = svc.engine_risks(svc.list_risks())
    units = {u.id: u.to_dict() for u in svc.list_business_units()}
    reports, uncertain = closing.simulate(risks, units, svc.correlation_pairs())
    assert uncertain == [], uncertain
    total = reports["residual"]["total"]
    low, high = total["interval"]["p99"]
    assert low < total["p99"] < high and high - low < 0.072 * total["p99"]
    assert not {"p50", "p90", "p99"} & set(total["uncertain"])
    exact = sum(risk_model.expected_annual_loss(r.get("residual_frequency") or r["frequency"],
                                                risk_model.term_index({"x": r}, True)[0]["x"]) for r in risks.values())
    assert total["mean"] == pytest.approx(exact, rel=0.02)
    assert reports["residual"]["correlation"]["applied"] and len(reports["residual"]["correlation"]["pairs"]) == 3


# -- the control ---------------------------------------------------------------------------------------------

def two_units():
    units = {"top": {"name": "Top", "parent_id": None}, "sub": {"name": "Sub", "parent_id": "top"},
             "empty": {"name": "Empty", "parent_id": None}}
    risks = {"a": risk(poisson(2), LOGNORMAL, "A", "top", residual_frequency=poisson(0.5)),
             "b": risk(poisson(0.4), {"dist": "pert", "min": 1e4, "mode": 5e4, "max": 1e6}, "B", "sub"),
             "c": risk({"type": "bernoulli", "p": 0.3}, {"dist": "fixed", "value": 25_000.0}, "C", "sub")}
    return risks, units


def wrong(monkeypatch, factor, where):
    """Makes one analytic figure wrong."""
    real = analytic.analyse

    def analyse(risks, units, residual=True, **kw):
        report = real(risks, units, residual=residual, **kw)
        where(report, factor, residual)
        return report

    monkeypatch.setattr(closing.analytic, "analyse", analyse)


def test_the_engines_agree_and_the_analytic_figures_are_kept(monkeypatch):
    monkeypatch.setattr(closing, "CONTROL_BLOCKS", 4)
    risks, units = two_units()
    links = [{"id": "d", "sigma": 0.8, "f": 1.5, "i": 1.0}]  # left out of the control
    found = closing.control({k: {**r, "drivers": links} for k, r in risks.items()}, units)
    assert found["years"] == 400_000 and len(found["checks"]) == 2 * 4 * 3
    assert found["level"] == closing.CONTROL_LEVEL / 24
    exact = analytic.analyse(risks, units, residual=True)
    assert found["analytic"]["residual"]["total"]["p99"] == exact["total"]["p99"]
    assert set(found["analytic"]["inherent"]["risks"]) == set(risks)
    assert found["analytic"]["inherent"]["total"]["p99"] > found["analytic"]["residual"]["total"]["p99"]


@pytest.mark.parametrize("figure, factor", [(f, x) for f in ("p50", "p90", "p99") for x in (0.0, 0.87, 1.15)]
                         + [("p90", 0.95), ("p90", 1.05)])
def test_a_wrong_figure_stops_the_closing(monkeypatch, figure, factor):
    """
    5% is not always found. Here the curve is flat around P50 (5% of the amount is 0.5% of the years,
    which the analytic engine allows itself), and for P99 it is close to the limit.
    """
    risks, units = two_units()

    def change(report, f, residual):
        if residual:
            report["total"][figure] *= f

    wrong(monkeypatch, factor, change)
    with pytest.raises(closing.ControlError, match=f"{figure.upper()} of Total \\(after controls\\)") as e:
        closing.control(risks, units)
    assert [(d["basis"], d["level"], d["figure"]) for d in e.value.disagreements] == [("residual", "total", figure)]


def test_a_wrong_unit_before_controls_is_found(monkeypatch):
    monkeypatch.setattr(closing, "CONTROL_BLOCKS", 4)
    risks, units = two_units()

    def change(report, f, residual):
        if not residual:
            next(u for u in report["business_units"] if u["id"] == "sub")["rolled_up"]["p90"] *= f

    wrong(monkeypatch, 0.9, change)
    with pytest.raises(closing.ControlError, match="P90 of Sub \\(before controls\\)"):
        closing.control(risks, units)


def test_a_closing_is_rarely_stopped_by_chance():
    """
    The exact chance of a false alarm, at the worst values the promise allows: summed over all
    possible numbers of years. For one test it must be at most its level, in every case.
    """
    years = 1_000_000
    for tests in (6, 600):
        level = closing.CONTROL_LEVEL / tests
        for percentile in (50, 90, 99):
            tail = 1 - percentile / 100
            low, high = tail * 0.99, tail * 1.01
            chance = 0.0
            for true, worst in ((low, "above"), (high, "over")):
                sd = np.sqrt(years * true * (1 - true))
                # the extreme end of each count (the other end, and the other count, are harmless)
                ends = ((-9, -4) if worst == "above" else (4, 9))
                for k in range(int(years * true + ends[0] * sd), int(years * true + ends[1] * sd)):
                    above, over = (k, 0) if worst == "above" else (years, k)
                    if closing._disagreement(above, over, years, percentile) < level:
                        chance += stats.binom.pmf(k, years, true)
            assert chance <= level * 1.0001


def test_a_percentile_on_a_flat_curve_is_not_a_disagreement():
    """
    The analytic engine only promises the probability (within 1%) where the curve is flat: with a
    chance of exactly 1%, 0 and the whole loss are both right for P99. Beyond that it is wrong.
    """
    years = 10 ** 6
    for p, ok in ((0.00995, True), (0.01, True), (0.01005, True), (0.0115, False)):
        hits = round(p * years)
        # P99 = 0: every year is at least 0, and the years with the loss are above it
        assert (closing._disagreement(years, hits, years, 99) > 1e-6) is ok
    for p, ok in ((0.01005, True), (0.01, True), (0.00995, True), (0.0085, False)):
        hits = round(p * years)  # P99 = the whole loss: no year is above it
        assert (closing._disagreement(hits, 0, years, 99) > 1e-6) is ok


def test_losses_and_gains_agree(monkeypatch):
    monkeypatch.setattr(closing, "CONTROL_BLOCKS", 4)
    risks = {"g": risk(poisson(3), {"dist": "norm", "params": {"loc": 2e4, "scale": 1e5}})}
    assert all(c["p_value"] > 1e-6 for c in closing.control(risks, UNITS)["checks"])


def test_what_the_analytic_engine_cannot_calculate_cannot_be_closed(small):
    risks = {"t": risk(poisson(3), {"dist": "t", "params": {"df": 2.5, "scale": 1000.0}}, "Currency")}
    with pytest.raises(AccuracyError, match="'Currency'"):
        closing.calculate(risks, UNITS, [])


def test_everything_for_a_closing(small, monkeypatch):
    monkeypatch.setattr(closing, "CONTROL_BLOCKS", 2)
    risks, units = two_units()
    steps = []
    out = closing.calculate(risks, units, [("a", "b", 0.5)], lambda n, what: steps.extend([what] * n))
    kept = out["closing"]
    assert kept["method"] == "closing-3" and set(kept["versions"]) == {"python", "numpy", "scipy"}
    assert kept["seeds"] == [1, kept["blocks"]] and kept["control_seeds"] == [1_000_001, 1_000_002]
    assert steps == ["checking against the analytic engine"] * 4 + ["simulating"] * (2 * kept["blocks"])
    assert out["reduction_in_p99"] == out["inherent"]["total"]["p99"] - out["residual"]["total"]["p99"]


def test_a_portfolio_that_is_too_large_stops_before_anything_is_calculated(monkeypatch):
    monkeypatch.setattr(closing.analytic, "analyse", lambda *a, **k: pytest.fail("it was started"))
    with pytest.raises(ValidationError, match="at most 20,000"):
        closing.calculate({"r": risk(poisson(50_000), {"dist": "fixed", "value": 1.0})}, UNITS, [])
