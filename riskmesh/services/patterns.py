"""
What the registers say when they are looked at as a whole: how long vulnerabilities and findings stay open
(domain/survival.py), and how often something happens at each supplier or unit when they share what is known
(domain/sharing.py). Nothing is stored, and no figure of the risk model depends on it.
"""

import math
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from ..domain import calibration as cal
from ..domain import kri as k
from ..domain import sharing
from ..domain import survival as sv
from ..domain.errors import ValidationError
from ..domain.models import SEVERITIES, BusinessUnit, Finding, Observation, Supplier, Vulnerability
from .core import ServiceCore

KINDS = ("vulnerabilities", "findings")
RECENT = 182        # days: those found since then against those before
AT_START = 5        # so many found on the very first day are a backlog, and older than they look


class Patterns(ServiceCore):

    # -- how long they stay open ----------------------------------------------------------------------------

    if TYPE_CHECKING:  # members of other service areas this one uses
        def scanned_since(self) -> Optional[str]: ...
        def seen_from(self, v: Vulnerability, since: Optional[str]) -> str: ...

    def _open_times(self, kind: str, today: str) -> Tuple[List[Tuple[str, str, sv.Item]], int, int]:
        """
        (severity, found, (days, closed, days open when first seen)) of each; how many could not be used; and how many
        were closed before anybody had seen them open, or on that day.
        """
        out: List[Tuple[str, str, sv.Item]] = []
        unusable = unseen = 0
        since = self.scanned_since() if kind == "vulnerabilities" else None
        rows: Sequence[Any] = self.repo.list(Vulnerability) if kind == "vulnerabilities" else self.repo.list(Finding)
        for e in rows:
            seen = None
            if kind == "vulnerabilities":
                seen = self.seen_from(e, since)
                found, closed = e.first_found, e.status == "FIXED"
                end = e.fixed_at if closed else e.last_found      # nobody has seen it open after the last scan
            else:
                found, closed = e.found_at, e.status == "CLOSED"
                end = e.closed_at if closed else e.accepted_on if e.status == "ACCEPTED" else today
            if not end or end[:10] < found[:10] or found[:10] > today:
                unusable += 1
                continue
            item = (float(k.days_between(found[:10], end[:10])), closed,
                    float(max(k.days_between(found[:10], seen[:10]), 0)) if seen else 0.0)
            if not sv.usable(item):
                unseen += 1
                continue
            out.append((e.severity, found[:10], item))
        return out, unusable, unseen

    def time_to_close(self, kind: str = "vulnerabilities", days: Sequence[float] = sv.DAYS,
                      today: Optional[str] = None) -> Dict[str, Any]:
        """
        How large a share of the vulnerabilities or findings is closed within some days, with those still open
        counted for as long as they have been open: in all, by severity, and those found in the last half year
        against those before. A vulnerability that was already open at the first scan that reported it counts from
        that scan on: those that were closed before it are not known. An accepted finding counts as open until it was accepted, and is then followed no more.
        """
        if kind not in KINDS:
            raise ValidationError(f"kind must be one of {', '.join(KINDS)}.")
        days = sorted({float(d) for d in days})
        if not days or not all(math.isfinite(d) for d in days) or days[0] <= 0 or days[-1] > 3650 or len(days) > 10:
            raise ValidationError("days: 1 to 10 numbers of days, each above 0 and at most 3650.")
        today = (today or date.today().isoformat())[:10]
        self._date(today, "today")
        items, unusable, unseen = self._open_times(kind, today)
        groups = [{"name": "All", **sv.summary([i for _, _, i in items], days)}]
        groups += [{"name": s, **sv.summary(own, days)} for s in SEVERITIES
                   if (own := [i for sev, _, i in items if sev == s])]
        new, old = ([i for _, found, i in items if (k.days_between(found, today) <= RECENT) == recent]
                    for recent in (True, False))
        lately: Dict[str, Any] = {"days": RECENT, "new": sv.summary(new, days), "earlier": sv.summary(old, days),
                                  "chance": None, "faster": None}
        if lately["new"]["enough"] and lately["earlier"]["enough"]:
            # on each day only those followed that long count, of both: the test says which is the faster as well
            lately["chance"], lately["faster"] = sv.compare(new, old)
        first = min((found for _, found, _ in items), default=None)
        backlog = sum(1 for _, found, _ in items if found == first)
        out: Dict[str, Any] = {"kind": kind, "as_of": today, "days": days, "groups": groups, "lately": lately,
                               "unusable": unusable, "unseen": unseen,
                               "late": sum(1 for _, _, i in items if len(i) > 2 and i[2] > 0), "backlog": backlog if backlog >= AT_START else 0, "first": first}
        out["said"] = self._said_of_times(out)
        return out

    @staticmethod
    def _said_of_times(o: Dict[str, Any]) -> List[str]:
        every, late = o["groups"][0], o["lately"]
        if not every["enough"]:
            return [f"There are {every['items']}. It takes at least {every['needs']} to say how long they stay open."]
        out = []
        if every["median"] is not None:
            out.append(f"Half of them are closed within {every['median']:.0f} days.")
        else:
            out.append("Less than half of them are known to be closed, so there is no median.")
        if every["open"] and every["closed_average"] is not None:
            out.append(f"The {every['items'] - every['open']} that are closed took {every['closed_average']:.0f} days on "
                       f"average, but {every['open']} are still open and count here for as long as they have been.")
        if late["chance"] is not None and late["chance"] < 0.05 and late["faster"] is not None:
            out.append(f"Those found in the last {late['days']} days are closed {'faster' if late['faster'] else 'slower'} "
                       "than the earlier ones, by more than chance.")
        elif late["chance"] is not None:
            out.append(f"No clear difference between those found in the last {late['days']} days and the earlier ones.")
        if o["late"]:
            out.append(f"{o['late']} were already open at the first scan that showed them. They count from that scan on, "
                       "because those that were closed before it are not known.")
        if o["unseen"]:
            out.append(f"{o['unseen']} are left out: they were closed no later than the first scan that showed them.")
        if o["backlog"] and not o["late"]:
            out.append(f"{o['backlog']} were found on the first day, {o['first']}. They may be older than that, and then "
                       "they took longer than it says.")
        if o["unusable"]:
            out.append(f"{o['unusable']} are left out, because their dates are missing or do not fit together.")
        return out

    # -- sharing what is known between those that resemble each other ----------------------------------------

    def compare_rates(self, by: str = "supplier", category: Optional[str] = None, since: Optional[str] = None,
                      today: Optional[str] = None) -> Dict[str, Any]:
        """
        How often something happens at each supplier (or unit) a year: its own observations, drawn towards what is
        seen at the others the less it has been followed. Those without any observation count too. A supplier is
        followed from its contract's start, if that is later. since: when recording began; else the first observation,
        whose day only marks the start and is not counted (as in calibrate_risk).
        """
        if by not in ("supplier", "unit"):
            raise ValidationError("by must be 'supplier' or 'unit'.")
        today = (today or date.today().isoformat())[:10]
        self._date(today, "today")
        if since:
            self._date(since, "since")
        field = "supplier_id" if by == "supplier" else "business_unit_id"
        seen = [o for o in self.repo.list(Observation) if getattr(o, field) and o.date <= today
                and (not category or o.category.lower() == category.strip().lower())]
        start = since[:10] if since else min((o.date for o in seen), default=None)
        units = self.repo.list(BusinessUnit)
        parents = {u.parent_id for u in units}
        at = {getattr(o, field) for o in seen}
        members: List[Tuple[str, str, Optional[str], Optional[str]]] = (
            [(s.id, s.name, s.contract_start, s.contract_end) for s in self.repo.list(Supplier)] if by == "supplier" else
            # a unit above others is only one of them when something was observed at itself
            [(u.id, u.name, None, u.closed_on) for u in units if u.id not in parents or u.id in at])
        groups, names, marked, sizes = [], {}, 0, []
        for ident, name, begins, ends in members:
            if start is None:
                break
            a, b = max(start, (begins or start)[:10]), min(today, (ends or today)[:10])
            if b <= a:
                continue
            own = [o for o in seen if getattr(o, field) == ident and a <= o.date <= b]
            first = 0 if since else sum(o.count for o in own if o.date == start)
            marked += first
            sizes += [o.count for o in own if since or o.date != start]
            names[ident] = name
            groups.append((ident, sum(o.count for o in own) - first, cal.years_between(a, b)))
        at_once = sharing.lump(sizes)
        out = sharing.shared_rates(groups, at_once)
        for r in out["rows"]:
            r["id"], r["name"] = r["name"], names[r["name"]]
            r["others"] = sharing.as_benchmark([g for g in groups if g[0] != r["id"]], r["years"], at_once)
        out.update(by=by, category=category, since=start, since_inferred=not since and start is not None,
                   not_counted_at_start=marked, as_of=today)
        out["said"] = self._said_of_rates(out)
        return out

    @staticmethod
    def _said_of_rates(o: Dict[str, Any]) -> List[str]:
        if not o["enough"]:
            return [f"There are {o['groups']} with {o['events']} events. It takes at least {o['needs_groups']} with "
                    f"{o['needs_events']} events in all to compare them."]
        low, high = o["new"]["interval"]
        out = [f"A new one, of which nothing is known, can be expected to have {o['new']['rate']:.2g} events a year "
               f"(90% interval {low:.2g} to {high:.2g})."]
        out.append("They really differ: more than chance can explain." if o["chance"] < 0.05 else
                   "What they differ by can be chance.")
        out.append("One that reports less than the others looks better than it is.")
        if o["at_once"] > 1.05:
            out.append("Several cases in one record count as fewer than as many on their own, as they came together.")
        if o["since_inferred"]:
            out.append(f"Recording is taken to start with the first event, on {o['since']}, whose day is not counted. State "
                       "when it began for sound figures.")
        return out
