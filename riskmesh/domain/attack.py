"""
MITRE ATT&CK identifiers, and CVE numbers on weaknesses.

Threats name the ATT&CK techniques they use (T1566, T1566.001), controls the ATT&CK mitigations
they implement (M1032) or the techniques they stop directly, and a threat actor may match an ATT&CK
group (G0034). Without an uploaded catalogue an identifier is only checked by its form; names and
tactics come from the catalogue (docs/THREATS.md).

ATT&CK is a trademark of The MITRE Corporation, and the catalogue is MITRE's work, used under its
terms of use. No part of the catalogue is shipped with RiskMesh.
"""

import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Set

TECHNIQUE = re.compile(r"T\d{4}(\.\d{3})?")
MITIGATION = re.compile(r"M\d{4}")
GROUP = re.compile(r"G\d{4}")
TACTIC = re.compile(r"TA\d{4}")
CVE = re.compile(r"CVE-\d{4}-\d{4,}")

KINDS = {"technique": (TECHNIQUE, "T1566 or T1566.001"), "mitigation": (MITIGATION, "M1032"),
         "group": (GROUP, "G0034"), "cve": (CVE, "CVE-2024-3400")}


def normalise(value: str, kind: str) -> str:
    """'t1566.001 ' -> 'T1566.001'; ValueError says what the form must be."""
    pattern, example = KINDS[kind]
    text = str(value).strip().upper()
    if not pattern.fullmatch(text):
        raise ValueError(f"'{str(value).strip()}' is not an ATT&CK {kind} ID (e.g. {example})."
                         if kind != "cve" else f"'{str(value).strip()}' is not a CVE number (e.g. {example}).")
    return text


def normalise_all(values: Optional[Iterable[str]], kind: str) -> List[str]:
    """Each value normalised, repeats removed, in the order given."""
    return list(dict.fromkeys(normalise(v, kind) for v in values or [] if str(v).strip()))


def parent(technique_id: str) -> str:
    """T1566.001 -> T1566 (a technique is its own parent)."""
    return technique_id.split(".", 1)[0]


# -- the catalogue: MITRE's STIX bundle -> RiskMesh's extract ---------------------------------------------

MAX_STIX_BYTES = 150_000_000   # the official Enterprise bundle is about 45 MB
DOMAINS = {"enterprise-attack": "Enterprise", "ics-attack": "ICS", "mobile-attack": "Mobile"}
EXTRACT_FORMAT = 1


def catalogue_name(domain: str) -> str:
    """The fixed name of a catalogue's reference data, so each upload is a new version of the same data."""
    return f"MITRE ATT&CK {DOMAINS.get(domain, domain)}"


def _external_id(obj: Dict[str, Any], pattern: "re.Pattern[str]") -> Optional[str]:
    for r in obj.get("external_references") or []:
        if isinstance(r, dict) and r.get("source_name") in ("mitre-attack", "mitre-ics-attack", "mitre-mobile-attack"):
            value = r.get("external_id")
            if isinstance(value, str) and pattern.fullmatch(value):
                return value
    return None


def read_stix(content: bytes) -> Dict[str, Any]:
    """MITRE's STIX 2 bundle as JSON; ValueError says why it cannot be used."""
    if not content:
        raise ValueError("The file is empty.")
    if len(content) > MAX_STIX_BYTES:
        raise ValueError(f"The file is larger than {MAX_STIX_BYTES // 1_000_000} MB.")
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except UnicodeDecodeError as e:
        raise ValueError("The file is not UTF-8 text.") from e
    except json.JSONDecodeError as e:
        raise ValueError(f"The file is not valid JSON (line {e.lineno}, column {e.colno}: {e.msg}).") from e
    except RecursionError as e:
        raise ValueError("The file has too many levels inside each other.") from e
    if not isinstance(data, dict) or data.get("type") != "bundle" or not isinstance(data.get("objects"), list):
        raise ValueError("This is not a STIX bundle: MITRE ATT&CK's file has \"type\": \"bundle\" and a list "
                         "\"objects\" (e.g. enterprise-attack.json).")
    return data


def is_stix(content: bytes) -> bool:
    """Whether a file looks like a STIX bundle rather than an extract (without reading all of it)."""
    head = content[:4096].decode("utf-8-sig", errors="ignore")
    return '"bundle"' in head and '"objects"' in head and '"techniques"' not in head


def extract(bundle: Dict[str, Any], source_sha256: str) -> Dict[str, Any]:
    """
    What RiskMesh keeps of a catalogue: tactics, techniques (with revoked and deprecated ones, and what
    replaces them), mitigations and groups with the techniques they address or use. Sorted, so the same
    bundle always gives the same extract. ValueError when it has no ATT&CK techniques.
    """
    objects = [o for o in bundle["objects"] if isinstance(o, dict)]
    by_ref: Dict[str, Dict[str, Any]] = {o["id"]: o for o in objects if isinstance(o.get("id"), str)}
    tactics: Dict[str, Dict[str, Any]] = {}
    techniques: Dict[str, Dict[str, Any]] = {}
    mitigations: Dict[str, Dict[str, Any]] = {}
    groups: Dict[str, Dict[str, Any]] = {}
    domains: Set[str] = set()
    for o in objects:
        t = o.get("type")
        domains |= {d for d in o.get("x_mitre_domains") or [] if isinstance(d, str)}
        if t == "x-mitre-tactic" and not o.get("revoked"):
            tid = _external_id(o, TACTIC)
            if tid:
                tactics[tid] = {"id": tid, "name": str(o.get("name") or ""), "shortname": str(o.get("x_mitre_shortname") or "")}
        elif t == "attack-pattern":
            tid = _external_id(o, TECHNIQUE)
            if tid:
                phases = [p.get("phase_name") for p in o.get("kill_chain_phases") or []
                          if isinstance(p, dict) and str(p.get("kill_chain_name", "")).startswith("mitre-")]
                techniques[tid] = {"id": tid, "name": str(o.get("name") or ""),
                                   "tactics": sorted({p for p in phases if isinstance(p, str)}),
                                   "platforms": sorted({p for p in o.get("x_mitre_platforms") or [] if isinstance(p, str)}),
                                   "revoked": bool(o.get("revoked")), "deprecated": bool(o.get("x_mitre_deprecated")),
                                   "replaced_by": None}
        elif t == "course-of-action" and not o.get("revoked") and not o.get("x_mitre_deprecated"):
            mid = _external_id(o, MITIGATION)
            if mid:
                mitigations[mid] = {"id": mid, "name": str(o.get("name") or ""), "techniques": set()}
        elif t == "intrusion-set" and not o.get("revoked") and not o.get("x_mitre_deprecated"):
            gid = _external_id(o, GROUP)
            if gid:
                groups[gid] = {"id": gid, "name": str(o.get("name") or ""),
                               "aliases": sorted({a for a in o.get("aliases") or [] if isinstance(a, str)} - {o.get("name")}),
                               "techniques": set()}
    if not techniques:
        raise ValueError("The bundle has no MITRE ATT&CK techniques.")

    def ext(ref: Any, pattern: "re.Pattern[str]") -> Optional[str]:
        obj = by_ref.get(ref) if isinstance(ref, str) else None
        return _external_id(obj, pattern) if obj else None
    for o in objects:
        if o.get("type") != "relationship" or o.get("revoked") or o.get("x_mitre_deprecated"):
            continue
        kind, src, dst = o.get("relationship_type"), o.get("source_ref"), o.get("target_ref")
        target = ext(dst, TECHNIQUE)
        if kind == "mitigates" and target:
            mid = ext(src, MITIGATION)
            if mid in mitigations:
                mitigations[mid]["techniques"].add(target)
        elif kind == "uses" and target:
            gid = ext(src, GROUP)
            if gid in groups:
                groups[gid]["techniques"].add(target)
        elif kind == "revoked-by":
            old, new = ext(src, TECHNIQUE), target
            if old in techniques and new and new != old:
                techniques[old]["replaced_by"] = new
    collection = next((o for o in objects if o.get("type") == "x-mitre-collection"), {})
    domain = next(iter(sorted(domains & set(DOMAINS))), None) or next(iter(sorted(domains)), "enterprise-attack")
    version = collection.get("x_mitre_version")
    modified = collection.get("modified") or max((str(o.get("modified") or "") for o in objects), default="")
    return {
        "attack": {"format": EXTRACT_FORMAT, "domain": domain, "name": catalogue_name(domain),
                   "version": version if isinstance(version, str) else None,
                   "modified": modified[:10] if isinstance(modified, str) and modified else None,
                   "source": str(collection.get("name") or "MITRE ATT&CK"), "source_sha256": source_sha256,
                   "notice": "MITRE ATT&CK is a trademark of The MITRE Corporation. The catalogue is MITRE's work, "
                             "used under its terms of use."},
        "tactics": sorted(tactics.values(), key=lambda x: x["id"]),
        "techniques": sorted(techniques.values(), key=lambda x: x["id"]),
        "mitigations": [{**m, "techniques": sorted(m["techniques"])} for m in sorted(mitigations.values(), key=lambda x: x["id"])],
        "groups": [{**g, "techniques": sorted(g["techniques"])} for g in sorted(groups.values(), key=lambda x: x["id"])],
    }


def extract_bytes(content: bytes) -> bytes:
    """The extract of a STIX bundle, as the JSON file that is stored as reference data."""
    data = extract(read_stix(content), hashlib.sha256(content).hexdigest())
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8")


# -- the Enterprise matrix's tactics in MITRE's order (their short names) -----------------------------------

TACTIC_ORDER = ("reconnaissance", "resource-development", "initial-access", "execution", "persistence",
                "privilege-escalation", "defense-evasion", "credential-access", "discovery", "lateral-movement",
                "collection", "command-and-control", "exfiltration", "impact")


def tactic_rank(shortname: str) -> int:
    return TACTIC_ORDER.index(shortname) if shortname in TACTIC_ORDER else len(TACTIC_ORDER)


# -- ATT&CK Navigator layer ------------------------------------------------------------------------------

NAVIGATOR_COLORS = {"covered": "#57ab5a", "partly": "#f2c744", "gap": "#e5534b"}
NAVIGATOR_SCORES = {"covered": 100, "partly": 50, "gap": 0}


def navigator_layer(name: str, domain: str, attack_version: Optional[str], rows: List[Dict[str, Any]],
                    description: str = "") -> Dict[str, Any]:
    """
    An ATT&CK Navigator layer (format 4.5) with each technique in use coloured by its coverage, for MITRE's
    own Navigator. rows: {"id", "coverage" (covered/partly/gap), "comment"}.
    """
    versions: Dict[str, str] = {"navigator": "5.1.0", "layer": "4.5"}
    if attack_version:
        versions["attack"] = attack_version.split(".")[0]
    return {
        "name": name[:200], "versions": versions, "domain": domain, "description": description[:1000],
        "techniques": [{"techniqueID": r["id"], "score": NAVIGATOR_SCORES[r["coverage"]],
                        "color": NAVIGATOR_COLORS[r["coverage"]], "comment": r.get("comment", "")[:1000],
                        "enabled": True, "showSubtechniques": "." in r["id"]} for r in rows],
        "gradient": {"colors": [NAVIGATOR_COLORS["gap"], NAVIGATOR_COLORS["partly"], NAVIGATOR_COLORS["covered"]],
                     "minValue": 0, "maxValue": 100},
        "legendItems": [{"label": "Covered by a control in place", "color": NAVIGATOR_COLORS["covered"]},
                        {"label": "Partly covered", "color": NAVIGATOR_COLORS["partly"]},
                        {"label": "Gap: used by a threat, not covered", "color": NAVIGATOR_COLORS["gap"]}],
        "hideDisabled": False, "selectTechniquesAcrossTactics": True, "selectSubtechniquesWithParent": False,
        "metadata": [{"name": "made by", "value": "RiskMesh"}],
    }
