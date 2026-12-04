"""
Accountability and consequences that are not money (ROADMAP item 7).

Owners in structures. A risk has its owner in the line (Risk.owner_id, else the risk owner of its
unit or the nearest unit above). A dimension of the matrix can place accountability as well
(OrgDimension.accountable), e.g. a function such as security, or a product. In such a structure each
risk has exactly one owner: the one named on the risk (Risk.structure_owner_ids, one per dimension),
else the owner of the risk's value in that dimension (its own place, or its unit's; the nearest value
above with an owner). A risk with no owner in a structure, or with several (it belongs to several
values with different owners and names none itself), is shown, so nothing is owned twice and nothing
falls between two chairs.

Consequences that are not money are stated on scales (ConsequenceScale) and reported as a separate
figure next to the economic loss; see domain/nonmonetary.py.
"""

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Optional, Tuple

from ..domain import nonmonetary
from ..domain import organisation as org
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import BusinessUnit, ConsequenceScale, OrgDimension, OrgNode, Person, Risk
from .core import ServiceCore

LINE = "line"


class Accountability(ServiceCore):
    """Mixin for RiskService (uses _create/_update/_delete/_require/repo and the engine view of risks)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def _scoped_engine(self, risks: List[Risk], scope: Optional[str]) -> Dict[str, Dict[str, Any]]: ...
        def _customer_scope(self, scope: Optional[str]) -> Optional[Tuple[str, str]]: ...
        def update_risk(self, risk_id: str, **changes: Any) -> Risk: ...

    # during an import: the scales and dimensions as they will be (the file's, else the stored ones)
    _batch_lookup: Optional[Tuple[Dict[str, ConsequenceScale], Dict[str, OrgDimension]]] = None

    @contextmanager
    def _accountability_batch(self, batch: Dict[Any, List[Any]], replace: bool) -> Iterator[None]:
        scales = {s.id: s for s in ([] if replace else self.repo.list(ConsequenceScale))}
        scales.update({s.id: s for s in batch.get(ConsequenceScale, [])})
        dimensions = {d.id: d for d in ([] if replace else self.repo.list(OrgDimension))}
        dimensions.update({d.id: d for d in batch.get(OrgDimension, [])})
        self._batch_lookup = (scales, dimensions)
        try:
            yield
        finally:
            self._batch_lookup = None

    # -- validation (called from RiskService._validate) ---------------------------------------

    def _validate_accountability(self, e) -> bool:
        if not isinstance(e, ConsequenceScale):
            return False
        self._name(e, "Consequence scale")
        try:
            e.levels = nonmonetary.check_scale(e.levels, e.base_amount, e.factor)
        except ValueError as ex:
            raise ValidationError(f"Consequence scale '{e.name}': {ex}") from ex
        e.base_amount, e.factor = float(e.base_amount), float(e.factor)
        return True

    def _check_risk_accountability(self, risk: Risk, scales: Optional[Dict[str, ConsequenceScale]] = None,
                                   dimensions: Optional[Dict[str, OrgDimension]] = None) -> None:
        """
        The owners in structures and the consequences that are not money. Scales and dimensions not given
        are those of the import being checked, or the stored ones; ones that cannot be found are left to
        the reference check.
        """
        if self._batch_lookup is not None:
            scales = scales if scales is not None else self._batch_lookup[0]
            dimensions = dimensions if dimensions is not None else self._batch_lookup[1]
        owners = risk.structure_owner_ids
        if owners is None:
            owners = {}
        if not isinstance(owners, dict) or not all(isinstance(k, str) and k and isinstance(v, str) and v
                                                   for k, v in owners.items()):
            raise ValidationError(f"Risk '{risk.name}': structure_owner_ids must map a dimension id to a person id.")
        risk.structure_owner_ids = dict(sorted(owners.items()))
        if owners:
            dimensions = dimensions if dimensions is not None else {d.id: d for d in self.repo.list(OrgDimension)}
            for dim_id in owners:
                d = dimensions.get(dim_id)
                if d is not None and not d.accountable:
                    raise ValidationError(f"Risk '{risk.name}': '{d.name}' does not place accountability, so a risk "
                                          "has no owner in it. Mark the dimension as accountable first.")
        try:
            risk.non_monetary = nonmonetary.check_entries(risk.non_monetary or [])
        except ValueError as ex:
            raise ValidationError(f"Risk '{risk.name}': {ex}") from ex
        if risk.non_monetary:
            scales = scales if scales is not None else {s.id: s for s in self.repo.list(ConsequenceScale)}
            for entry in risk.non_monetary:
                s = scales.get(entry["scale_id"])
                if s is not None and entry["level"] > len(s.levels):
                    raise ValidationError(f"Risk '{risk.name}': '{s.name}' has levels 1-{len(s.levels)}, "
                                          f"not {entry['level']}.")

    # -- consequence scales ---------------------------------------------------------------------

    def create_consequence_scale(self, name: str, levels: List[str], base_amount: float, factor: float,
                                 description: Optional[str] = None) -> ConsequenceScale:
        self._unique_scale_name(name)
        return self._create(ConsequenceScale, name=name, levels=levels, base_amount=base_amount, factor=factor,
                            description=description)

    def get_consequence_scale(self, scale_id: str) -> ConsequenceScale:
        return self._require(ConsequenceScale, scale_id, "Consequence scale")

    def list_consequence_scales(self) -> List[ConsequenceScale]:
        return sorted(self.repo.list(ConsequenceScale), key=lambda s: s.name.lower())

    def update_consequence_scale(self, scale_id: str, **changes: Any) -> ConsequenceScale:
        scale = self.get_consequence_scale(scale_id)
        if "name" in changes:
            self._unique_scale_name(changes["name"], scale_id)
        if "levels" in changes and isinstance(changes["levels"], list):
            used = [(r.name, e["level"]) for r in self.repo.list(Risk) for e in r.non_monetary
                    if e.get("scale_id") == scale_id and e.get("level", 0) > len(changes["levels"])]
            if used:
                raise ConflictError(f"'{scale.name}' would have {len(changes['levels'])} levels, but "
                                    f"{len(used)} risk(s) use a higher level, e.g. '{used[0][0]}' at level "
                                    f"{used[0][1]}. Change those risks first.")
        return self._update(ConsequenceScale, scale_id, changes)

    def delete_consequence_scale(self, scale_id: str) -> None:
        """The risks' consequences on this scale are removed with it (each change is audited)."""
        self._delete(ConsequenceScale, scale_id)

    def _unique_scale_name(self, name: Any, own_id: Optional[str] = None) -> None:
        key = str(name or "").strip().lower()
        if any(s.name.strip().lower() == key and s.id != own_id for s in self.repo.list(ConsequenceScale)):
            raise ConflictError(f"A consequence scale named '{str(name).strip()}' already exists.")

    @staticmethod
    def scale_view(scale: ConsequenceScale) -> Dict[str, Any]:
        """The scale with each level's description and the amount to avoid it."""
        return {**scale.to_dict(), "amounts": [
            {"level": n, "description": text, "amount": nonmonetary.amount(scale.base_amount, scale.factor, n)}
            for n, text in enumerate(scale.levels, 1)]}

    # -- figures ---------------------------------------------------------------------------------

    def _non_monetary_inputs(self, risks: List[Risk]) -> Optional[Dict[str, Any]]:
        """What the non-monetary figures depend on (for the run fingerprint), or None if no risk has any."""
        used = {r.id: r.non_monetary for r in risks if r.non_monetary}
        if not used:
            return None
        ids = {e["scale_id"] for entries in used.values() for e in entries}
        scales = [{"id": s.id, "name": s.name, "levels": s.levels, "base_amount": s.base_amount, "factor": s.factor}
                  for s in self.repo.list(ConsequenceScale) if s.id in ids]
        return {"risks": dict(sorted(used.items())), "scales": sorted(scales, key=lambda s: s["id"])}

    def non_monetary_figures(self, scope: Optional[str] = None, residual: bool = True,
                             economic_mean: Optional[float] = None,
                             engine: Optional[Dict[str, Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
        """
        The expected annual amounts the organisation would pay to avoid the consequences that are not money,
        by risk and by scale (events per year incl. the drivers' levels, x the chance per event, x the
        amount of the level), with the economic expected loss and the total including both beside it.
        None when no risk in scope has such consequences, or for a customer's own perspective.
        """
        cs = self._customer_scope(scope)
        if cs and cs[0] == "customer-own":
            return None
        risks = [r for r in self._scoped_risks(scope) if r.non_monetary]
        if not risks:
            return None
        engine = engine if engine is not None else self._scoped_engine(risks, scope)
        scales = {s.id: s.to_dict() for s in self.repo.list(ConsequenceScale)}
        rows = [{"id": r.id, "name": r.name, "non_monetary": r.non_monetary,
                 "frequency": (residual and engine[r.id].get("residual_frequency")) or engine[r.id]["frequency"]}
                for r in risks if r.id in engine]
        out = nonmonetary.figures(rows, scales, economic_mean)
        out["residual"] = residual
        return out

    def non_monetary_report(self, scope: Optional[str] = None, residual: bool = True) -> Dict[str, Any]:
        """The non-monetary figures with the economic expected loss of the same risks (analytic engine)."""
        risks = self._scoped_risks(scope)
        if not risks:
            raise ValidationError("There are no risks in scope.")
        from ..domain import analytic
        engine = self._scoped_engine(risks, scope)
        try:
            economic = float(analytic.aggregate([analytic._specs(d, residual) for d in engine.values()])
                             .statistics()["mean"])
        except ValueError as e:  # incl. the engine's AccuracyError
            raise ValidationError(f"The economic expected loss cannot be calculated: {e}") from e
        out = self.non_monetary_figures(scope, residual, economic, engine)
        if out is None:
            out = nonmonetary.figures([], {}, economic)
            out["residual"] = residual
        return out

    # -- owners in structures ----------------------------------------------------------------------

    def _check_accountable_change(self, dimension_id: str, changes: Dict[str, Any]) -> None:
        """A dimension in which risks have owners keeps placing accountability until they are removed."""
        if "accountable" in changes and not changes["accountable"]:
            owned = [r.name for r in self.repo.list(Risk) if dimension_id in r.structure_owner_ids]
            if owned:
                raise ConflictError(f"{len(owned)} risk(s) have an owner in this dimension, e.g. '{owned[0]}'. "
                                    "Remove those owners before it stops placing accountability.")

    def set_structure_owner(self, risk_id: str, dimension_id: str, person_id: Optional[str]) -> Risk:
        """Names the risk's owner in a structure (a dimension that places accountability); None removes it."""
        risk = self._require(Risk, risk_id, "Risk")
        self._require(OrgDimension, dimension_id, "Dimension")
        owners = dict(risk.structure_owner_ids)
        if person_id:
            owners[dimension_id] = person_id
        else:
            owners.pop(dimension_id, None)
        return self.update_risk(risk_id, structure_owner_ids=owners)

    def _owners(self) -> Tuple[List[Risk], List[OrgDimension], Dict[str, Dict[str, Dict[str, Any]]]]:
        """
        The risks, the structures that place accountability, and for each risk its owners:
        {risk id: {"line" or dimension id: {"person_ids": [...], "source", "value"}}}. Exactly one
        person id is an owner; none or several is a gap.
        """
        risks = sorted(self.repo.list(Risk), key=lambda r: r.name.lower())
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        dims = sorted((d for d in self.repo.list(OrgDimension) if d.accountable), key=lambda d: d.name.lower())
        out: Dict[str, Dict[str, Dict[str, Any]]] = {r.id: {} for r in risks}
        for r in risks:
            if r.owner_id:
                out[r.id][LINE] = {"person_ids": [r.owner_id], "source": "risk", "value": None}
                continue
            current: Optional[str] = r.business_unit_id
            seen = set()
            while current in units and current not in seen and not units[current].risk_owner_id:
                seen.add(current)
                current = units[current].parent_id
            unit = units.get(current) if current else None
            out[r.id][LINE] = ({"person_ids": [unit.risk_owner_id], "source": "unit", "value": unit.name}
                               if unit is not None and unit.risk_owner_id else
                               {"person_ids": [], "source": None, "value": None})
        for d in dims:
            nodes = {n.id: n for n in self.repo.list(OrgNode, dimension_id=d.id)}
            member = org.effective_nodes({u.id: (u.parent_id, u.dimension_node_ids) for u in units.values()},
                                         set(nodes))
            for r in risks:
                named = r.structure_owner_ids.get(d.id)
                if named:
                    out[r.id][d.id] = {"person_ids": [named], "source": "risk", "value": None}
                    continue
                values = (set(r.dimension_node_ids) & set(nodes)) or member.get(r.business_unit_id, set())
                found = [n for n in (_node_owner(nodes, v) for v in sorted(values)) if n is not None]
                people = sorted({n.owner_id for n in found if n.owner_id})
                out[r.id][d.id] = {"person_ids": people, "source": "value" if people else None,
                                   "value": ", ".join(sorted({n.name for n in found})) or None}
        return risks, dims, out

    def _person_names(self) -> Dict[str, str]:
        return {p.id: p.name for p in self.repo.list(Person)}

    def risk_owners(self, risk_id: str) -> Dict[str, Any]:
        """A risk's owner in the line and in each structure that places accountability, and where it comes from."""
        self._require(Risk, risk_id, "Risk")
        _, dims, owners = self._owners()
        names = self._person_names()
        mine = owners[risk_id]

        def row(key: str, name: str) -> Dict[str, Any]:
            o = mine[key]
            return {"dimension_id": None if key == LINE else key, "structure": name,
                    "person_id": o["person_ids"][0] if len(o["person_ids"]) == 1 else None,
                    "person": names.get(o["person_ids"][0]) if len(o["person_ids"]) == 1 else None,
                    "candidates": [{"id": p, "name": names.get(p)} for p in o["person_ids"]]
                    if len(o["person_ids"]) > 1 else [],
                    "source": o["source"], "via": o["value"]}
        return {"risk_id": risk_id, "owners": [row(LINE, "Line")] + [row(d.id, d.name) for d in dims]}

    def accountability_overview(self) -> Dict[str, Any]:
        """
        For the line and each structure that places accountability: how many risks have exactly one owner,
        and the risks with none (nothing may fall between two chairs) or with several (owned twice).
        """
        risks, dims, owners = self._owners()
        names = self._person_names()
        rows = []
        for key, name in [(LINE, "Line")] + [(d.id, d.name) for d in dims]:
            without, twice = [], []
            for r in risks:
                people = owners[r.id][key]["person_ids"]
                brief = {"id": r.id, "name": r.name, "business_unit_id": r.business_unit_id}
                if not people:
                    without.append(brief)
                elif len(people) > 1:
                    twice.append({**brief, "owners": [{"id": p, "name": names.get(p)} for p in people]})
            rows.append({"dimension_id": None if key == LINE else key, "structure": name, "risks": len(risks),
                         "owned": len(risks) - len(without) - len(twice), "without_owner": without,
                         "owned_twice": twice})
        return {"structures": rows, "complete": all(not r["without_owner"] and not r["owned_twice"] for r in rows),
                "note": "Owners in other structures than the line apply to dimensions that place accountability."}


def _node_owner(nodes: Dict[str, OrgNode], node_id: str) -> Optional[OrgNode]:
    """The value itself if it has an owner, else the nearest value above it that has one."""
    current: Optional[str] = node_id
    seen: set = set()
    while current in nodes and current not in seen:
        if nodes[current].owner_id:
            return nodes[current]
        seen.add(current)
        current = nodes[current].parent_id
    return None


ACCOUNTABILITY_WRITE_METHODS = ("create_consequence_scale", "update_consequence_scale", "delete_consequence_scale",
                                "set_structure_owner")
