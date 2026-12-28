"""
What the history of the KRIs says of what comes: the trend, a forecast, whether incidents follow a KRI, and unusual
months. The methods and what they have to prove first are in domain/forecast.py. Read only: nothing is stored, no
level of a driver is changed and no figure depends on it.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple

from ..domain import audit
from ..domain import forecast as fc
from ..domain import kri as k
from ..domain.changes import changes
from ..domain.models import Driver, DriverEffect, Incident, Kri, KriReading, RiskEvent
from .core import ServiceCore

MONTHS = 120    # how far back
METHOD_NAMES = {"simple": "Stays where it is", "drift": "Keeps its pace", "smoothing": "Weighted average",
                "linear": "Linear regression", "forest": "Random forest", "boosting": "Gradient boosting"}


def short_number(v: float) -> str:
    return "0" if abs(v) < 5e-3 else f"{v:.2g}" if abs(v) < 1 else f"{v:.3g}" if abs(v) < 100 else f"{v:.0f}"


class KriOutlook(ServiceCore):
    """Mixin for RiskService (uses the KRIs' data)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _kri_data(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]: ...
        def kri_unknown(self, vulnerabilities: List[Dict[str, Any]]) -> Callable[[Kri, str], Optional[str]]: ...
        def get_kri(self, kri_id: str) -> Kri: ...
        def list_kris(self) -> List[Kri]: ...
        def list_kri_readings(self, kri_id: str) -> List[KriReading]: ...

    def _kri_points(self, x: Kri, day: str) -> Dict[int, float]:
        """
        The KRI by month number. One measured by hand: the last reading of each month that has one, never carried on
        to a month without. A computed one: at the end of each full month since its data began.
        """
        if x.metric == "manual":
            return {fc.month_number(r.date): float(r.value) for r in self.list_kri_readings(x.id) if r.date <= day}
        vulns, findings = self._kri_data()
        of_findings = "finding" in x.metric
        began = min((v["found_at"] for v in findings), default=None) if of_findings else \
            min((v["entered_at"] for v in vulns), default=None)      # before the first scan only the slow ones are known
        if began is None or began > day:
            return {}
        last = fc.last_full_month(day)
        unknown = self.kri_unknown(vulns)
        out = {}
        for d in k.month_ends(day, MONTHS):
            m = fc.month_number(d)
            if m > last or d < began or unknown(x, d):
                continue
            value = k.metric_value(x.metric, x.params, d, vulns, findings)
            if value is not None:
                out[m] = float(value)
        return out

    def _kri_events(self, x: Kri) -> Tuple[Dict[int, int], Optional[int], str]:
        """The incidents by month, when recording them began, and which ones: of the risks the KRI's driver drives."""
        driven: Optional[Set[str]] = None
        about = "all incidents"
        if x.driver_id:
            driven = {e.risk_id for e in self.repo.list(DriverEffect, driver_id=x.driver_id)}
            driver = self.repo.get(Driver, x.driver_id)
            about = f"incidents of the risks that '{driver.name}' drives" if driver else about
        # the same incident can be in both registers: counted once
        seen = {(e.date[:10], e.name.strip().casefold(), e.risk_id) for e in self.repo.list(RiskEvent)
                if e.event_type == "INCIDENT"}
        known = {(d, name) for d, name, _ in seen}
        seen |= {(i.detected_at[:10], i.title.strip().casefold(), i.risk_id or "") for i in self.repo.list(Incident)
                 if (i.detected_at[:10], i.title.strip().casefold()) not in known}
        counts: Dict[int, int] = {}
        for day, _, rid in seen:
            if driven is None or rid in driven:
                counts[fc.month_number(day)] = counts.get(fc.month_number(day), 0) + 1
        return counts, min((fc.month_number(d) for d, _, _ in seen), default=None), about

    def kri_outlook(self, kri_id: str, as_of: Optional[str] = None) -> Dict[str, Any]:
        """
        One KRI's trend, forecast, months out of line, and whether incidents follow it. `methods` says how every
        method did on this KRI's own past; `said` is the result in sentences.
        """
        from .memo import MEMO
        day = (as_of or date.today().isoformat())[:10]
        self._date(day, "as_of")
        x = self.get_kri(kri_id)
        points = self._kri_points(x, day)
        events, recorded_from, about = self._kri_events(x)
        last = fc.last_full_month(day)
        used, before_gap = fc.since_gap(points)
        months, values, step, filled = fc.even_series(used)
        real = fc.measured(used, months, step)
        least = 0.0 if values and min(values) >= 0 else None
        most = 100.0 if x.unit == "%" and values and max(values) <= 100 else None

        def calculate() -> Dict[str, Any]:
            out = fc.forecast(values, step, x.green, x.red, x.higher_is_better, least, most, real)
            follows = (fc.follows(points, {m: n for m, n in events.items() if m <= last}, recorded_from, last)
                       if recorded_from is not None and step == 1 else None)
            return {"trend": fc.trend(values, step, real), "forecast": out, "events": follows, "changes": changes(values),
                    "unusual": found_unusual(values, months, real)}
        # the store is in the key, as for the other figures: no workspace can tell what another has calculated
        found = MEMO.get(audit.sha256({
            "store": id(self.repo), "kind": "kri_outlook", "version": fc.VERSION, "points": sorted(points.items()),
            "events": sorted(events.items()), "from": recorded_from, "last": last,
            "limits": [x.green, x.red, x.higher_is_better, least, most]}), calculate)
        history = [{"month": fc.month_name(m), "value": v} for m, v in zip(months, values, strict=True)]
        for p in found["forecast"]["points"]:
            p["month"] = fc.month_name(months[-1] + p["months_ahead"])
        if found["events"] is not None:
            found["events"]["about"] = about
        out = {"id": x.id, "name": x.name, "unit": x.unit, "green": x.green, "red": x.red,
               "higher_is_better": x.higher_is_better, "as_of": day, "step_months": step, "filled": filled,
               "before_gap": before_gap,
               "history": history, "trend": found["trend"], "forecast": found["forecast"], "events": found["events"],
               "unusual": [fc.month_name(m) for m in found["unusual"]],
               "changes": [{"month": fc.month_name(months[c["at"]]), "earliest": fc.month_name(months[c["earliest"]]),
                            "latest": fc.month_name(months[c["latest"]]), "before": c["before"], "after": c["after"],
                            "chance": c["chance"]} for c in found["changes"]],
               "months_old": last - months[-1] if months else None}
        out["said"] = sentences(out)
        return out

    def unusual_kri_months(self, as_of: Optional[str] = None) -> Dict[str, Any]:
        """The months where the KRIs together were unlike the others (an isolation forest over all of them)."""
        from .memo import MEMO
        day = (as_of or date.today().isoformat())[:10]
        self._date(day, "as_of")
        kris = self.list_kris()
        series = {x.id: self._kri_points(x, day) for x in kris}
        series = {i: p for i, p in series.items() if len(p) >= fc.UNUSUAL_MONTHS}   # a short one would hide the others
        out = MEMO.get(audit.sha256({"store": id(self.repo), "kind": "unusual_kri_months", "version": fc.VERSION,
                                     "series": {i: sorted(p.items()) for i, p in series.items()}}),
                       lambda: fc.unusual_months(series))
        names = {x.id: x.name for x in kris}
        out["kris"] = [names[i] for i in out["kris"]]
        for f in out["found"]:
            f["kris"] = [names[i] for i in f["kris"]]
        if not out["enough"]:
            out["said"] = [f"Unusual months are looked for with at least {out['needs_kris']} KRIs that vary and "
                           f"{out['needs_months']} months they all have."]
        elif not out["found"]:
            out["said"] = [f"No month stands out over the {out['months']} months the KRIs have in common."]
        else:
            out["said"] = [f"{f['month']} stands out: the combination of {', '.join(f['kris']) or 'the KRIs'} is unlike "
                           "the other months." for f in out["found"]]
        return out


def found_unusual(values: List[float], months: List[int], real: List[bool]) -> List[int]:
    """The months whose own measurement is out of line; a filled-in one cannot be."""
    return [m for i, m in enumerate(months) if real[i] and i in set(fc.unusual_values(values))]


def sentences(o: Dict[str, Any], number: Callable[[float], str] = short_number) -> List[str]:
    """The outlook in sentences, the uncertain ones saying so. `number`: how a number is written."""
    f, t, e = o["forecast"], o["trend"], o["events"]
    gap = ([f"{o['before_gap']} measurements before a long gap are not used."] if o.get("before_gap") else [])
    if not f["enough"]:
        if not f["varies"]:
            return [f"It has been the same in all {f['has']} measurements. How much it can move is not known, so there is no "
                    "forecast.", *gap]
        if f.get("apart"):
            return ["Too few measurements follow each other for a forecast.", *gap]
        return [f"There are {f['has']} measurements. A trend and a forecast need at least {f['needs']}.", *gap]
    out = []
    if t["clear"]:
        size = sorted((abs(t["low"]), abs(t["high"])))
        out.append(f"{'Rises' if t['a_month'] > 0 else 'Falls'} by {number(abs(t['a_month']))} a month "
                   f"(90% interval {number(size[0])} to {number(size[1])}).")
        if f["has"] < 24:
            out.append(f"With {f['has']} measurements a trend can still be chance.")
    else:
        out.append(f"{'Has risen' if t['a_month'] > 0 else 'Has fallen'} by about {number(abs(t['a_month']))} a month, but "
                   f"that can be chance: the 90% interval is {number(t['low'])} to {number(t['high'])}."
                   if t["a_month"] else "No trend.")
    p = f["points"][-1]
    out.append(f"In {p['months_ahead']} months about {number(p['value'])}, with 80% probability between "
               f"{number(p['low'])} and {number(p['high'])}.")
    if p["chance_red"] is not None:
        out.append(f"The chance that it is red then is {p['chance_red']:.0%}.")
    if f["red_in_months"]:
        out.append(f"If it goes on like this, it turns red in about {f['red_in_months']} months.")
    if f["chosen"] == "simple":
        out.append("No method has been clearly closer than the simple guess, that it stays where it is. That is the forecast.")
    else:
        row = next(m for m in f["methods"] if m["method"] == f["chosen"])
        out.append(f"The forecast is by {METHOD_NAMES[f['chosen']]}: {row['gain']:.0%} closer than the simple guess in "
                   f"{row['trials']} trials on this KRI's own past.")
    for c in o["changes"]:
        out.append(f"It changed level about {c['month']} (between {c['earliest']} and {c['latest']}): from about "
                   f"{number(c['before'])} to about {number(c['after'])}. What happened then?")
    if o["unusual"]:
        out.append(f"Out of line with the rest: {', '.join(o['unusual'])}.")
    if e is not None:
        if not e["enough"]:
            out.append(f"Whether incidents follow it cannot be said yet: {e['events']} incidents over {e['months']} months, "
                       f"and it takes {e['needs_events']} over {e['needs_months']}.")
        elif e["follows"]:
            out.append(f"Incidents follow it: a rise of {number(e['a_step'])} goes with {number(e['ratio'])} times as many the "
                       f"month after (95% interval {number(e['low'])} to {number(e['high'])}). It need not be the cause.")
        elif e["season"]:
            out.append("Incidents and the KRI go up and down together, but both follow the time of year, and that can be all "
                       "there is to it.")
        else:
            out.append(f"No clear sign that incidents follow it ({e['events']} incidents over {e['months']} months).")
    if o["filled"]:
        out.append(f"{o['filled']} missing measurements were filled in between their neighbours. They do not count as "
                   "measurements.")
    out += gap
    if o["months_old"] is not None and o["months_old"] > o["step_months"]:
        out.append(f"The latest measurement is {o['months_old']} months old, and the forecast counts from it.")
    return out
