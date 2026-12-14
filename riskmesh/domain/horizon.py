"""
The multi-year horizon's inputs (docs/HORIZON.md): when a threat arrives, how a risk grows, and the
exposure that builds up until a control stops it. This module checks and normalises them and turns an
arrival estimate into the probability of each calendar year; the projection itself uses these.

Nothing here changes the one-year figures. A risk without horizon inputs is the same year repeated.
"""

import math
from statistics import NormalDist
from typing import Any, Dict, List, Optional

MIN_YEAR, MAX_YEAR = 2000, 2200
MAX_HORIZON = 30
Z90 = NormalDist().inv_cdf(0.9)


def _year(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) \
            or not MIN_YEAR <= value <= MAX_YEAR:
        raise ValueError(f"{what} must be a year between {MIN_YEAR} and {MAX_YEAR}.")
    return int(value)


def _number(value: Any, what: str, low: float, high: float, low_open: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or (value <= low if low_open else value < low) or value > high:
        raise ValueError(f"{what} must be a number {'above' if low_open else 'from'} {low:g} and at most {high:g}.")
    return float(value)


# -- the arrival of a threat ----------------------------------------------------------------------------

def check_arrival(arrival: Any, this_year: int) -> Optional[Dict[str, Any]]:
    """
    {"p10": 2032, "p90": 2045, "as_of": 2026, "source": "..."}: the threat has arrived by the end of
    p10 with a 10% chance and by the end of p90 with a 90% chance, as estimated in as_of (default
    this year). The median follows from a lognormal on the years from as_of, like a loss estimate.
    None or {} means no arrival. ValueError says what is wrong.
    """
    if not arrival:
        return None
    if not isinstance(arrival, dict) or not set(arrival) <= {"p10", "p90", "as_of", "source"}:
        raise ValueError("The arrival is given as p10 and p90 (years), and optionally as_of and source.")
    as_of = _year(arrival.get("as_of", this_year), "as_of")
    p10, p90 = _year(arrival.get("p10"), "p10"), _year(arrival.get("p90"), "p90")
    if not as_of <= p10 < p90:
        raise ValueError(f"The arrival's p10 must be from {as_of} (when it was estimated) and before p90.")
    source = arrival.get("source")
    if source is not None and (not isinstance(source, str) or len(source) > 500):
        raise ValueError("The arrival's source must be a text of at most 500 characters.")
    out: Dict[str, Any] = {"p10": p10, "p90": p90, "as_of": as_of}
    if source and source.strip():
        out["source"] = source.strip()
    return out


def _lognormal(arrival: Dict[str, Any]):
    """mu and sigma of the years from as_of until the end of the arrival year."""
    lo = arrival["p10"] - arrival["as_of"] + 1
    hi = arrival["p90"] - arrival["as_of"] + 1
    mu = (math.log(lo) + math.log(hi)) / 2
    return mu, (math.log(hi) - math.log(lo)) / (2 * Z90)


def median_year(arrival: Dict[str, Any]) -> float:
    """The calendar year by whose end the threat has arrived with a 50% chance (fractional)."""
    mu, _ = _lognormal(arrival)
    return arrival["as_of"] - 1 + math.exp(mu)


def arrived_by(arrival: Dict[str, Any], year: int) -> float:
    """The probability that the threat has arrived by the end of a calendar year."""
    mu, sigma = _lognormal(arrival)
    x = year - arrival["as_of"] + 1
    return 0.0 if x <= 0 else NormalDist(mu, sigma).cdf(math.log(x))


def arrival_years(arrival: Dict[str, Any], first: int, years: int) -> Dict[Optional[int], float]:
    """
    The probability that the threat arrives in each year of the horizon first .. first+years-1. What
    falls before the horizon counts in its first year (it has arrived when the horizon starts); what
    falls after it is under the key None (not within the horizon). The values add up to 1.
    """
    out: Dict[Optional[int], float] = {}
    before = arrived_by(arrival, first - 1)
    for k in range(years):
        out[first + k] = arrived_by(arrival, first + k) - (before if k == 0 else arrived_by(arrival, first + k - 1))
    out[first] += before
    out[None] = 1.0 - arrived_by(arrival, first + years - 1)
    return out


# -- a risk's horizon --------------------------------------------------------------------------------------

KEYS = {"path", "growth", "starts_at_arrival", "frequency_after_arrival", "exposure"}
EXPOSURE_KEYS = {"value_per_year", "share_taken", "confidentiality_years"}


def needs_arrival(horizon: Optional[Dict[str, Any]]) -> bool:
    """Whether the horizon depends on the arrival of a threat the risk names."""
    h = horizon or {}
    return bool(h.get("starts_at_arrival") or h.get("frequency_after_arrival") or h.get("exposure"))


def check_risk_horizon(horizon: Any, normalise_frequency=None) -> Optional[Dict[str, Any]]:
    """
    A risk's horizon inputs, checked and normalised; None or {} means none.

    - path: a factor on the frequency for each year of the horizon (missing years repeat the last), or
      growth: a yearly growth rate (0.1 = 10% more events each year).
    - starts_at_arrival: no events before the arrival of the risk's threat.
    - frequency_after_arrival: another frequency (a frequency spec) from the arrival on.
    - exposure: {value_per_year, share_taken, confidentiality_years}: what is exposed each year is lost
      when the threat arrives, while it is still confidential, unless a control has stopped it.
    """
    if not horizon:
        return None
    if not isinstance(horizon, dict) or not set(horizon) <= KEYS:
        raise ValueError(f"The horizon has only these parts: {', '.join(sorted(KEYS))}.")
    out: Dict[str, Any] = {}
    if "path" in horizon and "growth" in horizon:
        raise ValueError("Give either a path or a growth rate, not both.")
    if horizon.get("path") is not None:
        path = horizon["path"]
        if not isinstance(path, list) or not 1 <= len(path) <= MAX_HORIZON:
            raise ValueError(f"The path is a list of 1 to {MAX_HORIZON} factors, one for each year.")
        out["path"] = [_number(x, "Each factor of the path", 0, 100, low_open=False) for x in path]
    if horizon.get("growth") is not None:
        out["growth"] = _number(horizon["growth"], "The growth rate", -1, 2)
    if horizon.get("starts_at_arrival"):
        if not isinstance(horizon["starts_at_arrival"], bool):
            raise ValueError("starts_at_arrival is true or false.")
        out["starts_at_arrival"] = True
    after = horizon.get("frequency_after_arrival")
    if after:
        if normalise_frequency is not None:
            after = normalise_frequency(after)
        out["frequency_after_arrival"] = after
    exposure = horizon.get("exposure")
    if exposure:
        if not isinstance(exposure, dict) or set(exposure) != EXPOSURE_KEYS:
            raise ValueError("The exposure has value_per_year, share_taken and confidentiality_years.")
        out["exposure"] = {
            "value_per_year": _number(exposure["value_per_year"], "value_per_year", 0, 1e13),
            "share_taken": _number(exposure["share_taken"], "share_taken", 0, 1),
            "confidentiality_years": _number(exposure["confidentiality_years"], "confidentiality_years", 0, 100),
        }
        if out.get("starts_at_arrival") or out.get("frequency_after_arrival"):
            raise ValueError("A risk with exposure loses it when the threat arrives; it has no other events "
                             "tied to the arrival.")
    return out or None


def frequency_factor(horizon: Optional[Dict[str, Any]], k: int) -> float:
    """The factor on the frequency in year k of the horizon (0 = the first year)."""
    h = horizon or {}
    if h.get("path"):
        path: List[float] = h["path"]
        return path[min(k, len(path) - 1)]
    if h.get("growth") is not None:
        return (1 + h["growth"]) ** k
    return 1.0


# -- a control over time -----------------------------------------------------------------------------------

def check_control(from_year: Any, stops_exposure: Any, confidentiality_years: Any) -> Dict[str, Any]:
    """A control's horizon fields, checked: the year it works from, and what it does to exposure."""
    out: Dict[str, Any] = {"horizon_from_year": None if from_year is None else _year(from_year, "horizon_from_year"),
                           "stops_exposure": False, "exposure_confidentiality_years": None}
    if not isinstance(stops_exposure, bool):
        raise ValueError("stops_exposure is true or false.")
    out["stops_exposure"] = stops_exposure
    if confidentiality_years is not None:
        out["exposure_confidentiality_years"] = _number(confidentiality_years, "exposure_confidentiality_years",
                                                        0, 100)
    return out
