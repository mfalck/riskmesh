"""
Reference data: checked, shown before it is stored, and kept in the raw archive.

Files with the same type and name are versions of the same data. Each one is
kept, and nothing is ever replaced. The current one has the newest data (its
date), so an old file uploaded late does not take over. Storing a file
changes no risk, estimate, scale or calculation.

See domain/reference.py for the types and what is checked.
"""

import base64
import hashlib
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import reference as ref
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import BusinessUnit, ImportFile, Risk, Vulnerability
from .core import ServiceCore

FILE_KIND = "reference_data"
MAX_COMPARED_BYTES = 5_000_000   # of other reference data, when scenario ids are compared


def _info(f: ImportFile) -> Dict[str, Any]:
    o = f.options
    return {"id": f.id, "type": o.get("type"), "type_label": ref.TYPES[o["type"]][0], "name": o.get("name"),
            "number": o.get("number"), "version": o.get("version"), "date": f.received_at, "source": f.source,
            "note": f.note, "filename": f.filename, "sha256": f.sha256, "size": f.size, "rows": f.rows,
            "uploaded_at": f.created_at}


def _age(f: ImportFile) -> Tuple[Any, ...]:
    """Sorts versions of the same data: the newest data last."""
    return f.received_at or "", f.options.get("number") or 0, f.created_at or "", f.id


class ReferenceData(ServiceCore):
    # [reference] epss_url, kev_url: where to fetch the public data (default ref.FETCH_URLS)
    reference_urls: Dict[str, str] = {}
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _archive(self, file_kind: str, content: bytes, filename: str, source: Optional[str],
                     received_at: Optional[str], options: Dict[str, Any]) -> ImportFile: ...
        def _record_rows(self, file: ImportFile, rows: int) -> None: ...
        def import_file_content(self, file_id: str) -> Tuple[str, bytes]: ...

    # -- stored versions

    def _reference_versions(self) -> Dict[Tuple[str, str], List[ImportFile]]:
        """Every set of reference data (type and name) with its versions, the current one last."""
        out: Dict[Tuple[str, str], List[ImportFile]] = {}
        for f in self.repo.list(ImportFile, file_kind=FILE_KIND):
            if f.options.get("type") in ref.TYPES:
                out.setdefault((f.options["type"], str(f.options.get("name")).casefold()), []).append(f)
        for versions in out.values():
            versions.sort(key=_age)
        return out

    def list_reference_data(self) -> List[Dict[str, Any]]:
        """Each set of reference data: its current version, and all versions (the newest data first)."""
        rows = []
        for versions in self._reference_versions().values():
            listed = [{**_info(f), "current": f is versions[-1]} for f in reversed(versions)]
            rows.append({**listed[0], "versions": listed})
        return sorted(rows, key=lambda r: (r["type_label"], str(r["name"]).casefold()))

    def get_reference_data(self, file_id: str) -> Dict[str, Any]:
        """One stored version, checked again with today's rules, and what changed since the one before it."""
        for (kind, name), versions in self._reference_versions().items():
            for n, f in enumerate(versions):
                if f.id == file_id:
                    data = ref.read(self.import_file_content(f.id)[1])
                    return {**_info(f), "current": n == len(versions) - 1,
                            **self._describe(data, (kind, name), versions[n - 1] if n else None)}
        self._require(ImportFile, file_id, "Reference data")
        raise ValidationError("This archived file is not reference data.")

    # -- checking

    def _describe(self, data: Dict[str, Any], key: Tuple[str, str], before: Optional[ImportFile]) -> Dict[str, Any]:
        report = ref.check(data)
        self._compare_scenarios(data, key, report)
        changes = None
        if before is not None:
            changes = {"compared_with": _info(before),
                       **ref.compare(ref.read(self.import_file_content(before.id)[1]), data)}
        return {"errors": report.errors, "more_errors": report.more_errors, "warnings": report.warnings,
                "more_warnings": report.more_warnings, "notes": report.notes,
                "summary": [{"label": label, "value": value} for label, value in report.summary],
                "entries": report.entries, "changes": changes}

    def _compare_scenarios(self, data: Dict[str, Any], key: Tuple[str, str], report: ref.Report) -> None:
        """Scenario ids that only this file has can be typing errors."""
        mine = ref.scenario_ids(data, key[0])
        if not mine:
            return
        others = [v[-1] for k, v in self._reference_versions().items() if k != key and k[0] in ref.WITH_SCENARIOS]
        others.sort(key=lambda f: f.size)
        known, read = set(), 0
        for f in others:
            read += f.size
            if read > MAX_COMPARED_BYTES:
                report.notes.append("Scenario ids were not compared with all other reference data, "
                                    "because there is too much of it.")
                return
            known |= ref.scenario_ids(ref.read(self.import_file_content(f.id)[1]), f.options["type"])
        unknown = sorted(mine - known)
        if known and unknown:
            report.warn(f"{len(unknown)} scenario ids are not in any other reference data. Check that they are "
                        f"right: {ref.several(unknown)}.")
        if key[0] == ref.EXTERNAL:  # a scenario that is only background has no figure to compare with
            mapping = data.get("mapping")
            missing = sorted(known - {s.strip() for s in (mapping if isinstance(mapping, dict) else {})})
            if missing:
                report.notes.append(f"{len(missing)} scenarios in other reference data are neither mapped nor skipped "
                                    f"here: {ref.several(missing)}.")

    def _read_upload(self, content: bytes, filename: str, name: Optional[str],
                     data_date: Optional[str]) -> Tuple[Dict[str, Any], ref.Identity, str, str]:
        """(data, identity, name, date of the data)"""
        try:
            data = ref.read(content)
            identity = ref.identify(data)
        except ValueError as e:
            raise ValidationError(str(e)) from e
        if identity.type == ref.KEV:
            name = ref.KEV_NAME   # there is only one such catalogue
        elif identity.type == ref.EPSS:
            name = ref.EPSS_NAME
        elif identity.type == ref.ATTACK:
            name = ref.attack_name(data) or name   # one per domain; a file without one gets an error from check()
        elif identity.type == ref.FRAMEWORK:
            name = name or ref.framework_name(data)
        stem = (filename or "").rsplit(".", 1)[0]
        name = " ".join((name if name and name.strip() else stem).split())
        if not name or len(name) > 100 or not name.isprintable():
            raise ValidationError("Give the data a name of at most 100 ordinary characters.")
        if data_date and not ref.is_date(data_date):
            raise ValidationError(f"The date of the data must be a date (YYYY-MM-DD), got {ref.short(data_date)}.")
        if data_date and identity.date and data_date != identity.date:
            raise ValidationError(f"The file says its data is from {identity.date}, not {data_date}.")
        day = identity.date or data_date or date.today().isoformat()
        # a day of slack: the date can be from another time zone
        if day > (date.today() + timedelta(days=1)).isoformat():
            raise ValidationError(f"The date of the data ({day}) is in the future.")
        return data, identity, name, day

    def _from_sheet(self, content: bytes, filename: str, name: Optional[str],
                    mappings: Optional[Dict[str, str]] = None) -> Tuple[bytes, str, List[str]]:
        """A control framework given as a CSV or Excel sheet, as the full Secure Controls Framework or as an
        OSCAL catalogue becomes its JSON (domain/frameworks.py), and FIRST's EPSS file the scores of the CVEs
        in our scans (domain/exploit.py); that is what is checked and archived.
        (content, filename, notes such as rows skipped)"""
        from ..domain import exploit, frameworks
        if exploit.is_epss(filename or "", content):
            ours = {c for v in self.repo.list(Vulnerability) for c in exploit.cves(v.cve)}
            if not ours:
                raise ValidationError("Import a vulnerability scan with CVE numbers first: only the EPSS scores of "
                                      "the CVEs in your scans are kept.")
            try:
                scores, notes = exploit.from_epss(content, ours)
            except ValueError as e:
                raise ValidationError(str(e)) from e
            stem = (filename or "epss").split(".", 1)[0]
            return scores, stem + "-ours.json", notes
        try:
            made = frameworks.from_source(content, filename or "", name, mappings)
        except ValueError as e:
            raise ValidationError(str(e)) from e
        if made is None:
            return content, filename, []
        stem = (filename or "framework").rsplit(".", 1)[0]
        return made[0], (stem if stem.endswith("-catalogue") else stem + "-catalogue") + ".json" \
            if not frameworks.is_sheet(filename or "", content) else stem + ".json", made[1]

    def preview_reference_data(self, content: bytes, filename: str = "reference.json", name: Optional[str] = None,
                               data_date: Optional[str] = None,
                               mappings: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """What a file is, what is wrong with it and what it would change. Nothing is stored. mappings: for
        the full SCF, the frameworks whose requirements become equivalents, with their prefixes."""
        content, filename, skipped = self._from_sheet(content, filename, name, mappings)
        data, identity, name, day = self._read_upload(content, filename, name, data_date)
        stored = self._reference_versions()
        key = (identity.type, name.casefold())
        versions = stored.get(key, [])
        current = versions[-1] if versions else None
        out = self._describe(data, key, current)
        digest = hashlib.sha256(content).hexdigest()
        same = next((f for f in self.repo.list(ImportFile) if f.sha256 == digest), None)
        rows_left_out = [s for s in skipped if s.startswith("row ")]
        if rows_left_out:
            out["warnings"].insert(0, f"{len(rows_left_out)} rows of the sheet were left out: "
                                      f"{ref.several(rows_left_out)}.")
        out["notes"] = [s for s in skipped if not s.startswith("row ")] + out["notes"]
        if same:
            out["errors"].insert(0, f"This file is already in the archive as '{same.filename}' "
                                    f"({(same.created_at or '')[:10]}).")
        if current is not None and day < (current.received_at or ""):
            out["warnings"].insert(0, f"The data is older ({day}) than the current version ({current.received_at}). "
                                      "It can be stored, but it will not be the current version.")
        names = sorted({str(v[-1].options.get("name")) for k, v in stored.items() if k[0] == identity.type})
        if names and not versions:
            out["warnings"].insert(0, f"This will be separate data, not a new version. Data of this type is already "
                                      f"stored as: {ref.several(names)}. Use the same name to make a new version.")
        return {"type": identity.type, "type_label": ref.TYPES[identity.type][0], "name": name,
                "existing_names": names, "version": identity.version, "date": day, "date_in_file": identity.date,
                "filename": filename, "sha256": digest, "size": len(content), "rows": identity.rows,
                "becomes_current": current is None or day >= (current.received_at or ""),
                **out, "can_be_stored": not out["errors"]}

    def import_reference_data(self, content: bytes, filename: str = "reference.json", name: Optional[str] = None,
                              source: Optional[str] = None, data_date: Optional[str] = None,
                              sha256: Optional[str] = None,
                              mappings: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """
        Stores a file that has no errors. sha256: the file that was shown and
        approved; any other file is refused. The API requires it, so a client
        cannot store a file nobody saw; callers that read the file themselves
        (the command line checks it first, the demo data) may leave it out.
        """
        content, filename, _ = self._from_sheet(content, filename, name, mappings)
        if sha256 and sha256.lower() != hashlib.sha256(content).hexdigest():
            raise ConflictError("This is not the file that was checked. Check it again before it is stored.")
        data, identity, name, day = self._read_upload(content, filename, name, data_date)
        if source and (len(source) > 300 or not source.isprintable()):
            raise ValidationError("The source must be at most 300 ordinary characters.")
        errors = ref.check(data)
        if errors.errors:
            more = len(errors.errors) + errors.more_errors - 5
            raise ValidationError("The file has errors and was not stored: " + " ".join(errors.errors[:5])
                                  + (f" (and {more} more)" if more > 0 else ""))
        versions = self._reference_versions().get((identity.type, name.casefold()), [])
        if versions:
            name = str(versions[-1].options["name"])   # the same data keeps its name as it was first written
        number = 1 + max((f.options.get("number") or 0 for f in versions), default=0)
        default_source = {ref.KEV: "CISA", ref.ATTACK: "MITRE", ref.EPSS: "FIRST"}.get(identity.type)
        file = self._archive(FILE_KIND, content, filename, source or default_source, day,
                             {"type": identity.type, "name": name, "version": identity.version, "number": number})
        self._record_rows(file, identity.rows)
        return self.get_reference_data(file.id)

    def fetch_reference_data(self, kind: str, url: Optional[str] = None, timeout: float = 60) -> Dict[str, Any]:
        """
        Fetches the newest public data (kind "epss": FIRST's EPSS scores, "kev": CISA's KEV catalogue) from
        `url`, else [reference] in riskmesh.toml, else where it is published, and stores it as a new version
        when it has changed and has no errors. Https only (http only to this computer); the proxy of the
        environment (HTTPS_PROXY) is used. Returns {"status": "stored" | "unchanged", ...}.
        """
        from urllib.parse import urlsplit

        import httpx

        from ..config import is_secure_url
        from ..domain import files
        if kind not in ref.FETCH_URLS:
            raise ValidationError(f"kind must be one of {', '.join(ref.FETCH_URLS)}.")
        url = (url or self.reference_urls.get(kind) or ref.FETCH_URLS[kind]).strip()
        if not is_secure_url(url):
            raise ValidationError(f"The address must be https (got {url!r}); plain http only to this computer.")
        chunks, size = [], 0
        try:
            with httpx.stream("GET", url, timeout=timeout, follow_redirects=True) as r:
                if not is_secure_url(str(r.url)):
                    raise ValidationError(f"{url} sent us on to {r.url}, which is not https.")
                r.raise_for_status()
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > files.MAX_UPLOAD_BYTES:
                        raise ValidationError(f"{url} sent more than {files.MAX_UPLOAD_BYTES:,} bytes.")
                    chunks.append(chunk)
        except httpx.HTTPError as e:
            raise ValidationError(f"Could not fetch {url}: {e}") from e
        content = b"".join(chunks)
        filename = urlsplit(url).path.rsplit("/", 1)[-1] or f"{kind}.json"
        expected = {"epss": ref.EPSS, "kev": ref.KEV}[kind]
        try:
            shown = self.preview_reference_data(content, filename)
        except ValidationError as e:
            raise ValidationError(f"What {url} sent could not be read: {e}") from e
        if shown["type"] != expected:
            raise ValidationError(f"{url} did not send {ref.TYPES[expected][0]} but {shown['type_label']}.")
        if any("already in the archive" in e for e in shown["errors"]):
            return {"status": "unchanged", "url": url, "type_label": shown["type_label"], "date": shown["date"]}
        if not shown["can_be_stored"]:
            raise ValidationError(f"What {url} sent has errors and was not stored: " + " ".join(shown["errors"][:3]))
        stored = self.import_reference_data(content, filename, shown["name"], urlsplit(url).hostname, None,
                                            shown["sha256"])
        return {"status": "stored", "url": url, **stored}

    # -- risks and scenarios

    def scenario_overlap(self) -> Dict[str, Any]:
        """
        Risks that may describe the same loss, and so count twice in the totals: two risks with the same
        scenario, and risks whose scenarios are in the same group of the current scenario overlap reference
        data. For review: nothing is merged or left out. Also the scenario ids of risks that no reference
        data knows (they may be typing errors).
        """
        current = [(kind, v[-1]) for (kind, _), v in self._reference_versions().items() if kind in ref.WITH_SCENARIOS]
        datas = [(kind, f, ref.read(self.import_file_content(f.id)[1])) for kind, f in current]
        titles: Dict[str, str] = {}
        known: set = set()
        for kind, _, data in datas:
            known |= ref.scenario_ids(data, kind)
            if kind == ref.SCENARIOS:
                for sc in data.get("scenarios") or []:
                    if isinstance(sc, dict) and isinstance(sc.get("id"), str) and isinstance(sc.get("title"), str):
                        titles[sc["id"].strip()] = sc["title"]
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        risks = sorted((r for r in self.repo.list(Risk) if r.scenario_ids), key=lambda r: r.name.casefold())
        by_scenario: Dict[str, List[Risk]] = {}
        for r in risks:
            for sc in r.scenario_ids:
                by_scenario.setdefault(sc, []).append(r)

        def row(r: Risk, scenarios: List[str]) -> Dict[str, Any]:
            unit = units.get(r.business_unit_id)
            return {"id": r.id, "name": r.name, "business_unit": unit.name if unit else None,
                    "scenarios": [{"id": sc, "title": titles.get(sc)} for sc in scenarios]}

        same = [{"scenario": {"id": sc, "title": titles.get(sc)}, "risks": [row(r, [sc]) for r in rs]}
                for sc, rs in sorted(by_scenario.items()) if len(rs) > 1]
        groups = []
        for kind, f, data in datas:
            if kind != ref.OVERLAP:
                continue
            for g in data.get("groups") or []:
                if not isinstance(g, dict):
                    continue
                group_id = g.get("id")
                members = [m.strip() for m in g.get("members") or [] if isinstance(m, str) and m.strip()]
                found: Dict[str, Tuple[Risk, List[str]]] = {}
                for m in members:
                    for r in by_scenario.get(m, []):
                        found.setdefault(r.id, (r, []))[1].append(m)
                if len(found) > 1:
                    keep = g.get("keep") if isinstance(g.get("keep"), str) else None
                    groups.append({"file": f.options.get("name"), "group": group_id, "label": g.get("label"),
                                   "keep": keep, "members": members,
                                   "risks": [row(r, scs) for r, scs in found.values()]})
        unknown = [row(r, [sc for sc in r.scenario_ids if sc not in known]) for r in risks] if known else []
        return {"linked_risks": len(risks), "reference_data": bool(datas),
                "same_scenario": same, "groups": groups, "unknown": [u for u in unknown if u["scenarios"]]}

    @staticmethod
    def _reference_error(f: ImportFile) -> Optional[str]:
        """
        Why the facts stored with reference data do not fit the file itself, or
        None. Only facts that are always read in the same way are compared, so a
        backup can be restored after the other checks have become stricter.
        """
        if f.file_kind != FILE_KIND:
            return None
        try:
            identity = ref.identify(ref.read(base64.b64decode(f.content_b64)))
        except ValueError as e:
            return f"it is not reference data ({e})"
        o = f.options if isinstance(f.options, dict) else {}
        name, number = o.get("name"), o.get("number")
        if (o.get("type"), o.get("version"), f.rows) != (identity.type, identity.version, identity.rows) \
                or not ref.is_date(f.received_at) or (identity.date and f.received_at != identity.date):
            return "its type, version, date or number of rows does not fit the file"
        if not isinstance(name, str) or not name.strip() or len(name) > 100 or type(number) is not int or number < 1 \
                or (identity.type == ref.KEV and name != ref.KEV_NAME) \
                or (identity.type == ref.EPSS and name != ref.EPSS_NAME) \
                or (identity.type == ref.ATTACK and name != ref.attack_name(ref.read(base64.b64decode(f.content_b64)))):
            return "its name or number is not valid"
        return None


REFERENCE_WRITE_METHODS = ("import_reference_data",)
