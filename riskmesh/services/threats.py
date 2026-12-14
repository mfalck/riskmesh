"""
Threats, threat actors and weaknesses (docs/THREATS.md).

A risk names the threats it comes from (what could happen, with the MITRE ATT&CK techniques they
use) and the weaknesses that would let them succeed here. A control names the ATT&CK mitigations it
implements and the techniques it stops directly. All of it describes and links: no figure changes.
"""

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import attack
from ..domain import reference as ref
from ..domain.errors import ValidationError
from ..domain.models import THREAT_ACTOR_TYPES, WEAKNESS_TYPES, Control, Risk, Threat, ThreatActor, Weakness
from .core import ServiceCore


def _ids(values: Any, kind: str, field_name: str) -> List[str]:
    if values is not None and not isinstance(values, (list, tuple)):
        raise ValidationError(f"{field_name} must be a list.")
    try:
        return attack.normalise_all(values, kind)
    except ValueError as e:
        raise ValidationError(f"{field_name}: {e}") from e


class Threats(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        from ..domain.models import ImportFile
        def _reference_versions(self) -> Dict[Tuple[str, str], List[ImportFile]]: ...
        def import_file_content(self, file_id: str) -> Tuple[str, bytes]: ...

    _attack_cache: Optional[Tuple[Tuple[str, ...], Dict[str, Any]]] = None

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
        elif isinstance(e, Control):
            e.attack_mitigation_ids = _ids(e.attack_mitigation_ids, "mitigation", "attack_mitigation_ids")
            e.technique_ids = _ids(e.technique_ids, "technique", "technique_ids")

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


THREAT_WRITE_METHODS = ("create_threat_actor", "update_threat_actor", "delete_threat_actor", "create_threat",
                        "update_threat", "delete_threat", "create_weakness", "update_weakness", "delete_weakness")
