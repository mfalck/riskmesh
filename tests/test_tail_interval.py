"""How uncertain the P99 of a fitted tail is, and how many losses above the threshold it takes to use the tail."""

import math

import numpy as np
import pytest
from scipy import stats

from riskmesh import bootstrap
from riskmesh.config import Settings, load_settings
from riskmesh.domain import calibration
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import AuditEntry
from riskmesh.presentation.cli import _print_tail_fit
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

BODY = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000}
GPD = stats.genpareto(0.3, scale=40_000)


def losses(n, seed=1, dist=GPD):
    return [float(x) for x in dist.rvs(n, random_state=np.random.default_rng(seed))]


def with_losses(svc, n, seed=1):
    risk = svc.create_risk(svc.create_business_unit("Group").id, "Claims", {"type": "poisson", "rate": 20.0}, BODY)
    for i, loss in enumerate(losses(n, seed)):
        svc.create_observation(f"2025-{1 + i % 12:02d}-{1 + i % 28:02d}", "claims", risk_id=risk.id, loss=loss + 5_000)
    return risk


# -- the interval -----------------------------------------------------------------------------------------------------

def test_the_ends_are_where_the_likelihood_says():
    """Each end is the P99 whose best tail is just within chi2(1)/2 of the best of all, worked out another way."""
    from scipy.optimize import minimize
    x = np.sort(losses(200, 4))
    n, k = 200, 40
    u, excess = x[n - k - 1], x[n - k:] - x[n - k - 1]

    def loglik(p99, xi, share):
        if not 0.011 < share < 0.9 or abs(xi) < 1e-7:
            return -math.inf
        sigma = xi * (p99 - u) / ((0.01 / share) ** -xi - 1)
        inside = 1 + xi * excess / sigma
        if sigma <= 0 or inside.min() <= 0:
            return -math.inf
        return (-k * math.log(sigma) - (1 + 1 / xi) * np.log(inside).sum()
                + k * math.log(share) + (n - k) * math.log(1 - share))

    def profile(p99):
        return max(-minimize(lambda v: min(-loglik(p99, *v), 1e12), (xi, k / n), method="Nelder-Mead",
                             options={"xatol": 1e-7, "fatol": 1e-8, "maxiter": 2000}).fun for xi in (0.05, 0.3, 0.7))

    low, high = calibration.p99_interval(excess, u, n)
    best = max(profile(p) for p in np.geomspace(low, high, 25))
    for end in (low, high):
        assert best - profile(end) == pytest.approx(stats.chi2(1).ppf(0.90) / 2, abs=0.06)


@pytest.mark.parametrize("true", [GPD, stats.lognorm(1.0, scale=20_000)])
def test_nine_in_ten_intervals_hold_the_true_p99(true):
    """With 100 losses above the threshold. 400 samples: between 85% and 95% is what chance leaves of 90%, and of the 88%
    that the method had in 288 other samples."""
    hits = 0
    for seed in range(400):
        x = np.sort(losses(500, 1000 + seed, true))
        low, high = calibration.p99_interval(x[400:] - x[399], x[399], 500)
        hits += low <= true.ppf(0.99) <= high
    assert 0.85 <= hits / 400 <= 0.95


def test_it_is_the_same_each_time_and_follows_the_scale():
    x = losses(150)
    a, b = (calibration.fit_tail(BODY, x)["tail_uncertainty"] for _ in range(2))
    assert a == b
    big = calibration.fit_tail(BODY, [1e6 * v for v in x])["tail_uncertainty"]
    assert (big["p99_low"], big["p99_high"]) == pytest.approx((1e6 * a["p99_low"], 1e6 * a["p99_high"]), rel=1e-6)


def test_fewer_losses_give_a_wider_interval():
    wide, narrow = (calibration.fit_tail(BODY, losses(n))["tail_uncertainty"] for n in (60, 3_000))
    assert wide["p99_high"] / wide["p99_low"] > 2 * narrow["p99_high"] / narrow["p99_low"]


@pytest.mark.parametrize("x", [
    [1_000.0] * 60 + [2_000.0] * 20,                          # rounded losses, all the same above the threshold
    [float(v) for v in range(1, 201)],                         # evenly spread: a tail that ends
    [float(v) for v in (np.random.default_rng(5).pareto(0.4, 200) + 1) * 1_000],   # so heavy that it has no mean
])
def test_awkward_losses_give_an_interval_or_no_upper_end(x):
    t = calibration.fit_tail(BODY, x)
    if t["status"] == "fitted":
        spread = t["tail_uncertainty"]
        assert spread["p99_low"] >= t["threshold"]
        assert spread["p99_high"] is None or (math.isfinite(spread["p99_high"]) and spread["p99_high"] >= spread["p99_low"])


# -- how many losses it takes -----------------------------------------------------------------------------------------

def test_below_the_limit_the_tail_is_shown_but_not_suggested():
    t = calibration.fit_tail(BODY, losses(120))
    u = t["tail_uncertainty"]
    assert t["status"] == "fitted" and t["exceedances"] == 24 and t["suggested"] is None
    assert u["status"] == "thin_gpd" and u["n_exceedances"] == 24 and u["min_exceedances"] == 30
    assert u["p99_low"] < t["gpd"]["p99"] < u["p99_high"] and "24" in u["warning"] and "30" in u["warning"]
    assert u["warning"] in t["warnings"]


def test_at_the_limit_it_is_suggested():
    t = calibration.fit_tail(BODY, losses(150))
    assert t["exceedances"] == 30 and t["suggested"]["dist"] == "spliced"
    assert t["tail_uncertainty"]["status"] == "empirical_gpd" and t["tail_uncertainty"]["warning"] is None


def test_a_lower_limit_is_followed_and_said():
    t = calibration.fit_tail(BODY, losses(120), min_exceedances=20)
    assert t["suggested"] and t["tail_uncertainty"]["status"] == "thin_gpd"
    assert "set to 20" in t["tail_uncertainty"]["warning"]
    assert calibration.fit_tail(BODY, losses(150), min_exceedances=40)["suggested"] is None


def test_too_few_above_cannot_be_applied(svc):
    risk = with_losses(svc, 120)
    with pytest.raises(ValidationError, match=r"24 .*30"):
        svc.apply_calibration(risk.id, tail=True)
    svc.tail_min_exceedances = 20
    assert svc.apply_calibration(risk.id, tail=True).impact["dist"] == "spliced"


# -- a tail in use ----------------------------------------------------------------------------------------------------

def thin(svc):
    return [w for w in svc.run_analysis("compare")["checks"]["warnings"] if w["kind"] == "thin_tail"]


def test_an_analysis_says_when_a_tail_in_use_rests_on_few_losses(svc):
    risk = with_losses(svc, 120)
    svc.tail_min_exceedances = 20
    svc.apply_calibration(risk.id, frequency=False, tail=True)
    assert thin(svc)[0]["risks"] == ["Claims"] and "24" in thin(svc)[0]["text"]
    svc.keep_estimate(risk.id, "Looked at again")
    assert thin(svc)


def test_a_tail_on_enough_losses_is_not_mentioned(svc):
    risk = with_losses(svc, 150)
    svc.apply_calibration(risk.id, frequency=False, tail=True)
    assert thin(svc) == []
    svc.tail_min_exceedances = 40        # a stricter limit set later
    assert len(thin(svc)) == 1


def test_a_tail_applied_by_an_earlier_version_is_judged_by_its_events(svc):
    risk = with_losses(svc, 120)
    svc.tail_min_exceedances = 20
    risk = svc.apply_calibration(risk.id, frequency=False, tail=True)
    review = {**risk.calibration_review}
    review["priors"] = {f: {k: v for k, v in p.items() if k != "tail"} for f, p in review["priors"].items()}
    svc.update_risk(risk.id, calibration_review=review)
    assert len(thin(svc)) == 1


# -- the setting ------------------------------------------------------------------------------------------------------

def load(tmp_path, text):
    path = tmp_path / "riskmesh.toml"
    path.write_text(text, encoding="utf-8")
    return load_settings(str(path))


def test_the_limit_is_a_setting(tmp_path):
    assert load(tmp_path, "").tail_min_exceedances == 30
    assert load(tmp_path, "[calibration]\ntail_min_exceedances = 45\n").tail_min_exceedances == 45


@pytest.mark.parametrize("value", ["9", "0", "-1", "true", "12.5", '"30"'])
def test_a_limit_that_makes_no_sense_is_refused(tmp_path, value):
    with pytest.raises(ValueError, match="tail_min_exceedances"):
        load(tmp_path, f"[calibration]\ntail_min_exceedances = {value}\n")


def test_a_changed_limit_is_in_the_audit_log(tmp_path):
    settings = load(tmp_path, '[storage]\nbackend = "json"\njson_path = "data.json"\n[calibration]\ntail_min_exceedances = 45\n')
    svc = bootstrap.make_service(settings)
    assert svc.tail_min_exceedances == 45
    svc.create_business_unit("Group")
    noted = svc.repo.list(AuditEntry, action="SETTINGS")[-1]
    assert noted.changes["settings"][1]["calibration"] == {"tail_min_exceedances": 45}


# -- shown ------------------------------------------------------------------------------------------------------------

def test_the_command_line_shows_it(capsys):
    _print_tail_fit(calibration.fit_tail(BODY, losses(120)))
    out = capsys.readouterr().out
    assert "90% interval" in out and "Warning: P99 rests on 24" in out and "--apply --tail" not in out


def test_the_desktop_lines_are_in_danish():
    pytest.importorskip("PySide6")
    from riskmesh.gui import i18n
    from riskmesh.gui.pages import tail_fit_lines
    before = i18n.language()
    i18n.set_language("da")
    try:
        for n, limit in ((120, 30), (120, 20), (150, 30)):
            for line in tail_fit_lines(calibration.fit_tail(BODY, losses(n), min_exceedances=limit)):
                assert i18n.tr_lines(line) != line and not i18n.missing(line.strip()), line
    finally:
        i18n.set_language(before)


def test_defaults_without_a_configuration():
    assert RiskService(MemoryRepository()).tail_min_exceedances == 30 == Settings().tail_min_exceedances
    assert calibration.TAIL_ENOUGH == 30 and calibration.TAIL_MIN_EXCEEDANCES == 10
