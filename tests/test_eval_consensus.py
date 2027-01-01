"""Experts who agree or not, weights that must earn their place, and the rules that call for a person."""
import math

import numpy as np
import pytest
from eval_makers import AS_OF, read

from mesh_erm_eval.contracts import CalibrationAnswer, SmeRating, Source, key
from mesh_erm_eval.erm.graph_contagion import build
from mesh_erm_eval.eval import guardrails, historical_robust
from mesh_erm_eval.eval import sme_consensus as sme

SRC = Source("f", "0", "s", 1)
NAN = math.nan
SME = ["Risiko", "Ekspert", "Mål", "Lav", "Sandsynlig", "Høj", "Valuta", "Dato"]


def rating(expert, likely, measure="frequency", low=None, high=None, risk="R1"):
    return SmeRating(risk, expert, measure, likely, SRC, low, high)


def test_krippendorff_against_the_published_example():
    """Krippendorff (2011), 'Computing Krippendorff's Alpha-Reliability', section E: interval data, alpha 0.849."""
    table = [[1, 2, 3, 3, 2, 1, 4, 1, 2, NAN, NAN, NAN], [1, 2, 3, 3, 2, 2, 4, 1, 2, 5, NAN, 3],
             [NAN, 3, 3, 3, 2, 3, 4, 2, 2, 5, 1, NAN], [1, 2, 3, 3, 2, 4, 4, 1, 2, 5, 1, NAN]]
    assert sme.krippendorff(np.array(table)) == pytest.approx(0.849, abs=5e-4)


def test_agreement_that_cannot_be_measured_is_not_given_a_figure():
    assert sme.krippendorff(np.array([[1.0, 2, 3]])) is None
    assert sme.krippendorff(np.array([[3.0, 3, 3], [3, 3, 3]])) is None
    assert sme.kendall(np.array([[1.0, 2], [1, 2]])) is None and sme.kendall(np.array([[1.0, 2, NAN], [1, 2, 3]])) is None


def test_kendall():
    assert sme.kendall(np.array([[1.0, 2, 3, 4], [10, 20, 30, 40]]))["w"] == pytest.approx(1)
    assert sme.kendall(np.array([[1.0, 2, 3], [3, 2, 1]]))["w"] == pytest.approx(0)
    # with ties, W and the mean of Spearman's rho: rho = (m W - 1) / (m - 1)
    from scipy.stats import spearmanr
    x = np.array([[1.0, 2, 2, 4, 5], [2, 1, 3, 3, 5], [1, 1, 4, 3, 2]])
    rho = np.mean([spearmanr(x[a], x[b])[0] for a, b in ((0, 1), (0, 2), (1, 2))])
    assert (3 * sme.kendall(x)["w"] - 1) / 2 == pytest.approx(rho, abs=0.02)


def test_huber_is_the_mean_without_and_near_the_middle_with_an_outlier():
    assert sme.huber([1, 2, 3, 4, 5]) == pytest.approx(3)
    assert 2.5 < sme.huber([1, 2, 3, 4, 1000]) < 4
    assert sme.huber([2, 2, 2, 9]) == 2


def test_one_far_out_expert_does_not_move_the_combined_estimate():
    some = [rating("a", 1, low=.5, high=2), rating("b", 1.2, low=.5, high=2), rating("c", 100, low=50, high=200)]
    median, _ = sme.combine(some, "median", None)
    assert median["likely"] == pytest.approx(1.2)
    spread = sme.disagreement(some)
    assert spread["far"] and spread["apart"] == pytest.approx(100) and ["a", "c"] in spread["disjoint"]


def answers(sure, wide, n=14):
    """Two experts: `sure` misses with narrow ranges, `wide` holds."""
    rng = np.random.default_rng(3)
    out = []
    for q in range(n):
        x = 50 + float(rng.normal(0, 10))
        out += [CalibrationAnswer(sure, f"q{q}", x + 20, x + 21, x + 22, x, SRC),
                CalibrationAnswer(wide, f"q{q}", x - 12 - q % 3, x + (4 if q % 2 else -4), x + 15, x, SRC)]
    return out


def test_weights_go_to_the_expert_whose_ranges_hold():
    found = sme.expert_weights(answers("Ane", "Bo"))
    assert found["weights"] and found["weights"]["bo"] > 0.95
    value, used = sme.combine([rating("Ane", 1), rating("Bo", 9)], "calibrated", found["weights"])
    assert used == "calibrated" and value["likely"] > 8


def test_weights_fall_back_to_equal_with_the_reason():
    few = sme.expert_weights(answers("Ane", "Bo", 5))
    assert few["weights"] is None and "10 questions" in few["why"]
    value, used = sme.combine([rating("Ane", 1), rating("Bo", 9)], "calibrated", None)
    assert used == "equal" and value["likely"] == pytest.approx(3)     # the geometric mean
    assert sme.combine([rating("Ane", 1), rating("Cy", 9)], "calibrated", {"ane": 1.0})[1] == "equal"


def case(score=2, extra=(), overrides=(), links=(["Fjordby Drift", "R1", "leverandør", "risiko"],), until="2027-06-30"):
    return read({
        "Risici": [["ID", "Navn", "Enhed"], ["R1", "Driftsstop", "Kundedrift"]],
        "SME": [SME, ["R1", "Ane", "score", None, score, None, None, "2026-11-01"],
                ["R1", "Bo", "score", None, 4, None, None, "2026-11-02"], *extra],
        "Fund": [["ID", "Vedrører", "Alvor", "Status"], ["F-1", "Fjordby Drift", "høj", "åben"],
                 ["F-2", "Et andet sted", "høj", "åben"]],
        "Erklæringer": [["Leverandør", "Titel", "Gyldig til", "Udeladt", "CUEC", "CUEC fulgt op"],
                        ["Fjordby Drift", "ISAE 3402", until, "Backup", "Gennemgå adgange; Log", "nej"]],
        "Links": [["Fra", "Til", "Fra type", "Til type"], *links],
        "Overrides": [["Rule", "Subject", "Reason", "Approved by", "Valid until"], *overrides],
        "Tab": [["Enhed", "Dato", "Beløb", "Valuta", "Risiko"], ["Kundedrift", "2026-02-01", 5e6, "DKK", "R1"]],
    })


def flags(data):
    past, g = historical_robust.evaluate(data), build(data)
    found = sme.evaluate(data, past, g)
    return {f["rule"]: f for f in guardrails.check(data, found, past, g)}, found


def test_a_low_score_despite_what_lies_behind_the_risk():
    found, _ = flags(case(until="2026-06-30"))
    assert {"LOW_DESPITE_FINDING", "LOW_DESPITE_CARVE_OUT", "LOW_DESPITE_CUEC", "LOW_DESPITE_EXPIRED_PROOF"} <= set(found)
    f = found["LOW_DESPITE_FINDING"]
    assert f["needs_review"] and "rated low by Ane" in f["facts"][0] and "F-1" in f["facts"][1] and len(f["facts"]) == 2
    assert "ran out 2026-06-30" in found["LOW_DESPITE_EXPIRED_PROOF"]["facts"][1]


def test_no_flag_when_the_risk_is_rated_high_or_nothing_is_linked():
    assert not any(r.startswith("LOW") for r in flags(case(score=4))[0])
    assert not any(r.startswith("LOW") for r in flags(case(links=()))[0])


def test_a_risk_without_a_level_is_flagged_too():
    data = case(extra=[["R2", "Ane", "frekvens", .1, .5, 2, None, "2026-11-01"]],
                links=(["Fjordby Drift", "R2", "leverandør", "risiko"],))
    assert "no expert has given a level" in flags(data)[0]["LOW_DESPITE_FINDING"]["facts"][0]


def test_far_apart_experts_and_losses_above_the_estimate():
    extra = [["R1", "Ane", "tab", 1e4, 5e4, 1e5, "DKK", "2026-11-01"], ["R1", "Bo", "tab", 5e5, 1e6, 2e6, "DKK", "2026-11-01"]]
    found, _ = flags(case(extra=extra))
    assert "no overlap: Ane and Bo" in found["EXPERTS_FAR_APART"]["facts"][1] or "no overlap" in str(found["EXPERTS_FAR_APART"])
    assert found["LOSS_ABOVE_ESTIMATE"]["needs_review"]


@pytest.mark.parametrize("approver, until, review, refused", [
    ("Direktør Dam", "2027-03-01", False, None), ("ane", "2027-03-01", True, "rated"), ("Direktør Dam", "2026-12-01", True, "ran out")])
def test_overrides(approver, until, review, refused):
    data = case(overrides=[["LOW_DESPITE_FINDING", "r1", "Rettes i januar", approver, until]])
    f = flags(data)[0]["LOW_DESPITE_FINDING"]
    assert f["needs_review"] is review and (refused in f["override"]["refused"] if refused else f["override"]["refused"] is None)
    assert flags(data)[0]["LOW_DESPITE_CARVE_OUT"]["needs_review"]       # an answer is for one rule only


def test_an_override_that_answers_nothing_is_said():
    data = case(overrides=[["LOW_DESPITE_FINDNG", "R1", "x", "Dam", "2027-03-01"], ["NOT_RATED", "R1", "x", "Dam", "2027-03-01"]])
    past, g = historical_robust.evaluate(data), build(data)
    found = guardrails.check(data, sme.evaluate(data, past, g), past, g)
    assert [t.split(": ")[1] for t in guardrails.unused_overrides(data, found)] == ["there is no such rule", "there is no such flag now"]


def test_an_override_without_a_reason_is_not_read():
    data = case(overrides=[["LOW_DESPITE_FINDING", "R1", None, "Dam", "2027-03-01"]])
    assert not data.records["overrides"] and flags(data)[0]["LOW_DESPITE_FINDING"]["needs_review"]


def test_what_an_estimate_rests_on_is_never_one_figure():
    b = flags(case())[1]["risks"][0]["basis"]
    assert {k: b[k]["state"] for k in ("freshness", "coverage", "carve_outs", "spread")} == {
        "freshness": "ok", "coverage": "unknown", "carve_outs": "weak", "spread": "weak"}
    assert b["weakest"] == ["carve_outs", "spread"]


def test_a_risk_nobody_rated():
    data = read({"Risici": [["ID", "Navn"], ["R9", "Glemt"]]})
    assert flags(data)[0]["NOT_RATED"]["subject"] == "R9" and key(" R9 ") == "r9" and AS_OF.year == 2026
