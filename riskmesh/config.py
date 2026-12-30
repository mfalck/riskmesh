"""
Configuration: a riskmesh.toml file, overridden by environment variables.

Where the file is looked for (first found wins):
  1. --config PATH on the command line (or the GUI's open dialog)
  2. the RISKMESH_CONFIG environment variable
  3. riskmesh.toml in the current folder
  4. the user's config folder: %APPDATA%\\RiskMesh\\riskmesh.toml on Windows,
     ~/.config/riskmesh/riskmesh.toml elsewhere

Relative paths in the file (json_path, sqlite URLs, logo) are relative to the file.
Secrets (Neo4j password, API key) should not be written in the file: name an
environment variable instead (password_env / api_key_env).

Environment variables always win:
  RISKMESH_BACKEND, RISKMESH_JSON_PATH, RISKMESH_SQL_URL, RISKMESH_NEO4J_URI,
  RISKMESH_NEO4J_USER, RISKMESH_NEO4J_PASSWORD, RISKMESH_NEO4J_DATABASE,
  RISKMESH_API_KEY, RISKMESH_CORS_ORIGINS, RISKMESH_ALLOWED_HOSTS (comma-separated),
  RISKMESH_WORKSPACE (which workspace the CLI and desktop app open)

Workspaces: [storage] is the workspace "default"; each [workspaces.<id>]
table is another, independent analysis with its own storage (file, database
or Neo4j database), its own users and its own audit log. No two workspaces
may share a storage location.

`riskmesh config init` writes a commented template; `riskmesh config show`
prints the effective settings.
"""

import os
import re
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from coremesh.urls import check_origin, is_secure_url, without_password

from .domain.models import FREQUENCIES, MAX_PROOF_AGE_DAYS

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

FILE_NAME = "riskmesh.toml"
BACKENDS = ("json", "sql", "neo4j", "memory")
ENGINES = ("analytic", "monte_carlo")
AUTH_MODES = ("none", "local", "oidc", "local+oidc")

TEMPLATE = '''# RiskMesh configuration. Environment variables (RISKMESH_*) override these values.

[storage]
title = "Default"                   # name of this workspace in the clients
backend = "json"                    # json | sql | neo4j | memory
json_path = "riskmesh_data.json"    # json backend; relative to this file
sql_url = "sqlite:///riskmesh.db"   # sql backend, e.g. postgresql+psycopg://user@host/riskmesh

[storage.neo4j]
uri = "neo4j://localhost:7687"
user = "neo4j"
password_env = "RISKMESH_NEO4J_PASSWORD"   # name of the environment variable holding the password
database = ""

[api]
host = "127.0.0.1"
port = 8000
api_key_env = "RISKMESH_API_KEY"    # if that variable is set, requests need header X-API-Key
# docs = true                       # show /docs and /openapi.json without login (default: only when auth.mode = "none")
cors_origins = []                   # web apps allowed to call the API, e.g. ["https://riskmesh.lovable.app"];
                                    # scheme://host[:port] only, never "*"
# allowed_hosts = []                # without login: names besides localhost the API answers to (behind a proxy)

[analysis]
engine = "analytic"                 # analytic | monte_carlo
interactive = "exact"               # pages one clicks through: exact (fast, risks as if independent) | full
reports = "full"                    # customer reports: full (simulates when risks depend on each other) | exact
prepare = true                      # the API calculates the full figures in the background after changes
n_trials = 50000                    # Monte Carlo only
seed = 42                           # Monte Carlo only
copula = "gaussian"                 # how correlated risks' bad years are joined: gaussian | t (docs/MODEL.md)
# degrees_of_freedom = 4            # the t-copula's, 2-100: the fewer, the more the worst years come together
# tail_stress = 0                   # 0-1: in 10% of the years every correlation moves this far towards 1

[calibration]
# Losses above the threshold (the largest 20%) needed before a tail fitted to them may replace the estimate's:
# 30 is about 150 losses. Lower, down to 10, is followed with a warning: P99 is then more uncertain than it says.
tail_min_exceedances = 30

[scoring]
# 1-5 likelihood from P(at least one event per year); 1-5 impact from the median loss per event
likelihood_bands = [0.05, 0.20, 0.50, 0.80]
impact_bands = [50000, 250000, 1000000, 5000000]
currency = "DKK"

[nis2]
# A single incident above this loss counts as significant (NIS2 art. 23(3); for some digital
# providers Implementing Regulation (EU) 2024/2690: EUR 500,000 or 5% of last year's
# turnover, whichever is lower). In the currency above.
significant_loss = 3750000
# significant_outage_hours = 24      # optionally also an outage longer than this

[dora]
# A major ICT-related incident affects a critical service and meets at least two other criteria (DORA art. 18,
# Delegated Regulation (EU) 2024/1772, as RiskMesh reads it; have it confirmed). The modelled ones:
# perspective = "entity"             # "entity": we are the financial entity; "provider": an ICT provider to them
# economic_loss = 750000             # economic impact above this, in the workspace's currency (default
#                                    # EUR 100,000 in EUR, 750,000 in DKK; other currencies must set it)
# client_share = 0.10                # more than this share of the clients affected
# hours = 24                         # longer than this, or a critical service down longer than:
# critical_downtime_hours = 2

[branding]
logo = ""                           # PNG or JPEG (max 1 MB) shown on customer reports, Excel workbooks and the
                                    # web app's charts; relative to this file; "" = none

[ui]
language = "en"                     # the desktop application: en | da (each user can choose another in Help)

[user]
name = ""                           # name recorded in the audit log by the GUI/CLI, with the login name when it differs
                                    # and by the API without login (default: "anonymous")

[reference]
# Where `riskmesh reference fetch` gets the public data (https; empty: where it is published). An internal
# mirror or a copy behind the firewall works too; the proxy of the environment (HTTPS_PROXY) is used.
epss_url = ""                       # default https://epss.empiricalsecurity.com/epss_scores-current.csv.gz
kev_url = ""                        # default CISA's known_exploited_vulnerabilities.json

[integration]
# The applications that own what RiskMesh then only reads (`riskmesh sync`); empty: RiskMesh owns it itself.
# Their API tokens (role viewer) go in RISKMESH_CONTRACTMESH_TOKEN and RISKMESH_ASSURANCEMESH_TOKEN.
contractmesh_url = ""               # suppliers, services, customers and their agreements
assurancemesh_url = ""              # controls' definitions, their tests, findings and assurance reports
max_conclusion_age_days = 365       # an older conclusion that a control works no longer counts: 0% of its effect
# ... and one of a control that runs often needs recent proof that it ran. Those not named keep these limits; 0: none.
max_proof_age_days = { CONTINUOUS = 90, DAILY = 90, WEEKLY = 90, MONTHLY = 90, QUARTERLY = 185, HALF_YEARLY = 365 }

[audit]
# Anchoring makes removal of the newest audit entries detectable (see README).
signing_key = ""                    # signing key file (riskmesh audit keygen); relative to this file
tsa_url = ""                        # RFC 3161 time-stamp authority, e.g. "https://freetsa.org/tsr" (only a hash is sent;
                                    # https only, plain http only to this computer)
anchor_on_period_close = true
# Segregation of duties: who records a control's test result cannot change it, who records a finding cannot
# close it, and who reopens a closed period cannot close it again. Needs more than one user.
segregation_of_duties = false
# Estimates after controls that the implemented controls contradict: "warn" shows them wherever the figures are
# used; "require" also refuses to close a period until each is corrected or explained (riskmesh residual-check).
residual_check = "warn"
# Refuse to close a period without an anchor. Default: true where users sign in ([auth] mode), else false.
# require_anchor = true
# What `verify` trusts. Keep these outside the database (and ideally outside the server's reach):
# without them a verification only shows that an anchor agrees with the key and certificate stored in it.
# tsa_ca_file = "tsa-ca.pem"        # the authority's CA certificate(s), PEM; relative to this file
# trusted_keys = ["<64 hex digits>"]  # fingerprints of the signing keys (riskmesh audit keygen prints it)

[model]
# Shown on the model card: who answers for the model, and who, independent of its owner, checked that it fits
# what it is used for here. Empty: the card says that it is not recorded.
owner = ""
validator = ""
validated_on = ""                   # YYYY-MM-DD

[auth]
# none       = no login (single user on your own machine; the API is open to anyone who can reach it)
# local      = RiskMesh users with passwords (create the first admin: riskmesh users create-admin)
# oidc       = single sign-on via Microsoft Entra ID or another OpenID Connect provider
# local+oidc = both
mode = "none"
session_hours = 12

[auth.oidc]
issuer = ""                         # e.g. "https://login.microsoftonline.com/<tenant-id>/v2.0"
client_id = ""
client_secret_env = "RISKMESH_OIDC_CLIENT_SECRET"
redirect_uri = "http://127.0.0.1:8000/api/auth/oidc/callback"   # must be registered at the provider
session_hours = 8                   # an SSO session; RiskMesh does not learn when the provider closes a user
                                    # (their API tokens last at most 30 days for the same reason)
frontend_url = "http://localhost:8080"                           # where users land after signing in
scopes = ["openid", "profile", "email"]
username_claim = "preferred_username"
role_claim = "roles"                # Entra ID app roles; use "groups" for group ids
role_map = { "RiskMesh.Admin" = "admin", "RiskMesh.Editor" = "editor", "RiskMesh.Viewer" = "viewer" }
default_role = "viewer"             # role for users without a mapped claim; "" = refuse them

# Workspaces: independent analyses (e.g. one per engagement), each with its own storage, users
# and audit log. [storage] above is the workspace "default". Choose one with --workspace or
# RISKMESH_WORKSPACE; the web app sends the header X-Workspace.
# [workspaces]
# list = true                       # false: the login page does not show the workspace names
#
# [workspaces.acme]
# title = "ACME A/S - NIS2 2026"
# backend = "json"
# json_path = "acme.json"
# logo = "acme-logo.png"            # replaces [branding] logo here ("" = none)
# sso = true                        # false: no single sign-on into this workspace
# role_map = { "RiskMesh.ACME" = "editor" }   # replaces [auth.oidc] role_map here
# default_role = ""                 # replaces [auth.oidc] default_role here ("" = only mapped users)
#
# [workspaces.bank]
# title = "Bank - DORA"
# backend = "sql"
# sql_url = "sqlite:///bank.db"

# Sandboxes: temporary analyses of a workspace that do not affect its overall risk picture (a
# project, an acquisition target, a what-if). Each is a SQLite file (needs riskmesh[sql]) in
# <path>/<workspace>/, and is reached as <workspace>~<sandbox>. See docs/SANDBOXES.md.
# [sandboxes]
# enabled = true
# path = "sandboxes"                # a folder of its own, relative to this file
# max = 20                          # active and archived sandboxes per workspace
'''

WORKSPACE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
SANDBOX_SEPARATOR = "~"  # <workspace>~<sandbox>; not allowed in workspace ids, so the two never clash
STORAGE_FIELDS = ("backend", "json_path", "sql_url", "neo4j_uri", "neo4j_user", "neo4j_password", "neo4j_database")


@dataclass
class Settings:
    backend: str = "json"
    json_path: str = "riskmesh_data.json"
    sql_url: str = "sqlite:///riskmesh.db"
    neo4j_uri: str = "neo4j://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: Optional[str] = None
    neo4j_database: Optional[str] = None
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_key: Optional[str] = None
    cors_origins: List[str] = field(default_factory=list)
    allowed_hosts: List[str] = field(default_factory=list)   # without login: Host names besides localhost
    api_docs: Optional[bool] = None    # None: only when login is off
    engine: str = "analytic"
    interactive: str = "exact"     # see RiskService.calculation
    reports: str = "full"
    prepare: bool = False          # see presentation/prepare.py; on by default in a loaded config (load_settings)
    n_trials: int = 50_000
    seed: Optional[int] = 42
    copula: str = "gaussian"           # see domain/dependence.Copula
    degrees_of_freedom: Optional[float] = None
    tail_stress: float = 0.0
    likelihood_bands: Tuple[float, ...] = (0.05, 0.20, 0.50, 0.80)
    impact_bands: Tuple[float, ...] = (50_000, 250_000, 1_000_000, 5_000_000)
    currency: str = "DKK"
    # NIS2: a single incident above this loss (or longer outage) counts as significant; ~EUR 500,000 in DKK
    significant_loss: Optional[float] = 3_750_000
    significant_outage_hours: Optional[float] = None
    dora: Dict[str, float] = field(default_factory=dict)   # [dora] thresholds of a major incident
    dora_perspective: str = "entity"                         # [dora] perspective: "entity" or "provider"
    user_name: Optional[str] = None
    language: str = "en"               # [ui] language of the desktop application (en, da)
    logo: Optional[str] = None         # [branding] logo (or the workspace's): a PNG/JPEG file, see domain/branding.py
    audit_signing_key: Optional[str] = None
    audit_tsa_url: Optional[str] = None
    audit_tsa_ca_file: Optional[str] = None
    audit_trusted_keys: List[str] = field(default_factory=list)
    anchor_on_period_close: bool = True
    segregation_of_duties: bool = False
    residual_check: str = "warn"       # warn | require
    tail_min_exceedances: int = 30    # [calibration]; as domain/calibration.TAIL_ENOUGH, which would load scipy here
    require_anchor: Optional[bool] = None  # no closing without an anchor; None: only when users sign in
    model_governance: Dict[str, str] = field(default_factory=dict)   # [model] owner, validator, validated_on
    reference_urls: Dict[str, str] = field(default_factory=dict)   # [reference] epss_url, kev_url
    # [integration]: the applications that own suppliers, services and customers (ContractMesh) and controls,
    # tests and findings (AssuranceMesh); empty: RiskMesh owns them itself
    contractmesh_url: Optional[str] = None
    assurancemesh_url: Optional[str] = None
    max_conclusion_age_days: int = 365   # AssuranceMesh's conclusion that a control works counts this long
    max_proof_age_days: Dict[str, int] = field(default_factory=lambda: dict(MAX_PROOF_AGE_DAYS))   # by its frequency
    auth_mode: str = "none"            # none | local | oidc | local+oidc
    session_hours: float = 12
    oidc_session_hours: float = 8      # a session from single sign-on; the provider may close the user meanwhile
    oidc_issuer: Optional[str] = None
    oidc_client_id: Optional[str] = None
    oidc_client_secret: Optional[str] = None
    oidc_redirect_uri: str = "http://127.0.0.1:8000/api/auth/oidc/callback"
    oidc_frontend_url: str = "http://localhost:8080"
    oidc_scopes: Tuple[str, ...] = ("openid", "profile", "email")
    oidc_username_claim: str = "preferred_username"
    oidc_role_claim: str = "roles"
    oidc_role_map: Dict[str, str] = field(default_factory=dict)
    oidc_default_role: Optional[str] = "viewer"
    config_file: Optional[str] = None  # which file was loaded, if any
    # the workspace these storage settings belong to, and all workspaces by id (with "default")
    workspace: str = "default"
    workspace_title: str = "Default"
    workspace_sso: bool = True
    workspaces: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    list_workspaces: bool = True
    # sandboxes: temporary analyses of a workspace, each a SQLite file in <sandbox_path>/<workspace>/
    sandbox: Optional[str] = None       # the sandbox of the workspace these settings open, if any
    sandboxes_enabled: bool = True
    sandbox_path: str = "sandboxes"
    sandbox_max: int = 20

    @property
    def address(self) -> str:
        """The workspace, or <workspace>~<sandbox>."""
        return f"{self.workspace}~{self.sandbox}" if self.sandbox else self.workspace

    def workspace_ids(self) -> List[str]:
        return list(self.workspaces) or [self.workspace]

    def workspace_info(self) -> List[Dict[str, Any]]:
        if not self.workspaces:
            return [{"id": self.workspace, "title": self.workspace_title}]
        return [{"id": wid, "title": ws.get("title") or wid} for wid, ws in self.workspaces.items()]

    def for_workspace(self, workspace_id: str) -> "Settings":
        """
        The same settings, with the storage (and single sign-on rules) of another workspace. For a
        sandbox (<workspace>~<sandbox>) those of its workspace, with `sandbox` set; whether it exists is
        in the workspace's data, so that is checked when it is opened (bootstrap.py).
        """
        if SANDBOX_SEPARATOR in workspace_id:
            parent, sandbox = workspace_id.split(SANDBOX_SEPARATOR, 1)
            if not WORKSPACE_ID.match(sandbox):
                raise KeyError(f"Unknown sandbox {workspace_id!r}")
            return replace(self.for_workspace(parent), sandbox=sandbox)
        if workspace_id == self.workspace:
            return replace(self, sandbox=None) if self.sandbox else self
        ws = self.workspaces.get(workspace_id)
        if ws is None:
            raise KeyError(f"Unknown workspace {workspace_id!r} (configured: {', '.join(self.workspace_ids())})")
        return replace(self, workspace=workspace_id, workspace_title=ws.get("title") or workspace_id,
                       **{k: ws[k] for k in STORAGE_FIELDS + ("workspace_sso", "oidc_role_map", "oidc_default_role", "logo")
                          if k in ws})

    @staticmethod
    def _location(ws: Dict[str, Any]) -> Optional[str]:
        backend = ws["backend"]
        if backend == "json":
            return "json:" + os.path.normcase(os.path.abspath(ws["json_path"]))
        if backend == "sql":
            return "sql:" + ws["sql_url"]
        if backend == "neo4j":
            return f"neo4j:{ws['neo4j_uri']}/{ws.get('neo4j_database') or ''}"
        return None  # memory: each one is separate

    @property
    def local_login(self) -> bool:
        return self.auth_mode in ("local", "local+oidc")

    @property
    def show_docs(self) -> bool:
        """/docs also loads scripts from another site, so it is off by default when there is a login."""
        return self.auth_mode == "none" if self.api_docs is None else self.api_docs

    @property
    def oidc_login(self) -> bool:
        return self.auth_mode in ("oidc", "local+oidc")

    def validate(self) -> "Settings":
        if self.backend not in BACKENDS:
            raise ValueError(f"backend must be one of {', '.join(BACKENDS)} (got {self.backend!r})")
        if self.engine not in ENGINES:
            raise ValueError(f"analysis.engine must be one of {', '.join(ENGINES)} (got {self.engine!r})")
        for key in ("interactive", "reports"):
            if getattr(self, key) not in ("exact", "full"):
                raise ValueError(f"analysis.{key} must be exact or full (got {getattr(self, key)!r})")
        from .domain.dependence import Copula
        try:
            Copula.make(self.copula, self.degrees_of_freedom, self.tail_stress)
        except ValueError as e:
            raise ValueError(f"analysis.{e}") from e
        if not isinstance(self.prepare, bool):
            raise ValueError(f"analysis.prepare must be true or false (got {self.prepare!r})")
        for name in ("likelihood_bands", "impact_bands"):
            bands = list(getattr(self, name))
            if len(bands) != 4 or bands != sorted(bands) or len(set(bands)) != 4:
                raise ValueError(f"scoring.{name} must be 4 increasing numbers (got {bands})")
        if not 100 <= int(self.n_trials) <= 1_000_000:
            raise ValueError("analysis.n_trials must be between 100 and 1,000,000")
        if self.auth_mode not in AUTH_MODES:
            raise ValueError(f"auth.mode must be one of {', '.join(AUTH_MODES)} (got {self.auth_mode!r})")
        if self.oidc_login and not (self.oidc_issuer and self.oidc_client_id):
            raise ValueError("auth.oidc needs issuer and client_id when single sign-on is enabled")
        for key, hours in (("auth.session_hours", self.session_hours), ("auth.oidc.session_hours", self.oidc_session_hours)):
            if not 0.25 <= hours <= 24 * 30:
                raise ValueError(f"{key} must be from 0.25 to 720 hours (got {hours})")
        if self.oidc_login and not is_secure_url(self.oidc_issuer):
            raise ValueError(f"auth.oidc.issuer must be an https address (got {self.oidc_issuer!r}); "
                             "plain http is only accepted for a provider on this computer")
        if isinstance(self.cors_origins, str):
            self.cors_origins = [self.cors_origins]
        self.cors_origins = list(dict.fromkeys(check_origin(o) for o in self.cors_origins))
        for kind, url in self.reference_urls.items():
            if not is_secure_url(url):
                raise ValueError(f"reference.{kind}_url must be an https address (got {url!r}); "
                                 "plain http is only accepted for a server on this computer")
        age = self.max_conclusion_age_days
        if isinstance(age, bool) or not isinstance(age, int) or age < 1:
            raise ValueError(f"integration.max_conclusion_age_days must be a whole number of days from 1 (got {age!r}).")
        for how_often, days in self.max_proof_age_days.items():
            if isinstance(days, bool) or not isinstance(days, int) or days < 0:
                raise ValueError(f"integration.max_proof_age_days.{how_often} must be a whole number of days, or 0 for no "
                                 f"limit (got {days!r}).")
        for name in ("contractmesh_url", "assurancemesh_url"):
            url = getattr(self, name)
            if url and not is_secure_url(url):
                raise ValueError(f"integration.{name} must be an https address (got {url!r}); "
                                 "plain http is only accepted for a server on this computer")
        if self.audit_tsa_url and not is_secure_url(self.audit_tsa_url):
            raise ValueError(f"audit.tsa_url must be an https address (got {self.audit_tsa_url!r}); "
                             "plain http is only accepted for a time-stamp authority on this computer")
        for role in list(self.oidc_role_map.values()) + ([self.oidc_default_role] if self.oidc_default_role else []):
            if role not in ("viewer", "editor", "admin"):
                raise ValueError(f"auth.oidc: unknown role {role!r} (use viewer, editor or admin)")
        seen: Dict[str, str] = {}
        for wid, ws in self.workspaces.items():
            if not WORKSPACE_ID.match(wid):
                raise ValueError(f"workspace id {wid!r}: use lower-case letters, digits, - and _ (max 40)")
            if ws["backend"] not in BACKENDS:
                raise ValueError(f"workspaces.{wid}.backend must be one of {', '.join(BACKENDS)}")
            for role in list(ws.get("oidc_role_map", {}).values()) + [ws.get("oidc_default_role") or "viewer"]:
                if role not in ("viewer", "editor", "admin"):
                    raise ValueError(f"workspaces.{wid}: unknown role {role!r}")
            where = self._location(ws)
            if where in seen:  # watertight: never two workspaces in one place
                raise ValueError(f"workspaces {seen[where]!r} and {wid!r} use the same storage ({where})")
            if where:
                seen[where] = wid
        if self.workspaces and self.workspace not in self.workspaces:
            raise ValueError(f"Unknown workspace {self.workspace!r} (configured: {', '.join(self.workspaces)})")
        from .domain.branding import read_logo
        for wid, path in ([(wid, ws.get("logo")) for wid, ws in self.workspaces.items()]
                          if self.workspaces else [(self.workspace, self.logo)]):
            if path:
                try:
                    read_logo(path)
                except ValueError as e:
                    raise ValueError(f"{'branding.logo' if wid == 'default' else f'workspaces.{wid}.logo'}: {e}") from None
        if not 1 <= int(self.sandbox_max) <= 1000:
            raise ValueError("sandboxes.max must be between 1 and 1000")
        folder = os.path.normcase(os.path.abspath(self.sandbox_path))
        for wid in self.workspace_ids():
            here = self.workspaces.get(wid) or {k: getattr(self, k) for k in STORAGE_FIELDS}
            where = self._location(here) or ""
            stored = where.split(":", 1)[1] if where.startswith("json:") else (
                os.path.normcase(os.path.abspath(where[len("sql:sqlite:///"):]))
                if where.startswith("sql:sqlite:///") and not where.endswith(":memory:") else "")
            if stored and (stored == folder or stored.startswith(folder + os.sep)):
                raise ValueError(f"sandboxes.path ({self.sandbox_path}) holds the storage of workspace {wid!r}: "
                                 "use a folder of its own")
        return self

    def public(self) -> Dict[str, Any]:
        """Settings for display, with secrets masked."""
        d = asdict(self)
        for secret in ("neo4j_password", "api_key", "oidc_client_secret"):
            d[secret] = "***" if d[secret] else None
        d["sql_url"] = without_password(d["sql_url"])
        d["workspaces"] = ", ".join(self.workspace_ids())
        return d


def user_config_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "RiskMesh"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "riskmesh"


def find_config(explicit: Optional[str] = None) -> Optional[Path]:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Config file not found: {path}")
        return path
    for candidate in (os.environ.get("RISKMESH_CONFIG"), Path.cwd() / FILE_NAME, user_config_dir() / FILE_NAME):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def _resolve_path(value: str, base: Path) -> str:
    p = Path(value).expanduser()
    return str(p if p.is_absolute() else (base / p).resolve())


def _resolve_sql_url(url: str, base: Path) -> str:
    prefix = "sqlite:///"
    if url.startswith(prefix) and not url.startswith(prefix + "/") and url != "sqlite:///:memory:":
        path = url[len(prefix):]
        if not Path(path).is_absolute():
            return prefix + _resolve_path(path, base).replace("\\", "/")
    return url


def _check_fingerprint(value: Any) -> str:
    text = str(value).strip().lower()
    if len(text) != 64 or any(c not in "0123456789abcdef" for c in text):
        raise ValueError(f"[audit] trusted_keys must be full key fingerprints (64 hex digits), not {value!r}; "
                         "`riskmesh audit keygen` and `riskmesh audit anchors` print them.")
    return text


def _env(name: str) -> Optional[str]:
    value = os.environ.get(name)
    return value if value not in (None, "") else None


# Every key the file may have. A key that is not here is a typo, and is refused: a misspelt `mode` under
# [auth] would otherwise turn login off without a word. A table maps its keys to None (a value) or to the
# keys of a table inside it; True: its keys are checked where it is read ([dora], [workspaces.<id>]).


def _keys(*values: str, **tables: Any) -> Dict[str, Any]:
    return {**dict.fromkeys(values), **tables}


KNOWN_KEYS: Dict[str, Any] = _keys(
    storage=_keys("backend", "json_path", "sql_url", "title",
                  neo4j=_keys("uri", "user", "database", "password", "password_env")),
    api=_keys("host", "port", "api_key", "api_key_env", "cors_origins", "allowed_hosts", "docs"),
    analysis=_keys("engine", "interactive", "reports", "prepare", "n_trials", "seed",
                   "copula", "degrees_of_freedom", "tail_stress"),
    calibration=_keys("tail_min_exceedances"),
    scoring=_keys("likelihood_bands", "impact_bands", "currency"),
    nis2=_keys("significant_loss", "significant_outage_hours"),
    dora=True,
    user=_keys("name"),
    ui=_keys("language"),
    branding=_keys("logo"),
    reference=_keys("epss_url", "kev_url"),
    integration=_keys("contractmesh_url", "assurancemesh_url", "max_conclusion_age_days",
                      max_proof_age_days=_keys(*FREQUENCIES)),
    audit=_keys("signing_key", "tsa_url", "tsa_ca_file", "trusted_keys", "anchor_on_period_close",
                "segregation_of_duties", "residual_check", "require_anchor"),
    model=_keys("owner", "validator", "validated_on"),
    auth=_keys("mode", "session_hours",
               oidc=_keys("issuer", "session_hours", "client_id", "client_secret", "client_secret_env", "redirect_uri",
                          "frontend_url", "scopes", "username_claim", "role_claim", "default_role", role_map={})),
    workspaces=True,
    sandboxes=_keys("enabled", "max", "path"),
)
FREE_TABLES = {"auth.oidc.role_map"}   # its keys are the identity provider's role names


def _check_known(data: Dict[str, Any], config: Path, known: Optional[Dict[str, Any]] = None, where: str = "") -> None:
    import difflib
    known = KNOWN_KEYS if known is None else known
    for key, value in data.items():
        place = f"[{where}] {key}" if where else f"[{key}]"
        path = f"{where}.{key}" if where else key
        if key not in known:
            close = difflib.get_close_matches(key, sorted(known), n=1)
            hint = f" Did you mean {close[0]!r}?" if close else f" Known here: {', '.join(sorted(known))}."
            raise ValueError(f"{config}: {place} is not a setting RiskMesh knows.{hint}")
        inner = known[key]
        if isinstance(inner, dict):
            if not isinstance(value, dict):
                raise ValueError(f"{config}: {place} must be a table, not a value.")
            if path not in FREE_TABLES:
                _check_known(value, config, inner, path)


def load_settings(path: Optional[str] = None) -> Settings:
    """Defaults <- config file <- environment variables."""
    s = Settings()
    s.prepare = True   # a server prepares the full figures unless switched off
    config = find_config(path)
    ws_tables: Dict[str, Any] = {}
    base = Path.cwd()
    if config is not None:
        with open(config, "rb") as f:
            try:
                data = tomllib.load(f)
            except tomllib.TOMLDecodeError as e:
                raise ValueError(f"{config}: {e}") from e
        base = config.parent
        s.config_file = str(config)
        _check_known(data, config)
        storage = data.get("storage", {})
        neo = storage.get("neo4j", {})
        api = data.get("api", {})
        analysis = data.get("analysis", {})
        scoring = data.get("scoring", {})
        s.backend = storage.get("backend", s.backend)
        s.workspace_title = storage.get("title", s.workspace_title)
        ws_cfg = data.get("workspaces", {})
        s.list_workspaces = bool(ws_cfg.get("list", True))
        ws_tables = {k: v for k, v in ws_cfg.items() if isinstance(v, dict)}
        if "json_path" in storage:
            s.json_path = _resolve_path(storage["json_path"], base)
        if "sql_url" in storage:
            s.sql_url = _resolve_sql_url(storage["sql_url"], base)
        s.neo4j_uri = neo.get("uri", s.neo4j_uri)
        s.neo4j_user = neo.get("user", s.neo4j_user)
        s.neo4j_database = neo.get("database") or None
        s.neo4j_password = neo.get("password") or (_env(neo["password_env"]) if neo.get("password_env") else None)
        s.api_host = api.get("host", s.api_host)
        s.api_port = int(api.get("port", s.api_port))
        s.api_key = api.get("api_key") or (_env(api["api_key_env"]) if api.get("api_key_env") else None)
        origins_cfg = api.get("cors_origins", s.cors_origins)
        s.cors_origins = [origins_cfg] if isinstance(origins_cfg, str) else list(origins_cfg)
        s.allowed_hosts = [str(h) for h in api.get("allowed_hosts", s.allowed_hosts)]
        if "docs" in api:
            s.api_docs = bool(api["docs"])
        s.engine = analysis.get("engine", s.engine)
        s.interactive = analysis.get("interactive", s.interactive)
        s.reports = analysis.get("reports", s.reports)
        s.prepare = analysis.get("prepare", s.prepare)
        s.n_trials = int(analysis.get("n_trials", s.n_trials))
        s.seed = analysis.get("seed", s.seed)
        s.copula = str(analysis.get("copula", s.copula))
        s.degrees_of_freedom = analysis.get("degrees_of_freedom", s.degrees_of_freedom)
        s.tail_stress = float(analysis.get("tail_stress", s.tail_stress) or 0.0)
        s.likelihood_bands = tuple(scoring.get("likelihood_bands", s.likelihood_bands))
        s.impact_bands = tuple(scoring.get("impact_bands", s.impact_bands))
        s.currency = scoring.get("currency", s.currency)
        enough = data.get("calibration", {}).get("tail_min_exceedances", s.tail_min_exceedances)
        if not isinstance(enough, int) or isinstance(enough, bool) or enough < 10:
            raise ValueError("[calibration] tail_min_exceedances must be a whole number of at least 10 "
                             f"(got {enough!r}).")
        s.tail_min_exceedances = enough
        nis2 = data.get("nis2", {})
        s.significant_loss = nis2.get("significant_loss", s.significant_loss)
        s.significant_outage_hours = nis2.get("significant_outage_hours", s.significant_outage_hours)
        dora = data.get("dora", {})
        known = ("perspective", "economic_loss", "client_share", "hours", "critical_downtime_hours",
                 "minimum_criteria")
        unknown = sorted(set(dora) - set(known))
        if unknown:
            raise ValueError(f"[dora] does not know {', '.join(unknown)}; it knows {', '.join(known)}.")
        s.dora_perspective = str(dora.get("perspective", s.dora_perspective))
        if s.dora_perspective not in ("entity", "provider"):
            raise ValueError("[dora] perspective must be \"entity\" or \"provider\".")
        s.dora = {k: float(v) for k, v in dora.items() if k != "perspective"}
        s.user_name = data.get("user", {}).get("name") or None
        s.language = str(data.get("ui", {}).get("language") or s.language)
        if data.get("branding", {}).get("logo"):
            s.logo = _resolve_path(data["branding"]["logo"], base)
        reference_cfg = data.get("reference", {})
        s.reference_urls = {k: str(reference_cfg[f"{k}_url"]).strip() for k in ("epss", "kev")
                            if str(reference_cfg.get(f"{k}_url") or "").strip()}
        integration_cfg = data.get("integration", {})
        s.contractmesh_url = str(integration_cfg.get("contractmesh_url") or "").strip() or None
        s.assurancemesh_url = str(integration_cfg.get("assurancemesh_url") or "").strip() or None
        s.max_conclusion_age_days = integration_cfg.get("max_conclusion_age_days", s.max_conclusion_age_days)
        s.max_proof_age_days = {**s.max_proof_age_days, **integration_cfg.get("max_proof_age_days", {})}
        audit_cfg = data.get("audit", {})
        if audit_cfg.get("signing_key"):
            s.audit_signing_key = _resolve_path(audit_cfg["signing_key"], base)
        s.audit_tsa_url = audit_cfg.get("tsa_url") or None
        if audit_cfg.get("tsa_ca_file"):
            s.audit_tsa_ca_file = _resolve_path(audit_cfg["tsa_ca_file"], base)
        keys = audit_cfg.get("trusted_keys", [])
        if isinstance(keys, str):
            keys = [keys]
        s.audit_trusted_keys = [_check_fingerprint(k) for k in keys if str(k).strip()]
        s.anchor_on_period_close = bool(audit_cfg.get("anchor_on_period_close", True))
        s.segregation_of_duties = bool(audit_cfg.get("segregation_of_duties", False))
        s.residual_check = str(audit_cfg.get("residual_check", s.residual_check))
        if s.residual_check not in ("warn", "require"):
            raise ValueError(f"[audit] residual_check must be \"warn\" or \"require\" (got {s.residual_check!r}).")
        if audit_cfg.get("require_anchor") is not None:
            s.require_anchor = bool(audit_cfg["require_anchor"])
        s.model_governance = {k: str(v).strip() for k, v in data.get("model", {}).items() if str(v).strip()}
        if s.model_governance.get("validated_on"):
            try:
                date.fromisoformat(s.model_governance["validated_on"])
            except ValueError:
                raise ValueError("[model] validated_on must be a date (YYYY-MM-DD), not "
                                 f"{s.model_governance['validated_on']!r}.") from None
        auth = data.get("auth", {})
        oidc = auth.get("oidc", {})
        s.auth_mode = auth.get("mode", s.auth_mode)
        s.session_hours = float(auth.get("session_hours", s.session_hours))
        s.oidc_issuer = oidc.get("issuer") or None
        s.oidc_client_id = oidc.get("client_id") or None
        s.oidc_client_secret = oidc.get("client_secret") or (
            _env(oidc["client_secret_env"]) if oidc.get("client_secret_env") else None)
        s.oidc_redirect_uri = oidc.get("redirect_uri", s.oidc_redirect_uri)
        s.oidc_frontend_url = oidc.get("frontend_url", s.oidc_frontend_url)
        s.oidc_scopes = tuple(oidc.get("scopes", s.oidc_scopes))
        s.oidc_session_hours = float(oidc.get("session_hours", s.oidc_session_hours))
        s.oidc_username_claim = oidc.get("username_claim", s.oidc_username_claim)
        s.oidc_role_claim = oidc.get("role_claim", s.oidc_role_claim)
        s.oidc_role_map = dict(oidc.get("role_map", {}))
        s.oidc_default_role = oidc.get("default_role", s.oidc_default_role) or None
        sandboxes = data.get("sandboxes", {})
        s.sandboxes_enabled = bool(sandboxes.get("enabled", True))
        s.sandbox_max = int(sandboxes.get("max", s.sandbox_max))
        s.sandbox_path = _resolve_path(sandboxes.get("path", s.sandbox_path), base)

    # environment variables win
    s.backend = _env("RISKMESH_BACKEND") or s.backend
    s.json_path = _env("RISKMESH_JSON_PATH") or s.json_path
    s.sql_url = _env("RISKMESH_SQL_URL") or s.sql_url
    s.neo4j_uri = _env("RISKMESH_NEO4J_URI") or s.neo4j_uri
    s.neo4j_user = _env("RISKMESH_NEO4J_USER") or s.neo4j_user
    s.neo4j_password = _env("RISKMESH_NEO4J_PASSWORD") or s.neo4j_password
    s.neo4j_database = _env("RISKMESH_NEO4J_DATABASE") or s.neo4j_database
    s.api_key = _env("RISKMESH_API_KEY") or s.api_key
    s.auth_mode = _env("RISKMESH_AUTH_MODE") or s.auth_mode
    s.audit_signing_key = _env("RISKMESH_AUDIT_SIGNING_KEY") or s.audit_signing_key
    env_tsa = _env("RISKMESH_AUDIT_TSA_URL")
    if env_tsa and not is_secure_url(env_tsa):
        raise ValueError(f"RISKMESH_AUDIT_TSA_URL must be an https address (got {env_tsa!r}); "
                         "plain http is only accepted for a time-stamp authority on this computer")
    s.audit_tsa_url = env_tsa or s.audit_tsa_url
    s.audit_tsa_ca_file = _env("RISKMESH_AUDIT_TSA_CA_FILE") or s.audit_tsa_ca_file
    env_keys = _env("RISKMESH_AUDIT_TRUSTED_KEYS")
    if env_keys:
        s.audit_trusted_keys = [_check_fingerprint(k) for k in env_keys.split(",") if k.strip()]
    s.oidc_client_secret = _env("RISKMESH_OIDC_CLIENT_SECRET") or s.oidc_client_secret
    hosts = _env("RISKMESH_ALLOWED_HOSTS")
    if hosts:
        s.allowed_hosts = [h.strip() for h in hosts.split(",") if h.strip()]
    origins = _env("RISKMESH_CORS_ORIGINS")
    if origins:
        s.cors_origins = [check_origin(o, "RISKMESH_CORS_ORIGINS") for o in origins.split(",") if o.strip()]
    if config is None:
        s.sandbox_path = _resolve_path(s.sandbox_path, base)
    chosen = _env("RISKMESH_WORKSPACE")
    sandbox = None
    if chosen and SANDBOX_SEPARATOR in chosen:
        chosen, sandbox = chosen.split(SANDBOX_SEPARATOR, 1)
    if ws_tables:
        _load_workspaces(s, ws_tables, base)
        if chosen and chosen != s.workspace:
            if chosen not in s.workspaces:
                raise ValueError(f"RISKMESH_WORKSPACE: unknown workspace {chosen!r} "
                                 f"(configured: {', '.join(s.workspaces)})")
            s = s.for_workspace(chosen)
    elif chosen not in (None, "default"):
        raise ValueError(f"RISKMESH_WORKSPACE: unknown workspace {chosen!r} (no [workspaces] configured)")
    if sandbox:
        s = s.for_workspace(f"{s.workspace}{SANDBOX_SEPARATOR}{sandbox}")
    return s.validate()


def _load_workspaces(s: Settings, tables: Dict[str, Any], base: Path) -> None:
    """[storage] becomes the workspace "default"; each [workspaces.<id>] table is another one."""
    if "default" in tables:
        raise ValueError("[workspaces.default] is reserved: the default workspace is [storage]")
    s.workspaces = {"default": {"title": s.workspace_title, "logo": s.logo,
                                **{k: getattr(s, k) for k in STORAGE_FIELDS}}}
    sso_global = {"workspace_sso": True, "oidc_role_map": dict(s.oidc_role_map),
                  "oidc_default_role": s.oidc_default_role}
    s.workspaces["default"].update(sso_global)
    known = {"title", "backend", "json_path", "sql_url", "neo4j", "sso", "role_map", "default_role", "logo"}
    for wid, t in tables.items():
        unknown = set(t) - known
        if unknown:
            raise ValueError(f"workspaces.{wid}: unknown keys {', '.join(sorted(unknown))}")
        backend = t.get("backend", "json")
        ws: Dict[str, Any] = {**sso_global, "title": t.get("title") or wid, "backend": backend,
                              "json_path": _resolve_path(t.get("json_path", f"riskmesh_{wid}.json"), base),
                              "sql_url": _resolve_sql_url(t["sql_url"], base) if "sql_url" in t else "",
                              "workspace_sso": bool(t.get("sso", True)),
                              "logo": (_resolve_path(t["logo"], base) if t["logo"] else None) if "logo" in t else s.logo}
        if backend == "sql" and not ws["sql_url"]:
            raise ValueError(f"workspaces.{wid}: the sql backend needs sql_url")
        neo = t.get("neo4j", {})
        if backend == "neo4j":
            if not neo.get("database"):
                raise ValueError(f"workspaces.{wid}: the neo4j backend needs neo4j.database (one database each)")
            ws.update(neo4j_uri=neo.get("uri", s.neo4j_uri), neo4j_user=neo.get("user", s.neo4j_user),
                      neo4j_database=neo["database"],
                      neo4j_password=neo.get("password") or (
                          _env(neo["password_env"]) if neo.get("password_env") else s.neo4j_password))
        if "role_map" in t:
            ws["oidc_role_map"] = dict(t["role_map"])
        if "default_role" in t:
            ws["oidc_default_role"] = t["default_role"] or None
        s.workspaces[wid] = ws


def write_template(path: Path, overwrite: bool = False) -> Path:
    """Writes the template whole or not at all, readable only by its owner (domain.files.write_private,
    like `riskmesh audit keygen`'s key and `riskmesh backup`)."""
    from .domain import files
    return files.write_private(path, TEMPLATE.encode("utf-8"), overwrite)
