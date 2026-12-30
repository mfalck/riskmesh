"""
Threats, threat actors and weaknesses (docs/THREATS.md).

A risk names the threats it comes from (what could happen, with the MITRE ATT&CK techniques they
use) and the weaknesses that would let them succeed here. A control names the ATT&CK mitigations it
implements and the techniques it stops directly. All of it describes and links: no figure changes.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import attack, horizon, risk_model
from ..domain import reference as ref
from ..domain.errors import ValidationError
from ..domain.models import (
    THREAT_ACTOR_TYPES,
    WEAKNESS_TYPES,
    BusinessUnit,
    Control,
    Risk,
    Threat,
    ThreatActor,
    Weakness,
)
from .control_assurance import credit
from .core import ServiceCore


def _ids(values: Any, kind: str, field_name: str) -> List[str]:
    if values is not None and not isinstance(values, (list, tuple)):
        raise ValidationError(f"{field_name} must be a list.")
    try:
        return attack.normalise_all(values, kind)
    except ValueError as e:
        raise ValidationError(f"{field_name}: {e}") from e


# a technique is covered when the controls on it stop it at least this share of the time (in place, and
# working as their tests say); below it, partly
COVERED = 0.9

class Threats(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        from ..domain.models import ImportFile
        def _reference_versions(self) -> Dict[Tuple[str, str], List[ImportFile]]: ...
        def import_file_content(self, file_id: str) -> Tuple[str, bytes]: ...
        def _descendant_ids(self, unit_id: str, units: Optional[List[BusinessUnit]] = None) -> List[str]: ...
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def get_business_unit(self, unit_id: str) -> BusinessUnit: ...
        def control_failure_rates(self, years: float = 3.0, by_reference: bool = False) -> List[Dict[str, Any]]: ...

    _attack_cache: Optional[Tuple[Tuple[str, ...], Dict[str, Any]]] = None
    _import_threats: Optional[Dict[str, Threat]] = None

    def attack_catalogue(self) -> Optional[Dict[str, Any]]:
        """
        The current version of each uploaded ATT&CK catalogue, merged: {"catalogues": [{name, version, date}],
        "techniques", "tactics", "mitigations", "groups"} by ID. None when none is uploaded.
        """
        current = [v[-1] for (kind, _), v in self._reference_versions().items() if kind == ref.ATTACK]
        if not current:
            return None
        key = tuple(sorted(f.id for f in current))
        if self._attack_cache is not None and self._attack_cache[0] == key:
            return self._attack_cache[1]
        out: Dict[str, Any] = {"catalogues": [], "techniques": {}, "tactics": {}, "mitigations": {}, "groups": {}}
        for f in sorted(current, key=lambda f: str(f.options.get("name"))):
            data = ref.read(self.import_file_content(f.id)[1])
            out["catalogues"].append({"name": f.options.get("name"), "version": f.options.get("version"),
                                      "date": f.received_at, "id": f.id})
            for part in ("techniques", "tactics", "mitigations", "groups"):
                for x in data.get(part) or []:
                    if isinstance(x, dict) and isinstance(x.get("id"), str):
                        out[part].setdefault(x["id"], x)
        self._attack_cache = (key, out)
        return out

    def attack_id_problems(self) -> List[Dict[str, Any]]:
        """
        ATT&CK IDs in use (on threats, controls and actors) that the uploaded catalogues do not have, or
        that MITRE has revoked or deprecated, with what replaces them. Nothing is renamed automatically.
        Empty without a catalogue: IDs are then only checked by their form.
        """
        cat = self.attack_catalogue()
        if cat is None:
            return []
        uses: Dict[Tuple[str, str], List[str]] = {}
        for t in self.repo.list(Threat):
            for i in t.technique_ids:
                uses.setdefault(("technique", i), []).append(f"threat {t.name}")
        for c in self.repo.list(Control):
            for i in c.technique_ids:
                uses.setdefault(("technique", i), []).append(f"control {c.name}")
            for i in c.attack_mitigation_ids:
                uses.setdefault(("mitigation", i), []).append(f"control {c.name}")
        for a in self.repo.list(ThreatActor):
            if a.attack_group_id:
                uses.setdefault(("group", a.attack_group_id), []).append(f"threat actor {a.name}")
        out = []
        for (kind, i), where in sorted(uses.items()):
            entry = cat[kind + "s"].get(i)
            if entry is None:
                problem = "not in the catalogue"
            elif entry.get("revoked"):
                problem = "revoked by MITRE"
            elif entry.get("deprecated"):
                problem = "deprecated by MITRE"
            else:
                continue
            out.append({"kind": kind, "id": i, "problem": problem, "used_by": sorted(where),
                        "replaced_by": entry.get("replaced_by") if entry else None})
        return out

    # -- validation (called from RiskService._validate) --------------------------------------------

    def _validate_threat(self, e) -> bool:
        if isinstance(e, ThreatActor):
            self._name(e, "Threat actor")
            self._enum(e.actor_type, THREAT_ACTOR_TYPES, "actor_type")
            if e.capability is not None and (isinstance(e.capability, bool) or e.capability not in (1, 2, 3, 4, 5)):
                raise ValidationError("capability must be 1-5 (1 = opportunist, 5 = most capable).")
            if e.attack_group_id is not None and str(e.attack_group_id).strip():
                e.attack_group_id = _ids([e.attack_group_id], "group", "attack_group_id")[0]
            else:
                e.attack_group_id = None
            return True
        if isinstance(e, Threat):
            self._name(e, "Threat")
            e.actor_ids = list(dict.fromkeys(e.actor_ids or []))
            e.technique_ids = _ids(e.technique_ids, "technique", "technique_ids")
            try:
                e.arrival = horizon.check_arrival(e.arrival, date.today().year)
            except ValueError as err:
                raise ValidationError(f"Threat '{e.name}': {err}") from err
            return True
        if isinstance(e, Weakness):
            self._name(e, "Weakness")
            self._enum(e.weakness_type, WEAKNESS_TYPES, "weakness_type")
            e.asset_ids = list(dict.fromkeys(e.asset_ids or []))
            e.cves = _ids(e.cves, "cve", "cves")
            return True
        return False

    def _validate_threat_links(self, e) -> None:
        """The links on risks and controls (called with their own validation)."""
        if isinstance(e, Risk):
            e.threat_ids = list(dict.fromkeys(e.threat_ids or []))
            e.weakness_ids = list(dict.fromkeys(e.weakness_ids or []))
            try:
                e.horizon = horizon.check_risk_horizon(e.horizon, risk_model.normalise_frequency)
            except ValueError as err:
                raise ValidationError(f"Risk '{e.name}': {err}") from err
            if horizon.needs_arrival(e.horizon) and self.arrival_threat(e) is None:
                raise ValidationError(f"Risk '{e.name}': its horizon depends on when a threat arrives, so it must "
                                      "name a threat that has an arrival.")
        elif isinstance(e, Control):
            e.attack_mitigation_ids = _ids(e.attack_mitigation_ids, "mitigation", "attack_mitigation_ids")
            e.technique_ids = _ids(e.technique_ids, "technique", "technique_ids")
            try:
                for k, v in horizon.check_control(e.horizon_from_year, e.stops_exposure,
                                                  e.exposure_confidentiality_years).items():
                    setattr(e, k, v)
            except ValueError as err:
                raise ValidationError(f"Control '{e.name}': {err}") from err

    def arrival_threat(self, risk: Risk) -> Optional[Threat]:
        """The first of a risk's threats that has an arrival: the one its horizon follows."""
        batch = self._import_threats  # during an import: the threats in the file
        for tid in risk.threat_ids:
            t = batch.get(tid) if batch is not None else self.repo.get(Threat, tid)
            if t is not None and t.arrival:
                return t
        return None

    # -- threat actors ------------------------------------------------------------------------------

    def create_threat_actor(self, name: str, **optional: Any) -> ThreatActor:
        return self._create(ThreatActor, name=name, **optional)

    def get_threat_actor(self, actor_id: str) -> ThreatActor:
        return self._require(ThreatActor, actor_id, "Threat actor")

    def list_threat_actors(self) -> List[ThreatActor]:
        return sorted(self.repo.list(ThreatActor), key=lambda x: x.name.lower())

    def update_threat_actor(self, actor_id: str, **changes: Any) -> ThreatActor:
        return self._update(ThreatActor, actor_id, changes)

    def delete_threat_actor(self, actor_id: str) -> None:
        """Unlinks it from its threats."""
        self._delete(ThreatActor, actor_id)

    # -- threats --------------------------------------------------------------------------------------

    def create_threat(self, name: str, **optional: Any) -> Threat:
        return self._create(Threat, name=name, **optional)

    def get_threat(self, threat_id: str) -> Threat:
        return self._require(Threat, threat_id, "Threat")

    def list_threats(self) -> List[Threat]:
        return sorted(self.repo.list(Threat), key=lambda x: x.name.lower())

    def update_threat(self, threat_id: str, **changes: Any) -> Threat:
        return self._update(Threat, threat_id, changes)

    def delete_threat(self, threat_id: str) -> None:
        """Unlinks it from risks."""
        self._delete(Threat, threat_id)

    # -- weaknesses -----------------------------------------------------------------------------------

    def create_weakness(self, name: str, **optional: Any) -> Weakness:
        return self._create(Weakness, name=name, **optional)

    def get_weakness(self, weakness_id: str) -> Weakness:
        return self._require(Weakness, weakness_id, "Weakness")

    def list_weaknesses(self) -> List[Weakness]:
        return sorted(self.repo.list(Weakness), key=lambda x: x.name.lower())

    def update_weakness(self, weakness_id: str, **changes: Any) -> Weakness:
        return self._update(Weakness, weakness_id, changes)

    def delete_weakness(self, weakness_id: str) -> None:
        """Unlinks it from risks."""
        self._delete(Weakness, weakness_id)

    # -- the register ---------------------------------------------------------------------------------

    def threat_register(self) -> Dict[str, Any]:
        """
        Actors, threats and weaknesses with what links to them: the risks of each threat and weakness,
        the threats of each actor, and the open scan findings with a weakness's CVEs.
        """
        from ..domain.models import Vulnerability
        risks = self.repo.list(Risk)
        actors = self.list_threat_actors()
        threats = self.list_threats()
        open_by_cve: Dict[str, List[str]] = {}
        for v in self.repo.list(Vulnerability):
            if v.status == "OPEN" and v.cve:
                for cve in str(v.cve).replace(",", " ").split():
                    open_by_cve.setdefault(cve.strip().upper(), []).append(v.host)
        names = {a.id: a.name for a in actors}
        cat = self.attack_catalogue()
        techniques = cat["techniques"] if cat else {}
        groups = cat["groups"] if cat else {}
        return {
            "catalogues": cat["catalogues"] if cat else [],
            "technique_names": {i: techniques[i]["name"] for t in threats for i in t.technique_ids if i in techniques},
            "group_names": {a.attack_group_id: groups[a.attack_group_id]["name"] for a in actors
                            if a.attack_group_id in groups},
            "id_problems": self.attack_id_problems(),
            "actors": [{**a.to_dict(), "threats": [t.name for t in threats if a.id in t.actor_ids]} for a in actors],
            "threats": [{**t.to_dict(), "actors": [names[i] for i in t.actor_ids if i in names],
                         "risks": [{"id": r.id, "name": r.name} for r in risks if t.id in r.threat_ids]}
                        for t in threats],
            "weaknesses": [{**w.to_dict(), "risks": [{"id": r.id, "name": r.name} for r in risks
                                                     if w.id in r.weakness_ids],
                            "open_vulnerabilities": [{"cve": c, "hosts": sorted(set(open_by_cve[c]))}
                                                     for c in w.cves if c in open_by_cve]}
                           for w in self.list_weaknesses()],
            "unlinked_risks": [{"id": r.id, "name": r.name} for r in risks
                               if (r.category or "").lower() == "cyber" and not r.threat_ids],
        }

    # -- coverage ------------------------------------------------------------------------------------

    def threat_coverage(self, unit_id: Optional[str] = None, category: Optional[str] = None) -> Dict[str, Any]:
        """
        Which ATT&CK techniques the threats on the risks in scope use, and which controls in place stop
        them (directly, through a sub-technique's parent, or through a mitigation in the catalogue).
        Gaps first, by the expected loss of their risks; by tactic when a catalogue is uploaded.
        Describes only: no figure changes (docs/THREATS.md, section 3).
        """
        from .decisions import _eal
        risks = self.repo.list(Risk)
        units: Optional[List[str]] = None
        if unit_id:
            self.get_business_unit(unit_id)  # NotFound when it is not there
            units = self._descendant_ids(unit_id)
            risks = [r for r in risks if r.business_unit_id in units]
        if category:
            risks = [r for r in risks if (r.category or "").lower() == category.strip().lower()]
        engine = self.engine_risks(risks) if risks else {}
        eal: Dict[str, float] = {}
        for r in risks:
            try:
                eal[r.id] = _eal(engine[r.id])
            except (KeyError, ValueError, TypeError):
                eal[r.id] = 0.0
        in_scope = {r.id for r in risks}
        threats = {t.id: t for t in self.repo.list(Threat)}
        actors = {a.id: a for a in self.repo.list(ThreatActor)}
        cat = self.attack_catalogue()
        techniques = cat["techniques"] if cat else {}
        mitigations = cat["mitigations"] if cat else {}

        used: Dict[str, Dict[str, Any]] = {}
        for r in risks:
            for tid in r.threat_ids:
                t = threats.get(tid)
                if t is None:
                    continue
                for tech in t.technique_ids:
                    u = used.setdefault(tech, {"risks": {}, "threats": set()})
                    u["risks"][r.id] = r.name
                    u["threats"].add(t.name)

        controls = [c for c in self.repo.list(Control) if c.implementation_status != "RETIRED"
                    and (units is None or c.business_unit_id in units or in_scope & set(c.risk_ids))]

        # a control without a stored failure rate, but with tests or findings: the failure rate they suggest
        suggested = {r["id"]: r["failure_rate"] for r in self.control_failure_rates()
                     if r["evidence"] > 0} if controls else {}

        def failure(c: Control) -> Tuple[float, str]:
            if not credit(c):
                return 1.0, "not concluded effective"
            if c.failure_rate is not None:
                return c.failure_rate, "stored"
            if c.id in suggested:
                return suggested[c.id], "suggested by its tests and findings"
            return 0.0, "none"

        def in_place(c: Control) -> float:
            """How much of the time the control is there to act: in place, and working (its tests)."""
            share = 1.0 if c.implementation_status == "IMPLEMENTED" else max(0.0, min(1.0, c.in_place or 0.0))
            return share * (1.0 - failure(c)[0])

        def effect(c: Control) -> Tuple[float, str]:
            """How much of what it covers it stops when it acts: its frequency reduction. A control that only
            reduces the loss (impact) does not stop the technique; one with no effect stated is taken as stopping
            all of it, and the row says so."""
            if c.frequency_reduction is not None:
                return float(c.frequency_reduction), "stated"
            if c.impact_reduction is not None:
                return 0.0, "reduces the loss only"
            return 1.0, "not stated"

        def stops(c: Control) -> Dict[str, str]:
            """technique -> how this control stops it."""
            out = dict.fromkeys(c.technique_ids, "directly")
            for m in c.attack_mitigation_ids:
                for t in (mitigations.get(m) or {}).get("techniques", []):
                    out.setdefault(t, f"mitigation {m}")
            return out
        reach = {c.id: stops(c) for c in controls}

        rows: List[Dict[str, Any]] = []
        for tech, u in used.items():
            found: List[Dict[str, Any]] = []
            for c in controls:
                how = reach[c.id].get(tech) or reach[c.id].get(attack.parent(tech))
                if how:
                    e, e_basis = effect(c)
                    fr, fr_basis = failure(c)
                    found.append({"id": c.id, "name": c.name, "status": c.implementation_status,
                                  "in_place": in_place(c), "effect": e, "effect_basis": e_basis,
                                  "failure_rate": fr, "failure_basis": fr_basis,
                                  "stops": in_place(c) * e, "how": how})
            # several controls on one technique: it gets through only when each of them lets it through
            degree = 1.0
            for f in found:
                degree *= 1.0 - f["stops"]
            degree = 1.0 - degree if found else 0.0
            info = techniques.get(tech) or techniques.get(attack.parent(tech)) or {}
            tactics = sorted(info.get("tactics") or [], key=attack.tactic_rank)
            rows.append({
                "id": tech, "name": (techniques.get(tech) or {}).get("name"), "tactics": tactics,
                "coverage": "covered" if degree >= COVERED else "partly" if degree > 0 else "gap",
                "in_place": round(degree, 4),
                "expected_loss": sum(eal.get(rid, 0.0) for rid in u["risks"]),
                "risks": [{"id": rid, "name": name} for rid, name in sorted(u["risks"].items(), key=lambda x: x[1])],
                "threats": sorted(u["threats"]), "controls": sorted(found, key=lambda f: (-f["stops"], f["name"])),
                "planned": [f["name"] for f in found if f["in_place"] < 1],
                "effect_not_stated": [f["name"] for f in found if f["effect_basis"] == "not stated"],
                "mitigated_only": [f["name"] for f in found if f["effect_basis"] == "reduces the loss only"],
            })
        order = {"gap": 0, "partly": 1, "covered": 2}
        rows.sort(key=lambda x: (order[x["coverage"]], -x["expected_loss"], x["id"]))

        by_tactic: Dict[str, List[str]] = {}
        for row in rows:
            for tac in row["tactics"] or ["(tactic not known)"]:
                by_tactic.setdefault(tac, []).append(row["id"])
        tactic_names = {t.get("shortname"): t.get("name") for t in (cat["tactics"].values() if cat else [])}
        tactics_out = [{"tactic": tac, "name": tactic_names.get(tac) or tac, "techniques": ids,
                        "gaps": sum(1 for r in rows if r["id"] in ids and r["coverage"] == "gap")}
                       for tac, ids in sorted(by_tactic.items(), key=lambda x: attack.tactic_rank(x[0]))]

        used_ids = set(used) | {attack.parent(t) for t in used}
        idle = [{"id": c.id, "name": c.name, "techniques": sorted(reach[c.id])} for c in controls
                if (c.technique_ids or c.attack_mitigation_ids) and reach[c.id]
                and not any(t in used_ids or attack.parent(t) in used for t in reach[c.id])]

        groups = cat["groups"] if cat else {}
        suggestions = []
        seen_groups = set()
        for r in risks:
            for tid in r.threat_ids:
                t = threats.get(tid)
                for aid in t.actor_ids if t else []:
                    a = actors.get(aid)
                    g = groups.get(a.attack_group_id) if a and a.attack_group_id else None
                    if a is None or g is None or g["id"] in seen_groups:
                        continue
                    seen_groups.add(g["id"])
                    ours = {x for th in threats.values() if aid in th.actor_ids for x in th.technique_ids}
                    ours |= {attack.parent(x) for x in ours}
                    other = [x for x in g.get("techniques", []) if x not in ours and attack.parent(x) not in ours]
                    if other:
                        suggestions.append({"actor": a.name, "group": g["id"], "group_name": g.get("name"),
                                            "techniques": [{"id": x, "name": (techniques.get(x) or {}).get("name")}
                                                           for x in other]})
        notes = []
        if cat is None:
            notes.append("No ATT&CK catalogue is uploaded: mitigations cannot be matched to techniques and tactics "
                         "are not known. Only techniques a control names directly count.")
        if not used:
            notes.append("No threat with ATT&CK techniques is linked to the risks in scope.")
        gaps = [r for r in rows if r["coverage"] == "gap"]
        return {
            "scope": {"unit_id": unit_id, "category": category, "risks": len(risks)},
            "catalogues": cat["catalogues"] if cat else [],
            "summary": {"techniques": len(rows), "covered": sum(r["coverage"] == "covered" for r in rows),
                        "partly": sum(r["coverage"] == "partly" for r in rows), "gaps": len(gaps),
                        # the whole expected loss of the risks that have at least one gap, each risk once:
                        # not the loss the gaps cause (the coverage does not say how much a technique adds)
                        "gap_expected_loss": sum(eal.get(rid, 0.0) for rid in {x["id"] for r in gaps
                                                                                 for x in r["risks"]}),
                        "risks_with_gaps": len({x["id"] for r in gaps for x in r["risks"]})},
            "techniques": rows, "tactics": tactics_out, "idle_controls": idle,
            "group_techniques": suggestions, "notes": notes,
        }

    def threat_coverage_navigator(self, unit_id: Optional[str] = None, category: Optional[str] = None
                                  ) -> Dict[str, Any]:
        """The coverage as an ATT&CK Navigator layer (JSON), to show in MITRE's Navigator."""
        cov = self.threat_coverage(unit_id, category)
        cat = (cov["catalogues"] or [{}])[0]
        rows = [{"id": r["id"], "coverage": r["coverage"],
                 "comment": "Risks: " + ", ".join(x["name"] for x in r["risks"])
                            + (". Controls: " + ", ".join(c["name"] for c in r["controls"]) if r["controls"] else
                               ". No control covers it.")} for r in cov["techniques"]]
        scope = " ".join(x for x in (category, "risks") if x) if category else "all risks"
        if unit_id:
            scope += f" in {self.get_business_unit(unit_id).name} and below"
        s = cov["summary"]
        return attack.navigator_layer(
            f"RiskMesh coverage: {scope}", "enterprise-attack", cat.get("version"), rows,
            f"{s['techniques']} techniques used by threats: {s['covered']} covered, {s['partly']} partly, "
            f"{s['gaps']} gaps. Made by RiskMesh; ATT&CK is a trademark of The MITRE Corporation.")


THREAT_WRITE_METHODS = ("create_threat_actor", "update_threat_actor", "delete_threat_actor", "create_threat",
                        "update_threat", "delete_threat", "create_weakness", "update_weakness", "delete_weakness")
