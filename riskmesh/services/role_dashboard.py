"""
The overview for each role (docs/ROLE_DASHBOARD.md): what management, the risk manager and a risk
owner each look at first.

management: the figures - the expected loss and the bad year, appetite, the largest risks, the
change since the last closed period, open incidents and overdue findings.
risk_manager: what needs doing in the register - risks without an owner or a control, drafts and
risks converted from a score, assessments not reviewed for a year, controls not tested for a year,
units without a risk owner, overdue findings and estimates the observed events disagree with, each with
the item it is about.
owner: one person's risks, controls and findings, with what is overdue.

Simulation-free where it can be (the scores and expected losses of the overview), and the analytic
engine of the pages one clicks through for the bad year and appetite. A role here is a view, not a
permission: what someone may change is still their user role.
"""

import math
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain.errors import ValidationError
from ..domain.models import (
    BusinessUnit,
    Control,
    ControlEvent,
    Finding,
    Incident,
    Person,
    Risk,
    User,
)

VIEWS = ("management", "risk_manager", "owner")
STALE_DAYS = 365          # an assessment or a control test older than this is due again
TOP = 5


def card(key: str, label: str, value: Any, unit: str = "count", hint: str = "", level: str = "") -> Dict[str, Any]:
    """unit: money | count | share | text; level: '' | good | warn | bad (for the colour)."""
    return {"key": key, "label": label, "value": value, "unit": unit, "hint": hint, "level": level}


def table(key: str, title: str, columns: List[str], rows: List[List[Any]], money: Tuple[int, ...] = (),
          empty: str = "") -> Dict[str, Any]:
    return {"key": key, "title": title, "columns": columns, "rows": rows, "money": list(money), "empty": empty}


def _two_digits(value: float) -> float:
    """As precise as a bad year can be known: 1,234,567 -> 1,200,000."""
    if not value:
        return value
    step = 10 ** max(0, math.floor(math.log10(abs(value))) - 1)
    return float(round(value / step) * step)


class RoleDashboard:
    if TYPE_CHECKING:  # members of other service areas this one uses
        from ..storage.base import Repository
        repo: Repository

        def _graph(self) -> Dict[str, Any]: ...
        def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        def latest_control_tests(self) -> Dict[str, ControlEvent]: ...
        def residual_consistency(self, tolerance: float = 0.25) -> List[Dict[str, Any]]: ...
        def uncounted_controls(self) -> List[Dict[str, Any]]: ...
        def calibration_reviews(self, expert_years: float = 2.0, expert_events: float = 5.0,
                                include_kept: bool = False, today: Optional[date] = None) -> List[Dict[str, Any]]: ...
        def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                       full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]: ...
        def simulation_report(self, n_trials: int = 50_000, seed: Optional[int] = 42,
                              residual: bool = True, unit_id: Optional[str] = None,
                              engine: str = "analytic", vary_drivers: bool = False) -> Dict[str, Any]: ...
        def decision_reviews(self, today: Optional[date] = None) -> List[Dict[str, Any]]: ...
        def acceptance_reviews(self, today: Optional[date] = None) -> List[Dict[str, Any]]: ...
        def list_periods(self) -> List[Any]: ...
        def period_facts(self, key: Optional[str] = None, level: Optional[str] = None) -> List[Any]: ...

    def person_for_user(self, user: Optional[User]) -> Optional[Person]:
        """The person a login is: the same e-mail, or else the same name (case ignored)."""
        if user is None:
            return None
        people = self.repo.list(Person)
        email = (user.email or "").strip().lower()
        if email:
            found = [p for p in people if (p.email or "").strip().lower() == email]
            if len(found) == 1:
                return found[0]
        names = {n.strip().lower() for n in (user.display_name, user.username) if n}
        found = [p for p in people if p.name.strip().lower() in names]
        return found[0] if len(found) == 1 else None

    def role_dashboard(self, view: str = "management", person_id: Optional[str] = None,
                       as_of: Optional[str] = None) -> Dict[str, Any]:
        """The cards and tables of one role's overview. `as_of` (ISO date) is today unless given."""
        if view not in VIEWS:
            raise ValidationError(f"view must be one of {', '.join(VIEWS)}.")
        today = date.fromisoformat(as_of) if as_of else date.today()
        ctx = self._role_context(today)
        if view == "management":
            return {"view": view, "as_of": today.isoformat(), **self._role_management(ctx)}
        if view == "risk_manager":
            return {"view": view, "as_of": today.isoformat(), **self._role_risk_manager(ctx)}
        if not person_id:
            raise ValidationError("Choose the person whose overview it is.")
        person = self.repo.get(Person, person_id)
        if person is None:
            raise ValidationError("Unknown person.")
        return {"view": view, "as_of": today.isoformat(), "person": {"id": person.id, "name": person.name},
                **self._role_owner(ctx, person)}

    # -- shared ---------------------------------------------------------------------------------

    def _role_context(self, today: date) -> Dict[str, Any]:
        risks = self.repo.list(Risk)
        graph = self._graph()
        scores = {r.id: self.risk_scores(r, graph) for r in risks}
        controls = self.repo.list(Control)
        return {
            "today": today, "stale": (today - timedelta(days=STALE_DAYS)).isoformat(),
            "risks": risks, "scores": scores, "controls": controls,
            "units": {u.id: u for u in self.repo.list(BusinessUnit)},
            "people": {p.id: p for p in self.repo.list(Person)},
            "mitigated": {rid for c in controls if c.implementation_status == "IMPLEMENTED" for rid in c.risk_ids},
            "tests": self.latest_control_tests(),
            "findings": [f for f in self.repo.list(Finding) if f.status in ("OPEN", "IN_PROGRESS")],
        }

    @staticmethod
    def _role_eal(ctx: Dict[str, Any], risk: Risk) -> float:
        return float(ctx["scores"][risk.id]["residual"]["expected_annual_loss"] or 0)

    @staticmethod
    def _role_unit(ctx: Dict[str, Any], unit_id: Optional[str]) -> str:
        u = ctx["units"].get(unit_id or "")
        return u.name if u else ""

    @staticmethod
    def _role_person(ctx: Dict[str, Any], person_id: Optional[str]) -> str:
        p = ctx["people"].get(person_id or "")
        return p.name if p else ""

    @staticmethod
    def _role_overdue(ctx: Dict[str, Any], f: Finding) -> bool:
        return bool(f.due_at and f.due_at < ctx["today"].isoformat())

    def _role_untested(self, ctx: Dict[str, Any], c: Control) -> bool:
        """Implemented, and no finished test or review within the last year."""
        if c.implementation_status != "IMPLEMENTED":
            return False
        last = ctx["tests"].get(c.id)
        return last is None or last.date < ctx["stale"]

    @staticmethod
    def _role_reviewed(r: Risk) -> str:
        """When the risk was last assessed: its review, an imported risk's assessment, or its last change."""
        source = r.sheet_source or {}
        return str(r.last_reviewed or source.get("assessed_on") or r.updated_at or r.created_at or "")[:10]

    def _role_review_due(self, ctx: Dict[str, Any], r: Risk) -> str:
        """Why the risk is due for review: its planned date has passed or, without one, a year has. Else empty."""
        if r.next_review:
            return f"Review was due {r.next_review}" if r.next_review < ctx["today"].isoformat() else ""
        last = self._role_reviewed(r)
        return f"Not reassessed since {last}" if last and last < ctx["stale"] else ""

    # -- management -----------------------------------------------------------------------------

    def _role_management(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        risks = ctx["risks"]
        total = sum(self._role_eal(ctx, r) for r in risks)
        cards = [card("expected", "Expected loss a year", total, "money", "after controls, all risks")]
        appetite_rows: List[List[Any]] = []
        if risks:
            # the appetite verdict for the management: with the dependence, as in the reports
            engine, _, vary = self.engine_for("reports")
            report = self.simulation_report(10_000, 42, engine=engine, vary_drivers=vary)
            cards.append(card("p90", "A bad year (P90)", _two_digits(report["total"]["p90"]), "money",
                              "the loss is this or more in 1 year of 10; roughly"))
            appetites = report.get("appetite") or []
            outside = [a for a in appetites if a["breached"]]
            cards.append(card("appetite", "Outside appetite", len(outside), "count",
                              f"of {len(appetites)} risk appetites" if appetites else "no risk appetite is set",
                              "bad" if outside else ("good" if appetites else "")))
            # how uncertain that is takes the report's calculation: here it is what the estimates say
            appetite_rows = [[a["name"], "outside" if a["breached"] else "kept at the estimates", a.get("worst_ratio")]
                             for a in appetites]
        previous = self._role_last_closed()
        if previous is not None:
            delta = total - previous[1]
            cards.append(card("change", f"Change since {previous[0]}", delta, "money",
                              f"expected loss then {previous[1]:,.0f}", "bad" if delta > 0 else "good"))
        incidents = [i for i in self.repo.list(Incident) if i.status in ("OPEN", "CONTAINED")]
        cards.append(card("incidents", "Open incidents", len(incidents), "count", "open or contained",
                          "warn" if incidents else "good"))
        overdue = [f for f in ctx["findings"] if self._role_overdue(ctx, f)]
        cards.append(card("findings", "Overdue findings", len(overdue), "count", f"of {len(ctx['findings'])} open",
                          "bad" if overdue else "good"))
        top = sorted(risks, key=lambda r: -self._role_eal(ctx, r))[:TOP]
        tables = [
            table("top", "The largest risks", ["Risk", "Unit", "Owner", "Expected a year"],
                  [[r.name, self._role_unit(ctx, r.business_unit_id), self._role_person(ctx, r.owner_id), self._role_eal(ctx, r)]
                   for r in top], money=(3,), empty="No risks yet."),
            table("appetite", "Risk appetite", ["Appetite", "Status", "Worst ratio"], appetite_rows,
                  empty="No risk appetite is set."),
        ]
        return {"cards": cards, "tables": tables}

    def _role_last_closed(self) -> Optional[Tuple[str, float]]:
        closed = sorted((p for p in self.list_periods() if p.status == "closed"), key=lambda p: p.end)
        if not closed:
            return None
        fact = next((f for f in self.period_facts(closed[-1].key, "total")), None)
        if fact is None or fact.eal_residual is None:
            return None
        return closed[-1].key, float(fact.eal_residual)

    # -- risk manager ---------------------------------------------------------------------------

    def _role_risk_manager(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        risks, todo = ctx["risks"], []
        no_owner = [r for r in risks if not r.owner_id]
        no_control = [r for r in risks if r.id not in ctx["mitigated"]]
        drafts = [r for r in risks if (r.sheet_source or {}).get("from_score")]
        stale = [r for r in risks if self._role_review_due(ctx, r)]
        untested = [c for c in ctx["controls"] if self._role_untested(ctx, c)]
        failed = [c for c in ctx["controls"] if ctx["tests"].get(c.id) is not None
                  and ctx["tests"][c.id].status in ("FAILED", "PARTIAL")]
        no_unit_owner = [u for u in ctx["units"].values() if not u.risk_owner_id]
        overdue = [f for f in ctx["findings"] if self._role_overdue(ctx, f)]
        for r in no_owner:
            todo.append(["Risk without an owner", r.name, self._role_unit(ctx, r.business_unit_id)])
        for r in no_control:
            todo.append(["Risk without an implemented control", r.name, self._role_unit(ctx, r.business_unit_id)])
        for r in drafts:
            todo.append(["Converted from a score: assess it", r.name, self._role_unit(ctx, r.business_unit_id)])
        for r in stale:
            todo.append([self._role_review_due(ctx, r), r.name, self._role_unit(ctx, r.business_unit_id)])
        for c in failed:
            todo.append([f"Last test {ctx['tests'][c.id].status.lower()} ({ctx['tests'][c.id].date})", c.name,
                         self._role_unit(ctx, c.business_unit_id)])
        for c in untested:
            last = ctx["tests"].get(c.id)
            todo.append([f"Not tested since {last.date}" if last else "Never tested", c.name,
                         self._role_unit(ctx, c.business_unit_id)])
        for f in overdue:
            todo.append([f"Finding overdue since {f.due_at}", f.title, self._role_person(ctx, f.owner_id) or f.owner_name or ""])
        for u in no_unit_owner:
            todo.append(["Unit without a risk owner", u.name, ""])
        what = {"above_before": "Higher after controls than before them",
                "no_control": "Lower after controls, but no control acts on it",
                "lower": "Lower after controls than its controls explain",
                "higher": "Higher after controls than its controls imply"}
        unit_of = {r.id: r.business_unit_id for r in risks}
        for row in self.residual_consistency():
            if row["explained"]:
                continue
            todo.append([what[row["verdict"]], row["risk"], self._role_unit(ctx, unit_of.get(row["risk_id"]))])
        for row in self.uncounted_controls():
            if not row["said"]:
                todo.append(["Effect of its controls is not counted", row["risk"],
                             self._role_unit(ctx, unit_of.get(row["risk_id"]))])
        # the observed events disagree with the estimate and nobody has decided yet (services/evidence.py)
        disputed = self.calibration_reviews(today=ctx["today"])
        for row in disputed:
            todo.append(["Observed events disagree with the estimate", row["risk"],
                         self._role_unit(ctx, row["business_unit_id"])])
        decide = self.acceptance_reviews(today=ctx["today"])
        for row in decide:
            todo.append([self._role_acceptance(row), row["risk"], self._role_unit(ctx, unit_of.get(row["risk_id"]))])
        look = self.decision_reviews(today=ctx["today"])
        for row in look:
            todo.append([self._role_decision(row), row["name"], row["owner"] or ""])
        cards = [
            card("no_owner", "Risks without an owner", len(no_owner), level="warn" if no_owner else "good"),
            card("no_control", "Risks without a control", len(no_control), hint="no implemented control",
                 level="warn" if no_control else "good"),
            card("drafts", "Converted from a score", len(drafts), hint="imported; to assess in RiskMesh",
                 level="warn" if drafts else "good"),
            card("stale", "Due for review", len(stale), hint="past the planned date, or a year old", level="warn" if stale else "good"),
            card("untested", "Controls not tested for a year", len(untested),
                 hint=f"{len(failed)} failed their last test", level="bad" if failed else
                 ("warn" if untested else "good")),
            card("findings", "Overdue findings", len(overdue), hint=f"of {len(ctx['findings'])} open",
                 level="bad" if overdue else "good"),
            card("calibration", "Estimates the data disagrees with", len(disputed),
                 hint="see Data, To review: apply the calibration or keep the estimate",
                 level="warn" if disputed else "good"),
            card("acceptances", "Acceptances to decide on", len(decide), hint="expired, outgrown or missing",
                 level="warn" if decide else "good"),
            card("decisions", "Decisions to look at", len(look), hint="overdue, or something has changed since",
                 level="warn" if look else "good"),
        ]
        return {"cards": cards, "tables": [table("todo", "To do", ["What", "Item", "Unit or owner"], todo,
                                                 empty="Nothing to do: the register is up to date." if risks else
                                                 "The register is empty: start by adding a risk.")]}

    @staticmethod
    def _role_acceptance(row: Dict[str, Any]) -> str:
        if row["problem"] == "NOT_ACCEPTED":
            return "To be accepted, but nobody has"
        if row["problem"] == "EXPIRED":
            return f"Acceptance expired {row['valid_until']}"
        if row["problem"] == "TAIL_HIGHER":
            return "The worst years have become worse since it was accepted"
        return "Expected loss has risen since it was accepted"

    @staticmethod
    def _role_decision(row: Dict[str, Any]) -> str:
        return {"OVERDUE": "To be decided, and the date has passed",
                "REVIEW_DUE": "Decision to be looked at again",
                "SIGNAL_RED": "A signal has turned red since it was decided",
                "DECIDE_AGAIN": "To be decided again"}.get(row["status"], "A loss has risen since it was decided")

    # -- owner ----------------------------------------------------------------------------------

    def _role_owner(self, ctx: Dict[str, Any], person: Person) -> Dict[str, Any]:
        mine = sorted((r for r in ctx["risks"] if r.owner_id == person.id), key=lambda r: -self._role_eal(ctx, r))
        controls = [c for c in ctx["controls"] if c.owner_id == person.id]
        findings = sorted((f for f in ctx["findings"] if f.owner_id == person.id), key=lambda f: f.due_at or "9")
        untested = [c for c in controls if self._role_untested(ctx, c)]
        overdue = [f for f in findings if self._role_overdue(ctx, f)]
        no_control = [r for r in mine if r.id not in ctx["mitigated"]]
        cards = [
            card("risks", "My risks", len(mine), hint=f"{len(no_control)} without an implemented control",
                 level="warn" if no_control else ""),
            card("expected", "Their expected loss a year", sum(self._role_eal(ctx, r) for r in mine), "money",
                 "after controls"),
            card("controls", "My controls", len(controls), hint=f"{len(untested)} not tested for a year",
                 level="warn" if untested else ""),
            card("findings", "My open findings", len(findings), hint=f"{len(overdue)} overdue",
                 level="bad" if overdue else ""),
        ]
        disputed = [r for r in self.calibration_reviews(today=ctx["today"]) if r["owner_id"] == person.id]
        if disputed:
            cards.append(card("calibration", "My estimates the data disagrees with", len(disputed),
                              hint=", ".join(r["risk"] for r in disputed[:3]), level="warn"))
        ids = {r.id for r in mine}
        due = [r for r in mine if self._role_review_due(ctx, r)]
        if due:
            cards.append(card("reviews", "My risks due for review", len(due),
                              hint=", ".join(r.name for r in due[:3]), level="warn"))
        decide = [row for row in self.acceptance_reviews(today=ctx["today"]) if row["risk_id"] in ids]
        if decide:
            cards.append(card("acceptances", "Acceptances of my risks to decide on", len(decide),
                              hint=", ".join(row["risk"] for row in decide[:3]), level="warn"))
        look = [row for row in self.decision_reviews(today=ctx["today"]) if row["owner_id"] == person.id]
        if look:
            cards.append(card("decisions", "My decisions to look at", len(look),
                              hint=", ".join(row["name"] for row in look[:3]), level="warn"))

        def test_text(c: Control) -> str:
            last = ctx["tests"].get(c.id)
            return f"{last.status.lower()} {last.date}" if last else "never"
        tables = [
            table("risks", "My risks", ["Risk", "Unit", "Level after controls", "Expected a year"],
                  [[r.name, self._role_unit(ctx, r.business_unit_id), ctx["scores"][r.id]["residual"]["level"],
                    self._role_eal(ctx, r)] for r in mine], money=(3,), empty="No risks have this owner."),
            table("controls", "My controls", ["Control", "Status", "Last test", "Due"],
                  [[c.name, c.implementation_status.replace("_", " ").lower(), test_text(c),
                    "test now" if self._role_untested(ctx, c) else ""] for c in controls],
                  empty="No controls have this owner."),
            table("findings", "My findings", ["Finding", "Severity", "Due", ""],
                  [[f.title, f.severity.lower(), f.due_at or "", "overdue" if self._role_overdue(ctx, f) else ""]
                   for f in findings], empty="No open findings."),
        ]
        return {"cards": cards, "tables": tables}
