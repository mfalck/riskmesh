"""
Risk transfer: insurance policies on the risks, the figures gross and net of them, and the
policies as alternatives to controls (domain/insurance.py has the terms and the calculation).

A report covers the policies in force on its risks. The analytic engine calculates them exactly
where it can: per-event terms, and aggregate terms on a policy without per-event terms, with the
risks independent as in the analytic report. A policy with both, and a report that includes the
dependence between the risks, are simulated (INSURANCE_TRIALS years, a fixed seed), and the
block says so.
"""

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import analytic, risk_model
from ..domain import insurance as ins
from ..domain.errors import ValidationError
from ..domain.models import InsurancePolicy, Risk
from .core import ServiceCore

INSURANCE_TRIALS = 100_000
INSURANCE_SEED = 42


class Insurance(ServiceCore):
    """Mixin for RiskService (uses _create/_update/_delete/_require/repo)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        copula: Any   # dependence.Copula, see RiskService.copula
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def _scoped_engine(self, risks: List[Risk], scope: Optional[str]) -> Dict[str, Dict[str, Any]]: ...
        def _open_units(self) -> List[Any]: ...
        def correlation_pairs(self, risk_ids=None) -> List[Tuple[str, str, float]]: ...
        def appetites_for(self, unit_id: Optional[str] = None) -> List[Dict[str, Any]]: ...

    # -- validation (called from RiskService._validate) --------------------------------

    def _validate_insurance(self, e) -> bool:
        if not isinstance(e, InsurancePolicy):
            return False
        self._name(e, "Policy")
        self._enum(e.status, ins.POLICY_STATUSES, "status")
        terms = ins.check_terms(e.deductible, e.limit, e.aggregate_deductible, e.aggregate_limit, e.premium)
        for key, value in terms.items():
            setattr(e, key, value)
        if e.renewal_date:
            self._date(e.renewal_date, "renewal_date")
        e.risk_ids = list(dict.fromkeys(e.risk_ids or []))
        if not e.risk_ids:
            raise ValidationError("A policy must cover at least one risk.")
        return True

    def _check_one_cover(self, policy: InsurancePolicy) -> None:
        """A risk is covered by one policy in force at most."""
        if policy.status != "IN_FORCE":
            return
        for other in self.repo.list(InsurancePolicy):
            if other.id == policy.id or other.status != "IN_FORCE":
                continue
            both = set(other.risk_ids) & set(policy.risk_ids)
            if both:
                names = sorted(r.name for r in (self.repo.get(Risk, rid) for rid in both) if r is not None)
                raise ValidationError(f"{', '.join(names) or 'A risk'} is already covered by the policy in force "
                                      f"'{other.name}'. Combine the covers into one policy, or mark one as proposed.")

    # -- CRUD ---------------------------------------------------------------------------------

    def create_policy(self, name: str, risk_ids: List[str], **optional: Any) -> InsurancePolicy:
        self._check_one_cover(InsurancePolicy(name=name, risk_ids=list(risk_ids or []), **optional))
        return self._create(InsurancePolicy, name=name, risk_ids=list(risk_ids or []), **optional)

    def get_policy(self, policy_id: str) -> InsurancePolicy:
        return self._require(InsurancePolicy, policy_id, "Policy")

    def list_policies(self, risk_id: Optional[str] = None, status: Optional[str] = None) -> List[InsurancePolicy]:
        out = self.repo.list(InsurancePolicy)
        if risk_id:
            out = [p for p in out if risk_id in p.risk_ids]
        if status:
            out = [p for p in out if p.status == status]
        return sorted(out, key=lambda p: (p.status != "IN_FORCE", p.name.lower()))

    def update_policy(self, policy_id: str, **changes: Any) -> InsurancePolicy:
        current = self.get_policy(policy_id)
        try:
            candidate = InsurancePolicy.from_dict({**current.to_dict(), **changes})
        except TypeError as e:
            raise ValidationError(str(e)) from e
        self._check_one_cover(candidate)
        return self._update(InsurancePolicy, policy_id, changes)

    def delete_policy(self, policy_id: str) -> None:
        self._delete(InsurancePolicy, policy_id)

    # -- what the engines need ------------------------------------------------------------------

    @staticmethod
    def _spec(p: InsurancePolicy, keep: Optional[set] = None) -> Dict[str, Any]:
        return {"id": p.id, "name": p.name, "status": p.status,
                "risk_ids": sorted(r for r in p.risk_ids if keep is None or r in keep),
                "deductible": p.deductible, "limit": p.limit, "aggregate_deductible": p.aggregate_deductible,
                "aggregate_limit": p.aggregate_limit, "premium": p.premium}

    def policy_specs(self, risk_ids=None, status: str = "IN_FORCE") -> List[Dict[str, Any]]:
        """The policies (in force by default) on these risks, each with only these of its risks."""
        keep = set(risk_ids) if risk_ids is not None else None
        out = [self._spec(p, keep) for p in sorted(self.repo.list(InsurancePolicy), key=lambda p: p.id)
               if p.status == status]
        out = [p for p in out if p["risk_ids"]]
        if status == "IN_FORCE":
            ins.check_programme(out)
        return out

    def _insurance_inputs(self, risk_ids: List[str]) -> Optional[Dict[str, Any]]:
        """Part of a run's inputs, only when there is insurance (so other fingerprints stay as they were)."""
        specs = self.policy_specs(risk_ids)
        return {"version": ins.VERSION, "policies": specs} if specs else None

    # -- the report's block -----------------------------------------------------------------------

    def insurance_block(self, report: Dict[str, Any], unit_id: Optional[str], residual: bool,
                        dependent: bool = False) -> Optional[Dict[str, Any]]:
        """
        Gross, net and premium for an analytic report's risks (None without insurance on them). With
        `dependent` (the report includes the dependence between the risks), or terms the analytic engine
        cannot take exactly, the block is simulated.
        """
        if unit_id and unit_id.startswith("customer-own:"):
            return None   # the customer's own loss: our insurance does not pay it
        risks = self._scoped_risks(unit_id)
        engine = self._scoped_engine(risks, unit_id)
        policies = self.policy_specs(list(engine))
        if not policies:
            return None
        appetites = self.appetites_for(unit_id)
        why = "the report includes the dependence between the risks" if dependent else None
        if not why:
            specs = {rid: analytic._specs(r, residual) for rid, r in engine.items()}
            try:
                block = ins.analytic_block(specs, policies, analytic.annual_loss, appetites=appetites)
            except ins.NeedsSimulation as e:
                why = str(e)
            except analytic.AccuracyError as e:
                why = f"the analytic engine cannot calculate it ({e})"
            else:
                block["note"] = ("Exact, with the risks independent as in this report." if report.get("correlation")
                                 else None)
                return self._scoped_note(block, unit_id)
        units = {u.id: u.to_dict() for u in self._open_units()}
        result = risk_model.run_simulation(engine, units, INSURANCE_TRIALS, INSURANCE_SEED, residual,
                                           self.correlation_pairs(list(engine)), policies=policies,
                                           copula=self.copula)
        block = result.report(appetites=appetites)["insurance"]
        block["note"] = (f"Simulated ({INSURANCE_TRIALS:,} years, seed {INSURANCE_SEED}), because {why}; the "
                         "gross figures here are the simulation's, so they can differ a little from the report's.")
        return self._scoped_note(block, unit_id)

    @staticmethod
    def _scoped_note(block: Dict[str, Any], unit_id: Optional[str]) -> Dict[str, Any]:
        if unit_id:
            scope = ("A policy's annual terms are applied to its risks in this scope only.")
            block["note"] = f"{block['note']} {scope}" if block.get("note") else scope
        return block

    # -- policies as alternatives to controls ----------------------------------------------------

    def insurance_values(self, residual: bool = True,
                         state: Optional[Dict[str, Dict[str, Any]]] = None,
                         in_force: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """
        What each policy is worth, as an alternative to a control: the expected recovery against the
        premium, and what it does to the tail of the whole organisation's annual loss. A policy in force
        is valued by taking it out of the programme, a proposed one by adding it (in place of the cover
        in force on the same risks). `state`: the risks as the engines see them (default: as they are),
        e.g. after an investment plan. `in_force`: the policies to count as in force (default: those that are);
        each row's `in_programme` says whether it is one of them.
        """
        engine = state if state is not None else self._scoped_engine(self._scoped_risks(None), None)
        in_force = in_force if in_force is not None else self.policy_specs(list(engine))
        counted = {p["id"] for p in in_force}
        proposed = [p for p in self.policy_specs(list(engine), status="PROPOSED") if p["id"] not in counted]
        rows = []
        base = self._programme(engine, in_force, residual)
        for p in in_force + proposed:
            if p["id"] in counted:
                other = [q for q in in_force if q["id"] != p["id"]]
                without, with_ = self._programme(engine, other, residual), base
                replaces: List[str] = []
            else:
                kept = [q for q in in_force if not set(q["risk_ids"]) & set(p["risk_ids"])]
                replaces = [q["name"] for q in in_force if q not in kept]
                without, with_ = base, self._programme(engine, kept + [p], residual)
            change = without["net"]["mean"] - with_["net"]["mean"]
            own = next(r for r in with_["policies"] if r["id"] == p["id"])["recovered"]["mean"]
            premium = float(p["premium"] or 0.0)
            premium_change = premium - sum(float(q["premium"] or 0.0) for q in in_force if q["name"] in replaces)
            p99_cut = without["net"]["p99"] - with_["net"]["p99"]
            tvar_cut = without["net"]["tvar99"] - with_["net"]["tvar99"]
            rows.append({
                "id": p["id"], "name": p["name"], "status": p["status"], "risk_ids": p["risk_ids"],
                "in_programme": p["id"] in counted,
                "terms": ins.describe(p), "premium": premium, "replaces": replaces,
                # what it recovers itself, and what the programme's net expected loss changes by (less, where it
                # replaces a policy in force)
                "expected_recovery": own, "net_loss_reduction": change, "premium_change": premium_change,
                "net_benefit": change - premium_change,
                "expected_loss_ratio": own / premium if premium > 0 else None,
                "p99_without": without["net"]["p99"], "p99_with": with_["net"]["p99"],
                "tvar99_without": without["net"]["tvar99"], "tvar99_with": with_["net"]["tvar99"],
                "p99_reduction": p99_cut, "tvar99_reduction": tvar_cut,
                # what a krone off the bad year costs: compare with a control's cost per krone of P99 it removes
                "cost_per_p99_reduction": max(premium_change - change, 0.0) / p99_cut if p99_cut > 0 else None,
                "engine": without["engine"] if without["engine"] != "analytic" else with_["engine"],
            })
        rows.sort(key=lambda r: (r["status"] != "IN_FORCE", -(r["p99_reduction"] or 0)))
        return {"policies": rows, "gross": base["gross"], "net": base["net"],
                "premium": sum(float(p["premium"] or 0.0) for p in in_force),
                "note": "Net figures of the whole organisation, with the risks independent (exact) unless too many "
                        "events a year exceed a policy's deductible to count (then simulated). The cost of transfer "
                        "is the premium less the expected recovery: the price of the smaller tail."}

    def _programme(self, engine: Dict[str, Dict[str, Any]], policies: List[Dict[str, Any]],
                   residual: bool, appetites: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """The total gross and net of the risks with these policies (analytic where exact), and the appetites net."""
        if not engine:
            empty = {"mean": 0.0, "p99": 0.0, "tvar99": 0.0}
            return {"gross": empty, "net": empty, "engine": "analytic", "policies": [],
                    "appetite": []}
        try:
            if analytic.binding_caps(engine, residual):
                raise ins.NeedsSimulation("an annual penalty cap matters")
            specs = {rid: analytic._specs(r, residual) for rid, r in engine.items()}
            block = ins.analytic_block(specs, policies, analytic.annual_loss, appetites=appetites)
        except (ins.NeedsSimulation, analytic.AccuracyError):
            units = {u.id: u.to_dict() for u in self._open_units()}
            result = risk_model.run_simulation(engine, units, INSURANCE_TRIALS, INSURANCE_SEED, residual,
                                               policies=policies)
            block = ins.simulated_block(policies, result.risk_losses, result.recovered, appetites=appetites)
        return {"gross": block["total"]["gross"], "net": block["total"]["net"], "engine": block["engine"],
                "policies": block["policies"], "appetite": block.get("appetite") or []}


INSURANCE_WRITE_METHODS = ("create_policy", "update_policy", "delete_policy")
