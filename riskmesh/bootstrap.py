"""One place that turns Settings into a ready RiskService (used by the CLI, API and GUI)."""

import getpass
import json
import os
import threading
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import SANDBOX_SEPARATOR, WORKSPACE_ID, Settings
from .domain import audit
from .domain.errors import ConflictError, NotFoundError, PermissionDenied, ValidationError
from .domain.models import BusinessUnit, SandboxRecord
from .services import RiskService
from .services.core import _now, _package_version, build_hash
from .services.currency import CurrencyDefaults
from .services.integration import owned_elsewhere
from .services.risk_service import ScoringScale
from .services.sandboxes import slug_for
from .storage import create_repository


def login_name() -> str:
    try:
        return getpass.getuser()
    except Exception:  # no login name available (e.g. some services)
        return "unknown"


def default_user(settings: Settings) -> str:
    return settings.user_name or login_name()


def local_actor(name: Optional[str], settings: Settings) -> str:
    """
    The name the desktop app and the command line record in the audit log. A name can be stated (--user, or
    [user] name), but the computer's login name is always kept with it when it is another, so the log shows who
    was logged in: 'Anna (login abc123)'. Only where users sign in (the API, and with [auth] mode the desktop app
    and the command line) is a name recorded alone.
    """
    login = login_name()
    stated = name or settings.user_name or login
    if stated == login or stated.endswith(f"(login {login})"):
        return stated
    return f"{stated} (login {login})"


def make_service(settings: Settings, actor: Optional[str] = None, source: str = "system") -> RiskService:
    """The service of the settings' workspace, or of its sandbox if `settings.sandbox` is set."""
    if settings.sandbox:
        parent = make_service(replace(settings, sandbox=None), actor, source)
        try:
            return open_sandbox(parent, settings, settings.sandbox, actor, source)
        finally:
            parent.repo.close()
    repo = create_repository(settings)
    scoring = ScoringScale(likelihood_bands=tuple(settings.likelihood_bands),
                           impact_bands=tuple(settings.impact_bands))
    if source in ("cli", "gui"):
        actor = local_actor(actor, settings)
    svc = RiskService(repo, scoring=scoring, actor=actor or default_user(settings), source=source)
    svc.anchor_key_path = settings.audit_signing_key
    svc.logo_path = settings.logo
    svc.calculation = {"interactive": settings.interactive, "reports": settings.reports}
    svc.set_copula(settings.copula, settings.degrees_of_freedom, settings.tail_stress)
    svc.tsa_url = settings.audit_tsa_url
    svc.tsa_ca_file = settings.audit_tsa_ca_file
    svc.trusted_keys = list(settings.audit_trusted_keys)
    svc.anchor_on_period_close = settings.anchor_on_period_close
    svc.segregation_of_duties = settings.segregation_of_duties
    svc.residual_check = settings.residual_check
    svc.tail_min_exceedances = settings.tail_min_exceedances
    svc.reference_urls = dict(settings.reference_urls)
    svc.owned = owned_elsewhere(settings.contractmesh_url, settings.assurancemesh_url)
    svc.conclusion_max_age_days = settings.max_conclusion_age_days
    svc.proof_max_age_days = dict(settings.max_proof_age_days)
    svc.currency_defaults = CurrencyDefaults(code=settings.currency, impact_bands=tuple(settings.impact_bands),
                                             significant_loss=settings.significant_loss)
    svc.significant_outage_hours = settings.significant_outage_hours
    svc.dora_perspective = settings.dora_perspective
    if settings.dora:
        from .services.significance import DoraThresholds
        values = dict(settings.dora)
        if "minimum_criteria" in values:
            values["minimum_criteria"] = int(values["minimum_criteria"])
        svc.dora_thresholds = DoraThresholds(**values)  # type: ignore[arg-type]
    svc.require_anchor = settings.auth_mode != "none" if settings.require_anchor is None else settings.require_anchor
    svc.model_governance = dict(settings.model_governance)
    svc.effective_settings = json.loads(json.dumps({
        "program": f"{_package_version()} (build {build_hash()})",
        "likelihood_bands": settings.likelihood_bands, "impact_bands": settings.impact_bands,
        "copula": svc.copula.as_dict(), "calculation": svc.calculation, "login": settings.auth_mode,
        "segregation_of_duties": svc.segregation_of_duties, "residual_check": svc.residual_check,
        "require_anchor": svc.require_anchor, "anchor_on_period_close": svc.anchor_on_period_close,
        "anchoring": svc.anchoring_enabled(), "trusted_keys": sorted(svc.trusted_keys),
        "significant_loss": settings.significant_loss, "significant_outage_hours": settings.significant_outage_hours,
        "dora": {**settings.dora, "perspective": settings.dora_perspective}, "owned_elsewhere": sorted(svc.owned),
        "calibration": {"tail_min_exceedances": svc.tail_min_exceedances},
        "max_conclusion_age_days": svc.conclusion_max_age_days,
        "max_proof_age_days": svc.proof_max_age_days, "model": svc.model_governance}))
    if any(not u.number for u in repo.list(BusinessUnit)):  # data from before department numbers
        with svc.context(actor="system", source="upgrade"):
            svc.register_organisation()
    return svc


# =========================================================================
# Sandboxes: temporary analyses of a workspace, each in a SQLite file (docs/SANDBOXES.md)
# =========================================================================

DEFAULT_SANDBOX_DAYS = 90


def _sandbox_folder(settings: Settings) -> Path:
    return Path(settings.sandbox_path) / settings.workspace


def _sandbox_settings(settings: Settings, record: SandboxRecord) -> Settings:
    """
    The storage of a sandbox of the workspace `settings` opens. The register is data (it can come from
    an import or a restored backup), so its path is never used: the file is always
    <sandbox_path>/<workspace>/<slug>.db, with a slug of the allowed form.
    """
    if not WORKSPACE_ID.match(record.slug or ""):
        raise ConflictError(f"Sandbox {record.slug!r}: not a valid sandbox name.")
    folder = Path(settings.sandbox_path).resolve()
    path = (folder / settings.workspace / f"{record.slug}.db").resolve()
    if folder not in path.parents:
        raise ConflictError(f"Sandbox '{record.slug}': its file is outside the sandboxes folder.")
    # the storage of the sandbox itself (sandbox=None: these settings open the file, not the register)
    return replace(settings, backend="sql", sql_url="sqlite:///" + path.as_posix(), sandbox=None,
                   workspace_title=record.title, audit_signing_key=None, anchor_on_period_close=False, require_anchor=False,
                   contractmesh_url=None, assurancemesh_url=None)   # a sandbox may try changes to anything


def _check_enabled(settings: Settings) -> None:
    if not settings.sandboxes_enabled:
        raise ConflictError("Sandboxes are turned off in this installation ([sandboxes] enabled = false).")
    try:
        import sqlalchemy  # noqa: F401
    except ImportError as e:
        raise ConflictError("Sandboxes are stored in SQLite and need the sql extra: pip install riskmesh[sql]") from e


def open_sandbox(parent: RiskService, settings: Settings, slug: str, actor: Optional[str] = None,
                 source: str = "system") -> RiskService:
    """The service of a sandbox of the workspace `parent` belongs to (settings: the workspace's)."""
    _check_enabled(settings)
    record = parent.get_sandbox(slug)
    if record.status == "deleted":
        raise NotFoundError(f"Sandbox '{slug}' was deleted on {(record.deleted_at or '')[:10]}.")
    here = _sandbox_settings(replace(settings, sandbox=None), record)
    if not Path(here.sql_url[len("sqlite:///"):]).is_file():
        raise NotFoundError(f"The file of sandbox '{slug}' is missing ({record.file}).")
    svc = make_service(here, actor, source)
    if parent.role is not None:  # signed in to the workspace, whose users are the sandbox's too
        svc.actor, svc.role = parent.actor, parent.role
        svc.actor_id = parent.actor_id
    info = svc.sandbox_info()
    if info is None or (info.parent, info.slug) != (settings.workspace, slug):  # not made by RiskMesh as this sandbox
        svc.repo.close()
        raise ConflictError(f"The file of sandbox '{slug}' is not marked as sandbox '{slug}' of this workspace.")
    return svc


def create_sandbox(parent: RiskService, settings: Settings, title: str, expires_on: Optional[str] = None,
                   purpose: Optional[str] = None, source: str = "empty",
                   unit_ids: Optional[List[str]] = None) -> SandboxRecord:
    """
    Makes a sandbox: checks the request, writes its file (empty, or a copy of the workspace or of
    chosen units), marks it, and records it in the workspace's register. If any step fails, the file
    is removed again and nothing is registered.
    """
    _check_enabled(settings)
    expires_on = expires_on or (date.today() + timedelta(days=DEFAULT_SANDBOX_DAYS)).isoformat()
    units = parent.check_sandbox_request(title, expires_on, source, list(unit_ids or []), settings.sandbox_max)
    data, origins = parent.sandbox_selection(source, units)
    folder = _sandbox_folder(settings)
    folder.mkdir(parents=True, exist_ok=True)
    taken = {r.slug for r in parent.list_sandboxes(include_deleted=True)}
    slug = slug_for(title, taken)
    path = folder / f"{slug}.db"
    if path.exists():
        raise ConflictError(f"A file for sandbox '{slug}' already exists ({path}); move it away first.")
    fields: Dict[str, Any] = dict(title=title.strip(), owner=parent.actor, expires_on=expires_on[:10],
                                  purpose=purpose or None, source=source, unit_ids=units)
    record = SandboxRecord(slug=slug, file=f"{settings.workspace}/{slug}.db", **fields)
    svc: Optional[RiskService] = None
    try:
        made = svc = make_service(_sandbox_settings(replace(settings, sandbox=None), record), parent.actor,
                                  parent.source)
        made.actor = parent.actor  # as signed in, without the computer's login name
        made.actor_id = parent.actor_id
        with made.context(actor=parent.actor, source=parent.source, reason=parent.reason,
                          actor_id=parent.actor_id):
            def fill() -> None:
                if data:
                    made.import_data(data)
                made._mark_sandbox(parent=settings.workspace, slug=slug, copied_at=_now() if data else None,
                                   origins=origins, **fields)
            made.as_one_change(fill)
        made.repo.close()
        svc = None
        registered = parent._register_sandbox(file=record.file, **fields)
        if registered.slug != slug:  # another sandbox took the name meanwhile
            raise ConflictError(f"Sandbox '{slug}' was made by someone else at the same time; try again.")
        return registered
    except BaseException:
        if svc is not None:
            svc.repo.close()
        _remove_file(path)
        raise


def _remove_file(path: Path) -> Optional[str]:
    """Removes a sandbox's file (and SQLite's own files beside it); returns an error, if any."""
    error = None
    for p in (path, Path(str(path) + "-journal"), Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        try:
            if p.exists():
                os.remove(p)
        except OSError as e:
            error = f"{p}: {e}"
    return error


def _may_manage(parent: RiskService, record: SandboxRecord, role: Optional[str]) -> None:
    """Its owner or an administrator (role None: no login)."""
    role = role or parent.role
    if role is not None and role != "admin" and parent.actor != record.owner:
        raise PermissionDenied(f"Only the owner of the sandbox ({record.owner}) or an administrator can do this.")


def extend_sandbox(parent: RiskService, settings: Settings, slug: str, expires_on: str,
                   role: Optional[str] = None) -> SandboxRecord:
    record = parent.get_sandbox(slug)
    _may_manage(parent, record, role)
    if record.status != "active":
        raise ConflictError(f"Sandbox '{slug}' is {record.status}; only an active one can be extended.")
    try:
        day = date.fromisoformat(str(expires_on)[:10]).isoformat()
    except ValueError as e:
        raise ValidationError(f"expires_on must be a date (YYYY-MM-DD), not {expires_on!r}") from e
    if day < date.today().isoformat():
        raise ValidationError("expires_on cannot be in the past.")
    _sync(parent, settings, record, expires_on=day)
    return parent._update_sandbox_record(slug, expires_on=day)


def archive_sandbox(parent: RiskService, settings: Settings, slug: str, role: Optional[str] = None) -> SandboxRecord:
    record = parent.get_sandbox(slug)
    _may_manage(parent, record, role)
    if record.status != "active":
        raise ConflictError(f"Sandbox '{slug}' is already {record.status}.")
    _sync(parent, settings, record, status="archived")
    return parent._update_sandbox_record(slug, status="archived", archived_at=_now())


def _sync(parent: RiskService, settings: Settings, record: SandboxRecord, **changes: Any) -> None:
    svc = open_sandbox(parent, replace(settings, sandbox=None), record.slug, parent.actor, parent.source)
    try:
        with svc.context(actor=parent.actor, source=parent.source, reason=parent.reason):
            svc._sync_sandbox_info(**changes)
    finally:
        svc.repo.close()


def delete_sandbox(parent: RiskService, settings: Settings, slug: str, role: Optional[str] = None,
                   close: Optional[Any] = None) -> Tuple[SandboxRecord, Optional[str]]:
    """
    Deletes a sandbox's file. The register keeps the record, with who and when and the SHA-256 of
    the sandbox's last full export. Returns the record and an error if the file could not be removed.
    `close` closes the sandbox where it is open (the API keeps services open).
    """
    record = parent.get_sandbox(slug)
    _may_manage(parent, record, role)
    if record.status == "deleted":
        raise ConflictError(f"Sandbox '{slug}' is already deleted.")
    path = Path(_sandbox_settings(replace(settings, sandbox=None), record).sql_url[len("sqlite:///"):])
    fingerprint = None
    if path.is_file():
        svc = open_sandbox(parent, replace(settings, sandbox=None), slug)
        try:
            fingerprint = audit.sha256(svc.export_data())
        finally:
            svc.repo.close()
    if close is not None:
        close()
    updated = parent._update_sandbox_record(slug, status="deleted", deleted_at=_now(), deleted_by=parent.actor,
                                            deleted_fingerprint=fingerprint)
    return updated, _remove_file(path)


class Workspaces:
    """
    The services of all configured workspaces, opened when first used. Each
    workspace has its own repository, so data, users, tokens and audit log
    never mix: there is no shared database with a workspace column.
    """

    def __init__(self, settings: Settings, actor: Optional[str] = None, source: str = "system",
                 first: Optional[RiskService] = None):
        self.settings = settings
        self.actor = actor
        self.source = source
        self._services: Dict[str, RiskService] = {}
        self._lock = threading.Lock()  # each workspace is only opened once
        if first is not None:
            self._services[settings.workspace] = first

    @property
    def default(self) -> str:
        return self.settings.workspace

    def ids(self) -> List[str]:
        return self.settings.workspace_ids()

    @staticmethod
    def split(workspace_id: str) -> Tuple[str, Optional[str]]:
        """<workspace>~<sandbox> -> (workspace, sandbox); a workspace -> (workspace, None)."""
        if SANDBOX_SEPARATOR in workspace_id:
            parent, slug = workspace_id.split(SANDBOX_SEPARATOR, 1)
            if not WORKSPACE_ID.match(slug):
                raise NotFoundError(f"Unknown sandbox {slug!r}")
            return parent, slug
        return workspace_id, None

    def __contains__(self, workspace_id: object) -> bool:
        if not isinstance(workspace_id, str):
            return False
        try:
            parent, slug = self.split(workspace_id)
        except NotFoundError:
            return False
        if parent not in self.ids():
            return False
        if slug is None:
            return True
        if not self.settings.sandboxes_enabled:
            return False
        try:
            return self.service(parent).get_sandbox(slug).status != "deleted"
        except NotFoundError:
            return False

    def info(self) -> List[Dict[str, Any]]:
        return self.settings.workspace_info()

    def settings_for(self, workspace_id: str) -> Settings:
        parent, slug = self.split(workspace_id)
        here = self.settings.for_workspace(parent)
        if slug is None:
            return here
        record = self.service(parent).get_sandbox(slug)
        return replace(here, sandbox=slug, workspace_title=record.title)

    def people(self, workspace_id: Optional[str] = None) -> RiskService:
        """Where the users of a workspace are: a sandbox uses those of its workspace."""
        return self.service(self.split(workspace_id or self.default)[0])

    def service(self, workspace_id: Optional[str] = None) -> RiskService:
        wid = workspace_id or self.default
        svc = self._services.get(wid)
        if svc is None:
            if wid not in self:
                raise NotFoundError(f"Unknown workspace {wid!r}")
            parent, slug = self.split(wid)
            if slug is not None:
                owner = self.service(parent)
                with self._lock:
                    svc = self._services.get(wid)
                    if svc is None:
                        svc = self._services[wid] = open_sandbox(owner, self.settings.for_workspace(parent), slug,
                                                                 self.actor, self.source)
                return svc
            with self._lock:
                svc = self._services.get(wid)
                if svc is None:
                    svc = self._services[wid] = make_service(self.settings_for(wid), actor=self.actor,
                                                             source=self.source)
        return svc

    def forget(self, workspace_id: str) -> None:
        """Closes a sandbox that is open here (before its file is deleted)."""
        with self._lock:
            svc = self._services.pop(workspace_id, None)
        if svc is not None:
            svc.repo.close()

    def close(self) -> None:
        for svc in self._services.values():
            svc.repo.close()
        self._services.clear()
