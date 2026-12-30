"""
Business tier. All rules live here: validation, references between
entities, cascades on delete, audit trail, derived scores, import/export
and the quantitative model.

It depends only on the `Repository` interface, so it works unchanged with
the JSON, SQL and Neo4j backends, and it knows nothing about HTTP or GUIs.
"""

import functools
import logging
import math
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple, cast

from coremesh.audit import verify_chain

from ..domain import analytic, audit, decisions, methods, risk_model
from ..domain import dependence as copulas
from ..domain import events as risk_events
from ..domain.consequences import Severity
from ..domain.errors import ConflictError, NotFoundError, ValidationError
from ..domain.models import (
    BACKUP_TYPES,
    CONTROL_EVENT_STATUSES,
    CONTROL_EVENT_TYPES,
    CONTROL_TYPES,
    DATA_TYPES,
    ENTITY_TYPES,
    IMPLEMENTATION_STATUSES,
    ORGANIZATION_TYPES,
    REFERENCES,
    RISK_EVENT_STATUSES,
    RISK_EVENT_TYPES,
    TEST_DIMENSIONS,
    VERIFIED_TYPES,
    AnalysisRun,
    ApiToken,
    Asset,
    AuditEntry,
    BusinessUnit,
    Control,
    ControlEvent,
    CurrencySetting,
    DatasetInfo,
    Entity,
    ImportFile,
    OrgEvent,
    OrgNode,
    Person,
    Risk,
    RiskEvent,
    SandboxRecord,
    Threat,
    User,
)
from .acceptance import ACCEPTANCE_WRITE_METHODS, RiskTreatment
from .accountability import ACCOUNTABILITY_WRITE_METHODS, Accountability
from .anchors import ANCHOR_WRITE_METHODS, AnchorAdmin
from .assurance import ASSURANCE_WRITE_METHODS, AssuranceReports
from .branding import Branding
from .closing import CLOSING_WRITE_METHODS, Closing
from .core import ScoringScale, _is_optional, _now, _package_version, build_hash  # noqa: F401
from .currency import Currencies
from .customer_access import CUSTOMER_ACCESS_ADMIN, CUSTOMER_ACCESS_WRITE_METHODS, CustomerAccess
from .customer_report import CustomerReport
from .decision_log import DECISION_LOG_WRITE_METHODS, DecisionLog
from .decisions import DECISION_WRITE_METHODS, Decisions
from .dependencies import Dependencies
from .dora import DoraExtract
from .drivers import DRIVER_WRITE_METHODS, Drivers
from .effectiveness import EFFECTIVENESS_WRITE_METHODS, Effectiveness
from .evidence import EVIDENCE_WRITE_METHODS, Evidence
from .excel import ExcelExchange
from .frameworks import FRAMEWORK_WRITE_METHODS, ControlFrameworks
from .incidents import INCIDENT_WRITE_METHODS, Incidents
from .insurance import INSURANCE_WRITE_METHODS, Insurance
from .integration import last_syncs
from .kri_outlook import KriOutlook
from .kris import KRI_WRITE_METHODS, KrisFindings
from .management_report import ManagementReport
from .objectives import OBJECTIVE_WRITE_METHODS, Objectives
from .organisation import ORGANISATION_WRITE_METHODS, Organisation
from .patterns import Patterns
from .portfolio import PORTFOLIO_WRITE_METHODS, Portfolio
from .projection import Horizon
from .questions import Questions
from .reference import REFERENCE_WRITE_METHODS, ReferenceData
from .register import REGISTER_WRITE_METHODS, RiskRegister
from .reporting import REPORTING_WRITE_METHODS, Reporting
from .role_dashboard import RoleDashboard
from .sandboxes import SANDBOX_WRITE_METHODS, Promotion, Sandboxes
from .scenarios import SCENARIO_WRITE_METHODS, Scenarios
from .shared_weakness import SHARED_WRITE_METHODS, SharedWeaknesses
from .sheet_import import SHEET_IMPORT_WRITE_METHODS, SheetImport
from .significance import Significance
from .soundness import Soundness
from .third_party import THIRD_PARTY_WRITE_METHODS, ThirdParty
from .threats import THREAT_WRITE_METHODS, Threats
from .tour import Tour
from .unit_view import UnitView
from .users import USER_WRITE_METHODS, UserAdmin, token_state

log = logging.getLogger(__name__)

EXPORT_VERSION = "3.0"
BACKUP_FORMAT_VERSION = 1  # backup_data(); restore_data() reads only this version
CONTROL_TEST_SCORE = {"PASSED": 1.0, "PARTIAL": 0.5, "FAILED": 0.0}
RECORDED_RESULTS = tuple(CONTROL_TEST_SCORE)   # a control test's result: evidence once recorded


def _finite(e: Entity) -> None:
    """NaN and infinity cannot be calculated with, compared or sent as JSON: refused in every field, at any depth."""
    waiting: List[Tuple[str, Any]] = [(f, v) for f, v in e.to_dict().items()]
    while waiting:
        where, value = waiting.pop()
        if isinstance(value, float) and not math.isfinite(value):
            raise ValidationError(f"{type(e).__name__} {where}: numbers must be finite (not {value}).")
        if isinstance(value, dict):
            waiting.extend((f"{where}.{k}", v) for k, v in value.items())
        elif isinstance(value, (list, tuple)):
            waiting.extend((f"{where}[{i}]", v) for i, v in enumerate(value))


# the copula of the calculation this thread is in (None: the one chosen), see RiskService._with_copula
_PINNED_COPULA: ContextVar[Optional[copulas.Copula]] = ContextVar("riskmesh_copula", default=None)


# what an estimate is made of: a change of anything else does not make it newer (the model card's "old" estimates)
ESTIMATE_FIELDS = frozenset(("frequency", "impact", "residual_frequency", "residual_impact", "events", "method",
                             "method_inputs"))
MANY_A_YEAR = 1_000        # more events a year than this looks like a wrong unit
LARGE_LOSS_BANDS = 1_000   # so does an average loss this many times the highest band of the scale


def _no_numbers_as_text(value: Any, name: str) -> None:
    """Refuses "1e3" or "1.000" in an estimate: as text, what was meant is a guess (a thousand or one?)."""
    if isinstance(value, dict):
        for k, v in value.items():
            if k not in ("name", "id", "note", "description", "method_version"):
                _no_numbers_as_text(v, f"{name}.{k}")
    elif isinstance(value, (list, tuple)):
        for v in value:
            _no_numbers_as_text(v, name)
    elif isinstance(value, str):
        try:
            float(value)
        except ValueError:
            return
        raise ValidationError(f"{name}: {value[:40]!r} is text; give it as a number (without quotes).")


class RiskService(Currencies, UserAdmin, AnchorAdmin, Closing, Reporting, ThirdParty, Portfolio, Incidents, DoraExtract, Evidence,
                  Objectives, Threats, Decisions, Insurance, Drivers,
                  Scenarios, CustomerReport, RoleDashboard, ManagementReport, Significance, ExcelExchange, KrisFindings,
                  ReferenceData, Organisation, Accountability, Tour, Sandboxes, Promotion, Branding, SheetImport, KriOutlook,
                  Patterns, ControlFrameworks, AssuranceReports, Horizon, RiskTreatment, DecisionLog, Dependencies,
                  RiskRegister, CustomerAccess, Questions, SharedWeaknesses, Effectiveness,
                  Soundness, UnitView):

    # How much to calculate (analysis.interactive / analysis.reports in the config): "exact" adds the
    # risks up exactly with the analytic engine and leaves their dependence out (said in a note);
    # "full" includes the dependence: exactly where the analytic engine can (domain/conditional.py),
    # otherwise by simulation.
    calculation: Dict[str, str] = {"interactive": "exact", "reports": "full"}
    # How correlated risks' bad years are joined (analysis.copula, degrees_of_freedom and tail_stress in
    # the config; see domain/dependence.py). The Gaussian copula without stress is the default.
    _chosen_copula: copulas.Copula = copulas.GAUSSIAN

    @property
    def copula(self) -> copulas.Copula:
        """The copula of the calculation this thread is in, or the one chosen."""
        return _PINNED_COPULA.get() or self._chosen_copula

    @contextmanager
    def _with_copula(self, copula: copulas.Copula) -> Iterator[None]:
        """
        One copula for a whole calculation in this thread, whatever is chosen meanwhile: the API's
        requests share this service, so a result must never be stored under another copula than its own.
        """
        token = _PINNED_COPULA.set(copula)
        try:
            yield
        finally:
            _PINNED_COPULA.reset(token)

    def set_copula(self, copula: Optional[str] = None, degrees_of_freedom: Optional[float] = None,
                   tail_stress: Optional[float] = None) -> Dict[str, Any]:
        """
        Chooses the copula for the calculations of this service from now on (checked; ValidationError if
        not allowed). Stored runs keep theirs: the copula is part of a run's settings when it is not the
        default, so a run with another one is never reused for it.
        """
        self._chosen_copula = copulas.Copula.make(copula, degrees_of_freedom, tail_stress)
        return self.copula_info()

    def copula_info(self) -> Dict[str, Any]:
        """The copula in use, in words too, and what can be chosen."""
        return {**self.copula.as_dict(), "name": self.copula.name(), "default": self.copula.is_default,
                "choices": list(copulas.COPULAS), "reach": self._copula_reach(self.repo.list(Risk)),
                "degrees_of_freedom_range": [copulas.LEAST_DEGREES_OF_FREEDOM, copulas.MOST_DEGREES_OF_FREEDOM]}

    def _copula_reach(self, risks: List[Risk], means: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        """
        How much of the portfolio the t-copula or the tail stress can reach: only risks with a correlation. The
        others keep their independence in the worst years too, so the stress depends on which pairs are entered.
        """
        ids = [r.id for r in risks]
        paired = {i for a, b, rho in self.correlation_pairs(ids) if rho for i in (a, b)}
        if means is None:
            g = self._graph()
            means = {r.id: float(self.risk_scores(r, g)["residual"]["expected_annual_loss"] or 0) for r in risks}
        total = sum(means.values())
        return {"risks": len(paired), "of": len(ids),
                "share_of_expected_loss": sum(means.get(i, 0.0) for i in paired) / total if total else 0.0}

    def _copula_params(self) -> Dict[str, Any]:
        """For a run's settings: the copula, only when it is not the default (earlier runs keep their fingerprints)."""
        return {} if self.copula.is_default else {"copula": self.copula.as_dict()}

    def as_one_change(self, work: Callable[[], Any]) -> Any:
        """Runs work (calls of this service) as one write: all of it or nothing, stored once at the end."""
        return work()

    def reset_all(self) -> None:
        """
        Deletes all risk data, runs and the audit log (demo/testing); the chain
        starts again. Users and their tokens are kept (otherwise nobody could log
        in afterwards) and are recorded at the start of the new chain.
        """
        users, tokens = self.repo.list(User), self.repo.list(ApiToken)
        self.repo.clear()
        self._head = None
        self._last_audit_ts = None
        self._settings_noted = False   # the new chain starts without them
        for t in tokens:
            self.repo.save(t)
        for u in users:
            self._save(u, "CREATE", details=f"{u.username} (kept when the data was reset)", stamp=False)
        for t in tokens:
            if t.token_type == "api":   # an API key the log does not know is an error (check_tokens)
                self._audit("TOKEN", t.kind, t.id, f"API token '{t.name}' (kept when the data was reset)",
                            state=token_state(t))

    # =====================================================================
    # Example data: marked as such wherever it goes (riskmesh demo)
    # =====================================================================

    def dataset_info(self) -> Optional[DatasetInfo]:
        """What the data is, if it is an example: None for real data."""
        found = self.repo.list(DatasetInfo)
        return found[0] if found else None

    @property
    def is_demo(self) -> bool:
        info = self.dataset_info()
        return bool(info and info.demo)

    def demo_notice(self) -> Optional[str]:
        """The line every client and report shows on example data; None for real data."""
        info = self.dataset_info()
        if not (info and info.demo):
            return None
        return (f"DEMO DATA - {info.title}: an invented organisation, not real figures"
                + (f" (dates relative to {info.loaded_on})" if info.loaded_on else ""))

    def check_can_load_example(self) -> None:
        """
        Example data replaces everything, so it is only loaded where nothing real can be lost: in a
        workspace without data, or one that already holds example data.
        """
        if self.is_sandbox:
            raise ConflictError("Example data is not loaded into a sandbox: load it in a workspace of its own.")
        if self.is_demo:
            return
        if any(self.repo.list(cls) for cls in DATA_TYPES if cls not in (DatasetInfo, CurrencySetting)):
            raise ConflictError(
                "This workspace holds data that is not example data, and loading an example would delete it. "
                "Load the example in a workspace of its own: add one to the configuration, e.g. "
                "[workspaces.demo] with its own storage, and use `riskmesh -w demo demo`.")

    def mark_dataset(self, name: str, title: str, loaded_on: Optional[str] = None,
                     description: Optional[str] = None) -> DatasetInfo:
        """Marks the data as an example. Only for data that was just loaded by `riskmesh demo`."""
        for old in self.repo.list(DatasetInfo):
            self._delete(DatasetInfo, old.id)
        return self._create(DatasetInfo, name=name, title=title, demo=True, loaded_on=loaded_on,
                            description=description)

    # =====================================================================
    # Backup and restore (everything, including the audit trail)
    # =====================================================================

    def backup_data(self) -> Dict[str, Any]:
        """
        A complete copy: risk data, audit trail, runs and users. Unlike
        export_data() it can rebuild a system with its history intact, also on
        a different backend. Contains password hashes: keep backups as
        confidential as the database itself. Login sessions and API keys are
        not in it (see restore_data).
        """
        content = {cls.kind: [e.to_dict() for e in self.repo.list(cls)] for cls in BACKUP_TYPES}
        head = self.repo.latest(AuditEntry, "seq")
        return {
            "format": "riskmesh-backup",
            "format_version": BACKUP_FORMAT_VERSION,
            "package_version": _package_version(),
            "created_at": _now(),
            "audit_head_seq": head.seq if head else 0,
            "audit_head_hash": head.hash if head else audit.GENESIS,
            "content_sha256": audit.sha256(content),
            "content": content,
        }

    def restore_data(self, backup: Dict[str, Any], force: bool = False,
                     accept_failed_verification: bool = False, accept_lost_anchors: bool = False) -> Dict[str, Any]:
        """A backup brought back as it was, also what ContractMesh or AssuranceMesh owns: see _restore_data."""
        with self.syncing():
            return self._restore_data(backup, force, accept_failed_verification, accept_lost_anchors)

    def _restore_data(self, backup: Dict[str, Any], force: bool = False,
                      accept_failed_verification: bool = False, accept_lost_anchors: bool = False) -> Dict[str, Any]:
        """
        Restores a backup into this (empty) storage exactly as it was. With force=True existing
        data is deleted first.

        Nothing is kept unless the restored data passes: the backup's shape and checksum are
        checked first, then the audit chain and the data are verified, and the head the backup
        declares compared, inside the same transaction. A backup that fails is refused and the
        storage keeps what it had. The checksum alone proves nothing: whoever rewrites a backup
        can compute it again. accept_failed_verification=True keeps a backup that fails (to
        recover a system whose own verification already failed) and reports the failure.

        The restored log ends with a RESTORE entry: what was restored, over what. A backup that lacks anchors
        the storage has is older than they are, or was rewritten; it is refused unless
        accept_lost_anchors=True, which is recorded too.

        Login sessions and API keys are never restored, also not from older backups that contain
        them: users log in again and create new API keys. The audit trail does not record them in
        a form verify_audit() can compare, so a backup rewritten with a token whose secret the
        writer knows would otherwise be restored as valid.
        """
        content = self._backup_content(backup)
        replaced = self.repo.latest(AuditEntry, "seq")
        known = [a.to_dict() for a in self.list_anchors()]
        lost: List[Dict[str, Any]] = []
        self._settings_noted = False   # the restored log may have others
        try:
            with self.repo.transaction():
                if any(self.repo.list(cls) for cls in ENTITY_TYPES):
                    if not force:
                        raise ConflictError("The target storage is not empty; restore with force=True to replace it.")
                    self.repo.clear()
                counts = {}
                for cls in BACKUP_TYPES:
                    rows = content.get(cls.kind, [])
                    for row in rows:
                        try:
                            self.repo.save(cls.from_dict(row))
                        except (TypeError, ValueError, KeyError) as e:
                            raise ValidationError(f"The backup's {cls.kind} {row['id']} cannot be read: {e}") from e
                    counts[cls.kind] = len(rows)
                self._head = None
                self._last_audit_ts = None
                result = self.verify_audit()
                for field, name in (("head_seq", "audit_head_seq"), ("head_hash", "audit_head_hash")):
                    if result[field] != backup.get(name):
                        result["ok"] = False
                        result["chain_errors"].append({"seq": result["head_seq"], "error":
                                                       f"the restored chain's head differs from the backup's {name}"})
                if not result["ok"] and not accept_failed_verification:
                    problems = [e["error"] for e in result["chain_errors"] + result["data_errors"]
                                + result["anchor_errors"]]
                    raise ValidationError(
                        "The backup failed verification and was not restored; the storage is unchanged. "
                        + "; ".join(problems[:5]) + (f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""))
                lost = self.missing_anchors(known, {e.seq: e for e in self.repo.list(AuditEntry)})
                if lost and not accept_lost_anchors:
                    raise ConflictError(
                        f"The backup does not contain {len(lost)} of the {len(known)} anchors that are here (the "
                        f"newest at entry #{max(a['seq'] for a in lost)}): it is older than them, or its log was "
                        "rewritten. Nothing was restored. To go back to it anyway, accept losing them "
                        "(--accept-lost-anchors); that is recorded in the log.")
                self._audit("RESTORE", "data", None,
                            f"backup of {backup.get('created_at')} restored"
                            + (f" over a log of {replaced.seq} entries" if replaced else "")
                            + (f"; {len(lost)} anchors were lost" if lost else "")
                            + ("" if result["ok"] else "; it did not pass verification"),
                            changes={"head": [replaced.hash if replaced else None, result["head_hash"]],
                                     "content_sha256": [None, backup.get("content_sha256")]})
                held = self._hold_back_releases()
        finally:
            self._head = None  # a refused restore leaves the chain as it was; read its head again
            self._last_audit_ts = None
        return {"restored": counts, "verification": result, "lost_anchors": lost,
                "releases_held_back": held,
                "tokens_not_restored": len(content.get(ApiToken.kind) or [])}

    def _check_runs(self, entries: List[AuditEntry]) -> List[Dict[str, Any]]:
        """
        Every stored run must be in the audit trail, as it was last recorded there: a run's figures
        are shown and reused as the current result while the data is unchanged, so a run edited in
        the storage or in a backup would otherwise pass as RiskMesh's own. Runs made before their
        state was recorded (no state_hash) are reported as not verifiable, not as errors.
        """
        latest: Dict[str, AuditEntry] = {}
        for e in entries:
            if e.entity_type == AnalysisRun.kind and e.entity_id:
                latest[e.entity_id] = e
        errors: List[Dict[str, Any]] = []
        for run in self.repo.list(AnalysisRun):
            last = latest.get(run.id)
            if last is None:
                error = "not in the audit log"
            elif last.state_hash is None:
                if any(e.state_hash for e in entries if e.entity_type == AnalysisRun.kind and e.entity_id == run.id):
                    error = "changed outside RiskMesh (differs from the last audited state)"
                else:
                    continue  # made before runs recorded their state
            elif last.state_hash != audit.state_hash(run):
                error = "changed outside RiskMesh (differs from the last audited state)"
            else:
                continue
            errors.append({"entity_type": AnalysisRun.kind, "entity_id": run.id, "error": error})
        # a run is never deleted: one that is only in the audit trail was removed in the storage
        stored = {run.id for run in self.repo.list(AnalysisRun)}
        for run_id, e in latest.items():
            if run_id not in stored and e.action != "DELETE":
                errors.append({"entity_type": AnalysisRun.kind, "entity_id": run_id,
                               "error": "missing from the data, but not deleted in the audit log"})
        return errors

    @staticmethod
    def _backup_content(backup: Any) -> Dict[str, Any]:
        """The content of a backup whose format, shape and checksum are right."""
        if not isinstance(backup, dict) or backup.get("format") != "riskmesh-backup":
            raise ValidationError("Not a RiskMesh backup file (use import for exports).")
        if backup.get("format_version") != BACKUP_FORMAT_VERSION:
            raise ValidationError(f"Backup format version {backup.get('format_version')!r} cannot be restored by this "
                                  f"version of RiskMesh (it reads version {BACKUP_FORMAT_VERSION}).")
        content = backup.get("content")
        if not isinstance(content, dict):
            raise ValidationError("The backup has no content.")
        known = {cls.kind for cls in ENTITY_TYPES}
        unknown = sorted(str(k) for k in content if k not in known)
        if unknown:
            raise ValidationError("The backup has data this version of RiskMesh does not know: "
                                  + ", ".join(unknown[:5]) + ".")
        for kind, rows in content.items():
            if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"]
                                                     for r in rows):
                raise ValidationError(f"The backup's {kind} is not a list of records with an id.")
            if len({r["id"] for r in rows}) != len(rows):
                raise ValidationError(f"The backup has the same id twice in {kind}.")
        if audit.sha256(content) != backup.get("content_sha256"):
            raise ValidationError("The backup file is damaged or was modified (checksum mismatch).")
        return content

    # =====================================================================
    # Audit verification
    # =====================================================================

    def verify_audit(self, check_data: bool = True, against: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Checks that the audit chain is intact and (optionally) that the stored
        data matches the last audited state of every entity.

        Detects: altered entries, removed or inserted entries, reordering, and
        data changed or deleted outside RiskMesh. It cannot detect removal of
        the newest entries unless the returned head hash is kept somewhere else
        and compared later ("anchoring"). `against` is such a copy (export_anchors()): the chain must contain
        every anchor in it. `proven` is false when the log is intact as far as it goes, but its completeness or
        the anchors' proofs could not be shown.
        """
        kept = self.read_anchors(against) if against is not None else None
        entries = sorted(self.repo.list(AuditEntry), key=lambda e: e.seq)
        chain_errors = verify_chain(entries, audit.entry_hash)

        data_errors: List[Dict[str, Any]] = []
        if check_data:
            latest: Dict[Tuple[str, str], AuditEntry] = {}
            for e in entries:
                if e.entity_id and e.action in ("CREATE", "UPDATE", "DELETE"):
                    latest[(e.entity_type, e.entity_id)] = e
            seen = set()
            for cls in VERIFIED_TYPES:
                for entity in self.repo.list(cls):
                    key = (cls.kind, entity.id)
                    seen.add(key)
                    last = latest.get(key)
                    if last is None:
                        error = "not in the audit log"
                    elif last.action == "DELETE":
                        error = "deleted according to the audit log, but still present"
                    elif last.state_hash not in (audit.state_hash(entity), audit.legacy_state_hash(entity)):
                        error = "changed outside RiskMesh (differs from the last audited state)"
                    else:
                        continue
                    data_errors.append({"entity_type": cls.kind, "entity_id": entity.id, "error": error})
            data_errors.extend(self._check_runs(entries))
            for key, last in latest.items():
                if key not in seen and last.action != "DELETE":
                    data_errors.append({"entity_type": key[0], "entity_id": key[1],
                                        "error": "missing from the data, but not deleted in the audit log"})

        anchors = self.check_anchors({e.seq: e for e in entries})
        if check_data:
            data_errors.extend(self.check_periods())
            data_errors.extend(self.check_archive(entries))
            data_errors.extend(self.check_tokens(entries))
        if kept is not None:
            anchors["anchor_errors"].extend(self.missing_anchors(kept, {e.seq: e for e in entries}))
        # what the chain alone cannot show: the newest entries removed, from the end, leave a chain that is intact
        coverage: List[str] = []
        newest = max((a["seq"] for a in anchors["anchors"]), default=0)
        if entries and not anchors["anchors"]:
            coverage.append("There are no anchors, so the chain cannot show that its newest entries were removed: "
                            "a closing, a deletion or any change at the end of the log could be taken out without "
                            "a trace. Set up anchoring (riskmesh audit keygen, [audit] signing_key) and anchor "
                            "regularly.")
        elif uncovered := [e for e in entries if e.seq > newest and e.action != "ANCHOR"]:  # not the anchor's own
            coverage.append(f"{len(uncovered)} entries after the newest anchor (#{newest}) are not covered: their "
                            "removal from the end could not be detected. Anchor again (riskmesh audit anchor).")
        ok = not chain_errors and not data_errors and not anchors["anchor_errors"]
        return {
            "ok": ok,
            "proven": ok and not coverage and not anchors["anchor_warnings"],
            "compared_with": len(kept) if kept is not None else None,
            "coverage_warnings": coverage,
            **anchors,
            "entries": len(entries),
            "head_seq": entries[-1].seq if entries else 0,
            "head_hash": entries[-1].hash if entries else audit.GENESIS,
            "chain_errors": chain_errors,
            "data_errors": data_errors,
            "checked_data": check_data,
            "verified_at": _now(),
        }

    def _validate(self, e: Entity) -> None:
        _finite(e)
        if isinstance(e, Risk):
            for name in ("frequency", "impact", "residual_frequency", "residual_impact", "events", "method_inputs"):
                _no_numbers_as_text(getattr(e, name), name)
        if isinstance(e, CurrencySetting):
            self._validate_currency(e)
        elif isinstance(e, BusinessUnit):
            self._name(e, "Business unit")
            self._enum(e.organization_type, ORGANIZATION_TYPES, "organization_type")
            e.delegate_ids = list(dict.fromkeys(e.delegate_ids or []))
            e.dimension_node_ids = sorted(set(e.dimension_node_ids or []))
            if e.closed_on is not None:
                self._date(e.closed_on, "closed_on")
                e.closed_on = str(e.closed_on)[:10]
            self._lei(e)
        elif isinstance(e, Asset):
            self._name(e, "Asset")
            if not e.asset_type:
                raise ValidationError("Asset type cannot be empty.")
            self._non_negative(e.value, "value")
        elif isinstance(e, Person):
            self._name(e, "Person")
        elif isinstance(e, Risk):
            self._name(e, "Risk")
            e.asset_ids = list(dict.fromkeys(e.asset_ids or []))
            e.service_ids = list(dict.fromkeys(e.service_ids or []))
            e.supplier_ids = list(dict.fromkeys(e.supplier_ids or []))
            e.objective_ids = list(dict.fromkeys(e.objective_ids or []))
            self._validate_threat_links(e)
            e.dimension_node_ids = sorted(set(e.dimension_node_ids or []))
            self._check_placement(e, {n.id: n for n in self.repo.list(OrgNode)})  # an import checks it again
            self._check_risk_accountability(e)  # an import checks it again
            if e.events:
                if e.method and e.method != methods.QUANTITATIVE:
                    raise ValidationError(f"Risk '{e.name}': events under a risk are for risks with estimates "
                                          "entered directly, not for one assessed with a method.")
                try:
                    e.events = risk_events.check(e.events)
                    if e.estimates_after_controls:
                        e.events = self._before_controls(e)
                    for f, spec in risk_events.derive(e.events).items():
                        setattr(e, f, spec)
                except (ValueError, TypeError, KeyError, ArithmeticError) as ex:
                    raise ValidationError(f"Risk '{e.name}': {ex}") from ex
            else:
                e.events = []
                if e.estimates_after_controls:
                    raise ValidationError(f"Risk '{e.name}': estimates of today, with the figures before controls "
                                          "derived, are for risks with events (one event is fine).")
            if e.method and e.method != methods.QUANTITATIVE:
                try:
                    m = methods.get(e.method)
                    inputs = m.validate(e.method_inputs or {})
                except ValueError as ex:
                    raise ValidationError(f"Risk '{e.name}': {ex}") from ex
                # a method that keeps earlier versions returns the version the assessment was made with
                e.method_inputs = {"method_version": m.version, **inputs}
                try:
                    e.method_adjustments = decisions.check_adjustments(e.method_adjustments)
                    specs = decisions.adjust_specs(m.to_specs(inputs, self.scoring), e.method_adjustments)
                except ValueError as ex:
                    raise ValidationError(f"Risk '{e.name}': {ex}") from ex
                for f, spec in specs.items():
                    setattr(e, f, spec)
            else:
                # the estimates are entered directly; they already contain what was adjusted before
                e.method, e.method_inputs, e.method_adjustments = methods.QUANTITATIVE, {}, {}
                if not e.frequency or not e.impact:
                    raise ValidationError(f"Risk '{e.name}': give a frequency and an impact, or an assessment method.")
            e.evidence_categories = list(dict.fromkeys(str(c).strip() for c in e.evidence_categories or []
                                                       if str(c).strip()))
            e.scenario_ids = list(dict.fromkeys(str(c).strip() for c in e.scenario_ids or [] if str(c).strip()))
            from ..domain.uncertainty import SOURCES
            from .sheet_import import check_source
            check_source(e.sheet_source)
            self._validate_treatment(e)
            if e.estimate_source is not None and e.estimate_source not in SOURCES:
                raise ValidationError(f"Risk '{e.name}': the source of the estimates must be one of "
                                      f"{', '.join(SOURCES)}.")
            if not isinstance(e.estimate_uncertainty or {}, dict) or not set(e.estimate_uncertainty or {}) <= {
                    "frequency", "loss"}:
                raise ValidationError(f"Risk '{e.name}': the uncertainty is given as frequency and loss factors.")
            for what, k in list((e.estimate_uncertainty or {}).items()):
                if isinstance(k, bool) or not isinstance(k, (int, float)) or not 1 < k <= 20:
                    raise ValidationError(f"Risk '{e.name}': the {what} factor of uncertainty must be above 1 and "
                                          "at most 20 (2: between half and twice the estimate).")
            e.estimate_uncertainty = {k: float(v) for k, v in (e.estimate_uncertainty or {}).items()}
            e.estimate_basis = (str(e.estimate_basis).strip() or None) if e.estimate_basis is not None else None
            if e.estimate_basis and len(e.estimate_basis) > 200:
                raise ValidationError(f"Risk '{e.name}': the basis of the estimates is at most 200 characters.")
            try:
                e.frequency = risk_model.normalise_frequency(e.frequency) or e.frequency
                e.residual_frequency = risk_model.normalise_frequency(e.residual_frequency)
                risk_model.validate_frequency(e.frequency)
                risk_model.check_impact(e.impact)
                if e.residual_frequency:
                    risk_model.validate_frequency(e.residual_frequency)
                if e.residual_impact:
                    risk_model.check_impact(e.residual_impact)
                for label, spec in (("outage_hours", e.outage_hours),
                                    ("residual_outage_hours", e.residual_outage_hours)):
                    if spec:
                        risk_model.check_impact(spec)
                        dist = risk_model.build_impact_distribution(spec)
                        low = float(spec["value"]) if dist is None else float(dist.ppf(0.001))
                        if low < 0:
                            raise ValueError(f"{label} cannot be negative")
                share = e.outage_share
                if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < float(share) <= 1:
                    raise ValueError("outage_share is the share of the events that take services down: above 0 "
                                     "and at most 1")
                e.outage_share = float(share)
            except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError) as ex:
                raise ValidationError(f"Risk '{e.name}': {ex}") from ex
        elif isinstance(e, Control):
            self._name(e, "Control")
            self._enum(e.control_type, CONTROL_TYPES, "control_type")
            self._enum(e.implementation_status, IMPLEMENTATION_STATUSES, "implementation_status")
            if e.effectiveness_rating is not None and e.effectiveness_rating not in (1, 2, 3, 4, 5):
                raise ValidationError("effectiveness_rating must be 1-5.")
            self._validate_control_economics(e)
            e.risk_ids = list(dict.fromkeys(e.risk_ids or []))
            # ids of events the risks no longer have are ignored when the effect is applied (events.chosen)
            e.event_ids = list(dict.fromkeys(str(i) for i in e.event_ids or []))
            from ..domain.kri import iso_control
            e.iso_refs = list(dict.fromkeys(r for r in (iso_control(x) for x in e.iso_refs or []) if r))
            self._validate_threat_links(e)
        elif isinstance(e, RiskEvent):
            self._name(e, "Risk event")
            self._enum(e.event_type, RISK_EVENT_TYPES, "event_type")
            self._enum(e.status, RISK_EVENT_STATUSES, "status")
            self._date(e.date, "date")
            self._non_negative(e.financial_impact, "financial_impact")
        elif isinstance(e, ControlEvent):
            self._enum(e.event_type, CONTROL_EVENT_TYPES, "event_type")
            self._enum(e.status, CONTROL_EVENT_STATUSES, "status")
            self._date(e.date, "date")
            if e.status in RECORDED_RESULTS and str(e.date)[:10] > date.today().isoformat():
                raise ValidationError(f"A result ({e.status}) cannot be dated in the future ({e.date}); a test that "
                                      "is planned is IN_PROGRESS.")
            for name in ("sample_size", "exceptions"):
                n = getattr(e, name)
                if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 0):
                    raise ValidationError(f"{name} must be a whole number, 0 or more.")
            if e.sample_size is not None and (e.exceptions or 0) > e.sample_size:
                raise ValidationError("A test cannot have more exceptions than items in its sample.")
            if e.dimension is not None:
                self._enum(e.dimension, TEST_DIMENSIONS, "dimension")
        elif not (self._validate_portfolio(e) or self._validate_incident(e) or self._validate_evidence(e)
                     or self._validate_objective(e) or self._validate_insurance(e) or self._validate_acceptance(e)
                     or self._validate_decision(e) or self._validate_threat(e) or self._validate_driver(e)
                     or self._validate_shared(e)
                     or self._validate_scenario(e) or self._validate_kri(e)
                     or self._validate_organisation(e) or self._validate_accountability(e)
                     or self._validate_frameworks(e) or self._validate_assurance(e)):
            self._validate_third_party(e)
        # Unit name uniqueness and hierarchy cycles need the repository:
        # see _check_unit_rules and import_data.

    # =====================================================================
    # Business units
    # =====================================================================

    def _descendant_ids(self, unit_id: str, units: Optional[List[BusinessUnit]] = None) -> List[str]:
        """unit_id and all units below it."""
        children: Dict[Optional[str], List[str]] = defaultdict(list)
        for bu in units if units is not None else self.repo.list(BusinessUnit):
            children[bu.parent_id].append(bu.id)
        out, stack = [], [unit_id]
        while stack:
            current = stack.pop()
            if current not in out:
                out.append(current)
                stack.extend(children.get(current, []))
        return out

    def _open_units(self) -> List[BusinessUnit]:
        return [u for u in self.repo.list(BusinessUnit) if not u.closed_on]

    def _check_unit_rules(self, bu: BusinessUnit) -> None:
        for other in self.repo.list(BusinessUnit, name=bu.name.strip() if bu.name else bu.name):
            if other.id != bu.id and not other.closed_on and not bu.closed_on:
                raise ConflictError(f"Business unit with name '{bu.name}' already exists.")
        code = (bu.code or "").strip().casefold()
        if code and not bu.closed_on:   # a closed unit's org. number can be given to a new one; the GUID tells them apart
            other = next((o for o in self.repo.list(BusinessUnit) if o.id != bu.id and not o.closed_on
                          and (o.code or "").strip().casefold() == code), None)
            if other:
                raise ConflictError(f"The org. number '{bu.code}' is already used by '{other.name}'.")
        if bu.parent_id and bu.parent_id in self._descendant_ids(bu.id):
            raise ValidationError("A business unit cannot be placed below itself.")

    def create_business_unit(self, name: str, description: Optional[str] = None,
                             parent_id: Optional[str] = None, effective_date: Optional[str] = None,
                             **optional: Any) -> BusinessUnit:
        """effective_date: when the unit came into being, if that was earlier than today."""
        self._not_by_hand(optional)
        bu = BusinessUnit(name=name, description=description, parent_id=parent_id, **optional)
        self._validate(bu)
        self._check_unit_rules(bu)
        self._number_units([bu], self.repo.list(BusinessUnit))
        created = self._create(BusinessUnit, **{k: v for k, v in bu.to_dict().items()
                                                if k not in ("created_at", "updated_at")})
        self._sync_history(effective_date)
        return created

    @staticmethod
    def _not_by_hand(fields: Dict[str, Any]) -> None:
        if fields.get("number") is not None:
            raise ValidationError("RiskMesh gives each unit its permanent number; use `code` for your own.")
        if fields.get("closed_on") is not None:
            raise ValidationError("Close a unit with close_business_unit (or split or merge it).")

    def get_business_unit(self, unit_id: str) -> BusinessUnit:
        return self._require(BusinessUnit, unit_id, "Business unit")

    def list_business_units(self, include_closed: bool = False) -> List[BusinessUnit]:
        units = self.repo.list(BusinessUnit) if include_closed else self._open_units()
        return sorted(units, key=lambda b: b.name)

    def update_business_unit(self, unit_id: str, effective_date: Optional[str] = None,
                             **changes: Any) -> BusinessUnit:
        """effective_date: when a new name, parent etc. took effect, if that was earlier than today."""
        candidate = self.get_business_unit(unit_id)
        if set(changes) & {"number", "closed_on"}:
            raise ValidationError("A unit's number never changes, and it is closed with close_business_unit.")
        if candidate.closed_on and set(changes) - {"description"}:
            raise ConflictError(f"'{candidate.name}' was closed on {candidate.closed_on}; reopen it to change it.")
        if candidate.number is None:  # from before numbers existed
            self._number_units([candidate], self.repo.list(BusinessUnit))
            changes["number"] = candidate.number
        for k, v in changes.items():
            if hasattr(candidate, k):
                setattr(candidate, k, v)
        if "name" in changes:
            self._validate(candidate)
        self._lei(candidate)
        self._check_unit_rules(candidate)
        updated = self._update(BusinessUnit, unit_id, changes)
        self._sync_history(effective_date)
        return updated

    def delete_business_unit(self, unit_id: str, cascade: bool = False) -> List[str]:
        """
        Deletes a unit with everything that belongs to it (assets, risks,
        controls, events). If it has child units, `cascade=True` is required
        and the whole subtree is deleted. Returns the deleted unit IDs.
        For mistakes: a unit that really existed is closed, split or merged
        instead. Its number is not reused and its history is kept either way.
        """
        self.get_business_unit(unit_id)
        units = self._descendant_ids(unit_id)
        if len(units) > 1 and not cascade:
            raise ConflictError("Business unit has child units; delete with cascade=True.")
        for uid in reversed(units):  # children first
            self._delete_unit_appetites(uid)
            self._delete_unit_objectives(uid)
            self._delete_observations_at("business_unit_id", uid)
            self._delete(BusinessUnit, uid)
        self._sync_history()
        return units

    def assign_risk_owner(self, unit_id: str, person_id: Optional[str]) -> BusinessUnit:
        """Sets (or with person_id=None clears) the risk owner."""
        return self.update_business_unit(unit_id, risk_owner_id=person_id)

    def add_delegate(self, unit_id: str, person_id: str) -> BusinessUnit:
        bu = self.get_business_unit(unit_id)
        self._require(Person, person_id, "Person")
        if person_id in bu.delegate_ids:
            return bu
        return self._update(BusinessUnit, unit_id, {"delegate_ids": bu.delegate_ids + [person_id]})

    def remove_delegate(self, unit_id: str, person_id: str) -> BusinessUnit:
        bu = self.get_business_unit(unit_id)
        if person_id not in bu.delegate_ids:
            return bu
        return self._update(BusinessUnit, unit_id, {"delegate_ids": [d for d in bu.delegate_ids if d != person_id]})

    def organisation_tree(self) -> List[Dict[str, Any]]:
        """Nested hierarchy of the units that are not closed: [{id, name, ..., children: [...]}, ...]."""
        units = self._open_units()
        known = {u.id for u in units}
        nodes = {u.id: {**u.to_dict(), "children": []} for u in units}
        roots = []
        for u in sorted(units, key=lambda x: x.name):
            if u.parent_id in known:
                nodes[u.parent_id]["children"].append(nodes[u.id])
            else:
                roots.append(nodes[u.id])
        return roots

    # =====================================================================
    # Assets and persons
    # =====================================================================

    def create_asset(self, unit_id: str, name: str, asset_type: str, description: Optional[str] = None,
                     criticality: Optional[str] = None, **optional: Any) -> Asset:
        self.get_business_unit(unit_id)
        return self._create(Asset, name=name, asset_type=asset_type, business_unit_id=unit_id,
                            description=description, criticality=criticality, **optional)

    def get_asset(self, asset_id: str) -> Asset:
        return self._require(Asset, asset_id, "Asset")

    def list_assets(self, unit_id: Optional[str] = None) -> List[Asset]:
        filters = {"business_unit_id": unit_id} if unit_id else {}
        return sorted(self.repo.list(Asset, **filters), key=lambda a: a.name)

    def update_asset(self, asset_id: str, **changes: Any) -> Asset:
        return self._update(Asset, asset_id, changes)

    def delete_asset(self, asset_id: str) -> None:
        self._delete(Asset, asset_id)

    def create_person(self, name: str, title: Optional[str] = None, email: Optional[str] = None) -> Person:
        return self._create(Person, name=name, title=title, email=email)

    def get_person(self, person_id: str) -> Person:
        return self._require(Person, person_id, "Person")

    def list_persons(self) -> List[Person]:
        return sorted(self.repo.list(Person), key=lambda p: p.name)

    def update_person(self, person_id: str, **changes: Any) -> Person:
        return self._update(Person, person_id, changes)

    def delete_person(self, person_id: str) -> None:
        """Deletes a person; they are removed as risk owner, delegate and owner of risks/controls."""
        self._delete(Person, person_id)

    # =====================================================================
    # Risks
    # =====================================================================

    def create_risk(self, unit_id: str, name: str, frequency: Optional[Dict[str, Any]] = None,
                    impact: Optional[Dict[str, Any]] = None, **optional: Any) -> Risk:
        """Optional: description, category, asset_ids, owner_id, residual_frequency, residual_impact,
        service_ids, supplier_ids; or method + method_inputs instead of frequency/impact."""
        if (optional.get("method") or methods.QUANTITATIVE) != methods.QUANTITATIVE:
            if optional.get("method_adjustments"):
                raise ValidationError("Control adjustments are made when a control is implemented.")
            given = {"frequency": frequency, "impact": impact, **optional}
            self._no_lost_estimates({f: given.get(f) for f in self.ESTIMATES if given.get(f)}, None)
        self._use_current_method(optional.get("method"), optional)
        return self._create(Risk, name=name, business_unit_id=unit_id, frequency=frequency, impact=impact,
                            **optional)

    def get_risk(self, risk_id: str) -> Risk:
        return self._require(Risk, risk_id, "Risk")

    def list_risks(self, unit_id: Optional[str] = None, category: Optional[str] = None,
                   include_children: bool = False) -> List[Risk]:
        risks = self.repo.list(Risk, **({"category": category} if category else {}))
        if unit_id:
            units = set(self._descendant_ids(unit_id) if include_children else [unit_id])
            risks = [r for r in risks if r.business_unit_id in units]
        return sorted(risks, key=lambda r: r.name)

    def update_risk(self, risk_id: str, **changes: Any) -> Risk:
        stored = self.get_risk(risk_id)
        if stored.events and changes.get("events") is None:
            changes.pop("events", None)
            self._estimates_to_events(stored, changes)
        if "method" in changes or "method_inputs" in changes:
            self._use_current_method(changes.get("method"), changes, stored)
        source = stored.sheet_source or {}
        if (source.get("from_score") and "sheet_source" not in changes
                and any(f in changes for f in ("method", "method_inputs", *self.ESTIMATES))):
            # assessed in RiskMesh: no longer only a score converted on the scale
            changes["sheet_source"] = {**source, "from_score": False, "assessed_on": date.today().isoformat()}
        key = (changes["method"] or methods.QUANTITATIVE) if "method" in changes else stored.method
        if key and key != methods.QUANTITATIVE:
            given = {f: changes.pop(f) for f in self.ESTIMATES if f in changes}
            self._no_lost_estimates(given, stored)
            self._check_adjustment_change(changes, stored, key)
        elif changes.get("method_adjustments"):
            raise ValidationError("Control adjustments are only for risks assessed with a method; "
                                  "change the estimates instead.")
        return self._update(Risk, risk_id, changes)

    ESTIMATES = ("frequency", "impact", "residual_frequency", "residual_impact")

    def _before_controls(self, risk: Risk) -> List[Dict[str, Any]]:
        """
        The events of a risk estimated as it is today: their estimates become the figures after controls,
        and the figures before are those divided by the effects of the implemented controls on each event
        (an event's frequency or loss given without figures after controls is taken as today's).
        """
        controls = [c for c in self.repo.list(Control) if risk.id in c.risk_ids
                    and c.implementation_status == "IMPLEMENTED" and (c.frequency_reduction or c.impact_reduction)]
        # (one that AssuranceMesh does not conclude to work has no effect, so nothing is added back for it)
        out = []
        for e in risk.events:
            e = dict(e)
            e["residual_frequency"] = e.get("residual_frequency") or e["frequency"]
            e["residual_impact"] = e.get("residual_impact") or e["impact"]
            kf, before = 1.0, e["residual_impact"]
            for c in controls:
                if e["id"] in risk_events.chosen(risk.events, c.event_ids):
                    fr, ir = self._effect(c)
                    kf = kf * (1 - fr)
                    before = decisions.change_loss(before, ir, remove=True, control=c.id) or before
            e["frequency"] = decisions.scale_frequency(e["residual_frequency"], 1 / kf)
            # (an event's consequences stay as they were given: the parts of today's loss)
            e["impact"] = before
            out.append(e)
        return out

    @staticmethod
    def _estimates_to_events(stored: Risk, changes: Dict[str, Any]) -> None:
        """
        A risk with events has its estimates derived from them. Unchanged estimates (a form that sends
        them back) are dropped; new figures after controls (e.g. from implementing a control) are
        spread over the events; anything else is refused, because it would be lost.
        """
        given = {f: changes.pop(f) for f in RiskService.ESTIMATES if f in changes}
        changed = {f: v for f, v in given.items() if v != getattr(stored, f)}
        if "frequency" in changed or "impact" in changed:
            raise ValidationError(f"'{stored.name}' has events: change the frequency and loss of its events, "
                                  "or remove the events to enter the risk's own estimates.")
        if changed:
            try:
                changes["events"] = risk_events.apply_residual(stored.events, changed.get("residual_frequency"),
                                                               changed.get("residual_impact"))
            except (ValueError, KeyError, TypeError) as ex:
                raise ValidationError(f"'{stored.name}': {ex}") from ex

    @staticmethod
    def _no_lost_estimates(given: Dict[str, Any], stored: Optional[Risk]) -> None:
        """
        A method derives these from its inputs each time the risk is stored, so a change to them
        would be lost. It is refused; a form that sends them back unchanged is fine.
        """
        changed = [f for f, v in given.items() if stored is None or v != getattr(stored, f)]
        if changed:
            raise ValidationError(
                f"{', '.join(changed)} cannot be set on a risk assessed with a method: they follow from the "
                "method's inputs. Change the inputs, or change the method to 'quantitative' to enter estimates.")

    @staticmethod
    def _same_assessment(key: Optional[str], inputs: Any, stored: Risk) -> bool:
        """True when these inputs say the same as the stored ones (apart from the method's version)."""
        if key != stored.method:
            return False
        try:
            m = methods.get(str(key))
            a, b = (m.validate({k: v for k, v in (x or {}).items() if k != "method_version"})
                    for x in (inputs, stored.method_inputs))
        except (ValueError, AttributeError):
            return False  # _validate reports what is wrong
        return a == b

    def _check_adjustment_change(self, changes: Dict[str, Any], stored: Risk, key: str) -> None:
        """
        Adjustments come from implementing controls; by hand they can only be removed. A new
        assessment may already take the controls into account, so then it must be decided
        whether they still apply: otherwise they could be counted twice, or lost.
        """
        if "method_adjustments" in changes:
            wanted = changes["method_adjustments"] or {}
            if not isinstance(wanted, dict) or any(stored.method_adjustments.get(c) != a for c, a in wanted.items()):
                raise ValidationError("Control adjustments can only be removed here; they are made when a "
                                      "control is implemented.")
            changes["method_adjustments"] = wanted
            return
        active = [a.get("name") or c for c, a in stored.method_adjustments.items() if not a.get("included")]
        if active and not self._same_assessment(key, changes.get("method_inputs", stored.method_inputs), stored):
            raise ValidationError(
                f"The figures after controls also include: {', '.join(active)}. Decide whether the new assessment "
                "already takes them into account: send method_adjustments with those that still apply on top of "
                "it (as they are stored), or {} if none do.")

    @staticmethod
    def _use_current_method(method: Optional[str], data: Dict[str, Any], stored: Optional[Risk] = None) -> None:
        """
        New assessments use the current version of a method. A stored assessment keeps the version
        it was made with when its inputs are changed, so a small correction does not also change
        the model under it; only a version whose figures were wrong (outdated) moves to the current
        one. Upgrading on purpose is update_assessment_method.
        """
        key = method or (stored.method if stored else None)
        inputs = data.get("method_inputs")
        if stored is not None and stored.method == key and isinstance(inputs, dict) and inputs.get("method_version") \
                and stored.method_inputs.get("method_version") \
                and str(inputs["method_version"]) != str(stored.method_inputs["method_version"]):
            raise ValidationError(
                f"The assessment of '{stored.name}' was made with version {stored.method_inputs['method_version']} of "
                "its method. Another version can give other figures, so it is not changed along with the inputs: use "
                f"'riskmesh methods --update \"{stored.name}\"' (POST /risks/<id>/update-method), with the reason.")
        if not key or key == methods.QUANTITATIVE or not isinstance(inputs, dict):
            return
        try:
            m = methods.get(key)
            kept = stored.method_inputs.get("method_version") if stored is not None and stored.method == key else None
            if kept and stored is not None and "method_version" not in inputs and not m.outdated(stored.method_inputs):
                data["method_inputs"] = {**inputs, "method_version": kept}
                return
            if not m.outdated(inputs) and not (stored and stored.method == key and m.outdated(stored.method_inputs)):
                return
            if stored is not None and stored.method == key and m.outdated(stored.method_inputs):
                same = m.validate({**inputs, "method_version": stored.method_inputs.get("method_version")})
                if same == m.validate(stored.method_inputs):
                    data["method_inputs"] = dict(stored.method_inputs)
                    return
        except ValueError:
            pass  # _validate reports what is wrong
        data["method_inputs"] = {k: v for k, v in inputs.items() if k != "method_version"}

    def outdated_assessments(self, every: bool = False) -> List[Dict[str, Any]]:
        """
        Risks assessed with an earlier version of a method whose figures have since been
        corrected, with the figures as they are and as the current version gives them. Each is
        the risk's own annual loss, before drivers and outages. Nothing is changed. every: also
        those made with an earlier version that is not wrong, only replaced (`reason` is then None).
        """
        out = []
        for risk in self.list_risks():
            if not risk.method or risk.method == methods.QUANTITATIVE:
                continue
            try:
                m = methods.get(risk.method)
                why = m.outdated(risk.method_inputs)
                version = risk.method_inputs.get("method_version")
                if not why and not (every and version and str(version) != str(m.version)):
                    continue
                inputs = m.validate(m.upgraded(risk.method_inputs))
                new = decisions.adjust_specs(m.to_specs(inputs, self.scoring), risk.method_adjustments)
            except ValueError:  # e.g. a plugin that is not installed
                continue
            now = {f: getattr(risk, f) for f in new}
            row: Dict[str, Any] = {"id": risk.id, "name": risk.name, "business_unit_id": risk.business_unit_id,
                                   "method": risk.method, "version": risk.method_inputs.get("method_version"),
                                   "current_version": m.version, "reason": why, "residual": None}
            row["inherent"] = {"now": self._own_figures(now, ""), "updated": self._own_figures(new, "")}
            if new.get("residual_frequency") or new.get("residual_impact"):
                row["residual"] = {"now": self._own_figures(now, "residual_"),
                                   "updated": self._own_figures(new, "residual_")}
            out.append(row)
        return out

    @staticmethod
    def _own_figures(specs: Dict[str, Any], prefix: str) -> Dict[str, float]:
        freq = specs.get(prefix + "frequency") or specs["frequency"]
        impact = specs.get(prefix + "impact") or specs["impact"]
        stats = analytic.aggregate([(freq, impact)]).statistics()
        return {f: stats[f] for f in ("mean", "p50", "p80", "p90", "p99")}

    def update_assessment_method(self, risk_id: str) -> Risk:
        """
        Recalculates one risk with the current version of its method; recorded with the old and new figures.
        A version that is not known to be wrong is only replaced for a reason.
        """
        row = next((r for r in self.outdated_assessments(every=True) if r["id"] == risk_id), None)
        if row is None:
            self.get_risk(risk_id)
            raise ValidationError("This risk already uses the current version of its method.")
        if not row["reason"]:
            self._need_reason(f"Version {row['version']} of the {row['method']} method is not wrong, only replaced, and "
                              "another version can give other figures")
        part = row["residual"] or row["inherent"]
        basis = (f"{row['method']} method version {row['version']} -> {row['current_version']}: expected annual loss "
                 f"{part['now']['mean']:,.0f} -> {part['updated']['mean']:,.0f}, "
                 f"P99 {part['now']['p99']:,.0f} -> {part['updated']['p99']:,.0f}")
        risk = self.get_risk(risk_id)
        inputs = methods.get(risk.method).upgraded(risk.method_inputs)
        with self.context(reason=f"{self.reason} - {basis}" if self.reason else basis):
            return self._update(Risk, risk_id, {"method_inputs": inputs})

    def delete_risk(self, risk_id: str) -> None:
        """Deletes the risk and its events, and unlinks it from controls."""
        self._delete(Risk, risk_id)

    def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Derived 1-5 scores and key figures, inherent and residual (incl. outage consequences)."""
        s = self.scoring
        if risk.outage_hours or risk.residual_outage_hours:
            graph = graph or self._graph()
        e = self.engine_risk(risk, graph)  # incl. consequences and the drivers' levels

        def severity(residual: bool):
            sev = Severity.from_risk(e, residual)
            return sev if sev.has_consequences else sev.impact
        inherent = risk_model.risk_scores(e["frequency"], severity(False), s.likelihood_bands, s.impact_bands)
        residual = risk_model.risk_scores(e.get("residual_frequency") or e["frequency"], severity(True),
                                          s.likelihood_bands, s.impact_bands)
        return {"inherent": inherent, "residual": residual}

    def risk_view(self, risk: Risk, controls_by_risk: Optional[Dict[str, List[str]]] = None,
                  graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """A risk as presented to clients: stored fields + derived scores + linked controls."""
        if controls_by_risk is None:
            controls_by_risk = self._controls_by_risk()
        summary = outdated = None
        if risk.method and risk.method != methods.QUANTITATIVE:
            try:
                m = methods.get(risk.method)
                outdated = m.outdated(risk.method_inputs)
                summary = m.summary(risk.method_inputs)
            except (ValueError, KeyError):
                summary = None
        return {**risk.to_dict(), "method_summary": summary, "method_outdated": outdated, "scores": self.risk_scores(risk, graph),
                "control_ids": controls_by_risk.get(risk.id, [])}

    def _controls_by_risk(self) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = defaultdict(list)
        for c in self.repo.list(Control):
            for rid in c.risk_ids:
                out[rid].append(c.id)
        return out

    def list_risk_views(self, **filters: Any) -> List[Dict[str, Any]]:
        cbr = self._controls_by_risk()
        risks = self.list_risks(**filters)
        graph = self._graph() if any(r.outage_hours or r.residual_outage_hours for r in risks) else None
        return [self.risk_view(r, cbr, graph) for r in risks]

    # =====================================================================
    # Controls
    # =====================================================================

    def create_control(self, unit_id: str, name: str, **optional: Any) -> Control:
        """Optional: description, control_type, implementation_status,
        effectiveness_rating, owner_id, risk_ids, event_ids (events of those risks it acts on), in_place."""
        self._check_event_ids(optional.get("event_ids"), optional.get("risk_ids") or [], name)
        return self._create(Control, name=name, business_unit_id=unit_id, **optional)

    def _check_event_ids(self, event_ids: Any, risk_ids: List[str], name: str) -> None:
        """The events a control is given must be events of its risks."""
        if not event_ids:
            return
        if not isinstance(event_ids, list):
            raise ValidationError("event_ids must be a list.")
        known = {ev["id"] for rid in risk_ids for ev in getattr(self.repo.get(Risk, rid), "events", None) or []}
        names = {ev["name"]: ev["id"] for rid in risk_ids
                 for ev in getattr(self.repo.get(Risk, rid), "events", None) or []}
        for i, x in enumerate(event_ids):
            if x not in known and x in names:  # an event's name is fine too
                event_ids[i] = names[x]
        unknown = [x for x in event_ids if x not in known]
        if unknown:
            raise ValidationError(f"Control '{name}': {str(unknown[0])[:80]!r} is not an event of its risks.")

    def get_control(self, control_id: str) -> Control:
        return self._require(Control, control_id, "Control")

    def list_controls(self, unit_id: Optional[str] = None, risk_id: Optional[str] = None) -> List[Control]:
        controls = self.repo.list(Control, **({"business_unit_id": unit_id} if unit_id else {}))
        if risk_id:
            controls = [c for c in controls if risk_id in c.risk_ids]
        return sorted(controls, key=lambda c: c.name)

    def update_control(self, control_id: str, **changes: Any) -> Control:
        """
        A control whose effect implement_control built into its risks takes them along: no longer
        implemented, its effect is taken out; a new failure rate or reduction moves them.
        """
        before = Control.from_dict(self.get_control(control_id).to_dict())
        if changes.get("event_ids") or "risk_ids" in changes:
            if changes.get("event_ids"):
                changes["event_ids"] = list(changes["event_ids"])
            self._check_event_ids(changes.get("event_ids", before.event_ids) if changes.get("event_ids") else None,
                                  changes.get("risk_ids", before.risk_ids) or [], before.name)
        after = self._follow_control(before, self._update(Control, control_id, changes))
        # a failure rate says how much a partly effective control works (services/control_assurance.py)
        return self._assure(after) if after.assurance and "failure_rate" in changes else after

    def delete_control(self, control_id: str) -> None:
        """Deletes the control and its test events, and takes an effect built into its risks out again."""
        before = Control.from_dict(self.get_control(control_id).to_dict())
        if before.built_in and before.implementation_status == "IMPLEMENTED":
            gone = Control.from_dict({**before.to_dict(), "implementation_status": "RETIRED"})
            self._follow_control(before, gone)
        self._delete(Control, control_id)

    def latest_control_tests(self) -> Dict[str, ControlEvent]:
        """
        The test that says how each control stands: the latest one. A control in several places has a latest test in
        each, and what was tested (its design, its operation) has its own: the worst of them counts, so that one
        passed at one supplier does not hide one that failed at another. A test that names no place is about all.
        """
        def when(ev: ControlEvent) -> Tuple[str, str]:
            return ev.date, ev.created_at or ""
        done: Dict[str, List[ControlEvent]] = {}
        for ev in self.repo.list(ControlEvent):
            if ev.status != "IN_PROGRESS":
                done.setdefault(ev.control_id, []).append(ev)
        latest: Dict[str, ControlEvent] = {}
        for control_id, events in done.items():
            events = [e for e in events if not e.place_retired] or events
            newest: Dict[Tuple[Optional[str], str], ControlEvent] = {}
            places: List[Optional[str]] = [*{e.place_id for e in events if e.place_id}] or [None]
            for place in places:
                for e in events:
                    key = place, e.dimension or "OPERATING_EFFECTIVENESS"
                    if e.place_id in (None, place) and (key not in newest or when(e) > when(newest[key])):
                        newest[key] = e
            worst = min(CONTROL_TEST_SCORE[e.status] for e in newest.values())
            latest[control_id] = max((e for e in newest.values() if CONTROL_TEST_SCORE[e.status] == worst), key=when)
        return latest

    # =====================================================================
    # Risk events and control events
    # =====================================================================

    def create_risk_event(self, risk_id: str, name: str, date: str, **optional: Any) -> RiskEvent:
        """Optional: event_type, status, description, impact_description, financial_impact."""
        return self._create(RiskEvent, risk_id=risk_id, name=name, date=date, **optional)

    def get_risk_event(self, event_id: str) -> RiskEvent:
        return self._require(RiskEvent, event_id, "Risk event")

    def list_risk_events(self, risk_id: Optional[str] = None, unit_id: Optional[str] = None) -> List[RiskEvent]:
        events = self.repo.list(RiskEvent, **({"risk_id": risk_id} if risk_id else {}))
        if unit_id:
            risk_ids = {r.id for r in self.list_risks(unit_id, include_children=True)}
            events = [e for e in events if e.risk_id in risk_ids]
        return sorted(events, key=lambda e: e.date, reverse=True)

    def update_risk_event(self, event_id: str, **changes: Any) -> RiskEvent:
        return self._update(RiskEvent, event_id, changes)

    def delete_risk_event(self, event_id: str) -> None:
        self._delete(RiskEvent, event_id)

    def create_control_event(self, control_id: str, date: str, **optional: Any) -> ControlEvent:
        """Optional: event_type, status, description."""
        return self._create(ControlEvent, control_id=control_id, date=date, **optional)

    def get_control_event(self, event_id: str) -> ControlEvent:
        return self._require(ControlEvent, event_id, "Control event")

    def list_control_events(self, control_id: Optional[str] = None, unit_id: Optional[str] = None,
                            status: Optional[str] = None) -> List[ControlEvent]:
        filters = {k: v for k, v in (("control_id", control_id), ("status", status)) if v}
        events = self.repo.list(ControlEvent, **filters)
        if unit_id:
            units = set(self._descendant_ids(unit_id))
            control_ids = {c.id for c in self.repo.list(Control) if c.business_unit_id in units}
            events = [e for e in events if e.control_id in control_ids]
        return sorted(events, key=lambda e: e.date, reverse=True)

    def update_control_event(self, event_id: str, **changes: Any) -> ControlEvent:
        """
        A recorded result (passed, failed, partial) is evidence: changing it needs a reason, and with
        segregation of duties someone other than who recorded it (see duties.py).
        """
        return self._update(ControlEvent, event_id, changes)

    def delete_control_event(self, event_id: str) -> None:
        self._delete(ControlEvent, event_id)

    # =====================================================================
    # Audit log
    # =====================================================================

    def list_audit(self, limit: int = 1000, entity_type: Optional[str] = None,
                   action: Optional[str] = None, entity_id: Optional[str] = None, user: Optional[str] = None,
                   since: Optional[str] = None, until: Optional[str] = None) -> List[AuditEntry]:
        """
        Newest first. With entity_id: the full history of one entity. `user`: part of the name is enough;
        `since` and `until`: days (UTC), both included.
        """
        for name, day in (("since", since), ("until", until)):
            if day:
                self._date(day, name)
        filters = {k: v for k, v in (("entity_type", entity_type), ("action", action),
                                     ("entity_id", entity_id)) if v}
        entries = sorted((e for e in self.repo.list(AuditEntry, **filters)
                          if (not user or user.strip().casefold() in e.user_id.casefold())
                          and (not since or e.timestamp[:10] >= since[:10])
                          and (not until or e.timestamp[:10] <= until[:10])), key=lambda a: a.seq, reverse=True)
        return entries[:max(1, min(limit, 10_000))]

    # =====================================================================
    # Quantification
    # =====================================================================

    # -- scope: the whole organisation, a unit (with its children), or one customer ---------------------

    @staticmethod
    def _customer_scope(scope: Optional[str]):
        """("customer"|"customer-own", customer id) for a customer scope, else None."""
        if scope and scope.startswith(("customer:", "customer-own:")):
            kind, _, cid = scope.partition(":")
            return kind, cid
        return None

    def _scoped_risks(self, scope: Optional[str]) -> List[Risk]:
        """
        The risks a report covers. scope is a business unit id (with its children), or
        "customer:<id>" / "customer-own:<id>": the risks that can hit the customer's services,
        directly or through the suppliers behind them.
        """
        cs = self._customer_scope(scope)
        if cs:
            ids = {r["id"] for r in self.customer_profile(cs[1])["risks"]}
            return [r for r in self.repo.list(Risk) if r.id in ids]
        return self.list_risks(scope, include_children=True) if scope else self.repo.list(Risk)

    def _scoped_engine(self, risks: List[Risk], scope: Optional[str]) -> Dict[str, Dict[str, Any]]:
        """
        The engine view of the risks. For "customer-own:<id>" each risk becomes the customer's own
        loss: its outage hours times the customer's loss per outage hour (risks that take nothing
        down cost the customer nothing measurable here and are left out).
        """
        engine = self.engine_risks(risks)
        cs = self._customer_scope(scope)
        if not cs or cs[0] != "customer-own":
            return engine
        c = self.get_customer(cs[1])
        if not c.own_loss_per_outage_hour:
            raise ValidationError(f"Set {c.name}'s own loss per outage hour to see the customer's perspective.")
        g = self._graph()
        by_id = {r.id: r for r in risks}
        out = {}
        for rid, d in engine.items():
            if not (d.get("outage_hours") or d.get("residual_outage_hours")):
                continue
            terms = self._own_loss_terms(by_id[rid], c, g)
            if not terms:   # a backup takes over at once, and always works
                continue
            zero = {"dist": "fixed", "value": 0}
            out[rid] = {**d, "impact": zero, "residual_impact": zero if d.get("residual_impact") else None,
                        "consequences": {"terms": terms}}
        if not out:
            raise ValidationError(f"None of the risks to {c.name}'s services has an outage duration that takes "
                                  "them down, so the customer's own loss cannot be estimated.")
        return out

    def simulate(self, n_trials: int = 50_000, seed: Optional[int] = 42,
                 residual: bool = True, unit_id: Optional[str] = None) -> risk_model.SimulationResult:
        """Monte Carlo simulation of all risks (or those under unit_id). seed None: other years each time."""
        if not 100 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 100 and 1,000,000.")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to simulate.")
        units = {u.id: u.to_dict() for u in self._open_units()}
        engine = self._scoped_engine(risks, unit_id)
        own = unit_id and unit_id.startswith("customer-own:")   # the customer's own loss: not our insurance
        return risk_model.run_simulation(engine, units, n_trials=n_trials, seed=seed,
                                         residual=residual,
                                         correlations=self.correlation_pairs([r.id for r in risks]),
                                         policies=None if own else self.policy_specs(list(engine)),
                                         copula=self.copula)

    def tail_contributions(self, n_trials: int = 100_000, seed: Optional[int] = 42, residual: bool = True,
                           unit_id: Optional[str] = None, level: float = 99, engine: str = "auto") -> Dict[str, Any]:
        """
        Which risks, units and categories cause the bad years (see _tail_contributions). Remembered
        while the data is unchanged (see services/memo.py), except Monte Carlo without a seed.
        """
        if seed is None and engine != "independent":
            return self._tail_contributions(n_trials, seed, residual, unit_id, level, engine)
        return self._remembered("tail", {"n_trials": n_trials, "seed": seed, "residual": residual, "level": level,
                                         "engine": engine}, unit_id,
                                lambda: self._tail_contributions(n_trials, seed, residual, unit_id, level, engine))

    def _tail_contributions(self, n_trials: int, seed: Optional[int], residual: bool,
                            unit_id: Optional[str], level: float, engine: str) -> Dict[str, Any]:
        """
        Which risks, units and categories cause the bad years: TVaR at `level` split over the
        risks (Euler allocation). Not stored as a run.

        engine="analytic": exact, without simulation (euler.py); also with drivers that vary from
        year to year and correlations, where domain/conditional.py can integrate them out.
        engine="independent": exact as well, leaving the correlations and the drivers' variation out
        (said in a note). engine="monte_carlo": from `n_trials` simulated years, with each
        contribution's standard error; the same data and seed give the same figures. engine="auto"
        (the default) is analytic where it can be, and says why when it is not.
        """
        from ..domain import euler
        if not 50 <= level <= 99.9:
            raise ValidationError("level must be between 50 and 99.9.")
        if engine not in ("auto", "analytic", "independent", "monte_carlo"):
            raise ValidationError("engine must be auto, analytic, independent or monte_carlo.")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        why_simulate = self._needs_simulation(risks, unit_id)
        left_out = why_simulate if engine == "independent" else None
        if left_out:
            why_simulate = None
        if why_simulate and engine in ("auto", "analytic") and self._dependence_exactly(unit_id):
            from ..domain.conditional import Joint
            specs = self._scoped_engine(risks, unit_id)
            try:
                joint = Joint(specs, residual, self.correlation_pairs(list(specs)), self.copula)
                alloc = joint.tail_contributions(specs, level)
            except analytic.AccuracyError as e:
                if engine == "analytic":
                    raise ValidationError(str(e)) from e
            else:
                units = {u.id: u.to_dict() for u in self._open_units()}
                result = {"engine": "analytic", "n_trials": None, "seed": None, "vary_drivers": True,
                          **risk_model.allocation_breakdown(alloc, specs, units,
                                                            {rid: joint.annual_loss(rid).mean for rid in specs})}
                result["residual"] = residual
                result["note"] = self._exact_note(risks, unit_id, why_simulate)
                return result
        if engine == "analytic" and why_simulate:
            raise ValidationError(f"The contributions cannot be calculated exactly: {why_simulate}. "
                                  "Use Monte Carlo.")
        if engine != "monte_carlo" and not why_simulate:
            specs = self._scoped_engine(risks, unit_id)
            try:
                losses = {rid: analytic.annual_loss(analytic._specs(r, residual)) for rid, r in specs.items()}
                alloc = euler.contributions(losses, level)
            except analytic.AccuracyError as e:
                if engine in ("analytic", "independent"):
                    raise ValidationError(str(e)) from e
                why_simulate = str(e)
            else:
                units = {u.id: u.to_dict() for u in self._open_units()}
                result = {"engine": "analytic", "n_trials": None, "seed": None,
                          **risk_model.allocation_breakdown(alloc, specs, units,
                                                            {rid: d.mean for rid, d in losses.items()})}
                result["residual"] = residual
                if left_out:
                    result["note"] = (f"Exact, as if the risks were independent: {left_out}, and that is "
                                      "left out here.")
                return result
        result = self.simulate(n_trials, seed, residual, unit_id).tail_allocation(level)
        result["residual"] = residual
        notes = []
        if why_simulate and engine == "auto":
            notes.append(f"Simulated, because {why_simulate}; each contribution has a standard error.")
        if result["tail_years"] < 100:
            notes.append(f"Only {result['tail_years']} simulated years are in the tail, so the contributions "
                         "are uncertain: see their standard errors, or simulate more years.")
        if notes:
            result["note"] = " ".join(notes)
        return result

    def _remembered(self, kind: str, params: Dict[str, Any], unit_id: Optional[str],
                    calculate: Callable[[], Any]) -> Any:
        """
        The result of a heavy calculation, remembered under a fingerprint of what was asked, the
        data it reads (that of a run, see _analysis_inputs, plus every objective and the risks'
        categories) and the engines' versions (see services/memo.py).
        """
        from ..domain import conditional
        from .memo import MEMO
        copula = self.copula   # read once: the key and the calculation must agree
        risks = self._scoped_risks(unit_id)
        engine = self._scoped_engine(risks, unit_id) if risks else {}
        key = audit.sha256({
            # the storage too: two workspaces with the same data never share a result, so the time an
            # answer takes cannot tell one workspace what another has just calculated
            "store": id(self.repo),
            "kind": kind, "params": params, "unit_id": unit_id, "inputs": self._analysis_inputs(unit_id),
            "objectives": self.objective_specs(), "categories": {rid: d.get("category") for rid, d in engine.items()},
            "versions": [analytic.ENGINE_VERSION, analytic.DEFAULT_POINTS, risk_model.ENGINE_VERSION, risk_model.SAMPLING,
                         risk_model.STATISTICS, conditional.VERSION, _package_version()],
            "copula": copula.as_dict()})

        def pinned() -> Any:
            with self._with_copula(copula):
                return calculate()
        return MEMO.get(key, pinned)

    def prepare_figures(self) -> List[str]:
        """
        Calculates in advance what the pages and reports ask for in the full mode (see engine_for),
        so they are ready when opened: the tail split of the heat map, the objectives' and the
        appetite's figures, and the whole portfolio's figures of the customer reports. Remembered
        (see _remembered); nothing is stored. Only when something makes the risks depend on each
        other (otherwise the full mode is the exact one, and quick). Returns what was prepared; a
        figure that cannot be calculated is left for its page, which says why.
        """
        from .customer_report import REPORT_TRIALS
        from .objectives import CHECK_TRIALS
        if not self.dependence():
            return []
        done = []
        engine, _, vary = self.engine_for("interactive", full=True)
        reports, _, reports_vary = self.engine_for("reports")
        work: List[Tuple[str, Callable[[], Any]]] = [
            ("tail contributions", lambda: self.tail_contributions(50_000, 42, True, None, 99, "auto")),
            ("objectives", lambda: self.simulation_report(CHECK_TRIALS, 42, residual=True, engine=engine,
                                                          vary_drivers=vary)),
            ("appetite", lambda: self.compare_inherent_residual(CHECK_TRIALS, 42, None, engine, vary)),
            ("customer reports", lambda: self.simulation_report(REPORT_TRIALS, 42, engine=reports,
                                                                vary_drivers=reports_vary)),
        ]
        for name, calculate in work:
            try:
                calculate()
            except (ValidationError, ValueError) as e:
                log.info("Not prepared (%s): %s", name, e)
            else:
                done.append(name)
        return done

    def input_sensitivity(self, swing: float = 0.2, unit_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Which estimates the total depends on most: every risk's frequency and loss per event moved
        `swing` down and up, one at a time, exactly (see domain/sensitivity.py). Remembered while the
        data is unchanged (see _remembered); nothing is stored.
        """
        from ..domain import sensitivity
        if isinstance(swing, bool) or not isinstance(swing, (int, float)) or not 0.01 <= swing <= 0.9:
            raise ValidationError("swing must be between 0.01 and 0.9 (0.2 is 20% down and up).")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")

        def calculate() -> Dict[str, Any]:
            try:
                out = sensitivity.tornado(self._scoped_engine(risks, unit_id), self.appetites_for(unit_id),
                                          float(swing))
            except analytic.AccuracyError as e:
                raise ValidationError(str(e)) from e
            dependence = self.dependence(unit_id)
            if dependence:
                out["notes"].append(f"In the model {dependence[0].lower() + dependence[1:]}; that is left out "
                                    "here, so the figures are those of independent risks.")
            return out
        return self._remembered("sensitivity", {"swing": float(swing)}, unit_id, calculate)

    def _calibrated_interval(self, risk_id: str) -> Optional[Tuple[float, float]]:
        """The 90% interval of the risk's frequency from calibration with incidents, when there is one."""
        try:
            c = self.calibrate_risk(risk_id)
        except (ValidationError, ValueError):
            return None   # no calibration for this risk: its source decides
        interval = (c.get("frequency") or {}).get("interval")
        return (float(interval[0]), float(interval[1])) if c.get("has_evidence") and interval else None

    def input_uncertainty(self, draws: int = 100, seed: int = 42, unit_id: Optional[str] = None,
                          stop: Optional[Callable[[], bool]] = None,
                          progress: Optional[Callable[[int, str], None]] = None,
                          common: Optional[float] = None, shared: Optional[float] = None) -> Dict[str, Any]:
        """
        The figures as ranges from the uncertainty of the estimates: each risk's frequency and loss
        factors (its own, from calibration with incidents, or from the source of its estimates) drawn
        `draws` times, each draw exact (see domain/uncertainty.py). Remembered while the data is
        unchanged (see _remembered); nothing is stored. `stop` (true: stop, PreparationStopped) and
        `progress` (percent, what) are for a calculation in a thread.
        """
        from ..domain import uncertainty
        if isinstance(draws, bool) or not isinstance(draws, int) or not 20 <= draws <= 5_000:
            raise ValidationError("draws must be a whole number from 20 to 5,000.")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")

        def calculate() -> Dict[str, Any]:
            engine = self._scoped_engine(risks, unit_id)
            factors = {}
            for r in risks:
                if r.id not in engine:  # a customer's own loss leaves some out
                    continue
                factors[r.id] = uncertainty.factors(engine[r.id], self._calibrated_interval(r.id))
            def tick(done: int) -> None:
                if stop is not None and stop():
                    from .closing import PreparationStopped
                    raise PreparationStopped("The calculation was stopped.")
                if progress is not None:
                    progress(int(100 * done / draws), f"draw {done} of {draws}")
            try:
                out = uncertainty.propagate(engine, factors, self.appetites_for(unit_id), draws, seed, tick,
                                            common=uncertainty.COMMON if common is None else common,
                                            shared=uncertainty.SHARED if shared is None else shared,
                                            units={u.id: u.to_dict() for u in self.repo.list(BusinessUnit)})
            except analytic.AccuracyError as e:
                raise ValidationError(str(e)) from e
            except ValueError as e:
                raise ValidationError(str(e)) from e
            dependence = self.dependence(unit_id)
            if dependence:
                out["notes"].append(f"In the model {dependence[0].lower() + dependence[1:]}; that is left out "
                                    "here, so the ranges are those of independent risks.")
            return out
        return self._remembered("uncertainty", {"draws": draws, "seed": seed, "common": common, "shared": shared},
                                unit_id, calculate)

    # [model]: who owns the model, who validated its use here, and when; shown on the model card
    model_governance: Dict[str, Any] = {}

    def _estimates_changed(self) -> Dict[str, str]:
        """When each risk's estimates last changed, from the audit log: a new description does not make them newer."""
        out: Dict[str, str] = {}
        for e in self.repo.list(AuditEntry, entity_type=Risk.kind):
            if e.entity_id and (e.action == "CREATE" or ESTIMATE_FIELDS & set(e.changes or {})):
                out[e.entity_id] = max(out.get(e.entity_id, ""), e.timestamp)
        return out

    def _implausible(self, risk: Risk) -> List[str]:
        """Estimates that are allowed but look like a slip: a wrong unit, or before and after swapped."""
        found: List[str] = []
        try:
            before, after = self._own_events_and_loss(risk, ""), self._own_events_and_loss(risk, "residual_")
        except (ValueError, TypeError, KeyError, ArithmeticError):
            return found
        if before[0] > MANY_A_YEAR:
            found.append(f"'{risk.name}': {before[0]:,.0f} events a year.")
        if before[1] > LARGE_LOSS_BANDS * max(self.scoring.impact_bands):
            found.append(f"'{risk.name}': an average loss of {before[1]:,.0f} per event, more than {LARGE_LOSS_BANDS} "
                         "times the highest band of the scale.")
        for prefix, when in (("", "before"), ("residual_", "after")):
            spec = getattr(risk, prefix + "impact")
            if not spec or risk.events:
                continue
            try:
                dist = risk_model.build_impact_distribution(spec)
                low, p95, mean = (float(dist.ppf(0.001)), float(dist.ppf(0.95)), float(dist.mean())) if dist \
                    else (float(spec["value"]),) * 3
            except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
                continue
            if low < 0:
                found.append(f"'{risk.name}': the loss per event {when} controls can be negative, a gain that is set "
                             "off against other risks.")
            if mean > p95 > 0:
                found.append(f"'{risk.name}': the average loss per event {when} controls ({mean:,.0f}) is above what 95 of "
                             f"100 events cost ({p95:,.0f}): a few extreme losses decide it. Narrow the range or cap it.")
        for i, what in enumerate(("events a year", "average loss per event")):
            if after[i] > before[i] * 1.001:
                found.append(f"'{risk.name}': the {what} is higher after controls ({after[i]:,.2f}) than before "
                             f"({before[i]:,.2f}).")
        return found

    @staticmethod
    def _own_events_and_loss(risk: Risk, prefix: str) -> Tuple[float, float]:
        frequency = getattr(risk, prefix + "frequency") or risk.frequency
        impact = getattr(risk, prefix + "impact") or risk.impact
        events = risk_model.expected_annual_loss(frequency, {"dist": "fixed", "value": 1.0})
        loss = risk_model.build_impact_distribution(impact)
        return events, float(loss.mean()) if loss is not None else float(impact["value"])

    def model_card(self, unit_id: Optional[str] = None, run_id: Optional[str] = None, checks: bool = False,
                   stop: Optional[Callable[[], bool]] = None,
                   progress: Optional[Callable[[int, str], None]] = None) -> Dict[str, Any]:
        """
        What a set of figures is, what it rests on, how far it is checked, and the conditions for using
        it (domain/modelcard.py). For an analysis run (run_id) its unit and engine; otherwise the
        figures as the reports calculate them. checks: also the dependence bounds and the ranges from the
        uncertainty of the estimates (slow; both remembered while the data is unchanged). Only reads.
        """
        from ..domain import modelcard, uncertainty
        run_info = None
        if run_id:
            run = self._require(AnalysisRun, run_id, "Analysis run")
            meta = self.run_meta(run)
            unit_id = run.params.get("unit_id")
            run_info = {k: meta.get(k) for k in ("id", "number", "label", "created_at", "stale", "engine")}
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to describe.")
        why = self.dependence(unit_id)
        # the copula the figures were made with: a run's own (its settings), otherwise the one in use
        copula = copulas.Copula.from_dict(run.params.get("copula")) if run_info is not None else self.copula
        if run_info is not None and run_info["engine"] != "closing":
            p = run.params
            engine, vary = p["engine"], bool(p.get("vary_drivers"))
            included = bool(why) and (engine == "monte_carlo" or vary)
        elif run_info is not None:
            engine, included = "closing", bool(why)
        else:
            engine, _, vary = self.engine_for("reports", unit_id)
            included = bool(why) and (engine == "monte_carlo" or vary)
        engine_name = {"analytic": "analytic", "monte_carlo": "Monte Carlo", "closing": "closing"}[engine]
        description = {"analytic": "Exact: the distributions are added up numerically, without simulation.",
                       "monte_carlo": "Simulated years; the tail figures have a sampling error.",
                       "closing": "A closing: the analytic engine, checked against a separate simulation."}[engine]

        engine_risks = self._scoped_engine(risks, unit_id)
        risks = [r for r in risks if r.id in engine_risks]  # a customer's own loss leaves some out
        means = {}
        for r in risks:
            try:
                means[r.id] = analytic.annual_loss(analytic._specs(engine_risks[r.id], True)).mean
            except (analytic.AccuracyError, ValueError):
                means[r.id] = 0.0
        total_mean = sum(means.values()) or 1.0
        by_source: Dict[str, int] = {}
        share: Dict[str, float] = {}
        calibrated = with_evidence = 0
        for r in risks:
            source = r.estimate_source or "none"
            by_source[source] = by_source.get(source, 0) + 1
            interval = None
            try:
                c = self.calibrate_risk(r.id)
                with_evidence += bool(c.get("has_evidence"))
                if c.get("has_evidence") and (c.get("frequency") or {}).get("interval"):
                    interval = tuple(c["frequency"]["interval"])
            except (ValidationError, ValueError):
                pass
            f = uncertainty.factors(engine_risks[r.id], interval)
            calibrated += f["frequency_from"] == "calibration with incidents"
            share[source] = share.get(source, 0.0) + means[r.id] / total_mean
        share["judgement"] = share.get("judgement", 0.0) + share.get("none", 0.0)
        methods: Dict[str, int] = {}
        for r in risks:
            label = r.method or "quantitative"
            if r.method and (r.method_inputs or {}).get("method_version"):
                label += f" v{r.method_inputs['method_version']}"
            methods[label] = methods.get(label, 0) + 1
        cutoff = (datetime.now(timezone.utc) - timedelta(days=modelcard.OLD_ESTIMATE_DAYS)).isoformat()
        estimated = self._estimates_changed()
        old = sum(1 for r in risks if max(estimated.get(r.id) or r.created_at or r.updated_at or cutoff,
                                          r.last_reviewed or "") < cutoff)
        implausible = [line for r in risks for line in self._implausible(r)]

        closed = [p for p in self.list_periods() if p.status == "closed" and p.run_id]
        last_check = None
        for period in closed:  # newest first
            try:
                b = self.backtest(period.key)
            except (ConflictError, ValidationError):
                continue
            if not b["complete"]:
                continue
            freq = b.get("frequency") or {}
            exc = b.get("exceedance") or {}
            summary = (f"{freq.get('observed', 0)} risks had incidents against {freq.get('expected', 0):.1f} "
                       "expected" if freq else "no risks to test")
            last_check = {"period": b["period"], "summary": summary, "frequency": freq.get("verdict"),
                          "p90": (exc.get("p90") or {}).get("verdict"), "p99": (exc.get("p99") or {}).get("verdict"),
                          "weak": bool(freq.get("power_note"))}
            break

        found: Dict[str, Any] = {}
        lines: List[str] = []
        if checks:
            if progress:
                progress(5, "the dependence bounds")
            if stop and stop():
                from .closing import PreparationStopped
                raise PreparationStopped("The calculation was stopped.")
            b = self.dependence_bounds(unit_id=unit_id)
            found["bounds"] = {"position": b.get("position"), "steady": (b.get("stability") or {}).get("steady")}
            rows = b["rows"]
            lines.append(f"Dependence bounds: P99 independent {rows['independent']['var']:,.0f}, modelled "
                         f"{rows['modelled']['var']:,.0f}, all bad together {rows['full_correlation']['var']:,.0f}.")
            if progress:
                progress(50, "the ranges from the estimates")
            u = self.input_uncertainty(unit_id=unit_id, stop=stop, progress=None)
            found["uncertainty"] = {"figures": u["figures"], "appetite": u["appetite"]}
            p99 = u["figures"]["p99"]
            lines.append(f"Ranges from the estimates ({u['draws']} draws): P99 {p99['p5']:,.0f} to "
                         f"{p99['p95']:,.0f}, today {p99['today']:,.0f}.")

        units = {r.business_unit_id for r in risks}
        unit_name = "the whole organisation"
        if unit_id:
            unit = self.repo.get(BusinessUnit, unit_id)
            unit_name = unit.name if unit else unit_id
        seq, head = self._chain_head()
        facts: Dict[str, Any] = {
            "scope": {"unit": unit_name, "unit_id": unit_id, "risks": len(risks), "units": len(units),
                      "currency": self.currency_code, "version": _package_version(),
                      "made": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                      "fingerprint": self.analysis_fingerprint(self._run_params("single", "analytic", 10_000, 42,
                                                                                True, unit_id)),
                      "audit_seq": seq, "audit_hash": head},
            "run": run_info,
            "method": {"engine": engine, "engine_name": engine_name, "description": description, "dependence": why,
                       "dependence_included": included,
                       "copula": {**copula.as_dict(), "name": copula.name(),
                                  "reach": self._copula_reach(risks, means),
                                  "applies": bool(self.correlation_pairs([r.id for r in risks]))}},
            "inputs": {"risks": len(risks), "by_source": by_source,
                       "share_of_expected_loss": share,
                       "share_by_source": dict(share),
                       "with_evidence": with_evidence, "calibrated": calibrated, "methods": methods, "old": old,
                       "without_owner": sum(1 for r in risks if not r.owner_id),
                       "implausible": implausible[:20]},
            "governance": {k: self.model_governance.get(k) or None for k in ("owner", "validator", "validated_on")},
            "sources": last_syncs(self),
            "outcomes": {"closed_periods": len(closed), "last_check": last_check},
            "checks": found, "check_lines": lines,
            "non_monetary": sum(1 for r in risks if r.non_monetary),
            "shared_weaknesses": self._shared_counted(risks),
        }
        # the table shows "none" on its own row; its share is in judgement for the conditions only
        facts["inputs"]["share_by_source"]["judgement"] = share["judgement"] - share.get("none", 0.0)
        facts["conditions"] = modelcard.conditions(facts)
        facts["markdown"] = modelcard.markdown(facts)
        return facts

    def dependence_bounds(self, residual: bool = True, unit_id: Optional[str] = None, n_trials: int = 50_000,
                          seeds: Sequence[int] = (1, 2, 3, 4, 5)) -> Dict[str, Any]:
        """
        The total's P99 and TVaR with independent risks, as modelled and with full correlation, and
        how steady the simulation is across `seeds` (see domain/bounds.py). Remembered while the data
        is unchanged (see _remembered); nothing is stored.
        """
        if not 1_000 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 1,000 and 1,000,000.")
        seeds = tuple(int(s) for s in seeds)
        if not 1 <= len(seeds) <= 20 or len(set(seeds)) != len(seeds):
            raise ValidationError("Give between 1 and 20 different seeds.")
        if n_trials * len(seeds) > 2_000_000:
            raise ValidationError("At most 2,000,000 simulated years in all: use fewer trials or seeds.")
        return self._remembered("bounds", {"residual": residual, "n_trials": n_trials, "seeds": list(seeds)},
                                unit_id, lambda: self._dependence_bounds(residual, unit_id, n_trials, seeds))

    def _dependence_bounds(self, residual: bool, unit_id: Optional[str], n_trials: int,
                           seeds: Sequence[int]) -> Dict[str, Any]:
        from ..domain import bounds
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        units = {u.id: u.to_dict() for u in self._open_units()}
        engine = self._scoped_engine(risks, unit_id)
        pairs = self.correlation_pairs([r.id for r in risks])
        dependent = self.dependence(unit_id) is not None
        try:
            independent = analytic.analyse(engine, units, residual=residual)
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e
        exact, why = None, ""
        if dependent:
            try:
                self._joint(risks, unit_id)
                exact = analytic.analyse(engine, units, residual=residual, vary_drivers=True,
                                         correlations=pairs, copula=self.copula)["total"]
            except (analytic.AccuracyError, ValueError) as e:  # the simulation stands in for it
                why = str(e).replace(" Use Monte Carlo instead.", "")
        simulated = [(seed, self.simulate(n_trials, seed, residual, unit_id).report()["total"]) for seed in seeds]
        report = bounds.summarise(independent["total"], independent["risks"], exact, simulated, n_trials,
                                  dependent, any(rho < 0 for _, _, rho in pairs),
                                  copula=self.copula if pairs else None)
        report["residual"] = residual
        if exact is None and dependent:
            report["notes"].append("The modelled figures are the average of the seeds, because the dependence "
                                   f"cannot be calculated exactly here ({why[:1].lower() + why[1:].rstrip('.')}).")
        return report

    def dependence(self, unit_id: Optional[str] = None) -> Optional[str]:
        """What makes the risks (of a unit, with the units below it) depend on each other, or None."""
        risks = self._scoped_risks(unit_id)
        return self._needs_simulation(risks, unit_id) if risks else None

    def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                   full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]:
        """
        (engine, note on the dependence or None, vary_drivers) for a calculation. purpose
        "interactive" (pages one clicks through) or "reports" picks the mode from `calculation`;
        `full` overrides it. Exact: the analytic engine, the dependence left out. Full: the analytic
        engine with the dependence (vary_drivers: the drivers' variation from year to year and the
        correlations, see domain/conditional.py) where it can integrate it out; otherwise Monte
        Carlo. Independent risks: the analytic engine (exact then).
        """
        if purpose not in self.calculation:
            raise ValidationError("purpose must be 'interactive' or 'reports'.")
        if full is None:
            full = self.calculation[purpose] == "full"
        why = self.dependence(unit_id)
        if not why:
            return "analytic", None, False
        if not full:
            return "analytic", f"Exact, as if the risks were independent: {why}, and that is left out here.", False
        if self._dependence_exactly(unit_id):
            return "analytic", self._exact_note(self._scoped_risks(unit_id), unit_id, why), True
        if not self.copula.is_default and self.correlation_pairs([r.id for r in self._scoped_risks(unit_id)]):
            reason = self._why_not_exactly(unit_id) or ""
            return "monte_carlo", (f"Simulated, because {why}, joined by a {self.copula.name()}, which the analytic "
                                   f"engine cannot integrate out here ({reason})."), False
        return "monte_carlo", f"Simulated, because {why}.", False

    def _dependence_exactly(self, unit_id: Optional[str] = None) -> bool:
        """Whether the analytic engine can include the dependence (drivers that vary, correlations)."""
        risks = self._scoped_risks(unit_id)
        if not risks:
            return False
        try:
            self._joint(risks, unit_id)
        except analytic.AccuracyError:
            return False
        return True

    def _why_not_exactly(self, unit_id: Optional[str] = None) -> Optional[str]:
        """Why the analytic engine cannot include the dependence here (None if it can, or nothing depends)."""
        risks = self._scoped_risks(unit_id)
        if not risks:
            return None
        try:
            self._joint(risks, unit_id)
        except analytic.AccuracyError as e:
            return str(e)
        return None

    def _exact_note(self, risks: List[Risk], unit_id: Optional[str], why: str) -> str:
        """The note on a result that includes the dependence without simulation."""
        engine = self._scoped_engine(risks, unit_id)
        what = []
        if any(float(link.get("sigma") or 0) > 0 for d in engine.values() for link in d.get("drivers") or []):
            what.append("the drivers' variation from year to year")
        if self.correlation_pairs([r.id for r in risks]):
            what.append("the correlations" if self.copula.is_default else f"the correlations ({self.copula.name()})")
        return f"Exact, with {' and '.join(what)} ({why})."

    @staticmethod
    def _binding_caps(engine: Dict[str, Dict[str, Any]]) -> List[str]:
        """The customers whose annual penalty cap can be reached, before or after controls."""
        return sorted(set(analytic.binding_caps(engine, True)) | set(analytic.binding_caps(engine, False)))

    def _joint(self, risks: List[Risk], unit_id: Optional[str]) -> None:
        """Raises an AccuracyError when the analytic engine cannot include the dependence between the risks."""
        from ..domain.conditional import Joint
        engine = self._scoped_engine(risks, unit_id)
        caps = self._binding_caps(engine)
        if caps:
            raise analytic.AccuracyError(f"The annual cap on the penalties to {', '.join(caps)} joins the risks "
                                         "behind them.")
        Joint(engine, True, self.correlation_pairs([r.id for r in risks]), self.copula)

    def _needs_simulation(self, risks: List[Risk], unit_id: Optional[str]) -> Optional[str]:
        """Why these risks cannot be added up exactly (they are not independent), or None."""
        pairs = self.correlation_pairs([r.id for r in risks])
        engine = self._scoped_engine(risks, unit_id)
        varying = sum(any(float(link.get("sigma") or 0) > 0 for link in d.get("drivers") or [])
                      for d in engine.values())
        reasons = []
        if pairs:
            reasons.append(f"{len(pairs)} pairs of risks are correlated")
        if varying:
            reasons.append(f"{varying} risks depend on drivers that vary from year to year")
        caps = self._binding_caps(engine)
        if caps:
            reasons.append(f"the annual cap on the penalties to {', '.join(caps)} can be reached")
        return " and ".join(reasons) or None

    def risk_spec(self, risk_id: str, residual: bool = True, event_id: Optional[str] = None) -> Tuple[Any, Any]:
        """
        The frequency and loss of one event of a risk as the engine sees it (the loss incl. the
        consequences of outages, as a Severity), or of one of its events.
        """
        risk = self.get_risk(risk_id)
        engine = self.engine_risks([risk])[risk.id]
        if event_id is None:
            return analytic._specs(engine, residual)
        event = next((e for e in engine.get("events") or [] if e["id"] == event_id), None)
        if event is None:
            raise NotFoundError(f"Risk '{risk.name}' has no event {event_id}.")
        return ((residual and event.get("residual_frequency")) or event["frequency"],
                (residual and event.get("residual_impact")) or event["impact"])

    def risk_curves(self, risk_id: str, residual: bool = True, event_id: Optional[str] = None) -> Dict[str, Any]:
        """The loss curve of a risk or one of its events, the density of one event's loss and the figures."""
        from ..domain import curves
        try:
            return curves.risk_curves(*self.risk_spec(risk_id, residual, event_id))
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e

    def impact_preview(self, impact: Dict[str, Any]) -> Dict[str, Any]:
        """The loss of one event as `impact` gives it: its density, mean and percentiles (nothing is stored)."""
        from ..domain import curves
        try:
            risk_model.check_impact(impact)
            return curves.event_preview(impact)
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e
        except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError) as e:
            raise ValidationError(f"The loss per event: {e}") from e

    def total_curves(self, residual: bool = True, unit_id: Optional[str] = None) -> Dict[str, Any]:
        """
        The loss curve of all risks (or those under unit_id) added up as independent, with a lognormal
        and a gamma of the same mean and variance. Correlations and drivers are left out.
        """
        from ..domain import curves
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to add up.")
        engine = self._scoped_engine(risks, unit_id)
        try:
            return curves.sum_curves([analytic._specs(r, residual) for r in engine.values()])
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e

    def approximate_total(self, residual: bool = True, unit_id: Optional[str] = None, compare: bool = True,
                          n_trials: int = 100_000, seed: Optional[int] = 42) -> Dict[str, Any]:
        """
        The total annual loss approximated by a lognormal and a gamma with its exact mean and variance,
        overall and per category, and with compare=True the Monte Carlo figures beside it. Quick, and
        a check of the shape of the tail; not stored as a run.
        """
        from ..domain import approximation
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to add up.")
        engine = self._scoped_engine(risks, unit_id)
        groups: Dict[str, List[str]] = defaultdict(list)
        for r in risks:
            groups[r.category or "(no category)"].append(r.id)
        try:
            result = approximation.approximate(engine, residual, dict(groups))
        except analytic.AccuracyError as e:
            raise ValidationError(f"The approximation needs the mean and variance of every risk: {e}") from e
        result["residual"] = residual
        result["risks"] = {r.id: {"name": r.name, "category": r.category, **result["risks"][r.id]} for r in risks}
        notes = []
        if self.correlation_pairs([r.id for r in risks]):
            notes.append("The correlations between risks are left out of the approximation.")
        if any(float(link.get("sigma") or 0) > 0 for d in engine.values() for link in d.get("drivers") or []):
            notes.append("The drivers' variation from year to year is left out of the approximation.")
        if compare:
            if not 100 <= n_trials <= 1_000_000:
                raise ValidationError("n_trials must be between 100 and 1,000,000.")
            sim = self.simulate(n_trials, seed, residual, unit_id)
            total = sim.total_losses()
            row = {"mean": float(total.mean()), "std": float(total.std())}
            row.update({f"p{q}": risk_model.sample_percentile(total, q) for q in approximation.PERCENTILES})
            row["tvar99"] = risk_model.loss_statistics(total)["tvar99"]   # exactly the worst 1% of the years
            result["monte_carlo"] = {**row, "n_trials": n_trials, "seed": seed}
        result["notes"] = notes
        return result

    def heatmap(self, residual: bool = True, unit_id: Optional[str] = None, tail_level: Optional[float] = None,
                n_trials: int = 100_000, seed: Optional[int] = 42, tail_engine: str = "auto") -> Dict[str, Any]:
        """
        The quantitative heat map: each risk by expected events a year and loss per event (log
        scales), with lines of equal expected annual loss. With tail_level, also each risk's
        contribution to the total's TVaR at that level (Monte Carlo, see tail_contributions).
        """
        from ..domain import heatmap
        risks = self._scoped_risks(unit_id)
        engine = self._scoped_engine(risks, unit_id) if risks else {}
        tail = None
        if tail_level is not None and engine:
            t = self.tail_contributions(n_trials, seed, residual, unit_id, tail_level, tail_engine)
            tail = {"level": t["level"], "tvar": t["tvar"], "engine": t["engine"], "n_trials": t["n_trials"],
                    "seed": t["seed"], "tail_years": t["tail_years"], "note": t.get("note"),
                    "contributions": {r["id"]: r["contribution"] for r in t["risks"]},
                    "std_errors": {r["id"]: r["std_error"] for r in t["risks"]},
                    "concentration": t.get("concentration")}
        return heatmap.build(engine, residual, tail, {u.id: u.name for u in self.repo.list(BusinessUnit)})

    def simulation_report(self, n_trials: int = 50_000, seed: Optional[int] = 42,
                          residual: bool = True, unit_id: Optional[str] = None,
                          engine: str = "analytic", vary_drivers: bool = False) -> Dict[str, Any]:
        """
        Loss-distribution report for all risks (or those under unit_id).

        engine="analytic": exact distributions via FFT (fast, no sampling noise,
        n_trials/seed are ignored); with vary_drivers, the drivers' variation from year to
        year counts too (see domain/conditional.py). engine="monte_carlo": simulation, needed
        once risks are correlated.
        """
        if engine == "analytic":
            risks = self._scoped_risks(unit_id)
            if not risks:
                raise ValidationError("There are no risks to analyse.")
            units = {u.id: u.to_dict() for u in self._open_units()}

            def calculate_exactly() -> Dict[str, Any]:
                try:
                    out = analytic.analyse(self._scoped_engine(risks, unit_id), units, residual=residual,
                                            appetites=self.appetites_for(unit_id),
                                            correlated=len(self.correlation_pairs([r.id for r in risks])),
                                            objectives=self.objective_specs([r.id for r in risks]),
                                            vary_drivers=vary_drivers,
                                            correlations=self.correlation_pairs([r.id for r in risks])
                                            if vary_drivers else None, copula=self.copula)
                except analytic.AccuracyError:
                    raise
                except ValueError as e:
                    raise ValidationError(f"{e} (try engine='monte_carlo')") from e
                dependent = bool((out.get("drivers") or {}).get("varying")
                                 or (out.get("correlation") or {}).get("applied"))
                block = self.insurance_block(out, unit_id, residual, dependent)
                if block:   # gross, net and premium (services/insurance.py)
                    out["insurance"] = block
                return out
            report = self._remembered("analytic", {"residual": residual, "vary_drivers": vary_drivers}, unit_id,
                                      calculate_exactly)
        elif engine == "monte_carlo":
            def simulated() -> Dict[str, Any]:
                return self.simulate(n_trials, seed, residual, unit_id).report(
                    appetites=self.appetites_for(unit_id), objectives=self.objective_specs())
            report = (simulated() if seed is None else
                      self._remembered("monte_carlo", {"n_trials": n_trials, "seed": seed, "residual": residual},
                                       unit_id, simulated))
            report["engine"] = "monte_carlo"
        else:
            raise ValidationError("engine must be 'analytic' or 'monte_carlo'.")
        report["residual"] = residual
        cs = self._customer_scope(unit_id)
        if cs:
            c = self.get_customer(cs[1])
            scoped = self._scoped_risks(unit_id)
            included = {r["id"] for r in report["risks"]}
            report["scope"] = {"customer_id": c.id, "customer": c.name,
                               "perspective": "customer" if cs[0] == "customer-own" else "ours",
                               "left_out": [r.name for r in scoped if r.id not in included]}
        non_monetary = self.non_monetary_figures(unit_id, residual, report["total"]["mean"])
        if non_monetary:  # a separate figure: the economic one above is unchanged
            report["non_monetary"] = non_monetary
        risks_ = self._scoped_risks(unit_id)
        driven = {link["id"] for links in self._driver_links().values() for link in links}
        if driven and risks_:
            exact = report.get("drivers") or {}   # from the analytic engine with vary_drivers
            report["drivers"] = {"count": len(driven), "variation_applied": engine == "monte_carlo" or bool(exact),
                                 "note": None if engine == "monte_carlo" else exact.get("note") or
                                 "The analytic engine applies the drivers' levels, not their year-to-year variation; "
                                 "use Monte Carlo for that."}
            if exact:
                report["drivers"]["groups"] = exact["groups"]
        return report

    def compare_inherent_residual(self, n_trials: int = 10_000, seed: int = 42,
                                  unit_id: Optional[str] = None, engine: str = "analytic",
                                  vary_drivers: bool = False) -> Dict[str, Any]:
        inherent = self.simulation_report(n_trials, seed, residual=False, unit_id=unit_id, engine=engine,
                                          vary_drivers=vary_drivers)
        residual = self.simulation_report(n_trials, seed, residual=True, unit_id=unit_id, engine=engine,
                                          vary_drivers=vary_drivers)
        return {
            "inherent": inherent,
            "residual": residual,
            "reduction_in_expected_loss": inherent["total"]["mean"] - residual["total"]["mean"],
            "reduction_in_p99": inherent["total"]["p99"] - residual["total"]["p99"],
        }

    # =====================================================================
    # Analysis runs: stored results and the run register
    # =====================================================================

    def _analysis_inputs(self, unit_id: Optional[str]) -> Dict[str, Any]:
        """Exactly the data a report depends on (and nothing else)."""
        risks = self._scoped_risks(unit_id)
        fields = ("id", "name", "business_unit_id", "frequency", "impact", "residual_frequency", "residual_impact")
        shock = ("outage_hours", "residual_outage_hours", "consequences", "drivers", "shared")
        engine = self._scoped_engine(risks, unit_id)
        risks = [r for r in risks if r.id in engine]
        # outage fields only when used, so the fingerprints of runs made before they existed stay valid
        rows = [{**{f: getattr(r, f) for f in fields}, **{f: engine[r.id][f] for f in shock if engine[r.id].get(f)}}
                for r in risks]
        out: Dict[str, Any] = {
            "risks": sorted(rows, key=lambda r: r["id"]),
            "units": sorted(({"id": u.id, "name": u.name, "parent_id": u.parent_id}
                             for u in self._open_units()), key=lambda u: str(u["id"])),
        }
        # only when used, so the fingerprints of runs made before they existed stay valid
        pairs = self.correlation_pairs([r.id for r in risks])
        if pairs:
            out["correlations"] = [list(p) for p in pairs]
        appetites = self.appetites_for(unit_id)
        if appetites:
            out["appetites"] = appetites
        objectives = self.objective_specs([r.id for r in risks])
        if objectives:
            out["objectives"] = objectives
        non_monetary = self._non_monetary_inputs(risks)
        if non_monetary:
            out["non_monetary"] = non_monetary
        cover = None if (unit_id or "").startswith("customer-own:") else self._insurance_inputs([r.id for r in risks])
        if cover:
            out["insurance"] = cover
        return out

    @staticmethod
    def _run_params(mode: str, engine: str, n_trials: int, seed: Optional[int], residual: bool,
                    unit_id: Optional[str], vary_drivers: bool = False,
                    copula: Optional[copulas.Copula] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"mode": mode, "engine": engine, "unit_id": unit_id}
        if vary_drivers and engine == "analytic":   # only then, so earlier runs keep their fingerprints
            from ..domain import conditional
            params.update(vary_drivers=True, conditional_version=conditional.VERSION)
        if copula is not None and not copula.is_default and (engine == "monte_carlo" or vary_drivers):
            params["copula"] = copula.as_dict()   # only then, so earlier runs keep their fingerprints
        if mode == "single":
            params["residual"] = residual
        if engine == "monte_carlo":
            params.update(n_trials=n_trials, seed=seed, engine_version=risk_model.ENGINE_VERSION,
                          sampling=risk_model.SAMPLING, statistics=risk_model.STATISTICS)
        else:
            params.update(grid_points=analytic.DEFAULT_POINTS, engine_version=analytic.ENGINE_VERSION)
        return params

    def analysis_fingerprint(self, params: Dict[str, Any]) -> str:
        return audit.sha256({"params": params, "inputs": self._analysis_inputs(params.get("unit_id"))})

    def run_analysis(self, mode: str = "compare", engine: str = "analytic", n_trials: int = 10_000,
                     seed: Optional[int] = 42, residual: bool = True, unit_id: Optional[str] = None,
                     use_cache: bool = True, label: Optional[str] = None,
                     vary_drivers: bool = False) -> Dict[str, Any]:
        """
        Returns the report for these settings. If an earlier run has the same
        fingerprint (same data, engine and settings) its stored report is
        returned instantly; otherwise it is calculated and stored as a new run.
        The report carries a "run" block saying which run it is and whether it
        was cached. Monte Carlo without a seed is never reused (not repeatable).
        "checks" (report_checks) says what the tail figures can bear; it is made each time, not stored.
        """
        if mode not in ("single", "compare"):
            raise ValidationError("mode must be 'single' or 'compare'.")
        if engine not in ("analytic", "monte_carlo"):
            raise ValidationError("engine must be 'analytic' or 'monte_carlo'.")
        vary_drivers = vary_drivers and engine == "analytic"
        copula = self.copula
        params = self._run_params(mode, engine, n_trials, seed, residual, unit_id, vary_drivers, copula)
        fingerprint = self.analysis_fingerprint(params)
        repeatable = not (engine == "monte_carlo" and seed is None)

        if use_cache and repeatable:
            previous = sorted(self.repo.list(AnalysisRun, fingerprint=fingerprint), key=lambda r: r.number)
            if previous:
                run = previous[-1]
                if label and run.label != label:
                    run = self.label_run(run.id, label)
                return {**run.report, "checks": self._run_checks(run, stale=False),
                        "run": self.run_meta(run, cached=True, fingerprint=fingerprint)}

        for _ in range(3):
            started = datetime.now(timezone.utc)
            with self._with_copula(copula):   # the one in the run's settings
                if mode == "compare":
                    report = self.compare_inherent_residual(n_trials, seed if seed is not None else 42, unit_id, engine,
                                                            vary_drivers)
                else:
                    report = self.simulation_report(n_trials, seed, residual, unit_id, engine, vary_drivers)
            duration = (datetime.now(timezone.utc) - started).total_seconds() * 1000
            new = self._store_run(fingerprint, mode, engine, params, report, round(duration, 1), label)
            if new is not None:
                return {**report, "checks": self._run_checks(new, stale=False),
                        "run": self.run_meta(new, cached=False, fingerprint=fingerprint)}
            fingerprint = self.analysis_fingerprint(params)
        raise ConflictError("The data was changed while the analysis was running. Run it again.")

    def _store_run(self, fingerprint: str, mode: str, engine: str, params: Dict[str, Any],
                   report: Dict[str, Any], duration_ms: float, label: Optional[str],
                   inputs: Optional[Dict[str, Any]] = None) -> Optional[AnalysisRun]:
        """
        Writes the run (under the write lock; the calculation itself ran outside it). Returns None if
        the data has changed since: the report would be stored, and reused, for data it does not fit.
        """
        if self.analysis_fingerprint(params) != fingerprint:
            return None
        head_seq, head_hash = self._chain_head()
        last = self.repo.latest(AnalysisRun, "number")
        run = AnalysisRun(number=(last.number if last else 0) + 1, fingerprint=fingerprint,
                          mode=mode, engine=engine, params=params, report=report, created_by=self.actor,
                          package_version=_package_version(), audit_seq=head_seq, audit_hash=head_hash,
                          duration_ms=duration_ms, label=label or None, currency=self.currency_code,
                          inputs=inputs, build=build_hash())
        run.created_at = run.updated_at = _now()
        self.repo.save(run)
        self._audit("RUN", run.kind, run.id,
                    f"run #{run.number}: {mode} {engine}" + (f" '{label}'" if label else ""),
                    changes={"fingerprint": [None, fingerprint]}, state=audit.state_hash(run))
        return run

    def run_meta(self, run: AnalysisRun, cached: Optional[bool] = None,
                  fingerprint: Optional[str] = None) -> Dict[str, Any]:
        """Run information without the (large) report."""
        current = fingerprint or self.analysis_fingerprint(run.params)
        meta = {k: v for k, v in run.to_dict().items() if k not in ("report", "inputs")}
        meta["inputs_kept"] = run.inputs is not None
        meta["stale"] = current != run.fingerprint  # the data changed since this run
        if cached is not None:
            meta["cached"] = cached
        return meta

    def list_runs(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Newest first, without reports, each marked stale if the data has changed since."""
        runs = sorted(self.repo.list(AnalysisRun), key=lambda r: r.number, reverse=True)[:max(1, limit)]
        fingerprints: Dict[str, str] = {}
        out = []
        for run in runs:
            key = audit.canonical(run.params)
            if key not in fingerprints:
                fingerprints[key] = self.analysis_fingerprint(run.params)
            out.append(self.run_meta(run, fingerprint=fingerprints[key]))
        return out

    def get_run(self, run_id: str) -> Dict[str, Any]:
        run = self._require(AnalysisRun, run_id, "Analysis run")
        meta = self.run_meta(run)
        return {**run.report, "checks": self._run_checks(run, meta["stale"]), "run": meta}

    def record_analysis_request(self, run_id: str, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Records that a run answers a request in another application, with the control status that request was
        based on: in the audit log, as that application's statement. The run itself is not changed (a stored run
        can answer several requests), and the status is never used in the calculation: RiskMesh reads controls
        from AssuranceMesh itself.
        """
        run = self._require(AnalysisRun, run_id, "Analysis run")
        said = {"app": str(request["app"]), "id": str(request["id"]), "question": request.get("question"),
                "control_status": list(request.get("control_status") or [])}
        self._audit("ANSWER", run.kind, run.id, f"run #{run.number} answers {said['app']} request {said['id']}",
                    changes={"request": [None, said]}, state=audit.state_hash(run))   # the run as it still is
        return {**said, "recorded": True}

    def label_run(self, run_id: str, label: Optional[str]) -> AnalysisRun:
        """Names a run, e.g. the figures presented at a board meeting."""
        run = self._require(AnalysisRun, run_id, "Analysis run")
        old, run.label = run.label, (label or "").strip()[:200] or None
        run.updated_at = _now()
        self.repo.save(run)
        self._audit("LABEL", run.kind, run.id, f"run #{run.number}", changes={"label": [old, run.label]},
                    state=audit.state_hash(run))
        return run

    def reproduce_run(self, run_id: str) -> Dict[str, Any]:
        """
        Recalculates a run from the current data and compares it with the
        stored report. Only meaningful while the run is not stale.
        """
        run = self._require(AnalysisRun, run_id, "Analysis run")
        if run.engine == "closing":  # a heavy calculation, see services/closing.py
            result = self.reproduce_closing_run(run_id)
            return {"run": self.run_meta(run), **result}
        meta = self.run_meta(run)
        if meta["stale"]:
            return {"run": meta, "reproducible": None,
                    "message": "The data has changed since this run, so it cannot be recalculated from the "
                               "current data. The stored report is still what was reported at the time."}
        p = run.params
        with self._with_copula(copulas.Copula.from_dict(p.get("copula"))):   # the run's own
            if p["mode"] == "compare":
                fresh = self.compare_inherent_residual(p.get("n_trials", 10_000), p.get("seed") or 42,
                                                       p.get("unit_id"), p["engine"], bool(p.get("vary_drivers")))
            else:
                fresh = self.simulation_report(p.get("n_trials", 10_000), p.get("seed"), p.get("residual", True),
                                               p.get("unit_id"), p["engine"], bool(p.get("vary_drivers")))
        same = audit.sha256(fresh) == audit.sha256(run.report)
        return {"run": meta, "reproducible": same,
                "message": "Recalculation gives exactly the stored result." if same else
                           "Recalculation differs from the stored result (e.g. a different package version)."}

    # =====================================================================
    # Overviews for dashboards
    # =====================================================================

    def control_test_counts(self) -> Dict[str, int]:
        """The implemented controls by their latest completed test."""
        tests = self.latest_control_tests()
        out = {"PASSED": 0, "PARTIAL": 0, "FAILED": 0, "NOT_TESTED": 0}
        for c in self.repo.list(Control):
            if c.implementation_status == "IMPLEMENTED":
                out[tests[c.id].status if c.id in tests else "NOT_TESTED"] += 1
        return out

    def control_effectiveness(self) -> Optional[float]:
        """
        0-100. Based on the latest completed test of each tested control
        (PASSED=1, PARTIAL=0.5, FAILED=0); if no control has been tested,
        on the average effectiveness_rating of implemented controls.
        None when there is nothing to base it on.
        """
        tests = self.latest_control_tests()
        if tests:
            return 100 * sum(CONTROL_TEST_SCORE[t.status] for t in tests.values()) / len(tests)
        ratings = [c.effectiveness_rating for c in self.repo.list(Control)
                   if c.implementation_status == "IMPLEMENTED" and c.effectiveness_rating]
        return 100 * sum(ratings) / (5 * len(ratings)) if ratings else None

    @staticmethod
    def _month_keys(months: int, today: Optional[date] = None) -> List[str]:
        today = today or datetime.now(timezone.utc).date()
        keys, y, m = [], today.year, today.month
        for _ in range(months):
            keys.append(f"{y:04d}-{m:02d}")
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        return list(reversed(keys))

    def dashboard_summary(self, months: int = 6) -> Dict[str, Any]:
        """Simulation-free figures for an overview page."""
        risks = self.repo.list(Risk)
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        controls = self.repo.list(Control)
        graph = self._graph()
        views = {r.id: self.risk_scores(r, graph) for r in risks}
        inherent_scores = [v["inherent"]["score"] for v in views.values()]
        residual_scores = [v["residual"]["score"] for v in views.values()]
        mitigated = {rid for c in controls for rid in c.risk_ids}

        severity = Counter(v["inherent"]["level"] for v in views.values())
        per_unit_count = Counter(r.business_unit_id for r in risks)
        per_unit_eal: Dict[str, float] = defaultdict(float)
        for r in risks:
            per_unit_eal[r.business_unit_id] += views[r.id]["residual"]["expected_annual_loss"]

        keys = self._month_keys(months)
        created = Counter((r.created_at or "")[:7] for r in risks)
        before_window = sum(n for k, n in created.items() if k and k < keys[0])
        cumulative, running = [], before_window
        for k in keys:
            running += created.get(k, 0)
            cumulative.append(running)
        prev = cumulative[-2] if len(cumulative) > 1 else 0
        trend_pct = (cumulative[-1] - prev) / prev * 100 if prev else 0.0

        effectiveness = self.control_effectiveness()
        return {
            "counts": {
                "business_units": len(units),
                "assets": len(self.repo.list(Asset)),
                "persons": len(self.repo.list(Person)),
                "risks": len(risks),
                "controls": len(controls),
                "controls_implemented": sum(1 for c in controls if c.implementation_status == "IMPLEMENTED"),
                "risks_with_controls": sum(1 for r in risks if r.id in mitigated),
                "risks_without_controls": sum(1 for r in risks if r.id not in mitigated),
                "high_priority_risks": sum(1 for s in inherent_scores if s >= 9),
                "open_risk_events": sum(1 for e in self.repo.list(RiskEvent) if e.status != "CLOSED"),
                "units_without_risk_owner": sum(1 for u in units.values() if not u.risk_owner_id),
            },
            "average_inherent_score": sum(inherent_scores) / len(inherent_scores) if risks else 0.0,
            "average_residual_score": sum(residual_scores) / len(residual_scores) if risks else 0.0,
            "control_effectiveness": effectiveness,
            "control_tests": self.control_test_counts(),
            "risks_by_category": dict(Counter(r.category or "uncategorised" for r in risks).most_common()),
            "risks_by_severity": [{"level": lvl, "count": severity.get(lvl, 0)}
                                  for lvl in reversed(risk_model.SEVERITY_LEVELS)],
            "risk_trend": [{"month": k, "new": created.get(k, 0), "total": t} for k, t in zip(keys, cumulative)],
            "risk_trend_pct": trend_pct,
            "top_units_by_risk_count": [
                {"id": uid, "name": units[uid].name if uid in units else None, "count": n}
                for uid, n in per_unit_count.most_common(5)
            ],
            "expected_annual_loss_total": sum(per_unit_eal.values()),
            "top_risks": [
                {"id": r.id, "name": r.name, "expected_annual_loss": views[r.id]["residual"]["expected_annual_loss"]}
                for r in sorted(risks, key=lambda r: views[r.id]["residual"]["expected_annual_loss"],
                                reverse=True)[:5]
            ],
            "expected_annual_loss_by_unit": [
                {"id": uid, "name": units[uid].name if uid in units else None, "expected_annual_loss": v}
                for uid, v in sorted(per_unit_eal.items(), key=lambda kv: kv[1], reverse=True)
            ],
        }

    def unit_risk_summary(self) -> List[Dict[str, Any]]:
        """Per business unit: risk count, average scores, high risks, EAL (own risks only)."""
        risks_by_unit: Dict[str, List[Risk]] = defaultdict(list)
        for r in self.repo.list(Risk):
            risks_by_unit[r.business_unit_id].append(r)
        out = []
        graph = self._graph()
        for u in self.list_business_units():
            scores = [self.risk_scores(r, graph) for r in risks_by_unit.get(u.id, [])]
            n = len(scores)
            out.append({
                "id": u.id, "number": u.number, "name": u.name, "code": u.code, "parent_id": u.parent_id,
                "organization_type": u.organization_type, "description": u.description,
                "risk_count": n,
                "average_inherent_score": sum(s["inherent"]["score"] for s in scores) / n if n else 0.0,
                "average_residual_score": sum(s["residual"]["score"] for s in scores) / n if n else 0.0,
                "high_risk_count": sum(1 for s in scores if s["inherent"]["score"] >= 9),
                "expected_annual_loss": sum(s["residual"]["expected_annual_loss"] for s in scores),
            })
        return out

    # =====================================================================
    # Import / export (backend independent, IDs are preserved)
    # =====================================================================

    def export_data(self) -> Dict[str, Any]:
        return {"version": EXPORT_VERSION, "currency": self.currency_code,
                **{cls.collection: [e.to_dict() for e in self.repo.list(cls)] for cls in DATA_TYPES}}

    def import_data(self, data: Dict[str, Any], replace: bool = True) -> Dict[str, int]:
        """
        An export brought back: see _import_data. Only one that replaces everything (for administrators) is
        taken as it is; a merge follows the same rules as changing the entities one by one, both for what
        ContractMesh or AssuranceMesh owns and for evidence (duties.py).
        """
        if not replace:
            return self._import_data(data, replace)
        with self.syncing():
            return self._import_data(data, replace)

    def _import_data(self, data: Dict[str, Any], replace: bool = True) -> Dict[str, int]:
        """
        Imports an export (or any subset of its lists). Everything is parsed
        and validated before anything is written; references must point to
        entities in the file or (with replace=False) already stored.
        With replace=True existing data is cleared first.
        """
        try:
            batch = {cls: [cls.from_dict(d) for d in data.get(cls.collection, [])] for cls in DATA_TYPES}
        except (TypeError, KeyError, AttributeError) as e:
            raise ValidationError(f"Invalid import file: {e}") from e
        # files from before units could be closed or belong to dimensions do not reopen or remove them
        given = {d.get("id"): d for d in data.get(BusinessUnit.collection, [])}
        valid_nodes = {n.id for n in batch[OrgNode]} | (set() if replace else {n.id for n in self.repo.list(OrgNode)})
        for unit in batch[BusinessUnit]:
            current = self.repo.get(BusinessUnit, unit.id)
            if current is not None and "closed_on" not in given[unit.id]:
                unit.closed_on = current.closed_on
            if current is not None and "dimension_node_ids" not in given[unit.id]:
                unit.dimension_node_ids = [n for n in current.dimension_node_ids if n in valid_nodes]
        given_risks = {d.get("id"): d for d in data.get(Risk.collection, [])}
        for risk in batch[Risk]:
            current_risk = self.repo.get(Risk, risk.id)
            if current_risk is not None and "dimension_node_ids" not in given_risks[risk.id]:
                risk.dimension_node_ids = [n for n in current_risk.dimension_node_ids if n in valid_nodes]
            if current_risk is not None and "events" not in given_risks[risk.id]:
                risk.events = current_risk.events  # a file from before risks had events keeps them
        if OrgEvent.collection not in data:
            batch[OrgEvent] = self.repo.list(OrgEvent)  # a file without history does not erase it
        if SandboxRecord.collection not in data:
            batch[SandboxRecord] = self.repo.list(SandboxRecord)  # nor one without the register of sandboxes
        self._sandbox_import(batch, replace)
        self._currency_import(data, batch, replace)

        self._import_threats = {t.id: t for t in batch.get(Threat, [])}  # a risk's arrival is the file's threat's
        try:
            with self._accountability_batch(batch, replace):  # owners and levels as they are in the file
                for items in batch.values():
                    for entity in items:
                        self._validate(entity)
        finally:
            self._import_threats = None
        self._check_archive_import(batch[ImportFile])

        known: Dict[type, Set[str]] = {cls: ({e.id for e in items} if replace else {e.id for e in items} | {e.id for e in self.repo.list(cls)})
                 for cls, items in batch.items()}
        for items in batch.values():
            for entity in items:
                try:
                    self._check_refs(entity, known)
                except NotFoundError as e:
                    raise ValidationError(f"Import refers to a missing entity: {e}") from e

        units = batch[BusinessUnit] + ([] if replace else
                                       [u for u in self.repo.list(BusinessUnit)
                                        if u.id not in {b.id for b in batch[BusinessUnit]}])
        names = Counter(u.name for u in units if not u.closed_on)
        dupes = [n for n, c in names.items() if c > 1]
        if dupes:
            raise ConflictError(f"Duplicate business unit names: {', '.join(dupes)}")
        codes = Counter((u.code or "").strip().casefold() for u in units if not u.closed_on and (u.code or "").strip())
        dupes = sorted({(u.code or "").strip() for u in units if not u.closed_on
                        and codes[(u.code or "").strip().casefold()] > 1})
        if dupes:
            raise ConflictError(f"Org. numbers used by more than one unit: {', '.join(dupes)}")
        for u in batch[BusinessUnit]:
            if u.parent_id and u.parent_id in self._descendant_ids(u.id, units):
                raise ValidationError(f"Business unit '{u.name}' is placed below itself.")
        self._check_organisation_import(batch, units, replace)

        if not replace:  # a restore of everything is taken as it is
            for new in batch[Risk]:
                old = self.repo.get(Risk, new.id)
                active = [a for a in old.method_adjustments.values() if not a.get("included")] if old else []
                if (old and active and new.method_adjustments == old.method_adjustments
                        and not self._same_assessment(new.method, new.method_inputs, old)):
                    raise ValidationError(
                        f"The file changes the assessment of '{new.name}', whose figures after controls also include "
                        f"{', '.join(str(a.get('name')) for a in active)}. They could be counted twice. Empty its "
                        "control adjustments in the file if the new assessment takes them into account; otherwise "
                        "change the assessment in the program.")

        # Write phase: one audit entry per entity that actually changes.
        incoming = {cls: {e.id for e in items} for cls, items in batch.items()}
        if replace:  # remove what is not in the file (the audit log itself is kept)
            for cls in reversed(DATA_TYPES):
                for stored in self.repo.list(cls):
                    if stored.id not in incoming[cls]:
                        self._remove(stored, "removed by import (replace)")
        now = _now()
        for cls in DATA_TYPES:
            for entity in batch[cls]:
                existing = self.repo.get(cls, entity.id)
                entity.created_at = entity.created_at or (existing.created_at if existing else None) or now
                entity.updated_at = entity.updated_at or now
                if existing is not None and not audit.diff(existing, entity):
                    continue  # unchanged
                self._save(entity, "UPDATE" if existing else "CREATE", existing,
                           f"imported: {getattr(entity, 'name', entity.id)}", stamp=False)
        self._sync_history()
        counts = {cls.kind: len(items) for cls, items in batch.items()}
        if batch[ImportFile] or replace:  # vulnerabilities are derived from the archived scans
            self._rebuild_vulnerabilities()
        self._audit("IMPORT", "data", None,
                    ("replace " if replace else "merge ") + ", ".join(f"{v} {k}" for k, v in counts.items() if v))
        return counts


    @staticmethod
    def _check_placement(risk: Risk, nodes: Dict[str, Any]) -> None:
        """A risk has at most one place in each dimension (unknown values are refused elsewhere)."""
        seen: Dict[str, str] = {}
        for node_id in risk.dimension_node_ids:
            node = nodes.get(node_id)
            if node is None:
                continue
            if node.dimension_id in seen:
                raise ValidationError(f"Risk '{risk.name}' can have only one place in each dimension, not both "
                                      f"'{nodes[seen[node.dimension_id]].name}' and '{node.name}'.")
            seen[node.dimension_id] = node_id

    def _check_organisation_import(self, batch: Dict[Any, List[Any]], units: List[BusinessUnit],
                                   replace: bool) -> None:
        """History is never rewritten, numbers are permanent and nothing belongs to a closed unit."""
        for event in batch[OrgEvent]:
            stored = self.repo.get(OrgEvent, event.id)
            if stored is not None and audit.diff(stored, event):
                raise ConflictError(f"The file changes recorded history (the change of {stored.effective_date}); "
                                    "history can only be added to.")
        own = {e.id for e in batch[OrgEvent]}
        events = batch[OrgEvent] + ([] if replace else [e for e in self.repo.list(OrgEvent) if e.id not in own])
        incoming = {u.id for u in batch[BusinessUnit]}
        self._number_units(batch[BusinessUnit], [u for u in units if u.id not in incoming], events)
        closed = {u.id: u for u in units if u.closed_on}
        if closed:
            checked: List[Any] = [e for items in batch.values() for e in items]
            checked += [u for u in units if u.id not in incoming]
            if not replace:
                new = {e.id for e in checked}
                checked += [e for cls in DATA_TYPES for e in self.repo.list(cls) if e.id not in new]
            for entity in checked:
                for src, field_name, dst, is_list, _ in REFERENCES:
                    if dst is BusinessUnit and src is type(entity) and not is_list:
                        unit = closed.get(getattr(entity, field_name))
                        if unit is not None:
                            self._check_not_closed(cast(Entity, entity), unit)
        nodes = {n.id: n for n in ([] if replace else self.repo.list(OrgNode))}
        nodes.update({n.id: n for n in batch[OrgNode]})
        for node in batch[OrgNode]:
            self._check_node(node, list(nodes.values()))
        for risk in batch[Risk]:
            self._check_placement(risk, nodes)


# ---------------------------------------------------------------------------
# Write operations run in one storage transaction holding the write lock.
# The audit chain head is re-read under the lock, so several processes (API
# workers, GUI, CLI) on the same database append to one linear chain, and a
# failed operation leaves neither half-saved data nor a dangling audit entry.
# ---------------------------------------------------------------------------

WRITE_METHODS = (
    "create_business_unit", "update_business_unit", "delete_business_unit", "assign_risk_owner",
    "add_delegate", "remove_delegate", "create_asset", "update_asset", "delete_asset",
    "create_person", "update_person", "delete_person", "create_risk", "update_risk", "delete_risk",
    "update_assessment_method",
    "create_control", "update_control", "delete_control", "create_risk_event", "update_risk_event",
    "delete_risk_event", "create_control_event", "update_control_event", "delete_control_event",
    "import_data", "label_run", "reset_all", "_store_run", "as_one_change", "mark_dataset",
    "record_analysis_request",
) + (USER_WRITE_METHODS + ANCHOR_WRITE_METHODS + REPORTING_WRITE_METHODS + CLOSING_WRITE_METHODS
     + THIRD_PARTY_WRITE_METHODS
     + PORTFOLIO_WRITE_METHODS + INCIDENT_WRITE_METHODS
     + EVIDENCE_WRITE_METHODS + OBJECTIVE_WRITE_METHODS + THREAT_WRITE_METHODS
     + DECISION_WRITE_METHODS + INSURANCE_WRITE_METHODS + DRIVER_WRITE_METHODS
     + SCENARIO_WRITE_METHODS + KRI_WRITE_METHODS + REFERENCE_WRITE_METHODS
     + ORGANISATION_WRITE_METHODS + ACCOUNTABILITY_WRITE_METHODS + SANDBOX_WRITE_METHODS
     + SHEET_IMPORT_WRITE_METHODS + FRAMEWORK_WRITE_METHODS + ASSURANCE_WRITE_METHODS
     + ACCEPTANCE_WRITE_METHODS + DECISION_LOG_WRITE_METHODS + SHARED_WRITE_METHODS
     + REGISTER_WRITE_METHODS + CUSTOMER_ACCESS_WRITE_METHODS + EFFECTIVENESS_WRITE_METHODS)


# What needs more than the editor's role, as in the API: users, tokens and anchors, closing and reopening
# periods, releasing to customers, and replacing or removing everything. Storing an analysis only needs to see the data.
ADMIN_WRITES = frozenset(USER_WRITE_METHODS + ANCHOR_WRITE_METHODS + REPORTING_WRITE_METHODS + CLOSING_WRITE_METHODS
                         + CUSTOMER_ACCESS_ADMIN + ("reset_all", "mark_dataset", "rebuild_vulnerabilities"))
VIEWER_WRITES = frozenset(("_store_run", "record_analysis_request", "_record_register"))


def _role_for(method: str, args: tuple, kwargs: Dict[str, Any]) -> str:
    """The role a write needs when someone is signed in (ServiceCore.role)."""
    if method == "import_data":  # (data, replace=True): replacing deletes what is not in the file
        return "admin" if kwargs.get("replace", args[1] if len(args) > 1 else True) else "editor"
    return "admin" if method in ADMIN_WRITES else "viewer" if method in VIEWER_WRITES else "editor"


def _write(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if self.role is not None:
            self.need_role(_role_for(method.__name__, args, kwargs))
        if self._tx_depth:  # already inside a write (nested call)
            self._check_writable(method.__name__, nested=True)  # e.g. inside as_one_change
            return method(self, *args, **kwargs)
        self._check_writable(method.__name__)  # a sandbox: never some writes, and none once it is read-only
        with self.repo.transaction():
            self._tx_depth += 1
            self._head = None  # another process may have appended: re-read under the lock
            noted = self._settings_noted
            try:
                self._note_settings()
                return method(self, *args, **kwargs)
            except BaseException:
                self._settings_noted = noted
                self._head = None  # the transaction is rolled back, so is our view of the chain
                raise
            finally:
                self._tx_depth -= 1
    return wrapper


for _name in WRITE_METHODS:
    setattr(RiskService, _name, _write(getattr(RiskService, _name)))
