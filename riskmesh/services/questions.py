"""
Five questions that the registers and the risk model can answer together: what it takes to break a limit, which supplier
takes most down with it, which vulnerabilities will not be fixed in time, what one event says about the others, and whose
estimates should weigh most. Nothing is stored, and no figure of the risk model depends on any of it.
"""

import re
from datetime import date
from itertools import combinations
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from ..domain import causes, cooke, late, network, reverse_stress
from ..domain import kri as k
from ..domain.errors import ValidationError
from ..domain.models import Asset, Customer, Risk, Service, Supplier, Vulnerability
from .core import ServiceCore
from .drivers import Drivers

if TYPE_CHECKING:
    from ..domain.risk_model import SimulationResult
    from .dependencies import _Index

STRESS_YEARS = 100_000
MAX_PAIRS = 20_000
SEVERITY_LEVEL = {"INFO": 0.0, "LOW": 1.0, "MEDIUM": 2.0, "HIGH": 3.0, "CRITICAL": 4.0}

EXPERT_COLUMNS: Dict[str, Sequence[str]] = {
    "expert": ("expert", "name", "ekspert", "navn"),
    "question": ("question", "item", "spørgsmål"),
    "low": ("low", "5%", "lav"),
    "middle": ("middle", "50%", "median", "midt"),
    "high": ("high", "95%", "høj"),
    "answer": ("answer", "known answer", "realization", "svar", "kendt svar"),
    "scale": ("scale", "skala"),
}
EXPERT_TEMPLATE = """expert;question;low;middle;high;answer;scale
Expert A;How many employees reported a phishing mail last year?;50;120;300;95;log
Expert B;How many employees reported a phishing mail last year?;10;80;200;;log
Expert A;Hours of outage if the main supplier fails (what we want to know);4;12;72;;log
Expert B;Hours of outage if the main supplier fails (what we want to know);8;24;96;;log
"""


class Questions(ServiceCore):

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _scoped_risks(self, unit_id: Optional[str]) -> List[Risk]: ...
        def appetites_for(self, unit_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
        def simulate(self, n_trials: int = 50_000, seed: Optional[int] = 42, residual: bool = True,
                     unit_id: Optional[str] = None) -> SimulationResult: ...
        def _remembered(self, kind: str, params: Dict[str, Any], unit_id: Optional[str],
                        calculate: Callable[[], Any]) -> Any: ...
        def _graph(self) -> Dict[str, Any]: ...
        def _dependency_index(self) -> _Index: ...
        def _firm(self, index: _Index, start: str, g: Dict[str, Any]) -> Set[str]: ...
        def _service_ids_hit_by(self, supplier_ids: Any, g: Dict[str, Any]) -> Dict[str, int]: ...
        @staticmethod
        def _chain(supplier_ids: Any, suppliers: Dict[str, Supplier]) -> Dict[str, int]: ...
        @staticmethod
        def _redundancy_groups(service: Service) -> List[List[str]]: ...
        def scanned_since(self) -> Optional[str]: ...
        def seen_from(self, v: Vulnerability, since: Optional[str]) -> str: ...
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def list_drivers(self) -> List[Any]: ...
        def list_correlations(self, risk_id: Optional[str] = None) -> List[Any]: ...

    # -- what would it take to break the limit ----------------------------------------------------------------

    def _limit(self, unit_id: Optional[str]) -> Tuple[Optional[float], Optional[float], Optional[str]]:
        """(loss, accepted chance, name) of the largest loss an appetite for exactly this part speaks of."""
        points = [(p["loss"], p["probability"], a["name"]) for a in self.appetites_for(unit_id)
                  if a["business_unit_id"] == unit_id for p in a["points"]]
        return max(points, key=lambda p: (p[0], -p[1])) if points else (None, None, None)

    def reverse_stress_test(self, limit: Optional[float] = None, chance: Optional[float] = None,
                            unit_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Which years cost `limit` or more, and what it takes before that happens in more than `chance` of the years
        (see domain/reverse_stress.py). Without a limit: the largest loss of the organisation's (or unit's) own
        appetite, with the chance accepted there. After controls and before insurance, in 100,000 simulated years.
        """
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        name = None
        if limit is None:
            limit, accepted, name = self._limit(unit_id)
            if limit is None:
                raise ValidationError("Give a limit: the loss a year that must not be reached. There is no appetite to "
                                      "take it from.")
            chance = accepted if chance is None else chance
        chance = 0.01 if chance is None else chance
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not 0 < limit < 1e18:
            raise ValidationError("The limit must be an amount above 0.")
        if isinstance(chance, bool) or not isinstance(chance, (int, float)) or not 0.0005 <= chance <= 0.5:
            raise ValidationError("The accepted chance must be from 0.0005 (0.05%) to 0.5.")
        top, accepted_chance = float(limit), float(chance)

        def calculate() -> Dict[str, Any]:
            result = self.simulate(STRESS_YEARS, 42, True, unit_id)
            out = reverse_stress.analyse(result.risk_losses, top, accepted_chance)
            names = {rid: r["name"] for rid, r in result.risks.items()}
            for r in out["risks"]:
                r["name"] = names[r["id"]]
            for s in out["stories"]:
                s["risks"] = [names[i] for i in s["risk_ids"]]
            out.update(limit=top, chance=accepted_chance, exceeded=out["chance_a_year"] > accepted_chance)
            out["said"] = self._said_of_stress(out)
            out["note"] = ("After controls and before insurance. It can only find ways that a risk describes: ask as well "
                           "what could break the limit that is not in the register.")
            return out
        found = self._remembered("reverse_stress", {"limit": top, "chance": accepted_chance}, unit_id, calculate)
        return {**found, "appetite": name}

    @staticmethod
    def _said_of_stress(o: Dict[str, Any]) -> List[str]:
        if not o["broken"]:
            out = [f"The limit is reached in none of {o['years']:,} simulated years."]
        else:
            out = [f"The limit is reached in {o['chance_a_year']:.2%} of the years, about every "
                   f"{1 / o['chance_a_year']:,.0f} years."]
            if o["alone"] is not None and not o["few"]:
                out.append(f"In {o['alone']:.0%} of those years one risk is enough on its own. In the others it takes "
                           "several together.")
        if o["few"] and o["broken"]:
            out.append(f"Only {o['broken']} of the simulated years reach it, so how it happens is uncertain.")
        if o["exceeded"]:
            out.append(f"That is more often than the {o['chance']:.2%} that is accepted.")
        elif o["factor"] is None:
            out.append("No loss that is only larger than estimated would reach it as often as is accepted.")
        else:
            out.append(f"All losses would have to be {o['factor']:.1f} times as large as estimated before it is reached "
                       f"in {o['chance']:.2%} of the years.")
        return out

    # -- which supplier takes most down with it ---------------------------------------------------------------

    def weak_links(self) -> Dict[str, Any]:
        """
        What each supplier, subcontractor and asset takes down when it fails, counted through the registered links and
        with working backups taken into account; the pairs that only take a service down together; and the places that
        most ways from a failure to a customer pass through (betweenness, see domain/network.py).
        """
        index, g = self._dependency_index(), self._graph()
        of = {cls: {i for i, e in index.items.items() if isinstance(e, cls)} for cls in (Supplier, Asset, Service, Customer)}
        services = of[Service]
        critical = {i for i in services if g["services"][i].criticality == "CRITICAL"}
        rows: List[Dict[str, Any]] = []
        for i in sorted(of[Supplier] | of[Asset]):
            reached = self._firm(index, i, g) - {i}
            down = reached & services
            direct = set(index.onward.get(i, ())) & services
            touched = set(self._walk_ids(index.onward, i)) & services
            rows.append({"id": i, "kind": index.items[i].kind, "name": index.name(i), "services": len(down),
                         "through_others": len(down - direct), "critical_services": len(down & critical),
                         "customers": len(reached & of[Customer]), "backed_up": len(touched - down),
                         "share_of_services": len(down) / len(services) if services else 0.0,
                         "hidden": bool(down) and not direct,
                         "service_names": sorted(index.name(s) for s in down)})
        rows.sort(key=lambda r: (-r["services"], -r["critical_services"], -r["customers"], r["name"].lower(), r["id"]))
        found, complete = self._pairs(g)
        inside = set().union(*of.values())
        links = {a: [b for b in to if b in inside] for a, to in index.onward.items() if a in inside}
        ends = of[Customer] or services
        share = network.betweenness(links, of[Supplier] | of[Asset], ends)
        between = [{"id": i, "kind": index.items[i].kind, "name": index.name(i), "share": s}
                   for i, s in sorted(share.items(), key=lambda x: (-x[1], index.name(x[0]).lower())) if s > 1e-12]
        out = {"rows": rows, "pairs": found, "pairs_complete": complete, "between": between[:20],
               "services": len(services), "customers": len(of[Customer]),
               "without_supplier": sorted(index.name(s) for s in services
                                          if not (set(index.back.get(s, ())) & (of[Supplier] | of[Asset])))}
        out["said"] = self._said_of_links(out)
        return out

    @staticmethod
    def _walk_ids(links: Dict[str, Dict[str, str]], start: str) -> Set[str]:
        seen, waiting = {start}, [start]
        while waiting:
            for other in links.get(waiting.pop(), ()):
                if other not in seen:
                    seen.add(other)
                    waiting.append(other)
        return seen - {start}

    def _pairs(self, g: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
        """Two suppliers that take a service down together, and neither alone; and whether every pair was tried."""
        found: Set[Tuple[str, str]] = set()
        for service in g["services"].values():
            for group in self._redundancy_groups(service):
                behind = [set(self._chain([s], g["suppliers"])) for s in group]
                for a, b in combinations(behind, 2):
                    found.update((min(x, y), max(x, y)) for x in a for y in b if x != y)
        alone = {s: set(self._service_ids_hit_by([s], g)) for s in {one for pair in found for one in pair}}
        out: List[Dict[str, Any]] = []
        for one, other in sorted(found)[:MAX_PAIRS]:
            both = set(self._service_ids_hit_by([one, other], g)) - alone[one] - alone[other]
            if both:
                out.append({"ids": [one, other], "names": [g["suppliers"][one].name, g["suppliers"][other].name],
                            "services": len(both),
                            "critical_services": sum(g["services"][s].criticality == "CRITICAL" for s in both),
                            "service_names": sorted(g["services"][s].name for s in both)})
        out.sort(key=lambda p: (-p["services"], -p["critical_services"], p["names"]))
        return out, len(found) <= MAX_PAIRS

    @staticmethod
    def _said_of_links(o: Dict[str, Any]) -> List[str]:
        if not o["services"]:
            return ["There are no services, so nothing is known to depend on a supplier."]
        first = o["rows"][0] if o["rows"] and o["rows"][0]["services"] else None
        if first is None:
            return ["No single supplier or asset takes a service down, as the links are registered."]
        out = [f"{first['name']} takes most down: {first['services']} of {o['services']} services."]
        hidden = [r["name"] for r in o["rows"] if r["hidden"]]
        if hidden:
            out.append(f"Not a direct supplier to any service, but takes some down through others: {_names(hidden)}.")
        if o["pairs"]:
            out.append("One pair of suppliers takes a service down only when both fail." if len(o["pairs"]) == 1 else
                       f"{len(o['pairs'])} pairs of suppliers take a service down only when both fail.")
        if o["without_supplier"]:
            out.append(f"No supplier or asset is registered for {_names(o['without_supplier'])}. That looks safer than "
                       "it may be.")
        return out

    # -- which vulnerabilities will not be fixed in time ------------------------------------------------------

    def late_vulnerabilities(self, days: int = 30, limit: int = 100) -> Dict[str, Any]:
        """
        The open vulnerabilities that will probably not be fixed within `days` of the scan that first showed them, by a
        logistic regression on the organisation's own scans; only when it has done better on its own past than the share
        late at each severity (see domain/late.py). Else the shares, and what is missing.
        """
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 365:
            raise ValidationError("days must be a whole number from 1 to 365.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10_000:
            raise ValidationError("limit must be a whole number from 1 to 10,000.")
        since = self.scanned_since()
        rows, by_key = [], {}
        for v in self.repo.list(Vulnerability):
            seen = self.seen_from(v, since)[:10]
            end = (v.fixed_at if v.status == "FIXED" else v.last_found) or ""
            if not end or end[:10] < seen:      # fixed before anybody had seen it, or without a date
                continue
            by_key[v.key] = v
            rows.append({"key": v.key, "host": v.host, "same": v.plugin_id or v.cve or v.title,
                         "severity": SEVERITY_LEVEL.get(v.severity, 0.0), "seen": date.fromisoformat(seen).toordinal(),
                         "end": date.fromisoformat(end[:10]).toordinal(), "fixed": v.status == "FIXED"})
        now = max((r["end"] for r in rows), default=0)
        out = late.analyse(rows, days, now)
        settled = [r for r in rows if now - r["seen"] > days and (r["fixed"] or r["end"] - r["seen"] > days)]
        shares = []
        for name, level in sorted(SEVERITY_LEVEL.items(), key=lambda x: -x[1]):
            own = [r["end"] - r["seen"] > days for r in settled if r["severity"] == level]
            if own:
                shares.append({"severity": name, "known": len(own), "late": sum(own), "share": sum(own) / len(own)})
        out["open_total"] = len(out["open"])
        out["open"] = [{**o, "host": v.host, "title": v.title, "severity": v.severity, "first_seen": self.seen_from(v, since)[:10]}
                       for o in out["open"][:limit] for v in [by_key[o["key"]]]]
        out.update(days=days, shares=shares, as_of=date.fromordinal(now).isoformat() if rows else None)
        out["said"] = self._said_of_late(out)
        return out

    @staticmethod
    def _said_of_late(o: Dict[str, Any]) -> List[str]:
        out = []
        if o["known"]:
            out.append(f"{o['late']} of the {o['known']} whose outcome is known were not fixed within {o['days']} days "
                       f"({o['late'] / o['known']:.0%}).")
        if not o["enough"]:
            out.append(f"Too little to foretell single ones from: it takes {o['needs']} with a known outcome, "
                       f"{o['needs_each']} of them late and {o['needs_each']} in time, found on {o['needs_days']} different "
                       f"days. There are {o['known']}, {o['late']} and {o['known'] - o['late']}, on {o['days_found']} days.")
        elif o["error"] is None:
            out.append("There is enough in all, but too little of it early on to test a forecast on, so none is given.")
        elif not o["better"]:
            out.append("The regression has not clearly done better on your own past than the share late at each severity, so "
                       "it is not used.")
        else:
            out.append(f"On your own past the regression missed by less than the share late at each severity (squared error "
                       f"{o['error']:.3f} against {o['error_simple']:.3f}, on {o['tested']}).")
            likely = sum(1 for v in o["open"] if v["chance"] >= 0.5)
            out.append(f"{o['open_total']} are open and not late yet. {likely} of those listed will more likely than not be "
                       "late.")
        return out

    # -- what one event says about the others -----------------------------------------------------------------

    def common_causes(self, happened: Optional[List[str]] = None, not_happened: Optional[List[str]] = None,
                      bad_years: Optional[List[str]] = None, good_years: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        The drivers and their risks as a Bayesian network: how often several risks happen in the same year, and, given the
        risks that happened (or did not) this year and the drivers known to have a bad or good one, how likely the others
        are (see domain/causes.py). Only drivers whose level varies from year to year connect the risks.
        """
        seen: Dict[str, str] = {}
        years: Dict[str, str] = {}
        for into, ids, value in ((seen, happened, "HAPPENED"), (seen, not_happened, "NOT_HAPPENED"),
                                 (years, bad_years, "BAD"), (years, good_years, "GOOD")):
            for i in ids or []:
                if into.get(i, value) != value:
                    raise ValidationError("The same risk or driver cannot be both.")
                into[i] = value
        risks = self._scoped_risks(None)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        drivers = {d.id: d for d in self.list_drivers()}
        specs = self.engine_risks(risks)
        model = {rid: {"frequency": r.get("residual_frequency") or r["frequency"], "mean": Drivers._eal(r),
                       "links": [link for link in r.get("drivers") or [] if link["sigma"] > 0]}
                 for rid, r in specs.items()}
        for d in years:
            if d in drivers and not any(link["id"] == d for r in model.values() for link in r["links"]):
                raise ValidationError(f"{drivers[d].name} does not vary from year to year, or drives no risk.")
        try:
            out = causes.analyse(model, seen, years)
        except ValueError as e:
            raise ValidationError(f"{str(e)[0].upper()}{str(e)[1:]}.") from e
        names = {r.id: r.name for r in risks}
        for r in out["risks"]:
            r["name"], r["driver_names"] = names[r["id"]], [drivers[d].name for d in r["drivers"]]
        for d in out["drivers"]:
            d["name"] = drivers[d["id"]].name
        out["risks"].sort(key=lambda r: (r["seen"] is None, -((r["after"] or 0) / r["before"] if r["before"] else 0),
                                         -r["loss_before"], r["name"].lower()))
        out["drivers"].sort(key=lambda d: (-d["after"], d["name"].lower()))
        linked = {d["id"] for d in out["drivers"]}
        out["steady_drivers"] = sorted(d.name for d in drivers.values() if d.id not in linked)
        out["correlations_left_out"] = len(self.list_correlations())
        out["said"] = self._said_of_causes(out)
        out["note"] = ("It follows from how strongly you said each driver pulls, not from data. What is seen says how likely "
                       "the causes are; it does not prove one.")
        return out

    @staticmethod
    def _said_of_causes(o: Dict[str, Any]) -> List[str]:
        if not o["drivers"]:
            return ["No driver varies from year to year, so nothing connects the risks. Set the 1-in-10 bad year of a "
                    "driver, and which risks it drives."]
        out = []
        for t in o["together"]:
            out.append(f"{t['risks']} or more risks happen in the same year with {t['chance']:.1%} chance, against "
                       f"{t['independent']:.1%} if nothing connected them.")
        if o["chance_of_what_was_seen"] is not None:
            up = [r for r in o["risks"] if r["after"] is not None and r["after"] > r["before"] * 1.05]
            out.append(f"Given what was seen, these are more likely than usual: {_names([r['name'] for r in up])}." if up else
                       "What was seen makes no other risk clearly more likely.")
        if o["thin"]:
            out.append("Hardly any of the drawn years fit what was seen, so these figures are uncertain.")
        elif o["sampled"]:
            out.append("Many drivers are connected, so the figures are from 100,000 drawn years.")
        if o["steady_drivers"]:
            out.append(f"Left out, as they do not vary or drive no risk: {', '.join(o['steady_drivers'])}.")
        if o["correlations_left_out"]:
            out.append(f"{o['correlations_left_out']} correlations between risks are not part of it.")
        return out

    # -- whose estimates should weigh most --------------------------------------------------------------------

    @staticmethod
    def expert_template() -> str:
        return EXPERT_TEMPLATE

    def expert_weights(self, content: bytes, filename: str = "experts.csv") -> Dict[str, Any]:
        """
        Weighs experts by how well their ranges held on questions with a known answer (Cooke's classical model, see
        domain/cooke.py), and combines their answers to the others. A CSV or .xlsx with a row per expert and question:
        expert, question, low (5%), middle (50%), high (95%), answer (where known) and scale (linear or log).
        """
        try:
            table = k.read_table(content, filename)
            start, col = k.find_columns(table, EXPERT_COLUMNS, ("expert", "question", "low", "middle", "high", "answer"))
        except ValueError as e:
            raise ValidationError(f"The file cannot be used: {e}.") from e
        errors: List[str] = []
        given: Dict[Tuple[str, str], List[float]] = {}
        experts: Dict[str, None] = {}
        questions: Dict[str, Dict[str, Any]] = {}
        for n, row in enumerate(table[start + 1:], start + 2):
            cells = {c: row[i] if i < len(row) else None for c, i in col.items()}
            text = {c: str(v).strip() if v is not None else "" for c, v in cells.items()}
            if not any(text.values()):
                continue
            if not text["expert"] or not text["question"]:
                errors.append(f"Row {n}: the expert or the question is missing.")
                continue
            numbers = [_plain_number(cells[c]) for c in ("low", "middle", "high")]
            answer = _plain_number(cells["answer"]) if text["answer"] else None
            if None in numbers or (text["answer"] and answer is None):
                errors.append(f"Row {n}: a value is not a plain number. Write 1250 or 0.5, without thousands separators.")
                continue
            values = [float(v) for v in numbers if v is not None]
            if not values[0] < values[1] < values[2]:
                errors.append(f"Row {n}: low, middle and high must rise.")
                continue
            scale = text.get("scale", "").lower()
            if scale not in ("", "linear", "log", "lineær"):
                errors.append(f"Row {n}: the scale must be linear or log.")
                continue
            q = questions.setdefault(text["question"], {"answers": set(), "scales": set()})
            if answer is not None:
                q["answers"].add(answer)
            if scale:
                q["scales"].add("log" if scale == "log" else "linear")
            experts.setdefault(text["expert"])
            if (text["expert"], text["question"]) in given:
                errors.append(f"Row {n}: {text['expert']} has already answered that question.")
            given[text["expert"], text["question"]] = values
        for name, q in questions.items():
            if len(q["answers"]) > 1 or len(q["scales"]) > 1:
                errors.append(f"'{name}' has more than one answer or scale.")
            elif "log" in q["scales"] and min([*q["answers"], *(v[0] for (_, x), v in given.items() if x == name)]) <= 0:
                errors.append(f"'{name}' is on a log scale, so every value must be above 0.")
            missing = [e for e in experts if (e, name) not in given]
            if missing:
                errors.append(f"'{name}' is not answered by {', '.join(missing)}. All must answer the same questions.")
        if errors:
            raise ValidationError(" ".join(errors[:10]) + (f" And {len(errors) - 10} more." if len(errors) > 10 else ""))
        if len(experts) > cooke.MAX_EXPERTS or len(questions) > cooke.MAX_QUESTIONS:
            raise ValidationError(f"At most {cooke.MAX_EXPERTS} experts and {cooke.MAX_QUESTIONS} questions.")
        known = sum(1 for q in questions.values() if q["answers"])
        if len(experts) < 2 or known < cooke.NEEDS:
            raise ValidationError(f"It takes at least 2 experts and {cooke.NEEDS} questions with a known answer. There are "
                                  f"{len(experts)} and {known}.")
        names, asked = list(experts), list(questions)
        out = cooke.analyse(names, np.array([[given[e, q] for q in asked] for e in names]),
                            np.array([next(iter(questions[q]["answers"]), np.nan) for q in asked]),
                            np.array(["log" in questions[q]["scales"] for q in asked]))
        out["questions"] = [{"question": q, "answer": next(iter(questions[q]["answers"]), None), "combined": c, "even": e}
                            for q, c, e in zip(asked, out.pop("combined"), out.pop("even"))]
        out["experts"].sort(key=lambda e: (-e["weight"], -e["calibration"], e["name"].lower()))
        out["said"] = self._said_of_experts(out)
        return out

    @staticmethod
    def _said_of_experts(o: Dict[str, Any]) -> List[str]:
        rows, n = o["experts"], o["known"]
        used = [e for e in rows if e["weight"] > 0]
        out = [f"{used[0]['name']} weighs most ({used[0]['weight']:.0%}): the answer was within the range in "
               f"{used[0]['within']} of {n}, and 9 in 10 is right."]
        if len(used) < len(rows):
            out.append(f"{len(rows) - len(used)} of {len(rows)} weigh nothing, because the others do better without them. "
                       "That is about the ranges they gave here, not about what they know.")
        if o["score"]["calibration"] < 0.05:
            out.append("Even weighed together their ranges do not hold. Do not use the combined answers as they are.")
        out.append("Weighing them does better than counting them equally, also on questions left out when the weights were "
                   "found." if o["score_left_out"]["score"] > o["score_even"]["score"] else
                   "On questions left out when the weights were found, counting them equally does as well or better: use that.")
        return out


def _names(names: Sequence[str]) -> str:
    """The first few, and dots when there are more."""
    return ", ".join(names[:5]) + (" ..." if len(names) > 5 else "")


def _plain_number(raw: Any) -> Optional[float]:
    """A number as it stands. None for "1.000", which is one or a thousand depending on who wrote it."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str) and re.fullmatch(r"\s*[-+]?[1-9]\d{0,2}([.,]\d{3})+\s*", raw):
        return None
    value = k._number(raw)
    return value if value is not None and np.isfinite(value) and abs(value) < 1e18 else None
