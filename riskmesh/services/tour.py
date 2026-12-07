"""
The guided tour of the demo data: what to look at, and where. The steps are worked out from the data
as it is, so they name the unit, risk, finding or supplier that shows each point, and a step whose
point the data does not show (e.g. in the small demo, which has no history) is left out.

Each step: {"id", "title", "text", "where" (in words), "web" (the web app's path), "gui" (the desktop
app's page, or None where it has none)}.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, cast

from ..domain.models import Control, Incident, OrgEvent, Risk, Service, Supplier
from .core import ServiceCore

TOUR_TRIALS = 20_000  # enough to see which appetite is exceeded, quick even for the large demo


class Tour(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        from ..domain.models import DatasetInfo

        def dataset_info(self) -> Optional[DatasetInfo]: ...
        def demo_notice(self) -> Optional[str]: ...
        def list_findings(self, status: Optional[str] = None, source_type: Optional[str] = None,
                          control_id: Optional[str] = None) -> List[Any]: ...
        def kri_overview(self, as_of: Optional[str] = None, months: int = 12) -> Dict[str, Any]: ...
        def list_periods(self) -> List[Any]: ...
        def list_appetites(self) -> List[Any]: ...

    def demo_tour(self) -> List[Dict[str, Any]]:
        """The steps of the guided tour; empty for real data (the tour is about the invented examples)."""
        info = self.dataset_info()
        if not (info and info.demo):
            return []
        steps: List[Dict[str, Any]] = [_step(
            "demo", "This is demo data",
            f"{self.demo_notice()}. Every page and report says so. Explore freely: it is kept in a workspace of "
            "its own, and loading it again starts over.",
            "Overview", "/dashboard", "Overview")]
        for make in (self._tour_reorganisations, self._tour_appetite, self._tour_concentration, self._tour_incident,
                     self._tour_findings, self._tour_kris, self._tour_periods, self._tour_methods,
                     self._tour_decisions, self._tour_audit):
            step = make()
            if step:
                steps.append(step)
        return steps

    # -- the steps ------------------------------------------------------------------------------------

    def _tour_reorganisations(self) -> Optional[Dict[str, Any]]:
        events = sorted((e for e in self.repo.list(OrgEvent) if e.event_type in ("SPLIT", "MERGED")),
                        key=lambda e: e.effective_date)
        if not events:
            return None
        told = []
        for e in events:
            before = [e.states.get(i, {}).get("name") for i in e.predecessor_ids]
            after = [e.states.get(i, {}).get("name") for i in e.successor_ids]
            verb = "was split into" if e.event_type == "SPLIT" else "were merged into"
            told.append(f"{' and '.join(n for n in before if n)} {verb} {' and '.join(n for n in after if n)} "
                        f"on {e.effective_date}")
        return _step("reorganisations", "Departments that were split and merged",
                     "; ".join(told) + ". Open a unit's history to see where its risks went, and the organisation "
                     "as it was on any day. Closed periods keep the units as they were then.",
                     "Organisation > Structure (history)", "/organization", "Organisation")

    def _tour_appetite(self) -> Optional[Dict[str, Any]]:
        if not self.list_appetites():
            return None
        report = cast(Any, self).simulation_report(n_trials=TOUR_TRIALS, seed=42)
        breached = [a for a in report.get("appetite", []) if a.get("breached")]
        if not breached:
            return None
        worst = max(breached, key=lambda a: a.get("worst_ratio") or 0)
        point = max(worst["points"], key=lambda p: p.get("ratio") or 0)
        return _step("appetite", f"{worst['name']} is exceeded",
                     f"Losses above {point['loss']:,.0f} a year are expected with a probability of "
                     f"{point['actual']:.1%}, where at most {point['tolerance']:.1%} is accepted "
                     f"(\"{worst.get('statement') or worst['name']}\"). See which risks drive it, and what the "
                     "candidate controls would do.",
                     "Appetite and correlation", "/appetite", "Appetite")

    def _tour_concentration(self) -> Optional[Dict[str, Any]]:
        services = self.repo.list(Service)
        suppliers = {s.id: s for s in self.repo.list(Supplier)}
        if not services or not suppliers:
            return None
        count = {sid: sum(1 for s in services if sid in (s.supplier_ids or [])) for sid in suppliers}
        top = max(count, key=lambda sid: (count[sid], suppliers[sid].name))
        if count[top] < 2:
            return None
        behind = [suppliers[i].name for i in (suppliers[top].subcontractor_ids or []) if i in suppliers]
        return _step("concentration", f"{count[top]} of our {len(services)} services depend on {suppliers[top].name}",
                     f"{suppliers[top].name}"
                     + (f", which itself depends on {' and '.join(behind)}," if behind else "")
                     + f" is behind {count[top]} of the {len(services)} services we deliver"
                     + ". Look at the supplier's services and customers, and the scenario where it is down.",
                     "Third parties", "/third-parties", "Third parties")

    def _tour_incident(self) -> Optional[Dict[str, Any]]:
        running = sorted((i for i in self.repo.list(Incident) if i.status != "CLOSED"),
                         key=lambda i: i.detected_at, reverse=True)
        if not running:
            return None
        i = running[0]
        nis2 = " It is significant under NIS2, so its deadlines count from when it was detected." \
            if i.nis2_significant else ""
        return _step("incident", f"An incident is running: {i.title}",
                     f"Detected {i.detected_at.replace('T', ' ')}, status {i.status.lower()}.{nis2} See which "
                     "customers must be told, and by when.",
                     "Incidents", "/incidents", "Incidents")

    def _tour_findings(self) -> Optional[Dict[str, Any]]:
        today = date.today().isoformat()
        overdue = sorted((f for f in self.list_findings() if f.status != "CLOSED" and f.due_at and f.due_at < today),
                         key=lambda f: f.due_at)
        if not overdue:
            return None
        f = overdue[0]
        days = (date.today() - date.fromisoformat(f.due_at[:10])).days
        return _step("findings", "A finding is long past its due date",
                     f"\"{f.title}\" ({(f.severity or '').lower()}, {f.reference or f.source_type or 'finding'}) "
                     f"was due on {f.due_at[:10]}, {days} days ago"
                     + (f", and {len(overdue) - 1} more are overdue" if len(overdue) > 1 else "") + ".",
                     "KRIs and findings", "/kris", None)

    def _tour_kris(self) -> Optional[Dict[str, Any]]:
        kris = self.kri_overview().get("kris", [])
        trends = [k for k in kris if len(k.get("trend") or []) >= 2]
        if not trends:
            return None
        red = [k["name"] for k in kris if k.get("status") == "red"]
        return _step("kris", "Indicators and their trends",
                     f"{len(kris)} KRIs, with a year of readings"
                     + (f"; red now: {', '.join(red)}" if red else "")
                     + ". Some tell a driver where it stands: compare the KRI's suggestion with the driver's level.",
                     "KRIs and findings", "/kris", None)

    def _tour_periods(self) -> Optional[Dict[str, Any]]:
        periods = [p for p in self.list_periods() if p.status == "closed"]
        if len(periods) < 2:
            return None
        points = cast(Any, self).trend("eal_residual")
        text = f"{len(periods)} periods are closed, with their figures frozen as they were then"
        if len(points) >= 2:
            first, last = points[0], points[-1]
            text += (f": the expected annual loss went from {first.get('value') or 0:,.0f} "
                     f"({first.get('period') or first.get('key')}) to {last.get('value') or 0:,.0f} "
                     f"({last.get('period') or last.get('key')})")
        return _step("periods", "Closed periods and the trend",
                     text + ". Compare two periods to see what changed, and which uncertain figures were accepted.",
                     "Reports", "/reports", "Reports")

    def _tour_methods(self) -> Optional[Dict[str, Any]]:
        assessed = [r for r in self.repo.list(Risk) if r.method and r.method != "quantitative"]
        if not assessed:
            return None
        named = ", ".join(f"{r.name} ({r.method.upper() if r.method == 'fair' else 'ISO 27005'})"
                          for r in sorted(assessed, key=lambda r: r.name)[:3])
        return _step("methods", "Risks assessed with different methods",
                     f"Most risks are estimated directly, but some with a method: {named}. Each shows the inputs, "
                     "the figures they give, and its rationale.",
                     "Risks", "/risks", "Risks")

    def _tour_decisions(self) -> Optional[Dict[str, Any]]:
        candidates = [c for c in self.repo.list(Control)
                      if c.implementation_status not in ("IMPLEMENTED",) and (c.implementation_cost or c.annual_cost)]
        if not candidates:
            return None
        names = ", ".join(c.name for c in sorted(candidates, key=lambda c: c.name)[:3])
        return _step("decisions", "What would the money buy?",
                     f"{len(candidates)} controls are proposed but not in place ({names}). The investment plan "
                     "ranks them by the loss they would avoid for what they cost.",
                     "Decisions", "/decisions", "Decisions")

    def _tour_audit(self) -> Optional[Dict[str, Any]]:
        return _step("audit", "Every change is in the audit log",
                     "Loading the demo was recorded too. The log is a hash chain: verify it to see that nothing "
                     "was changed afterwards.",
                     "Audit log", "/audit-log", "Audit log")


def _step(step_id: str, title: str, text: str, where: str, web: str, gui: Optional[str]) -> Dict[str, Any]:
    return {"id": step_id, "title": title, "text": text, "where": where, "web": web, "gui": gui}
