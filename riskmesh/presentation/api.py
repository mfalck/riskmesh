"""
REST API (presentation tier for web front ends such as the Lovable app).

Run:  py -m riskmesh serve            -> http://127.0.0.1:8000/docs

The browser talks only to this API; database credentials stay on the
server side. Endpoints are async and therefore handled one at a time per
process; several processes on one SQL database are serialised by the
storage write lock.

Access ([auth] mode in riskmesh.toml):
  none        open API (X-API-Key if configured); the audit log names [user] name, else "anonymous"
  local/oidc  every /api request needs "Authorization: Bearer <token>" (a
              login session or an API token; X-API-Key: <token> also works).
              Roles: viewer = read and run analyses, editor = change risk
              data, admin = users, tokens and replacing all data on import.

Workspaces: the header X-Workspace (or ?workspace=) picks the workspace a
request works on; without it, the default one. Each workspace has its own
storage, users and tokens, so a login only works in its own workspace.
"""

import hmac
import json
import logging
import math
import os
import re
import threading
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, List, Literal, Optional, TypeVar, cast
from urllib.parse import parse_qs, quote, unquote, urlencode

from coremesh.http import correlation
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBearer

from .. import __version__
from .. import bootstrap as sandboxes
from ..bootstrap import Workspaces
from ..config import Settings, check_origin, load_settings
from ..domain import audit, files, jsonfile, reference
from ..domain import models as m
from ..domain.errors import (
    AuthenticationError,
    ConflictError,
    DomainError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from ..domain.models import User
from ..services import RiskService
from ..services.core import request_context
from . import schemas as s
from .attempts import AttemptLimiter
from .body_limit import BodyLimitMiddleware
from .headers import SecurityHeadersMiddleware
from .heavy import HeavyWork
from .host_check import HostCheckMiddleware
from .oidc import STATE_TTL, PendingLogin
from .prepare import Preparer


def _changes(model) -> Dict[str, Any]:
    return model.model_dump(exclude_unset=True)


log = logging.getLogger(__name__)
# Sign-ins and refused requests, with who and from where (never a password, token or body). Send it to the
# organisation's log system: `riskmesh serve` logs it to standard error.
security_log = logging.getLogger("riskmesh.security")
MAX_UPLOAD_BYTES = files.MAX_UPLOAD_BYTES   # the same as the command line and the desktop app
MAX_IMPORT_BYTES = files.MAX_IMPORT_BYTES   # JSON import: includes the raw archive


WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
F = TypeVar("F", bound=Callable[..., Any])


def needs(role: str) -> Callable[[F], F]:
    """
    Marks an endpoint with the role it needs (put it directly above the function). It belongs to the
    function, not to the URL, so a proxy prefix or an odd URL cannot change it.
    """
    def mark(fn: F) -> F:
        fn.__dict__["riskmesh_role"] = role
        return fn
    return mark


def required_role(method: str, endpoint: Optional[Callable[..., Any]]) -> str:
    """The role marked with @needs; otherwise viewer to read and editor to change. Unknown: admin."""
    if endpoint is None:
        return "admin"
    marked = getattr(endpoint, "riskmesh_role", None)
    if marked:
        return marked
    return "viewer" if method in ("GET", "HEAD", "OPTIONS") else "editor"


class _CurrentService:
    """
    Stands for the service of the workspace the current request works on. With people=True: where
    its users, sessions and tokens are (for a sandbox, its workspace).
    """

    def __init__(self, workspaces: Workspaces, current: "ContextVar[str]", people: bool = False):
        object.__setattr__(self, "_workspaces", workspaces)
        object.__setattr__(self, "_current", current)
        object.__setattr__(self, "_people", people)

    def _target(self) -> RiskService:
        if self._people:
            return self._workspaces.people(self._current.get())
        return self._workspaces.service(self._current.get())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._target(), name, value)


class WorkspaceMiddleware:
    """Reads X-Workspace (or ?workspace=) and makes it the request's workspace; unknown ones get 404."""

    def __init__(self, app, workspaces: Workspaces, current: "ContextVar[str]",
                 changed: Optional[Callable[[str], None]] = None):
        self.app = app
        self.workspaces = workspaces
        self.current = current
        self.changed = changed   # called with the workspace after a request that changed data

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        wid = dict(scope.get("headers") or []).get(b"x-workspace", b"").decode("latin-1").strip()
        if not wid:
            wid = (parse_qs(scope.get("query_string", b"").decode("latin-1")).get("workspace") or [""])[0]
        wid = wid or self.workspaces.default
        if wid not in self.workspaces:
            response = JSONResponse(status_code=404, content={"detail": f"Unknown workspace {wid!r}"})
            return await response(scope, receive, send)
        token = self.current.set(wid)
        status = 0

        async def sending(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
        try:
            # who is calling is kept per request, never on the shared service; X-On-Behalf-Of is a statement of the
            # calling application, recorded as such, and grants nothing
            headers = dict(scope.get("headers") or [])
            on_behalf_of = _printable(headers.get(b"x-on-behalf-of", b"").decode("utf-8", "replace"))[:200] or None
            with request_context(correlation_id=correlation.current(), on_behalf_of=on_behalf_of):
                await self.app(scope, receive, sending if self.changed else send)
        finally:
            self.current.reset(token)
        if self.changed and status < 400 and _changes_data(scope):
            self.changed(wid)


def _printable(text: str) -> str:
    """The text without control characters, so that it cannot break a log line or a CSV row."""
    return "".join(c for c in text if c.isprintable()).strip()


# requests with these methods change data, except under these paths (calculations, logins)
_WRITES = ("POST", "PUT", "PATCH", "DELETE")
_READS = ("/api/simulations", "/api/analysis", "/api/auth", "/api/runs", "/api/closing")


def _changes_data(scope) -> bool:
    path = scope.get("path") or ""
    return scope.get("method") in _WRITES and path.startswith("/api/") and not path.startswith(_READS)


def _bootstrap_admin(svc: RiskService) -> None:
    """For containers: RISKMESH_ADMIN_USER/RISKMESH_ADMIN_PASSWORD create the first admin if there are no users."""
    user, password = os.environ.get("RISKMESH_ADMIN_USER"), os.environ.get("RISKMESH_ADMIN_PASSWORD")
    if user and password and not svc.list_users():
        with svc.context(actor="system", source="bootstrap"):
            svc.create_user(user, "admin", password)
        log.warning("Created the first administrator '%s' from RISKMESH_ADMIN_USER", user)



def _json_safe(value: Any) -> Any:
    """The value with every number that JSON cannot carry (NaN, infinity) written as text."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value

def create_app(service: Optional[RiskService] = None, settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or load_settings()
    workspaces = Workspaces(settings, actor="anonymous", source="api", first=service)
    current_ws: ContextVar[str] = ContextVar("riskmesh_workspace", default=workspaces.default)
    # every endpoint uses `svc`; it is the service of the request's workspace
    svc = cast(RiskService, _CurrentService(workspaces, current_ws))
    # logins, users and tokens: a sandbox has those of its workspace
    people = cast(RiskService, _CurrentService(workspaces, current_ws, people=True))
    auth_on = settings.auth_mode != "none"
    local_actor = (settings.user_name or "").strip()[:100] or "anonymous"   # who changes data without login
    if auth_on:
        _bootstrap_admin(svc)
    else:
        log.warning("auth.mode = none: the API is open to anyone who can reach it")
    oidc = None
    if settings.oidc_login:
        from .oidc import OidcClient
        oidc = OidcClient(settings)
    attempts = AttemptLimiter.shared()

    # analyses can take long, so the other figures have threads of their own (only for endpoints that read)
    analysis, figures = (HeavyWork(lambda: f"{current_ws.get()}|{svc.actor}", threads) for threads in (2, 4))
    # preparing and reproducing closings takes minutes or more: one at a time in this process (for all
    # workspaces), and never in the threads that others' analyses need
    closings = HeavyWork(lambda: f"{current_ws.get()}|{svc.actor}", 1, places=1, full=(
        "This server is already preparing a closing or recalculating a closing run (perhaps in another "
        "workspace). It does one at a time: try again when it is finished."))

    stopping = threading.Event()  # stops a calculation that could otherwise take minutes more

    def prepare(wid: str) -> None:
        """The full calculations of a workspace, in the background (see presentation/prepare.py)."""
        token = current_ws.set(wid)
        try:
            with request_context(actor="system", source="prepare"):
                svc.prepare_figures()
        finally:
            current_ws.reset(token)
    preparer = Preparer(prepare) if settings.prepare else None

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        stopping.set()
        if preparer:
            preparer.close()
        closings.close()
        analysis.close()
        figures.close()
        attempts.close()
        workspaces.close()

    app = FastAPI(
        lifespan=lifespan,
        title="RiskMesh API",
        version=__version__,
        docs_url="/docs" if settings.show_docs else None,
        redoc_url="/redoc" if settings.show_docs else None,
        openapi_url="/openapi.json" if settings.show_docs else None,
        description="Enterprise risk management with quantitative (Monte Carlo) risk analysis.",
    )
    app.state.workspaces = workspaces  # e.g. for creating a workspace's first admin in tests
    app.add_middleware(WorkspaceMiddleware, workspaces=workspaces, current=current_ws,
                       changed=preparer.soon if preparer else None)
    app.add_middleware(BodyLimitMiddleware, larger={
        "/api/import": MAX_IMPORT_BYTES, "/api/import.xlsx": MAX_UPLOAD_BYTES,
        "/api/findings/import": MAX_UPLOAD_BYTES, "/api/findings/preview": MAX_UPLOAD_BYTES,
        "/api/assurance-reports/extract": MAX_UPLOAD_BYTES, "/api/assurance-reports/preview": MAX_UPLOAD_BYTES,
        "/api/assurance-reports/import": MAX_UPLOAD_BYTES * 2, "/api/vulnerabilities/import": MAX_UPLOAD_BYTES,
        "/api/reference-data/preview": reference.MAX_BYTES, "/api/reference-data/import": reference.MAX_BYTES})
    # load_settings has checked them; settings made in code are checked here, never "*" or a path
    cors_origins = [check_origin(o) for o in settings.cors_origins]
    if not auth_on and not settings.api_key:
        # an open API: a page that rebinds its own domain to this computer must not reach it
        app.add_middleware(HostCheckMiddleware, allowed=settings.allowed_hosts, cors_origins=cors_origins)
    if cors_origins:  # added last, so it is outermost: also answers errors and pre-flight requests
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.add_middleware(SecurityHeadersMiddleware, docs=settings.show_docs)
    # outermost: every answer, also an error, names the request's correlation id (taken from the caller, or new)
    app.add_middleware(correlation.CorrelationIdMiddleware)

    # -- errors & auth ---------------------------------------------------

    @app.exception_handler(NotFoundError)
    async def _not_found(_: Request, exc: NotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ValidationError)
    async def _invalid(_: Request, exc: ValidationError):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_: Request, exc: RequestValidationError):
        # FastAPI's own answer repeats the input, and NaN or infinity in it cannot be sent as JSON (a 500)
        return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(exc.errors()))})

    @app.exception_handler(ConflictError)
    async def _conflict(_: Request, exc: ConflictError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    def _who(request: Request) -> str:
        """The caller, for the security log: address, method and path (never a token or a body)."""
        address = request.client.host if request.client else "-"
        return f"address={address} workspace={current_ws.get()} {request.method} {request.url.path}"

    @app.exception_handler(AuthenticationError)
    async def _unauthenticated(request: Request, exc: AuthenticationError):
        security_log.warning("Refused, not signed in: %s (%s)", _who(request), exc)
        return JSONResponse(status_code=401, content={"detail": str(exc)}, headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(PermissionDenied)
    async def _forbidden(request: Request, exc: PermissionDenied):
        user = getattr(request.state, "user", None)
        security_log.warning("Refused, not allowed: user=%s %s (%s)", user.username if user else svc.actor or "-",
                             _who(request), exc)
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    def _token_from(authorization: Optional[str], x_api_key: Optional[str]) -> Optional[str]:
        if authorization and authorization.lower().startswith("bearer "):
            return authorization[7:].strip()
        return x_api_key

    async def authorize(request: Request, authorization: Optional[str] = Header(None),
                        x_api_key: Optional[str] = Header(None),
                        x_change_reason: Optional[str] = Header(None)) -> Optional[User]:
        """Who is calling, may they do this, and the audit context for the request."""
        svc.source = "api"
        svc.reason = (unquote(x_change_reason)[:500] or None) if x_change_reason else None
        if not auth_on:
            if settings.api_key and not hmac.compare_digest((x_api_key or "").encode(), settings.api_key.encode()):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or invalid X-API-Key header")
            # without login nobody is identified: a name the client sends could be anyone's
            svc.actor = local_actor
            return None
        user = people.resolve_token(_token_from(authorization, x_api_key))
        request.state.user = user
        people.require_role(user, required_role(request.method, request.scope.get("endpoint")))
        assert user is not None  # require_role refuses anonymous callers
        svc.actor = user.username
        svc.actor_id = user.id
        return user

    def _may_replace(request: Request, replace: bool) -> None:
        """Replacing deletes what is not in the file: for admins. Uses the value the import itself uses."""
        if replace and auth_on:
            people.require_role(getattr(request.state, "user", None), "admin")

    # every /api route (except /api/auth/*) goes through authorize()
    # (HTTPBearer only gives /docs its Authorize button; it checks nothing)
    api = APIRouter(prefix="/api", dependencies=[Depends(authorize)]
                    + ([Depends(HTTPBearer(auto_error=False, description="The token from /api/auth/login"))]
                       if auth_on else []))
    auth = APIRouter(prefix="/api/auth", tags=["auth"])

    def _users_not_here() -> None:
        """Users and tokens of a sandbox are those of its workspace, and are managed there."""
        parent, slug = workspaces.split(current_ws.get())
        if slug is not None:
            raise ConflictError(f"Users and API tokens are managed in the workspace '{parent}', not in its sandbox.")

    def _demo_prefix() -> str:
        """Files made from demo data, or in a sandbox, say so in their names too."""
        slug = workspaces.split(current_ws.get())[1]
        return ("DEMO-" if svc.is_demo else "") + (f"SANDBOX-{slug}-" if slug and svc.is_sandbox else "")

    @auth.get("/config")
    async def auth_config():
        """What the login page should offer."""
        here = workspaces.settings_for(current_ws.get())
        sso = settings.oidc_login and here.workspace_sso
        return {"mode": settings.auth_mode, "local": settings.local_login, "oidc": sso,
                "oidc_login_url": f"/api/auth/oidc/login?workspace={quote(here.workspace)}" if sso else None,
                "workspace": {"id": current_ws.get(), "title": here.workspace_title, "demo": svc.is_demo,
                              "sandbox": svc.sandbox_state(), "currency": svc.currency_code},
                "default_workspace": workspaces.default,
                "workspaces": workspaces.info() if settings.list_workspaces else []}

    @auth.post("/login")
    async def login(body: s.LoginRequest, request: Request):
        if not settings.local_login:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Password login is not enabled")
        try:
            attempt = attempts.begin(workspaces.split(current_ws.get())[0], body.username, request.client.host if request.client else "")
        except HTTPException:
            security_log.warning("Sign-in refused, too many attempts: user=%r %s", body.username[:100], _who(request))
            raise
        try:
            user = people.authenticate(body.username, body.password)
        except AuthenticationError:
            security_log.warning("Sign-in failed: user=%r %s", body.username[:100], _who(request))
            raise
        attempts.succeeded(attempt)
        security_log.info("Signed in with a password: user=%s %s", user.username, _who(request))
        with people.context(actor=user.username, source="api", actor_id=user.id):
            token, record = people.issue_token(user.id, "session", hours=settings.session_hours)
        return {"token": token, "expires_at": record.expires_at, "user": people.user_view(user)}

    @auth.post("/logout")
    async def logout(authorization: Optional[str] = Header(None), x_api_key: Optional[str] = Header(None)):
        token = _token_from(authorization, x_api_key)
        if token and auth_on:
            people.logout(token)
        return {"ok": True}

    @auth.get("/me")
    async def me(authorization: Optional[str] = Header(None), x_api_key: Optional[str] = Header(None)):
        if not auth_on:
            return {"username": local_actor, "role": "admin", "auth_mode": "none", "demo": svc.is_demo,
                    "sandbox": svc.sandbox_state()}
        user = people.resolve_token(_token_from(authorization, x_api_key))
        if user is None:
            raise AuthenticationError("Please log in.")
        return {**people.user_view(user), "auth_mode": settings.auth_mode, "workspace": current_ws.get(),
                "demo": svc.is_demo, "sandbox": svc.sandbox_state()}

    @auth.post("/password")
    async def change_own_password(body: s.PasswordChange, request: Request,
                                  authorization: Optional[str] = Header(None)):
        user = people.resolve_token(_token_from(authorization, None))
        if user is None:
            raise AuthenticationError("Please log in.")
        attempt = attempts.begin(workspaces.split(current_ws.get())[0], user.username, request.client.host if request.client else "")
        people.authenticate(user.username, body.current_password)
        attempts.succeeded(attempt)
        with people.context(actor=user.username, source="api", actor_id=user.id):
            left = people.set_password(user.id, body.new_password, body.revoke_api_tokens)
        return {"ok": True, "api_tokens_active": left}

    @auth.get("/oidc/login")
    async def oidc_login(start: str = ""):
        """Starts single sign-on. `start` is the web app's random value; it comes back with the token."""
        if oidc is None or not workspaces.settings_for(current_ws.get()).workspace_sso:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Single sign-on is not enabled")
        url, cookie = oidc.begin(context=current_ws.get(), start=start)
        response = RedirectResponse(url, status_code=302)
        # lax: it must come along when the provider sends the browser back
        response.set_cookie(oidc.cookie, cookie, max_age=STATE_TTL, path="/", secure=oidc.secure, httponly=True,
                            samesite="lax")
        return response

    @auth.get("/oidc/callback")
    async def oidc_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                            error: Optional[str] = None):
        if oidc is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Single sign-on is not enabled")

        def back(**values: str) -> RedirectResponse:
            assert oidc is not None
            response = RedirectResponse(f"{settings.oidc_frontend_url.rstrip('/')}/login#{urlencode(values)}", status_code=302)
            response.delete_cookie(oidc.cookie, path="/", secure=oidc.secure, httponly=True, samesite="lax")
            return response

        try:  # first of all: was this login started in this browser?
            pending = PendingLogin.from_cookie(request.cookies.get(oidc.cookie), state)
        except AuthenticationError as e:
            return back(error=str(e))
        # the provider calls back without our header: the workspace is in the login's cookie
        wid = pending.context if pending.context in workspaces else workspaces.default
        own = {"workspace": wid, "start": pending.start}
        reset = current_ws.set(wid)
        try:
            if error:  # never shown as it is: the text comes from the address
                log.warning("Single sign-on was not completed: %.100r", error)
                raise AuthenticationError("The sign-in was cancelled or refused by the identity provider.")
            here = workspaces.settings_for(wid)
            if not here.workspace_sso:
                raise AuthenticationError("Single sign-on is not enabled for this workspace.")
            try:
                ident = oidc.identity(oidc.complete(code or "", pending), here)
            except AuthenticationError as e:
                security_log.warning("Single sign-on failed: %s (%s)", _who(request), e)
                raise
            with people.context(actor=ident["username"], source="api:oidc"):
                user = people.upsert_external_user(ident["external_id"], ident["username"], ident["role"],
                                                ident["display_name"], ident["email"])
                token, _ = people.issue_token(user.id, "session", hours=here.oidc_session_hours)
            security_log.info("Signed in with single sign-on: user=%s %s", user.username, _who(request))
        except AuthenticationError as e:
            return back(error=str(e), **own)
        finally:
            current_ws.reset(reset)
        return back(token=token, **own)

    # -- users and API tokens (admin) -------------------------------------------

    @api.get("/users", tags=["users"])
    @needs("admin")
    async def list_users():
        _users_not_here()
        return [people.user_view(u) for u in people.list_users()]

    @api.post("/users", status_code=201, tags=["users"])
    @needs("admin")
    async def create_user(body: s.UserCreate):
        _users_not_here()
        return people.user_view(people.create_user(body.username, body.role, body.password, body.display_name, body.email))

    @api.patch("/users/{user_id}", tags=["users"])
    @needs("admin")
    async def update_user(user_id: str, body: s.UserUpdate):
        _users_not_here()
        return people.user_view(people.update_user(user_id, **_changes(body)))

    @api.put("/users/{user_id}/password", tags=["users"])
    @needs("admin")
    async def set_user_password(user_id: str, body: s.PasswordSet):
        _users_not_here()
        return {"ok": True, "api_tokens_active": people.set_password(user_id, body.password, body.revoke_api_tokens)}

    @api.delete("/users/{user_id}", status_code=204, tags=["users"])
    @needs("admin")
    async def delete_user(user_id: str):
        _users_not_here()
        people.delete_user(user_id)

    @api.get("/users/{user_id}/tokens", tags=["users"])
    @needs("admin")
    async def list_tokens(user_id: str):
        _users_not_here()
        return [{k: v for k, v in t.to_dict().items() if k != "token_hash"} for t in people.list_tokens(user_id)]

    @api.post("/users/{user_id}/tokens", status_code=201, tags=["users"])
    @needs("admin")
    async def create_token(user_id: str, body: s.TokenCreate):
        _users_not_here()
        """An API token for scripts. The token is shown only in this response."""
        token, record = people.issue_token(user_id, "api", body.name, hours=body.days * 24 if body.days else None)
        return {"token": token, **{k: v for k, v in record.to_dict().items() if k != "token_hash"}}

    @api.delete("/tokens/{token_id}", status_code=204, tags=["users"])
    @needs("admin")
    async def revoke_token(token_id: str):
        _users_not_here()
        people.revoke_token(token_id)

    @api.get("/meta", tags=["meta"])
    async def meta():
        """Allowed values and scoring thresholds, for building forms."""
        return {
            "organization_types": m.ORGANIZATION_TYPES,
            "supplier_tiers": m.SUPPLIER_TIERS,
            "service_criticalities": m.SERVICE_CRITICALITIES,
            "regulations": m.REGULATIONS,
            "incident_statuses": m.INCIDENT_STATUSES,
            "objective_criticalities": m.OBJECTIVE_CRITICALITIES,
            "policy_statuses": m.POLICY_STATUSES,
            "treatments": m.TREATMENTS,
            "acceptance_parties": m.ACCEPTANCE_PARTIES,
            "threat_actor_types": m.THREAT_ACTOR_TYPES,
            "weakness_types": m.WEAKNESS_TYPES,
            "control_types": m.CONTROL_TYPES,
            "implementation_statuses": m.IMPLEMENTATION_STATUSES,
            "risk_event_types": m.RISK_EVENT_TYPES,
            "risk_event_statuses": m.RISK_EVENT_STATUSES,
            "control_event_types": m.CONTROL_EVENT_TYPES,
            "control_event_statuses": m.CONTROL_EVENT_STATUSES,
            "frequency_types": ["poisson", "bernoulli"],
            "impact_distributions": ["lognorm_p10_p90", "lognorm_min_p50_p90", "lognorm_percentiles", "pert", "triangular", "uniform", "fixed",
                                     "primary_secondary", "spliced"],
            "scoring": {"likelihood_bands": svc.scoring.likelihood_bands,
                        "impact_bands": svc.scoring.impact_bands},
        }

    @api.get("/integration/syncs", tags=["meta"])
    async def integration_syncs():
        """When the copy of what ContractMesh and AssuranceMesh own was last fetched, per configured application."""
        from ..services.integration import sync_status
        here = workspaces.settings_for(current_ws.get())
        return sync_status(svc, here.contractmesh_url, here.assurancemesh_url)

    @app.get("/health", tags=["meta"])
    async def health():
        if auth_on:  # open to everyone, so nothing about the installation
            return {"status": "ok"}
        here = workspaces.settings_for(current_ws.get())
        return {"status": "ok", "workspace": here.workspace,
                "backend": here.backend if service is None else type(svc.repo).__name__}

    # -- business units ----------------------------------------------------

    @api.get("/business-units", response_model=List[s.BusinessUnitOut], tags=["organisation"])
    async def list_business_units(include_closed: bool = False):
        return [u.to_dict() for u in svc.list_business_units(include_closed)]

    @api.get("/business-units/tree", tags=["organisation"])
    async def organisation_tree():
        return svc.organisation_tree()

    @api.get("/business-units/risk-summary", tags=["organisation"])
    @figures
    def unit_risk_summary():
        return svc.unit_risk_summary()

    @api.post("/business-units", response_model=s.BusinessUnitOut, status_code=201, tags=["organisation"])
    async def create_business_unit(body: s.BusinessUnitCreate):
        return svc.create_business_unit(**body.model_dump()).to_dict()

    @api.get("/business-units/{unit_id}", response_model=s.BusinessUnitOut, tags=["organisation"])
    async def get_business_unit(unit_id: str):
        return svc.get_business_unit(unit_id).to_dict()

    @api.patch("/business-units/{unit_id}", response_model=s.BusinessUnitOut, tags=["organisation"])
    async def update_business_unit(unit_id: str, body: s.BusinessUnitUpdate):
        return svc.update_business_unit(unit_id, **_changes(body)).to_dict()

    @api.delete("/business-units/{unit_id}", tags=["organisation"])
    async def delete_business_unit(unit_id: str, cascade: bool = False):
        return {"deleted": svc.delete_business_unit(unit_id, cascade=cascade)}

    @api.post("/business-units/{unit_id}/close", response_model=s.BusinessUnitOut, tags=["organisation"])
    async def close_business_unit(unit_id: str, body: s.UnitClose):
        """Closes a unit that nothing belongs to. It keeps its number and history."""
        return svc.close_business_unit(unit_id, body.effective_date, body.note).to_dict()

    @api.post("/business-units/{unit_id}/reopen", response_model=s.BusinessUnitOut, tags=["organisation"])
    async def reopen_business_unit(unit_id: str, body: s.UnitClose):
        return svc.reopen_business_unit(unit_id, body.effective_date, body.note).to_dict()

    @api.get("/organisation", tags=["organisation"])
    async def organisation_as_of(date: str):
        """The organisation as it was on a date."""
        return svc.organisation_as_of(date)

    @api.get("/organisation/history", tags=["organisation"])
    async def organisation_history():
        """Every change to the organisation, newest first."""
        return svc.organisation_history()

    @api.get("/organisation/history/{unit}", tags=["organisation"])
    async def unit_history(unit: str):
        """One unit, by id, number, name or former name: its changes, what it came from and what it became."""
        return svc.unit_history(unit)

    @api.get("/organisation/plan", tags=["organisation"])
    async def plan_reorganisation(unit_id: List[str] = Query(...)):
        """What must be decided before these units are split or merged."""
        return svc.plan_reorganisation(unit_id)

    @api.post("/organisation/reorganise", tags=["organisation"])
    async def reorganise(body: s.Reorganisation):
        """Splits, merges or replaces units. All or nothing, and nothing moves without a decision."""
        return svc.reorganise(body.predecessor_ids, [x.model_dump(exclude_unset=True) for x in body.successors],
                              body.assignments, body.default, body.effective_date, body.note)

    @api.get("/org-dimensions", tags=["organisation"])
    async def list_org_dimensions():
        return [x.to_dict() for x in svc.list_org_dimensions()]

    @api.post("/org-dimensions", status_code=201, tags=["organisation"])
    async def create_org_dimension(body: s.OrgDimensionCreate):
        return svc.create_org_dimension(**body.model_dump()).to_dict()

    @api.patch("/org-dimensions/{dimension_id}", tags=["organisation"])
    async def update_org_dimension(dimension_id: str, body: s.OrgDimensionUpdate):
        return svc.update_org_dimension(dimension_id, **_changes(body)).to_dict()

    @api.delete("/org-dimensions/{dimension_id}", status_code=204, tags=["organisation"])
    async def delete_org_dimension(dimension_id: str):
        svc.delete_org_dimension(dimension_id)

    @api.get("/org-dimensions/{dimension_id}/overview", tags=["organisation"])
    @figures
    def dimension_overview(dimension_id: str, residual: bool = True,
                           dependence: Literal["auto", "independent", "simulated"] = "auto",
                           seed: Optional[int] = Query(42, ge=0)):
        """The risk per value of a dimension. A risk counts once in every roll-up and in the total. With
        dependence (auto: when there is any), every value's figures come from the same simulated years with
        the correlations and the drivers' variation."""
        return svc.dimension_overview(dimension_id, residual, dependence, seed=seed)

    @api.get("/org-nodes", tags=["organisation"])
    async def list_org_nodes(dimension_id: Optional[str] = None):
        return [x.to_dict() for x in svc.list_org_nodes(dimension_id)]

    @api.post("/org-nodes", status_code=201, tags=["organisation"])
    async def create_org_node(body: s.OrgNodeCreate):
        return svc.create_org_node(**body.model_dump()).to_dict()

    @api.patch("/org-nodes/{node_id}", tags=["organisation"])
    async def update_org_node(node_id: str, body: s.OrgNodeUpdate):
        return svc.update_org_node(node_id, **_changes(body)).to_dict()

    @api.delete("/org-nodes/{node_id}", status_code=204, tags=["organisation"])
    async def delete_org_node(node_id: str):
        svc.delete_org_node(node_id)

    @api.put("/business-units/{unit_id}/risk-owner", response_model=s.BusinessUnitOut, tags=["organisation"])
    async def assign_risk_owner(unit_id: str, body: s.RiskOwnerAssign):
        return svc.assign_risk_owner(unit_id, body.person_id).to_dict()

    @api.put("/business-units/{unit_id}/delegates/{person_id}", response_model=s.BusinessUnitOut,
             tags=["organisation"])
    async def add_delegate(unit_id: str, person_id: str):
        return svc.add_delegate(unit_id, person_id).to_dict()

    @api.delete("/business-units/{unit_id}/delegates/{person_id}", response_model=s.BusinessUnitOut,
                tags=["organisation"])
    async def remove_delegate(unit_id: str, person_id: str):
        return svc.remove_delegate(unit_id, person_id).to_dict()

    # -- assets -------------------------------------------------------------

    @api.get("/assets", response_model=List[s.AssetOut], tags=["assets"])
    async def list_assets(business_unit_id: Optional[str] = None):
        return [a.to_dict() for a in svc.list_assets(business_unit_id)]

    @api.post("/assets", response_model=s.AssetOut, status_code=201, tags=["assets"])
    async def create_asset(body: s.AssetCreate):
        d = body.model_dump()
        return svc.create_asset(d.pop("business_unit_id"), **d).to_dict()

    @api.get("/assets/{asset_id}", response_model=s.AssetOut, tags=["assets"])
    async def get_asset(asset_id: str):
        return svc.get_asset(asset_id).to_dict()

    @api.patch("/assets/{asset_id}", response_model=s.AssetOut, tags=["assets"])
    async def update_asset(asset_id: str, body: s.AssetUpdate):
        return svc.update_asset(asset_id, **_changes(body)).to_dict()

    @api.delete("/assets/{asset_id}", status_code=204, tags=["assets"])
    async def delete_asset(asset_id: str):
        svc.delete_asset(asset_id)

    # -- persons ------------------------------------------------------------

    @api.get("/persons", response_model=List[s.PersonOut], tags=["persons"])
    async def list_persons():
        return [p.to_dict() for p in svc.list_persons()]

    @api.post("/persons", response_model=s.PersonOut, status_code=201, tags=["persons"])
    async def create_person(body: s.PersonCreate):
        return svc.create_person(**body.model_dump()).to_dict()

    @api.get("/persons/{person_id}", response_model=s.PersonOut, tags=["persons"])
    async def get_person(person_id: str):
        return svc.get_person(person_id).to_dict()

    @api.patch("/persons/{person_id}", response_model=s.PersonOut, tags=["persons"])
    async def update_person(person_id: str, body: s.PersonUpdate):
        return svc.update_person(person_id, **_changes(body)).to_dict()

    @api.delete("/persons/{person_id}", status_code=204, tags=["persons"])
    async def delete_person(person_id: str):
        svc.delete_person(person_id)

    # -- third parties --------------------------------------------------------

    @api.get("/third-parties/overview", tags=["third parties"])
    @figures
    def third_party_overview():
        """Concentration (who depends on which supplier and service) and review findings."""
        return svc.third_party_overview()

    @api.get("/third-parties/tolerance", tags=["third parties"])
    @figures
    def impact_tolerance(residual: bool = True, service_id: Optional[str] = None):
        """Per service with a tolerance in hours: how likely an outage beyond it is in a year, and from which risks."""
        return svc.impact_tolerance(residual=residual, service_id=service_id)

    @api.get("/third-parties/stress-test", tags=["third parties"])
    @figures
    def stress_test(hours: float, supplier_id: Optional[str] = None, service_id: Optional[str] = None):
        """What an outage of exactly `hours` costs per service and customer if a supplier or service goes down."""
        return svc.stress_test(hours, supplier_id=supplier_id, service_id=service_id)

    @api.get("/third-parties/concentration", tags=["third parties"])
    @figures
    def supplier_concentration(hours: float = 24.0):
        """
        Per supplier (fourth parties included): the services its failure takes down and those saved by
        redundancy, the customers and contract value behind them, the expected loss at stake, and what an
        outage of `hours` costs; with the single points of failure and backups that share a subcontractor.
        """
        return svc.supplier_concentration(hours)

    @api.get("/risks/{risk_id}/consequences", tags=["third parties"])
    @figures
    def risk_consequences(risk_id: str):
        """The services and customers one event of the risk costs money, per hour of outage."""
        return svc.consequence_terms(svc.get_risk(risk_id))

    @api.get("/suppliers", response_model=List[s.SupplierOut], tags=["third parties"])
    async def list_suppliers(tier: Optional[str] = None):
        return [x.to_dict() for x in svc.list_suppliers(tier)]

    @api.post("/suppliers", response_model=s.SupplierOut, status_code=201, tags=["third parties"])
    async def create_supplier(body: s.SupplierCreate):
        d = body.model_dump()
        return svc.create_supplier(d.pop("name"), **d).to_dict()

    @api.get("/suppliers/{supplier_id}", response_model=s.SupplierOut, tags=["third parties"])
    async def get_supplier(supplier_id: str):
        return svc.get_supplier(supplier_id).to_dict()

    @api.get("/suppliers/{supplier_id}/exposure", tags=["third parties"])
    @figures
    def supplier_exposure(supplier_id: str):
        """Services and customers hit if the supplier fails (also via suppliers that subcontract to it)."""
        return svc.supplier_exposure(supplier_id)

    @api.patch("/suppliers/{supplier_id}", response_model=s.SupplierOut, tags=["third parties"])
    async def update_supplier(supplier_id: str, body: s.SupplierUpdate):
        return svc.update_supplier(supplier_id, **_changes(body)).to_dict()

    @api.delete("/suppliers/{supplier_id}", status_code=204, tags=["third parties"])
    async def delete_supplier(supplier_id: str):
        svc.delete_supplier(supplier_id)

    # -- threats, threat actors and weaknesses (docs/THREATS.md) --------------------------------------

    @api.get("/threats/register", tags=["threats"])
    async def threat_register():
        """Actors, threats and weaknesses with their risks, and open scan findings with a weakness's CVEs."""
        return svc.threat_register()

    @api.get("/threats/coverage", tags=["threats"])
    async def threat_coverage(unit_id: Optional[str] = None, category: Optional[str] = None):
        """The ATT&CK techniques the threats on the risks in scope use, which controls in place stop them,
        and the gaps first, by the expected loss of their risks. Changes no figure."""
        return svc.threat_coverage(unit_id, category)

    @api.get("/threats/coverage/navigator", tags=["threats"])
    async def threat_coverage_navigator(unit_id: Optional[str] = None, category: Optional[str] = None):
        """The coverage as an ATT&CK Navigator layer (JSON), to open in MITRE's Navigator."""
        layer = svc.threat_coverage_navigator(unit_id, category)
        return Response(json.dumps(layer, indent=1), media_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="{_demo_prefix()}riskmesh-attack-coverage.json"'})

    @api.get("/frameworks", tags=["threats"])
    def control_frameworks():
        """The stored control frameworks (catalogues your controls refer to, docs/FRAMEWORKS.md). A catalogue
        is imported as reference data, also as a CSV or Excel sheet."""
        return svc.control_frameworks()

    @api.get("/frameworks/coverage", tags=["threats"])
    @figures
    def framework_coverage(name: Optional[str] = None, unit_id: Optional[str] = None):
        """For each control of a framework: your controls that refer to it, whether they are in place, the
        expected loss of the risks they act on, and open findings. Changes no figure."""
        return svc.framework_coverage(name, unit_id)

    @api.put("/frameworks/applicability", tags=["threats"])
    def set_applicability(body: s.ApplicabilityIn):
        """The statement of applicability: whether a catalogue control applies to you, and why (required when
        it does not). A new decision replaces the one before; the audit log keeps both."""
        d = svc.set_applicability(body.framework, body.control, body.applicable, body.justification,
                                  body.decided_by_id, body.decided_at, body.risk_ids)
        return d.to_dict()

    @api.delete("/frameworks/applicability", status_code=204, tags=["threats"])
    def clear_applicability(framework: str, control: str):
        """Takes a decision back: the catalogue control is not decided."""
        svc.clear_applicability(framework, control)

    @api.post("/frameworks/applicability/import", tags=["threats"])
    async def import_applicability(request: Request, framework: str, filename: str = "soa.xlsx"):
        """Your statement of applicability as a CSV or .xlsx (the request body): the control's number, whether
        it applies and why. All of it or nothing; rows that cannot be read are listed."""
        return svc.import_applicability(framework, await _upload(request), filename)

    @api.get("/frameworks/soa.xlsx", tags=["threats"])
    @figures
    def statement_of_applicability(framework: Optional[str] = None):
        """The statement of applicability as an Excel workbook: each catalogue control, whether it applies
        and why, your controls that meet it and how far they are in place."""
        return Response(svc.statement_of_applicability(framework),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition":
                                 f'attachment; filename="{_demo_prefix()}statement-of-applicability.xlsx"'})

    @api.get("/frameworks/template.xlsx", tags=["threats"])
    def framework_template(empty: bool = False):
        """A catalogue sheet to fill in: the ISO/IEC 27001:2022 Annex A numbers and themes with an empty
        title column, or only the headers (empty=true)."""
        return Response(svc.framework_template(not empty),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="control-framework.xlsx"'})

    @api.get("/threat-actors", response_model=List[s.ThreatActorOut], tags=["threats"])
    async def list_threat_actors():
        return [x.to_dict() for x in svc.list_threat_actors()]

    @api.get("/threat-actors/{item_id}", response_model=s.ThreatActorOut, tags=["threats"])
    async def get_threat_actor(item_id: str):
        return svc.get_threat_actor(item_id).to_dict()

    @api.post("/threat-actors", response_model=s.ThreatActorOut, status_code=201, tags=["threats"])
    async def create_threat_actor(body: s.ThreatActorCreate):
        d = body.model_dump()
        return svc.create_threat_actor(d.pop("name"), **d).to_dict()

    @api.patch("/threat-actors/{item_id}", response_model=s.ThreatActorOut, tags=["threats"])
    async def update_threat_actor(item_id: str, body: s.ThreatActorUpdate):
        return svc.update_threat_actor(item_id, **_changes(body)).to_dict()

    @api.delete("/threat-actors/{item_id}", status_code=204, tags=["threats"])
    async def delete_threat_actor(item_id: str):
        svc.delete_threat_actor(item_id)

    @api.get("/threats", response_model=List[s.ThreatOut], tags=["threats"])
    async def list_threats():
        return [x.to_dict() for x in svc.list_threats()]

    @api.get("/threats/{item_id}", response_model=s.ThreatOut, tags=["threats"])
    async def get_threat(item_id: str):
        return svc.get_threat(item_id).to_dict()

    @api.post("/threats", response_model=s.ThreatOut, status_code=201, tags=["threats"])
    async def create_threat(body: s.ThreatCreate):
        d = body.model_dump()
        return svc.create_threat(d.pop("name"), **d).to_dict()

    @api.patch("/threats/{item_id}", response_model=s.ThreatOut, tags=["threats"])
    async def update_threat(item_id: str, body: s.ThreatUpdate):
        return svc.update_threat(item_id, **_changes(body)).to_dict()

    @api.delete("/threats/{item_id}", status_code=204, tags=["threats"])
    async def delete_threat(item_id: str):
        svc.delete_threat(item_id)

    @api.get("/weaknesses", response_model=List[s.WeaknessOut], tags=["threats"])
    async def list_weaknesses():
        return [x.to_dict() for x in svc.list_weaknesses()]

    @api.get("/weaknesses/{item_id}", response_model=s.WeaknessOut, tags=["threats"])
    async def get_weakness(item_id: str):
        return svc.get_weakness(item_id).to_dict()

    @api.post("/weaknesses", response_model=s.WeaknessOut, status_code=201, tags=["threats"])
    async def create_weakness(body: s.WeaknessCreate):
        d = body.model_dump()
        return svc.create_weakness(d.pop("name"), **d).to_dict()

    @api.patch("/weaknesses/{item_id}", response_model=s.WeaknessOut, tags=["threats"])
    async def update_weakness(item_id: str, body: s.WeaknessUpdate):
        return svc.update_weakness(item_id, **_changes(body)).to_dict()

    @api.delete("/weaknesses/{item_id}", status_code=204, tags=["threats"])
    async def delete_weakness(item_id: str):
        svc.delete_weakness(item_id)

    @api.get("/objectives/overview", tags=["objectives"])
    @figures
    def objective_overview(residual: bool = True, full: Optional[bool] = None):
        """
        Every objective with the risks that threaten it, the risk to it and review findings. full:
        simulate when the risks depend on each other (default: the interactive calculation mode).
        """
        return svc.objective_overview(residual, full)

    @api.get("/objectives", response_model=List[s.ObjectiveOut], tags=["objectives"])
    async def list_objectives():
        return [x.to_dict() for x in svc.list_objectives()]

    @api.post("/objectives", response_model=s.ObjectiveOut, status_code=201, tags=["objectives"])
    async def create_objective(body: s.ObjectiveCreate):
        d = body.model_dump()
        return svc.create_objective(d.pop("name"), **d).to_dict()

    @api.patch("/objectives/{objective_id}", response_model=s.ObjectiveOut, tags=["objectives"])
    async def update_objective(objective_id: str, body: s.ObjectiveUpdate):
        return svc.update_objective(objective_id, **_changes(body)).to_dict()

    @api.delete("/objectives/{objective_id}", status_code=204, tags=["objectives"])
    async def delete_objective(objective_id: str):
        svc.delete_objective(objective_id)

    @api.get("/observations", response_model=List[s.ObservationOut], tags=["evidence"])
    async def list_observations(category: Optional[str] = None):
        return [x.to_dict() for x in svc.list_observations(category)]

    @api.post("/observations", response_model=s.ObservationOut, status_code=201, tags=["evidence"])
    async def create_observation(body: s.ObservationCreate):
        d = body.model_dump()
        return svc.create_observation(d.pop("date"), d.pop("category"), **d).to_dict()

    @api.patch("/observations/{observation_id}", response_model=s.ObservationOut, tags=["evidence"])
    async def update_observation(observation_id: str, body: s.ObservationUpdate):
        return svc.update_observation(observation_id, **_changes(body)).to_dict()

    @api.delete("/observations/{observation_id}", status_code=204, tags=["evidence"])
    async def delete_observation(observation_id: str):
        svc.delete_observation(observation_id)

    @api.get("/benchmarks", response_model=List[s.BenchmarkOut], tags=["evidence"])
    async def list_benchmarks():
        return [x.to_dict() for x in svc.list_benchmarks()]

    @api.post("/benchmarks", response_model=s.BenchmarkOut, status_code=201, tags=["evidence"])
    async def create_benchmark(body: s.BenchmarkCreate):
        d = body.model_dump()
        return svc.create_benchmark(d.pop("name"), d.pop("category"), **d).to_dict()

    @api.patch("/benchmarks/{benchmark_id}", response_model=s.BenchmarkOut, tags=["evidence"])
    async def update_benchmark(benchmark_id: str, body: s.BenchmarkUpdate):
        return svc.update_benchmark(benchmark_id, **_changes(body)).to_dict()

    @api.delete("/benchmarks/{benchmark_id}", status_code=204, tags=["evidence"])
    async def delete_benchmark(benchmark_id: str):
        svc.delete_benchmark(benchmark_id)

    @api.get("/evidence/categories", tags=["evidence"])
    async def evidence_categories():
        return svc.evidence_categories()

    @api.get("/evidence/compare", tags=["evidence"])
    @figures
    def compare_rates(by: str = "supplier", category: Optional[str] = None, since: Optional[str] = None):
        """
        How often something happens a year at each supplier (or by=unit), its own observations drawn towards the others'
        (hierarchical Bayes). `others`: what the others say of it, as a benchmark. Not stored.
        """
        return svc.compare_rates(by, category, since)

    @api.get("/calibration", tags=["evidence"])
    @figures
    def calibration_overview(expert_years: float = 2.0, expert_events: float = 5.0):
        """Every risk with evidence: its estimate, what the data says and the suggested estimate."""
        return svc.calibration_overview(expert_years, expert_events)

    @api.get("/calibration/review", tags=["evidence"])
    @figures
    def calibration_reviews(expert_years: float = 2.0, expert_events: float = 5.0, include_kept: bool = False):
        """
        The review list: risks whose observed events disagree with their estimate (the estimate outside the
        calibrated 90% interval of the frequency, or a heavier loss tail) and wait for a decision. With
        include_kept also those decided since their last event. Nothing changes.
        """
        return svc.calibration_reviews(expert_years, expert_events, include_kept)

    @api.get("/risks/{risk_id}/calibration/check", tags=["evidence"])
    async def calibration_check(risk_id: str, expert_years: float = 2.0, expert_events: float = 5.0):
        """Whether the risk's observed events disagree with its estimate, with the calibrated value and interval."""
        return svc.calibration_check(risk_id, expert_years, expert_events)

    @api.post("/risks/{risk_id}/calibration/keep", tags=["evidence"])
    async def keep_estimate(risk_id: str, body: s.CalibrationKeep):
        """Seen, kept: the estimate stays, with the reason in the audit log, until new events are recorded."""
        return svc.keep_estimate(risk_id, **body.model_dump()).to_dict()

    @api.get("/risks/{risk_id}/calibration", tags=["evidence"])
    async def calibrate_risk(risk_id: str, expert_years: float = 2.0, expert_events: float = 5.0,
                             since: Optional[str] = None):
        return svc.calibrate_risk(risk_id, expert_years, expert_events, since)

    @api.post("/risks/{risk_id}/calibration/apply", tags=["evidence"])
    async def apply_calibration(risk_id: str, body: s.CalibrationApply):
        """Replaces the estimate with the suggestion (recorded in the audit log with its basis and the reason)."""
        return svc.apply_calibration(risk_id, **body.model_dump()).to_dict()

    @api.get("/incidents/overview", tags=["incidents"])
    async def incident_overview():
        """Open incidents and every reporting / notification deadline not met yet, soonest first."""
        return svc.incident_overview()

    @api.get("/incidents", response_model=List[s.IncidentOut], tags=["incidents"])
    async def list_incidents(open_only: bool = False):
        return [x.to_dict() for x in svc.list_incidents(open_only)]

    @api.post("/incidents", response_model=s.IncidentOut, status_code=201, tags=["incidents"])
    async def create_incident(body: s.IncidentCreate):
        d = body.model_dump()
        return svc.create_incident(d.pop("title"), d.pop("detected_at"), **d).to_dict()

    @api.get("/incidents/{incident_id}", response_model=s.IncidentOut, tags=["incidents"])
    async def get_incident(incident_id: str):
        return svc.get_incident(incident_id).to_dict()

    @api.get("/incidents/{incident_id}/deadlines", tags=["incidents"])
    async def incident_deadlines(incident_id: str):
        """What it affects and the deadlines it starts (NIS2 and each affected customer's contract)."""
        return svc.incident_deadlines(incident_id)

    @api.post("/incidents/{incident_id}/notifications", response_model=s.IncidentOut, tags=["incidents"])
    async def record_notification(incident_id: str, body: s.NotificationSent):
        return svc.record_notification(incident_id, body.key, body.sent_at).to_dict()

    @api.patch("/incidents/{incident_id}", response_model=s.IncidentOut, tags=["incidents"])
    async def update_incident(incident_id: str, body: s.IncidentUpdate):
        return svc.update_incident(incident_id, **_changes(body)).to_dict()

    @api.delete("/incidents/{incident_id}", status_code=204, tags=["incidents"])
    async def delete_incident(incident_id: str):
        svc.delete_incident(incident_id)

    @api.get("/correlations", response_model=List[s.CorrelationOut], tags=["portfolio"])
    async def list_correlations(risk_id: Optional[str] = None):
        return [x.to_dict() for x in svc.list_correlations(risk_id)]

    @api.post("/correlations", response_model=s.CorrelationOut, status_code=201, tags=["portfolio"])
    async def create_correlation(body: s.CorrelationCreate):
        d = body.model_dump()
        return svc.create_correlation(d.pop("risk_a_id"), d.pop("risk_b_id"), d.pop("coefficient"), **d).to_dict()

    @api.patch("/correlations/{correlation_id}", response_model=s.CorrelationOut, tags=["portfolio"])
    async def update_correlation(correlation_id: str, body: s.CorrelationUpdate):
        return svc.update_correlation(correlation_id, **_changes(body)).to_dict()

    @api.delete("/correlations/{correlation_id}", status_code=204, tags=["portfolio"])
    async def delete_correlation(correlation_id: str):
        svc.delete_correlation(correlation_id)

    @api.get("/shared-weaknesses", response_model=List[s.SharedWeaknessOut], tags=["portfolio"])
    async def list_shared_weaknesses():
        return [x.to_dict() for x in svc.list_shared_weaknesses()]

    @api.get("/shared-weaknesses/report", tags=["portfolio"])
    def shared_weakness_report():
        """Each shared weakness and the losses as stated, with independent controls, and if they always failed together."""
        return svc.shared_weakness_report()

    @api.get("/shared-weaknesses/failures", tags=["portfolio"])
    def common_failure_report(n_trials: int = 100_000, seed: int = 42):
        """What a year costs when controls fail on several risks at once: the total without and with such years."""
        return svc.common_failure_report(n_trials, seed)

    @api.post("/shared-weaknesses", response_model=s.SharedWeaknessOut, status_code=201, tags=["portfolio"])
    async def create_shared_weakness(body: s.SharedWeaknessCreate):
        return svc.create_shared_weakness(**body.model_dump()).to_dict()

    @api.patch("/shared-weaknesses/{weakness_id}", response_model=s.SharedWeaknessOut, tags=["portfolio"])
    async def update_shared_weakness(weakness_id: str, body: s.SharedWeaknessUpdate):
        return svc.update_shared_weakness(weakness_id, **_changes(body)).to_dict()

    @api.delete("/shared-weaknesses/{weakness_id}", status_code=204, tags=["portfolio"])
    async def delete_shared_weakness(weakness_id: str):
        svc.delete_shared_weakness(weakness_id)

    @api.get("/appetites", response_model=List[s.AppetiteOut], tags=["portfolio"])
    async def list_appetites():
        return [x.to_dict() for x in svc.list_appetites()]

    @api.post("/appetites", response_model=s.AppetiteOut, status_code=201, tags=["portfolio"])
    async def create_appetite(body: s.AppetiteCreate):
        d = body.model_dump()
        return svc.create_appetite(d.pop("name"), d.pop("points"), **d).to_dict()

    @api.get("/appetites/{appetite_id}", response_model=s.AppetiteOut, tags=["portfolio"])
    async def get_appetite(appetite_id: str):
        return svc.get_appetite(appetite_id).to_dict()

    @api.patch("/appetites/{appetite_id}", response_model=s.AppetiteOut, tags=["portfolio"])
    async def update_appetite(appetite_id: str, body: s.AppetiteUpdate):
        return svc.update_appetite(appetite_id, **_changes(body)).to_dict()

    @api.delete("/appetites/{appetite_id}", status_code=204, tags=["portfolio"])
    async def delete_appetite(appetite_id: str):
        svc.delete_appetite(appetite_id)

    @api.get("/services", response_model=List[s.ServiceOut], tags=["third parties"])
    async def list_services(business_unit_id: Optional[str] = None):
        return [x.to_dict() for x in svc.list_services(business_unit_id)]

    @api.post("/services", response_model=s.ServiceOut, status_code=201, tags=["third parties"])
    async def create_service(body: s.ServiceCreate):
        d = body.model_dump()
        return svc.create_service(d.pop("business_unit_id"), d.pop("name"), **d).to_dict()

    @api.get("/services/{service_id}", response_model=s.ServiceOut, tags=["third parties"])
    async def get_service(service_id: str):
        return svc.get_service(service_id).to_dict()

    @api.get("/services/{service_id}/exposure", tags=["third parties"])
    @figures
    def service_exposure(service_id: str):
        return svc.service_exposure(service_id)

    @api.patch("/services/{service_id}", response_model=s.ServiceOut, tags=["third parties"])
    async def update_service(service_id: str, body: s.ServiceUpdate):
        return svc.update_service(service_id, **_changes(body)).to_dict()

    @api.delete("/services/{service_id}", status_code=204, tags=["third parties"])
    async def delete_service(service_id: str):
        svc.delete_service(service_id)

    @api.get("/customers", response_model=List[s.CustomerOut], tags=["third parties"])
    async def list_customers(regulation: Optional[str] = None):
        return [x.to_dict() for x in svc.list_customers(regulation)]

    @api.post("/customers", response_model=s.CustomerOut, status_code=201, tags=["third parties"])
    async def create_customer(body: s.CustomerCreate):
        d = body.model_dump()
        return svc.create_customer(d.pop("name"), **d).to_dict()

    @api.get("/customers/{customer_id}", response_model=s.CustomerOut, tags=["third parties"])
    async def get_customer(customer_id: str):
        return svc.get_customer(customer_id).to_dict()

    @api.get("/customers/{customer_id}/export.xlsx", tags=["third parties"])
    @figures
    def customer_workbook(customer_id: str):
        """The Excel workbook for this customer: its agreement and basic data only (see CUSTOMER_SHEETS)."""
        name = svc.get_customer(customer_id).name
        safe = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "customer"
        return Response(svc.export_customer_workbook(customer_id),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{_demo_prefix()}riskmesh-{safe}.xlsx"'})

    def _release_view(r: m.CustomerRelease) -> Dict[str, Any]:
        return {k: v for k, v in r.to_dict().items() if k != "report_data"}

    @api.get("/customers/{customer_id}/releases", tags=["third parties"])
    async def customer_releases(customer_id: str):
        """What was prepared for and released to the customer, the newest first."""
        svc.get_customer(customer_id)
        return [_release_view(r) for r in svc.customer_releases(customer_id)]

    @api.post("/customers/{customer_id}/releases", status_code=201, tags=["third parties"])
    def prepare_customer_release(customer_id: str, leave_out: List[str] = Query(default=[])):
        """
        Stores the report as it is now as a draft, to be read and released. The customer cannot see it. leave_out:
        penalties, open_points or exit; the report says that they are left out.
        """
        return _release_view(svc.prepare_customer_release(customer_id, leave_out))

    @api.get("/customer-releases/{release_id}/report.html", tags=["third parties"])
    async def customer_release_html(release_id: str, language: str = "en"):
        """The draft or release exactly as the customer gets it."""
        return Response(svc.customer_release_html(release_id, language), media_type="text/html; charset=utf-8")

    @api.get("/customer-releases/{release_id}/report.docx", tags=["third parties"])
    async def customer_release_docx(release_id: str, language: str = "en"):
        return Response(svc.customer_release_docx(release_id, language), media_type=WORD,
                        headers={"Content-Disposition": 'attachment; filename="customer-report.docx"'})

    @api.post("/customer-releases/{release_id}/release", tags=["third parties"])
    @needs("admin")
    async def release_customer_report(release_id: str):
        """The customer can fetch it from now on, with its token."""
        return _release_view(svc.release_customer_report(release_id))

    @api.post("/customer-releases/{release_id}/withdraw", tags=["third parties"])
    @needs("admin")
    async def withdraw_customer_release(release_id: str, body: s.ReleaseWithdraw):
        return _release_view(svc.withdraw_customer_release(release_id, body.reason))

    @api.get("/customers/{customer_id}/tokens", tags=["third parties"])
    @needs("admin")
    async def customer_tokens(customer_id: str):
        svc.get_customer(customer_id)
        return [{k: v for k, v in t.to_dict().items() if k != "token_hash"} for t in svc.customer_tokens(customer_id)]

    @api.post("/customers/{customer_id}/tokens", status_code=201, tags=["third parties"])
    @needs("admin")
    async def create_customer_token(customer_id: str, body: s.CustomerTokenCreate):
        """A token that only fetches what is released to this customer. It is shown only in this response."""
        token, record = svc.issue_customer_token(customer_id, body.name, body.days)
        return {"token": token, **{k: v for k, v in record.to_dict().items() if k != "token_hash"}}

    @api.delete("/customer-tokens/{token_id}", status_code=204, tags=["third parties"])
    @needs("admin")
    async def revoke_customer_token(token_id: str):
        svc.revoke_customer_token(token_id)

    @api.get("/customers/{customer_id}/report", tags=["third parties"])
    @figures
    def customer_report(customer_id: str):
        """The customer's assurance report as data (with a SHA-256 fingerprint of its content)."""
        return svc.customer_report(customer_id)

    @api.get("/customers/{customer_id}/report.html", tags=["third parties"])
    @figures
    def customer_report_html(customer_id: str, language: str = "en"):
        """The assurance report as a printable page (print / save as PDF in the browser); `language` en or da."""
        return Response(svc.customer_report_html(customer_id, language), media_type="text/html; charset=utf-8")

    @api.get("/customers/{customer_id}/report.docx", tags=["third parties"])
    @figures
    def customer_report_docx(customer_id: str, language: str = "en"):
        """The assurance report as a Word document; `language` en or da."""
        name = svc.get_customer(customer_id).name
        safe = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "customer"
        return Response(svc.customer_report_docx(customer_id, language),
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition":
                                 f'attachment; filename="{_demo_prefix()}riskmesh-{safe}-report.docx"'})

    @api.get("/branding/logo", tags=["third parties"])
    def branding_logo():
        """The workspace's logo ([branding] logo in the config), for the web app's charts; 404 if none is set."""
        logo = svc.logo()
        if logo is None:
            raise NotFoundError("No logo is configured for this workspace.")
        return Response(logo.data, media_type=logo.mime, headers={"Cache-Control": "private, max-age=300"})

    @api.get("/customers/{customer_id}/dora", tags=["third parties"])
    @figures
    def customer_dora(customer_id: str):
        """What the customer's DORA register of information needs from us (providers, supply chain, gaps)."""
        return svc.dora_extract(customer_id)

    @api.get("/customers/{customer_id}/dora.xlsx", tags=["third parties"])
    @figures
    def customer_dora_xlsx(customer_id: str):
        name = svc.get_customer(customer_id).name
        safe = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "customer"
        return Response(svc.export_dora_extract(customer_id),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{_demo_prefix()}dora-{safe}.xlsx"'})

    @api.get("/customers/{customer_id}/profile", tags=["third parties"])
    @figures
    def customer_profile(customer_id: str):
        """What the customer depends on: services, suppliers incl. fourth parties, risks, controls, findings."""
        return svc.customer_profile(customer_id)

    @api.patch("/customers/{customer_id}", response_model=s.CustomerOut, tags=["third parties"])
    async def update_customer(customer_id: str, body: s.CustomerUpdate):
        return svc.update_customer(customer_id, **_changes(body)).to_dict()

    @api.delete("/customers/{customer_id}", status_code=204, tags=["third parties"])
    async def delete_customer(customer_id: str):
        svc.delete_customer(customer_id)

    # -- risks --------------------------------------------------------------

    @api.get("/risks", response_model=List[s.RiskOut], tags=["risks"])
    @figures
    def list_risks(business_unit_id: Optional[str] = None, category: Optional[str] = None,
                         include_children: bool = False):
        return svc.list_risk_views(unit_id=business_unit_id, category=category,
                                   include_children=include_children)

    @api.post("/risks", response_model=s.RiskOut, status_code=201, tags=["risks"])
    async def create_risk(body: s.RiskCreate):
        d = body.model_dump()
        return svc.risk_view(svc.create_risk(d.pop("business_unit_id"), d.pop("name"),
                                             d.pop("frequency"), d.pop("impact"), **d))

    @api.get("/risks/{risk_id}", response_model=s.RiskOut, tags=["risks"])
    async def get_risk(risk_id: str):
        return svc.risk_view(svc.get_risk(risk_id))

    @api.patch("/risks/{risk_id}", response_model=s.RiskOut, tags=["risks"])
    async def update_risk(risk_id: str, body: s.RiskUpdate):
        return svc.risk_view(svc.update_risk(risk_id, **_changes(body)))

    @api.delete("/risks/{risk_id}", status_code=204, tags=["risks"])
    async def delete_risk(risk_id: str):
        svc.delete_risk(risk_id)

    # -- accountability and consequences that are not money ---------------------------------

    @api.get("/risks/{risk_id}/owners", tags=["accountability"])
    async def risk_owners(risk_id: str):
        """The risk's owner in the line and in each structure that places accountability, and where it comes from."""
        return svc.risk_owners(risk_id)

    @api.put("/risks/{risk_id}/owners/{dimension_id}", response_model=s.RiskOut, tags=["accountability"])
    async def set_structure_owner(risk_id: str, dimension_id: str, body: s.RiskOwnerAssign):
        """Names the risk's owner in a structure; null removes it (the owner of its value applies again)."""
        return svc.risk_view(svc.set_structure_owner(risk_id, dimension_id, body.person_id))

    @api.get("/accountability", tags=["accountability"])
    async def accountability_overview():
        """For the line and each accountable structure: the risks without an owner, and those owned twice."""
        return svc.accountability_overview()

    @api.get("/scenario-overlap", tags=["accountability"])
    async def scenario_overlap():
        """Risks that may describe the same loss: the same scenario, or scenarios in one group of the scenario
        overlap reference data. For review: nothing is merged or left out."""
        return svc.scenario_overlap()

    @api.get("/consequence-scales", response_model=List[s.ConsequenceScaleOut], tags=["accountability"])
    async def list_consequence_scales():
        return [svc.scale_view(x) for x in svc.list_consequence_scales()]

    @api.post("/consequence-scales", response_model=s.ConsequenceScaleOut, status_code=201, tags=["accountability"])
    async def create_consequence_scale(body: s.ConsequenceScaleCreate):
        return svc.scale_view(svc.create_consequence_scale(**body.model_dump()))

    @api.patch("/consequence-scales/{scale_id}", response_model=s.ConsequenceScaleOut, tags=["accountability"])
    async def update_consequence_scale(scale_id: str, body: s.ConsequenceScaleUpdate):
        return svc.scale_view(svc.update_consequence_scale(scale_id, **_changes(body)))

    @api.delete("/consequence-scales/{scale_id}", status_code=204, tags=["accountability"])
    async def delete_consequence_scale(scale_id: str):
        """The risks' consequences on this scale are removed with it."""
        svc.delete_consequence_scale(scale_id)

    @api.get("/non-monetary", tags=["accountability"])
    @figures
    def non_monetary_report(residual: bool = True, unit_id: Optional[str] = None):
        """
        The expected annual amount the organisation would pay to avoid consequences that are not money, by risk
        and by scale, beside the economic expected loss and the total including both. Not money that is lost.
        """
        return svc.non_monetary_report(unit_id, residual)

    # -- controls -----------------------------------------------------------

    @api.get("/controls", response_model=List[s.ControlOut], tags=["controls"])
    async def list_controls(business_unit_id: Optional[str] = None, risk_id: Optional[str] = None):
        return [c.to_dict() for c in svc.list_controls(business_unit_id, risk_id)]

    @api.post("/controls", response_model=s.ControlOut, status_code=201, tags=["controls"])
    async def create_control(body: s.ControlCreate):
        d = body.model_dump()
        return svc.create_control(d.pop("business_unit_id"), d.pop("name"), **d).to_dict()

    @api.get("/methods", tags=["meta"])
    async def list_methods():
        """The assessment methods available (plugins) and their input fields, for building forms."""
        from ..domain import methods as m_
        return [{"key": "quantitative", "label": "Quantitative (frequency and loss distributions)",
                 "version": "1", "description": "Enter the distributions directly.", "fields": []}] + \
            [x.describe() for x in m_.all_methods()]

    @api.get("/outdated-assessments", tags=["risks"])
    async def outdated_assessments():
        """Risks calculated with a method version that was corrected since, with the old and new figures."""
        return svc.outdated_assessments()

    @api.get("/residual-consistency", tags=["decisions"])
    @figures
    def residual_consistency(tolerance: float = 0.25):
        """Risks whose estimate after controls their implemented controls do not explain (only reads)."""
        if not 0 < tolerance <= 10:
            raise HTTPException(422, "tolerance must be above 0.")
        return svc.residual_consistency(tolerance)

    @api.get("/uncounted-controls", tags=["decisions"])
    @figures
    def uncounted_controls():
        """Risks with one estimate and implemented controls whose effect is not in it, or nobody has said (only reads)."""
        return svc.uncounted_controls()

    @api.get("/unproven-effects", tags=["decisions"])
    @figures
    def unproven_effects(unit_id: Optional[str] = None):
        """Implemented controls that AssuranceMesh does not conclude to work: where 0% of their effect counts, and where it
        is in the figures all the same (an override, an estimate entered by hand), with the figures without it (only reads)."""
        return svc.unproven_effects(unit_id)

    @api.post("/risks/{risk_id}/one-estimate", tags=["decisions"])
    async def one_estimate(risk_id: str, body: s.OneEstimate):
        """Says that the risk's one estimate is from before its controls (their effect is built in) or after them."""
        if body.is_from == "before":
            return svc.count_controls(risk_id).to_dict()
        return svc.controls_in_estimate(risk_id, body.reason).to_dict()

    @api.post("/risks/{risk_id}/explain-residual", tags=["decisions"])
    async def explain_residual(risk_id: str, body: s.ResidualExplanation):
        """Why a risk's estimate after controls stands although its implemented controls contradict it."""
        return svc.explain_residual(risk_id, body.reason).to_dict()

    @api.get("/controls/response-times", tags=["decisions"])
    @figures
    def response_times(tolerance: float = 0.25):
        """FAIR-CAM detection and response: the outage hours the controls' times imply, per risk (only reads)."""
        if not 0 < tolerance <= 10:
            raise HTTPException(422, "tolerance must be above 0.")
        return svc.response_times(tolerance)

    @api.get("/lost-control-effects", tags=["decisions"])
    @figures
    def lost_control_effects():
        """Implemented controls whose effect on a risk assessed with a method was lost (from the audit log)."""
        return svc.lost_control_effects()

    @api.post("/controls/{control_id}/lost-effect", response_model=s.RiskOut, tags=["decisions"])
    async def resolve_lost_effect(control_id: str, body: s.LostEffectDecision):
        """Adds the lost effect to the risk, or records that the assessment already includes the control."""
        return svc.risk_view(svc.resolve_lost_effect(control_id, body.risk_id, body.apply))

    @api.post("/risks/{risk_id}/update-method", response_model=s.RiskOut, tags=["risks"])
    async def update_assessment_method(risk_id: str):
        """Recalculates one risk with the current version of its method."""
        return svc.risk_view(svc.update_assessment_method(risk_id))

    @api.get("/significance", tags=["analysis"])
    @figures
    def significance(residual: bool = True, loss: Optional[float] = None, hours: Optional[float] = None):
        """NIS2: expected significant incidents per year (a single incident above the threshold), per risk."""
        return svc.significance_report(residual, loss, hours)

    @api.get("/significance/dora", tags=["analysis"])
    @figures
    def dora_major_incidents(residual: bool = True, perspective: Optional[str] = None):
        """
        DORA: expected major ICT-related incidents per year by the criteria that can be modelled: per risk as
        the financial entity (perspective=entity), or per customer under DORA as their ICT provider (provider).
        """
        return svc.dora_major_incidents(residual, perspective=perspective)

    @api.get("/scenarios/overview", tags=["scenarios"])
    @analysis
    def scenario_overview():
        """Every scenario next to today: total, P99 and which appetites and objectives it breaks."""
        return svc.scenario_overview()

    @api.post("/scenarios/try", tags=["scenarios"])
    @needs("viewer")
    @analysis
    def try_scenario(body: s.ScenarioIn):
        """Evaluates a scenario without saving it."""
        from ..domain.models import Scenario
        d = {k: v for k, v in body.model_dump().items() if v is not None}
        return svc.evaluate_scenario(scenario=Scenario(**{"name": "Unsaved scenario", **d}))

    @api.get("/scenarios", response_model=List[s.ScenarioOut], tags=["scenarios"])
    async def list_scenarios():
        return [x.to_dict() for x in svc.list_scenarios()]

    @api.post("/scenarios", response_model=s.ScenarioOut, status_code=201, tags=["scenarios"])
    async def create_scenario(body: s.ScenarioIn):
        d = {k: v for k, v in body.model_dump().items() if v is not None}
        if not d.get("name"):
            raise HTTPException(422, "name is required")
        return svc.create_scenario(d.pop("name"), **d).to_dict()

    @api.get("/scenarios/{scenario_id}", tags=["scenarios"])
    @analysis
    def evaluate_scenario(scenario_id: str):
        """Today vs the scenario: per risk, the total, appetite and objectives."""
        return svc.evaluate_scenario(scenario_id)

    @api.patch("/scenarios/{scenario_id}", response_model=s.ScenarioOut, tags=["scenarios"])
    async def update_scenario(scenario_id: str, body: s.ScenarioIn):
        return svc.update_scenario(scenario_id, **_changes(body)).to_dict()

    @api.delete("/scenarios/{scenario_id}", status_code=204, tags=["scenarios"])
    async def delete_scenario(scenario_id: str):
        svc.delete_scenario(scenario_id)

    @api.get("/drivers/overview", tags=["drivers"])
    @figures
    def driver_overview():
        """Drivers, the risks they drive and a tornado: total expected loss and P99 at -20% / +20%."""
        return svc.driver_overview()

    @api.post("/drivers/what-if", tags=["drivers"])
    @needs("viewer")
    @analysis
    def driver_what_if(body: s.WhatIf):
        """What setting drivers to these levels would do to the risks, the total, appetite and objectives."""
        return svc.driver_what_if(body.levels)

    @api.get("/drivers", response_model=List[s.DriverOut], tags=["drivers"])
    async def list_drivers():
        return [x.to_dict() for x in svc.list_drivers()]

    @api.post("/drivers", response_model=s.DriverOut, status_code=201, tags=["drivers"])
    async def create_driver(body: s.DriverCreate):
        d = body.model_dump()
        return svc.create_driver(d.pop("name"), **d).to_dict()

    @api.patch("/drivers/{driver_id}", response_model=s.DriverOut, tags=["drivers"])
    async def update_driver(driver_id: str, body: s.DriverUpdate):
        return svc.update_driver(driver_id, **_changes(body)).to_dict()

    @api.delete("/drivers/{driver_id}", status_code=204, tags=["drivers"])
    async def delete_driver(driver_id: str):
        svc.delete_driver(driver_id)

    @api.get("/driver-effects", response_model=List[s.DriverEffectOut], tags=["drivers"])
    async def list_driver_effects(driver_id: Optional[str] = None, risk_id: Optional[str] = None):
        return [x.to_dict() for x in svc.list_driver_effects(driver_id, risk_id)]

    @api.post("/driver-effects", response_model=s.DriverEffectOut, status_code=201, tags=["drivers"])
    async def create_driver_effect(body: s.DriverEffectCreate):
        d = body.model_dump()
        return svc.create_driver_effect(d.pop("driver_id"), d.pop("risk_id"), **d).to_dict()

    @api.patch("/driver-effects/{effect_id}", response_model=s.DriverEffectOut, tags=["drivers"])
    async def update_driver_effect(effect_id: str, body: s.DriverEffectUpdate):
        return svc.update_driver_effect(effect_id, **_changes(body)).to_dict()

    @api.delete("/driver-effects/{effect_id}", status_code=204, tags=["drivers"])
    async def delete_driver_effect(effect_id: str):
        svc.delete_driver_effect(effect_id)

    @api.get("/decisions/controls", tags=["decisions"])
    @analysis
    def control_values(tail: bool = True):
        """What each control is worth: expected loss it removes vs its annualised cost, and its P99 effect."""
        return svc.control_values(tail)

    @api.get("/decisions/best-sets", tags=["decisions"])
    @analysis
    def best_sets(include_insurance: bool = False):
        """The sets of planned controls that no other set beats: the most saved a year at each first-year cost."""
        return svc.best_sets(include_insurance)

    @api.get("/decisions/needed-frequency", tags=["decisions"])
    async def needed_frequency(annual_cost: float, loss: float, effect: float = 1.0):
        """
        How often an event must happen before a yearly cost pays for itself: for a rare and large event, where few
        data say how likely it is. loss: of one event; effect: the share of it the investment removes (0-1).
        """
        return svc.needed_frequency(annual_cost, loss, effect)

    @api.get("/decisions/plan", tags=["decisions"])
    @analysis
    def investment_plan(budget: float, include_in_progress: bool = True, for_appetite: bool = False,
                        include_insurance: bool = False):
        """
        Which planned controls to fund within the budget (first-year cost), and what that changes. for_appetite:
        what is left of the budget goes to bringing the risks within the appetite, even at a net cost.
        include_insurance: the proposed policies can be chosen too, and savings and appetites are net of insurance.
        """
        return svc.investment_plan(budget, include_in_progress, for_appetite=for_appetite,
                                   include_insurance=include_insurance)

    @api.get("/decisions/insurance", tags=["decisions"])
    @analysis
    def insurance_values():
        """Each policy as an alternative to a control: expected recovery vs premium, and its effect on the tail."""
        return svc.insurance_values()

    @api.get("/policies", response_model=List[s.PolicyOut], tags=["insurance"])
    async def list_policies(risk_id: Optional[str] = None, status: Optional[str] = None):
        return [x.to_dict() for x in svc.list_policies(risk_id, status)]

    @api.get("/policies/{policy_id}", response_model=s.PolicyOut, tags=["insurance"])
    async def get_policy(policy_id: str):
        return svc.get_policy(policy_id).to_dict()

    @api.post("/policies", response_model=s.PolicyOut, status_code=201, tags=["insurance"])
    async def create_policy(body: s.PolicyCreate):
        """An insurance policy on some risks; in force, it is in the net figures of every analysis."""
        d = body.model_dump(exclude_unset=True)
        return svc.create_policy(d.pop("name"), d.pop("risk_ids"), **d).to_dict()

    @api.patch("/policies/{policy_id}", response_model=s.PolicyOut, tags=["insurance"])
    async def update_policy(policy_id: str, body: s.PolicyUpdate):
        return svc.update_policy(policy_id, **_changes(body)).to_dict()

    @api.delete("/policies/{policy_id}", status_code=204, tags=["insurance"])
    async def delete_policy(policy_id: str):
        svc.delete_policy(policy_id)

    @api.get("/dependencies", tags=["risks"])
    def dependency_troubles():
        """The controls and suppliers that failed at something, with what each touches; and risks with no control."""
        return svc.dependency_troubles()

    @api.get("/dependencies/items", tags=["risks"])
    def dependency_items(kind: Optional[str] = None):
        """What one can follow the links of: id, kind and name."""
        return svc.dependency_items(kind)

    @api.get("/dependencies/{item_id}", tags=["risks"])
    def dependencies(item_id: str, max_distance: Optional[int] = Query(None, ge=1)):
        """What an item touches and what stands behind it, each with its distance and path. No causes, no figures."""
        return svc.dependencies(item_id, max_distance)

    def _acceptance(acceptance_id: str) -> Dict[str, Any]:
        found = svc.get_acceptance(acceptance_id)
        return next(a for a in svc.list_acceptances(risk_id=found.risk_id) if a["id"] == acceptance_id)

    @api.get("/acceptances", response_model=List[s.AcceptanceOut], tags=["risks"])
    def list_acceptances(risk_id: Optional[str] = None, status: Optional[str] = None):
        """Who has accepted which risks, and whether each acceptance still holds."""
        return svc.list_acceptances(risk_id, status)

    @api.get("/acceptances/reviews", tags=["risks"])
    def acceptance_reviews():
        """What someone must decide on: acceptances that expired or were outgrown, and risks to accept without one."""
        return svc.acceptance_reviews()

    @api.get("/acceptances/{acceptance_id}", response_model=s.AcceptanceOut, tags=["risks"])
    def get_acceptance(acceptance_id: str):
        return _acceptance(acceptance_id)

    @api.post("/acceptances", response_model=s.AcceptanceOut, status_code=201, tags=["risks"])
    def create_acceptance(body: s.AcceptanceCreate):
        """Records a decision someone made; the risk's expected loss is kept with it. No figure changes."""
        d = body.model_dump(exclude_unset=True)
        return _acceptance(svc.create_acceptance(d.pop("risk_id"), d.pop("justification"), **d).id)

    @api.patch("/acceptances/{acceptance_id}", response_model=s.AcceptanceOut, tags=["risks"])
    def update_acceptance(acceptance_id: str, body: s.AcceptanceUpdate):
        return _acceptance(svc.update_acceptance(acceptance_id, **_changes(body)).id)

    @api.delete("/acceptances/{acceptance_id}", status_code=204, tags=["risks"])
    def delete_acceptance(acceptance_id: str):
        svc.delete_acceptance(acceptance_id)

    def _decision(decision_id: str) -> Dict[str, Any]:
        svc.get_decision(decision_id)
        return next(d for d in svc.list_decisions() if d["id"] == decision_id)

    @api.get("/decision-log", response_model=List[s.DecisionOut], tags=["decisions"])
    def list_decisions(status: Optional[str] = None, risk_id: Optional[str] = None):
        """What is to be decided and what was, with whether it still stands on the figures it was based on."""
        return svc.list_decisions(status, risk_id)

    @api.get("/decision-log/reviews", response_model=List[s.DecisionOut], tags=["decisions"])
    def decision_reviews():
        """The decisions someone must look at: overdue, or taken on something that has changed since."""
        return svc.decision_reviews()

    @api.get("/decision-log/{decision_id}", response_model=s.DecisionOut, tags=["decisions"])
    def get_decision(decision_id: str):
        return _decision(decision_id)

    @api.post("/decision-log", response_model=s.DecisionOut, status_code=201, tags=["decisions"])
    def create_decision(body: s.DecisionCreate):
        """Something to decide, with its options, assumptions and early signals. No figure changes."""
        d = body.model_dump(exclude_unset=True)
        return _decision(svc.create_decision(d.pop("name"), **d).id)

    @api.patch("/decision-log/{decision_id}", response_model=s.DecisionOut, tags=["decisions"])
    def update_decision(decision_id: str, body: s.DecisionUpdate):
        return _decision(svc.update_decision(decision_id, **_changes(body)).id)

    @api.post("/decision-log/{decision_id}/decide", response_model=s.DecisionOut, tags=["decisions"])
    def decide_decision(decision_id: str, body: s.DecisionDecide):
        """Records what somebody decided; the figures it is based on are kept with it, and it is locked."""
        return _decision(svc.decide_decision(decision_id, **body.model_dump(exclude_unset=True)).id)

    @api.post("/decision-log/{decision_id}/review", response_model=s.DecisionOut, tags=["decisions"])
    def review_decision(decision_id: str, body: s.DecisionReview):
        """A look back: it stands until the next date, or it is to be decided again."""
        return _decision(svc.review_decision(decision_id, **body.model_dump(exclude_unset=True)).id)

    @api.delete("/decision-log/{decision_id}", status_code=204, tags=["decisions"])
    def delete_decision(decision_id: str):
        svc.delete_decision(decision_id)

    @api.post("/controls/{control_id}/implement", response_model=s.ControlOut, tags=["decisions"])
    async def implement_control(control_id: str):
        """Marks the control implemented and builds its effect into its risks' residual estimates (0% of it while
        AssuranceMesh does not conclude that the control works)."""
        return svc.implement_control(control_id).to_dict()

    @api.put("/controls/{control_id}/assurance-override", response_model=s.ControlOut, tags=["decisions"])
    async def set_assurance_override(control_id: str, body: s.AssuranceOverride):
        """Lets the effect of a control that is not concluded effective count until a day, with a reason. Not for one
        that is concluded ineffective."""
        return svc.set_assurance_override(control_id, body.reason, body.expires).to_dict()

    @api.delete("/controls/{control_id}/assurance-override", response_model=s.ControlOut, tags=["decisions"])
    async def withdraw_assurance_override(control_id: str):
        """Ends the override: the effect counts 0% again."""
        return svc.withdraw_assurance_override(control_id).to_dict()

    @api.get("/controls/{control_id}", response_model=s.ControlOut, tags=["controls"])
    async def get_control(control_id: str):
        return svc.get_control(control_id).to_dict()

    @api.patch("/controls/{control_id}", response_model=s.ControlOut, tags=["controls"])
    async def update_control(control_id: str, body: s.ControlUpdate):
        return svc.update_control(control_id, **_changes(body)).to_dict()

    @api.delete("/controls/{control_id}", status_code=204, tags=["controls"])
    async def delete_control(control_id: str):
        svc.delete_control(control_id)

    # -- risk events --------------------------------------------------------

    @api.get("/risk-events", response_model=List[s.RiskEventOut], tags=["events"])
    async def list_risk_events(risk_id: Optional[str] = None, business_unit_id: Optional[str] = None):
        return [e.to_dict() for e in svc.list_risk_events(risk_id, business_unit_id)]

    @api.post("/risk-events", response_model=s.RiskEventOut, status_code=201, tags=["events"])
    async def create_risk_event(body: s.RiskEventCreate):
        d = body.model_dump()
        return svc.create_risk_event(d.pop("risk_id"), d.pop("name"), d.pop("date"), **d).to_dict()

    @api.patch("/risk-events/{event_id}", response_model=s.RiskEventOut, tags=["events"])
    async def update_risk_event(event_id: str, body: s.RiskEventUpdate):
        return svc.update_risk_event(event_id, **_changes(body)).to_dict()

    @api.delete("/risk-events/{event_id}", status_code=204, tags=["events"])
    async def delete_risk_event(event_id: str):
        svc.delete_risk_event(event_id)

    # -- control events -----------------------------------------------------

    @api.get("/control-events", response_model=List[s.ControlEventOut], tags=["events"])
    async def list_control_events(control_id: Optional[str] = None, business_unit_id: Optional[str] = None,
                                  status: Optional[str] = None):
        return [e.to_dict() for e in svc.list_control_events(control_id, business_unit_id, status)]

    @api.post("/control-events", response_model=s.ControlEventOut, status_code=201, tags=["events"])
    async def create_control_event(body: s.ControlEventCreate):
        d = body.model_dump()
        return svc.create_control_event(d.pop("control_id"), d.pop("date"), **d).to_dict()

    @api.patch("/control-events/{event_id}", response_model=s.ControlEventOut, tags=["events"])
    async def update_control_event(event_id: str, body: s.ControlEventUpdate):
        return svc.update_control_event(event_id, **_changes(body)).to_dict()

    @api.delete("/control-events/{event_id}", status_code=204, tags=["events"])
    async def delete_control_event(event_id: str):
        svc.delete_control_event(event_id)

    # -- audit log ----------------------------------------------------------

    @api.get("/audit-log", response_model=List[s.AuditEntryOut], tags=["audit"])
    async def audit_log(limit: int = 1000, entity_type: Optional[str] = None, action: Optional[str] = None,
                        entity_id: Optional[str] = None, user: Optional[str] = None,
                        since: Optional[str] = None, until: Optional[str] = None):
        """Newest first. `user`: part of the name; `since` and `until`: days (UTC), both included."""
        return [a.to_dict() for a in svc.list_audit(limit, entity_type, action, entity_id, user, since, until)]

    @api.get("/audit-log/verify", tags=["audit"])
    @figures
    def verify_audit(check_data: bool = True):
        """
        Checks the hash chain and that stored data matches the last audited state. `ok`: nothing is wrong;
        `proven`: it was also shown that nothing is missing (see `coverage_warnings` and `anchor_warnings`).
        """
        return svc.verify_audit(check_data)

    # -- analysis -----------------------------------------------------------

    @api.get("/dashboard", tags=["analysis"])
    @figures
    def dashboard():
        return svc.dashboard_summary()

    @api.get("/analysis/calculation", tags=["analysis"])
    @figures
    def calculation(unit_id: Optional[str] = None):
        """
        How much is calculated: "interactive" (pages one clicks through) and "reports", each
        "exact" (fast; risks added up as if independent) or "full" (their dependence counts),
        "dependence": what makes the risks depend on each other, or null, and "full": how a full
        calculation is done here ({"engine", "vary_drivers", "note"}: exact with the drivers'
        variation where only drivers make the risks depend on each other, else Monte Carlo).
        """
        engine, note, vary = svc.engine_for("interactive", unit_id, full=True)
        return {**svc.calculation, "dependence": svc.dependence(unit_id),
                "full": {"engine": engine, "vary_drivers": vary, "note": note}, "prepare": preparer is not None}

    @api.get("/analysis/copula", tags=["analysis"])
    def get_copula():
        """
        How correlated risks' bad years are joined in the calculations: "gaussian" (the default) or "t"
        with its degrees of freedom, and tail_stress (0-1: in 10% of the years every correlation moves
        that far towards 1). From analysis.copula in the configuration until changed here.
        """
        return svc.copula_info()

    @api.put("/analysis/copula", tags=["analysis"])
    @needs("admin")
    def put_copula(body: s.CopulaIn):
        """
        Chooses the copula for this workspace's calculations until the server restarts (the
        configuration's analysis.copula is the lasting choice). Stored runs keep theirs: a run with
        another copula is never reused, and closed periods keep their figures.
        """
        return svc.set_copula(body.copula, body.degrees_of_freedom, body.tail_stress)

    @api.post("/analysis/prepare", tags=["analysis"], status_code=202)
    @needs("viewer")
    async def prepare_now():
        """
        Calculates the full figures (pages with dependence, customer reports) in the background now,
        so they are ready when asked for; the server also does it after changes. Nothing is stored.
        "preparing": false when it is switched off ([analysis] prepare = false).
        """
        if preparer:
            preparer.soon(current_ws.get(), 0.0)
        return {"preparing": preparer is not None}

    @api.post("/simulations", tags=["analysis"])
    @needs("viewer")
    @analysis
    def simulate(body: s.SimulationRequest):
        """One report (residual or inherent). Stored as a run; reused while the data is unchanged."""
        d = body.model_dump()
        report = svc.run_analysis(mode="single", engine=d["engine"], n_trials=d["n_trials"], seed=d["seed"],
                                  residual=d["residual"], unit_id=d["unit_id"], use_cache=d["cache"],
                                  label=d["label"], vary_drivers=d["vary_drivers"])
        if d["request"]:
            report["request"] = svc.record_analysis_request(report["run"]["id"], d["request"])
        return report

    @api.post("/simulations/compare", tags=["analysis"])
    @needs("viewer")
    @analysis
    def compare(n_trials: int = 50_000, seed: int = 42, unit_id: Optional[str] = None,
                      engine: str = "analytic", cache: bool = True, label: Optional[str] = None,
                      vary_drivers: bool = False):
        """
        Inherent vs residual. Stored as a run; reused while the data is unchanged. vary_drivers
        (analytic): the drivers' variation from year to year counts, without simulation.
        """
        if not 100 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 100 and 1,000,000.")
        return svc.run_analysis(mode="compare", engine=engine, n_trials=n_trials, seed=seed, unit_id=unit_id,
                                use_cache=cache, label=label, vary_drivers=vary_drivers)

    @api.post("/simulations/tail", tags=["analysis"])
    @needs("viewer")
    @analysis
    def tail_contributions(n_trials: int = 100_000, seed: int = 42, residual: bool = True,
                           unit_id: Optional[str] = None, level: float = 99, engine: str = "auto"):
        """
        Which risks, units and categories cause the bad years: TVaR at `level` split over the
        risks (Euler allocation). Not stored as a run. `engine`: auto (exact where the risks are
        independent, else Monte Carlo with standard errors), analytic, independent (exact, leaving
        correlations and the drivers' variation out) or monte_carlo.
        """
        if not 100 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 100 and 1,000,000.")
        return svc.tail_contributions(n_trials, seed, residual, unit_id, level, engine)

    @api.post("/simulations/sensitivity", tags=["analysis"])
    @needs("viewer")
    @analysis
    def input_sensitivity(swing: float = 0.2, unit_id: Optional[str] = None):
        """
        Which estimates the total depends on most: every risk's frequency and loss per event moved
        `swing` down and up (0.2: ±20%), one at a time, after controls, with the total's mean, P80,
        P99 and the appetites worked out again exactly (the risks as independent). Not stored.
        """
        return svc.input_sensitivity(swing, unit_id)

    @api.post("/simulations/value-of-information", tags=["analysis"])
    @needs("viewer")
    @analysis
    def value_of_information(effect_factor: float = 2.0, remaining: float = 0.5):
        """
        Which estimate is worth improving because it could change a choice: per planned control whether it pays for
        itself on average over what the estimates allow and the chance that this is wrong, and per estimate what it
        is worth a year to know it (`worth_knowing`), or to leave only `remaining` of its uncertainty
        (`worth_improving`), and where the choice turns. `effect_factor`: how uncertain the controls' effects are.
        Not stored.
        """
        return svc.value_of_information(effect_factor, remaining)

    @api.post("/simulations/reverse-stress", tags=["analysis"])
    @needs("viewer")
    @analysis
    def reverse_stress_test(limit: Optional[float] = None, chance: Optional[float] = None, unit_id: Optional[str] = None):
        """
        What breaks a limit: how often a year costs `limit` or more, which risks reach it together, and how many times
        larger the losses must be before it happens in more than `chance` of the years. Without a limit: from the
        organisation's (or unit's) appetite. After controls, before insurance. Not stored.
        """
        return svc.reverse_stress_test(limit, chance, unit_id)

    @api.post("/common-causes", tags=["analysis"])
    @needs("viewer")
    @analysis
    def common_causes(body: s.CausesIn):
        """
        The drivers and their risks as a Bayesian network: how often several risks happen in the same year, and how likely
        each is given the risks and the drivers' years that are known. Not stored.
        """
        return svc.common_causes(body.happened, body.not_happened, body.bad_years, body.good_years)

    @api.get("/weak-links", tags=["analysis"])
    @figures
    def weak_links():
        """
        What each supplier, subcontractor and asset takes down when it fails, the pairs that only do so together, and the
        places most ways to a customer pass through. Counted through the registered links.
        """
        return svc.weak_links()

    @api.get("/late-vulnerabilities", tags=["analysis"])
    @figures
    def late_vulnerabilities(days: int = 30, limit: int = 100):
        """
        The open vulnerabilities that will probably not be fixed within `days`, by a logistic regression on your own scans.
        Only when it has done better on your own past than the share late at each severity (`better`). Not stored.
        """
        return svc.late_vulnerabilities(days, limit)

    @api.post("/expert-weights", tags=["analysis"])
    @needs("viewer")
    async def expert_weights(request: Request, filename: str = "experts.csv"):
        """
        Weighs experts by how their ranges held on questions with a known answer (Cooke's classical model). The request
        body: a CSV or .xlsx with expert, question, low, middle, high, answer and scale. Not stored.
        """
        content = await _upload(request)
        return await run_in_threadpool(svc.expert_weights, content, filename)

    @api.post("/model-card", tags=["analysis"])
    @needs("viewer")
    @analysis
    def model_card(unit_id: Optional[str] = None, run_id: Optional[str] = None, checks: bool = False):
        """
        What the figures (of a unit, or of an analysis run) rest on, how far they are checked, and the
        conditions for using them; `markdown` is the card as a document. checks: also the dependence
        bounds and the ranges from the uncertainty of the estimates (slower). Not stored.
        """
        return svc.model_card(unit_id, run_id, checks)

    @api.post("/simulations/uncertainty", tags=["analysis"])
    @needs("viewer")
    @analysis
    def input_uncertainty(draws: int = 100, seed: int = 42, unit_id: Optional[str] = None,
                          common: Optional[float] = None, shared: Optional[float] = None):
        """
        The figures as ranges from the uncertainty of the estimates: each risk's frequency and loss
        factors (its own `estimate_uncertainty`, an interval from calibration with incidents, or its
        `estimate_source`) drawn `draws` times, each draw exact. The errors are partly shared: `common`
        by all estimates (default 0.25), `shared` by those of the same `estimate_basis` (default 0.5).
        Not stored.
        """
        return svc.input_uncertainty(draws, seed, unit_id, common=common, shared=shared)

    @api.post("/simulations/bounds", tags=["analysis"])
    @needs("viewer")
    @analysis
    def dependence_bounds(n_trials: int = 50_000, seeds: int = 5, residual: bool = True,
                          unit_id: Optional[str] = None):
        """
        The total's P99 and TVaR with independent risks, as modelled and with full correlation
        (every risk's bad year in the same year), the TVaR/P99 ratio as a sign of a heavy tail, and
        how steady the simulation is across `seeds` seeds (1, 2, ...). Not stored as a run.
        """
        if not 1 <= seeds <= 20:
            raise ValidationError("seeds must be between 1 and 20.")
        return svc.dependence_bounds(residual, unit_id, n_trials, range(1, seeds + 1))

    @api.get("/heatmap", tags=["analysis"])
    @figures
    def heatmap(residual: bool = True, unit_id: Optional[str] = None, tail_level: Optional[float] = None,
                n_trials: int = 50_000, seed: int = 42, tail_engine: str = "auto"):
        """
        The quantitative heat map: each risk by expected events a year and loss per event (log
        scales), and the lines of equal expected annual loss that cross the axes' ranges. With
        `tail_level` (e.g. 99) also each risk's contribution to the total's CVaR at that level, from
        `n_trials` simulated years, for the tail version (contribution against events a year).
        """
        if tail_level is not None and not 100 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 100 and 1,000,000.")
        return svc.heatmap(residual, unit_id, tail_level, n_trials, seed, tail_engine)

    @api.get("/risks/{risk_id}/curves", tags=["analysis"])
    @figures
    def risk_curves(risk_id: str, residual: bool = True, event_id: Optional[str] = None):
        """
        The loss curve of a risk (or one of its events): the cumulative distribution of the annual loss,
        the density of one event's loss, the chance of 0, 1, 2 ... events, and the expected annual loss,
        VaR and CVaR. Exact (no simulation).
        """
        return svc.risk_curves(risk_id, residual, event_id)

    @api.post("/impact/preview", tags=["analysis"])
    @figures
    def impact_preview(body: s.ImpactPreview):
        """
        The loss of one event as an estimate gives it, while it is entered: the density, the mean and
        P50, P80, P90 and P99. For an estimate from two percentiles (`lognorm_percentiles`, e.g. P50
        and P80) the mean and P99 come from the curve through them: two points cannot confirm the
        tail. Nothing is stored.
        """
        return svc.impact_preview(body.impact)

    @api.get("/curves", tags=["analysis"])
    @figures
    def total_curves(residual: bool = True, unit_id: Optional[str] = None):
        """
        The loss curve of all risks (or those under `unit_id`) added up as independent, with a lognormal
        and a gamma of the same mean and variance. Correlations and drivers are left out.
        """
        return svc.total_curves(residual, unit_id)

    # -- run register ---------------------------------------------------------

    @api.get("/runs", tags=["analysis"])
    @figures
    def list_runs(limit: int = 100):
        """Stored analysis runs, newest first, without reports; `stale` = data changed since."""
        return svc.list_runs(limit)

    @api.get("/runs/{run_id}", tags=["analysis"])
    async def get_run(run_id: str):
        return svc.get_run(run_id)

    @api.patch("/runs/{run_id}", tags=["analysis"])
    async def label_run(run_id: str, body: s.RunLabel):
        return svc.run_meta(svc.label_run(run_id, body.label))

    @analysis
    def _reproduce_ordinary(run_id: str):
        return svc.reproduce_run(run_id)

    @api.post("/runs/{run_id}/reproduce", tags=["analysis"])
    @needs("viewer")
    async def reproduce_run(run_id: str, request: Request):
        """
        Recalculates the run and checks that the result is identical. A closing run (engine
        "closing") is as heavy as preparing a closing, so it needs an administrator and is
        calculated in the background: the answer is 202, and `GET .../reproduction` has the
        result. If it cannot be recalculated, the answer says why at once (200).
        """
        # decided by the stored run, not by the URL or what the client says
        if not svc.is_closing_run(run_id):
            return await _reproduce_ordinary(run_id)
        if auth_on:
            svc.require_role(getattr(request.state, "user", None), "admin")
        impossible = svc.reproduction_impossible(run_id)
        if impossible is not None:
            return impossible
        svc.refuse_if_closing_is_busy()
        target = workspaces.service(current_ws.get())
        closings.start(lambda: _job(target, target.begin_reproduction(run_id),
                                    lambda token: target.run_reproduction_job(token, run_id, stopping.is_set)))
        return JSONResponse(status_code=202, content=svc.reproduction_status(run_id))

    @api.get("/runs/{run_id}/reproduction", tags=["analysis"])
    async def reproduction(run_id: str):
        """
        The latest reproduction of a closing run: `state` is running, done, failed, interrupted or
        none. It is kept only until the next preparation or reproduction.
        """
        return svc.reproduction_status(run_id)

    # -- periods and reports ------------------------------------------------

    @api.get("/periods", tags=["reports"])
    async def list_periods():
        """
        With the method of each closed period, the uncertain figures accepted in it, and how many
        of its figures are uncertain (null: not known, because of its method).
        """
        details = svc.period_details()
        none = {"method": None, "accepted": [], "uncertain_count": None}
        return [{**p.to_dict(), **details.get(p.key, none)} for p in svc.list_periods()]

    @api.post("/periods/{key}/prepare", status_code=202, tags=["reports"])
    @needs("admin")
    async def prepare_period(key: str):
        """
        Starts calculating the figures for closing a period (admin). Answers at once: follow
        it with `GET .../preparation`. Does nothing if they are ready. The figures depend on the
        data, not on the period, so one preparation can be used for several periods.
        """
        svc.check_period_can_close(key)
        if svc.closing_run() is None:
            svc.refuse_if_closing_is_busy()
            target = workspaces.service(current_ws.get())  # it goes on after the request
            closings.start(lambda: _job(target, target.begin_closing(),
                                        lambda token: target.run_closing_job(token, stopping.is_set)))
        return svc.closing_status()

    def _job(target: RiskService, token: Optional[str], run: Callable[[str], Any]):
        """The work of a registered job, and what to do if it is never begun (see HeavyWork.start)."""
        if token is None:  # another process has just finished it
            return (lambda: None), (lambda: None)

        def work() -> None:
            try:
                run(token)
            except DomainError as e:  # kept in the job, where the status shows it
                log.info("The closing calculation ended: %s", e)
            except Exception:
                log.exception("The closing calculation failed")
        return work, lambda: target.abandon_closing_job(token, "The server was stopped.")

    @api.get("/periods/{key}/preparation", tags=["reports"])
    @figures
    def period_preparation(key: str):
        """
        Whether the period can be closed now: `state` is ready, running, failed, interrupted or
        missing. `uncertain` lists figures that must be accepted, `also_uncertain` the others, and
        `busy` is true while a closing calculation of any kind is running.
        """
        return svc.closing_status()

    @api.post("/periods/{key}/close", tags=["reports"])
    @needs("admin")
    async def close_period(key: str, body: s.PeriodClose):
        """
        Freezes the period's figures (admin), from a prepared calculation that fits the current
        data (otherwise 409: prepare it first). Uncertain figures must be accepted, all of them
        and with a reason (otherwise 409). Anchors the audit chain if configured.
        """
        accept = body.accept.model_dump() if body.accept else None
        return svc.close_period(key, body.note, accept, prepare=False).to_dict()

    @api.post("/periods/{key}/reopen", tags=["reports"])
    @needs("admin")
    async def reopen_period(key: str, body: s.PeriodReopen):
        """Opens a closed period with the reason why; its figures are kept as an earlier version."""
        return svc.reopen_period(key, body.reason).to_dict()

    @api.get("/periods/{key}/model-card", tags=["reports"])
    async def period_model_card(key: str):
        """The model card kept with a closed period: what its figures rested on and the conditions for using
        them, as they were at closing; `markdown` is the card as a document."""
        return svc.period_model_card(key)

    @api.get("/dashboard/role", tags=["reports"])
    @figures
    def role_dashboard(view: str = "management", person_id: Optional[str] = None, as_of: Optional[str] = None):
        """What one role looks at first: view management, risk_manager or owner (with person_id); cards and
        tables (docs/ROLE_DASHBOARD.md)."""
        return svc.role_dashboard(view, person_id, as_of)

    @api.get("/reports/management", tags=["reports"])
    @figures
    def management_report(unit_id: Optional[str] = None, language: str = "en", format: str = "json"):
        """The report for management and the board (docs/MANAGEMENT_REPORT.md): `format` json (the figures and
        the summary), docx (Word) or pptx (PowerPoint); `language` en or da; `unit_id` for one unit."""
        if format == "json":
            return svc.management_report(unit_id, language)
        kinds = {"docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                          svc.management_report_docx),
                 "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation",
                          svc.management_report_pptx)}
        if format not in kinds:
            raise ValidationError("format must be json, docx or pptx.")
        media, make = kinds[format]
        return Response(make(unit_id, language), media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{_demo_prefix()}riskmesh-report.{format}"'})

    @api.get("/register", tags=["reports"])
    @figures
    def risk_register(unit_id: Optional[str] = None, risk_id: Optional[List[str]] = Query(None),
                      language: str = "en", format: str = "json", danish_excel: bool = False):
        """The risk register for reading (docs/RISK_REGISTER.md), every figure from one stored run: `format` json,
        csv (the same figures, for a reporting tool; `danish_excel=true`
        separates with ; and writes 1234,5 for a Danish Excel) or xlsx (`language` en or da); `unit_id` for one unit and those
        below it; `risk_id`, repeated, for chosen risks. Each file is recorded in the audit log."""
        if format == "json":
            return svc.risk_register(unit_id, risk_id)
        media = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                 "csv": "text/csv; charset=utf-8"}
        if format not in media:
            raise ValidationError("format must be json, csv or xlsx.")
        return Response(svc.export_register(format, unit_id, risk_id, language, danish_excel), media_type=media[format], headers={
            "Content-Disposition": f'attachment; filename="{_demo_prefix()}riskmesh-register.{format}"'})

    @api.get("/periods/{key}/facts", tags=["reports"])
    async def period_facts(key: str, level: Optional[str] = None):
        """Each with `uncertain`: for each simulated figure true, false or null (not known)."""
        return svc.facts_with_certainty(key, level)

    @api.get("/reports/facts.csv", tags=["reports"])
    async def facts_csv(danish_excel: bool = False):
        """All frozen period figures as CSV, for Power BI and other tools. `danish_excel=true` separates with ; and
        writes 1234,5, so that it opens in columns in a Danish Excel."""
        from ..services.reporting import facts_to_csv
        facts = svc.period_facts()
        return Response(facts_to_csv(facts, svc.period_details(), svc.facts_certainty(facts), svc.demo_notice(),
                                     svc.sandbox_notice(), svc.currency_code, danish_excel), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{_demo_prefix()}riskmesh-period-facts.csv"'})

    # -- sandboxes: temporary analyses of the workspace (docs/SANDBOXES.md) ----------------------

    def _role(request: Request) -> Optional[str]:
        user = getattr(request.state, "user", None)
        return user.role if user is not None else None

    def _here() -> Settings:
        return workspaces.settings_for(workspaces.split(current_ws.get())[0])

    @api.get("/sandboxes", tags=["sandboxes"])
    async def list_sandboxes(include_deleted: bool = False):
        """The workspace's sandboxes, with their state (active, expired, archived or deleted)."""
        return [svc.sandbox_view(r) for r in svc.list_sandboxes(include_deleted)]

    @api.post("/sandboxes", status_code=201, tags=["sandboxes"])
    async def create_sandbox(body: s.SandboxCreate):
        """
        A new sandbox: empty, a copy of everything, or of chosen units. Reach it with the header
        X-Workspace: <workspace>~<slug>.
        """
        record = sandboxes.create_sandbox(svc, _here(), body.title, body.expires_on, body.purpose, body.source,
                                          body.unit_ids)
        return {**svc.sandbox_view(record), "workspace": f"{current_ws.get()}~{record.slug}"}

    @api.get("/sandboxes/{slug}", tags=["sandboxes"])
    async def get_sandbox(slug: str):
        return svc.sandbox_view(svc.get_sandbox(slug))

    @api.patch("/sandboxes/{slug}", tags=["sandboxes"])
    async def extend_sandbox(slug: str, body: s.SandboxUpdate, request: Request):
        """A new expiry date (its owner or an administrator)."""
        return svc.sandbox_view(sandboxes.extend_sandbox(svc, _here(), slug, body.expires_on, _role(request)))

    @api.post("/sandboxes/{slug}/archive", tags=["sandboxes"])
    async def archive_sandbox(slug: str, request: Request):
        """Read-only for good; the data is kept (its owner or an administrator)."""
        return svc.sandbox_view(sandboxes.archive_sandbox(svc, _here(), slug, _role(request)))

    @api.delete("/sandboxes/{slug}", tags=["sandboxes"])
    async def delete_sandbox(slug: str, request: Request):
        """
        Deletes the sandbox's data for good (its owner or an administrator). The register keeps who
        and when, and the SHA-256 of its last full export.
        """
        address = f"{current_ws.get()}~{slug}"
        record, error = sandboxes.delete_sandbox(svc, _here(), slug, _role(request),
                                                 close=lambda: workspaces.forget(address))
        if error:
            log.error("The file of deleted sandbox %s could not be removed: %s", address, error)
        return {**svc.sandbox_view(record), "file_removed": error is None}

    @api.post("/sandboxes/{slug}/promote/preview", tags=["sandboxes"])
    async def promotion_preview(slug: str, body: s.PromotionRequest):
        """
        What moving chosen results of the sandbox to this workspace would do: new, update, unchanged or
        conflict for each, and what they refer to that is missing here. Nothing is changed.
        """
        return svc.promotion_preview(_sandbox(slug), body.ids, body.mapping, body.as_new)

    @api.post("/sandboxes/{slug}/promote", tags=["sandboxes"])
    async def promote(slug: str, body: s.PromotionApply):
        """Moves them as previewed, in one change recorded with the sandbox as its source."""
        return svc.promote_from(_sandbox(slug), body.ids, body.preview_hash, body.mapping, body.as_new)

    def _sandbox(slug: str) -> RiskService:
        address = f"{current_ws.get()}~{slug}"
        if address not in workspaces:
            raise NotFoundError(f"Sandbox '{slug}' not found.")
        return workspaces.service(address)

    @api.get("/sandbox", tags=["sandboxes"])
    async def sandbox_info():
        """In a sandbox, what it is: clients show `notice` on every page. Elsewhere sandbox is false."""
        info = svc.sandbox_info()
        return {"sandbox": info is not None, "state": svc.sandbox_state(), "notice": svc.sandbox_notice(),
                "info": {k: v for k, v in info.to_dict().items() if k != "origins"} if info else None}

    @api.get("/currency", tags=["meta"])
    async def currency():
        """
        The currency every amount is in, with the impact bands and the NIS2 threshold in it. `source`:
        "workspace" when the workspace has its own setting, "configuration" while it uses the defaults.
        """
        return svc.currency()

    @api.get("/demo", tags=["meta"])
    async def demo_info():
        """Whether the data is an invented example: clients show `notice` on every page."""
        info = svc.dataset_info()
        return {"demo": svc.is_demo, "notice": svc.demo_notice(), "dataset": info.to_dict() if info else None}

    @api.get("/demo/tour", tags=["meta"])
    @figures
    def demo_tour():
        """The guided tour of the demo data: what to look at, and where (empty for real data)."""
        return svc.demo_tour()

    @api.get("/reports/trend", tags=["reports"])
    async def trend(metric: str = "eal_residual", level: str = "total", entity_id: Optional[str] = None,
                    period_type: Optional[str] = None, structure: str = "reported"):
        """structure=current shows a unit's earlier periods on today's organisation."""
        return svc.trend(metric, level, entity_id, period_type, structure)

    @api.get("/reports/compare", tags=["reports"])
    async def compare_periods(a: str, b: str):
        return svc.compare_periods(a, b)

    @api.get("/reports/transitions", tags=["reports"])
    async def transitions(a: Optional[str] = None, b: Optional[str] = None, period_type: Optional[str] = None,
                          basis: str = "residual"):
        """How the risks moved between the levels of the 5x5 heat map: two closed periods, or every
        consecutive pair of one period type (year, quarter, month), added up."""
        return svc.transitions(a, b, period_type, basis)

    @api.get("/reports/backtest", tags=["reports"])
    async def backtest(period: str):
        """A closed period's forecast (after controls) tested against the incidents of the year after it."""
        return svc.backtest(period)

    # -- audit anchors ----------------------------------------------------------

    @api.get("/audit-log/anchors", tags=["audit"])
    async def list_anchors():
        return [a.to_dict() for a in svc.list_anchors()]

    @api.post("/audit-log/anchor", status_code=201, tags=["audit"])
    @needs("admin")
    async def create_anchor(body: s.AnchorCreate):
        """Signs and/or time-stamps the current chain head (admin)."""
        return svc.create_anchor(body.reason).to_dict()

    # -- import / export ----------------------------------------------------

    @api.get("/export", tags=["data"])
    @figures
    def export_data():
        return svc.export_data()

    @api.get("/export.xlsx", tags=["data"])
    @figures
    def export_excel():
        """All data as an Excel workbook (also the template: edit it and upload it again)."""
        from datetime import date as _date
        return Response(svc.export_excel(),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition":
                                 f'attachment; filename="{_demo_prefix()}riskmesh-{_date.today().isoformat()}.xlsx"'})

    @api.post("/import.xlsx", tags=["data"])
    async def import_excel(request: Request, replace: bool = False, dry_run: bool = False):
        """
        Upload a workbook (the request body is the .xlsx file). dry_run=true only checks it and
        returns what would change. replace=true deletes stored rows that are missing from a sheet.
        """
        _may_replace(request, replace)
        content = await request.body()
        if not content:
            raise ValidationError("Send the .xlsx file as the request body.")
        import hashlib
        svc.source = f"excel:sha256:{hashlib.sha256(content).hexdigest()}"
        return svc.import_excel(content, replace=replace, dry_run=dry_run)

    @api.post("/import", tags=["data"], openapi_extra={"requestBody": {
        "required": True, "content": {"application/json": {"schema": {"type": "object"}}}}})
    async def import_data(request: Request, replace: bool = True):
        """Imports an export. The file is only received once the user is known to be allowed to."""
        _may_replace(request, replace)
        data = jsonfile.loads_object(await request.body(), "The request body")
        # the audit log records exactly which content was imported
        svc.source = f"import:sha256:{audit.sha256(data)}"
        return {"imported": svc.import_data(data, replace=replace)}

    # -- KRIs and findings -------------------------------------------------------------

    async def _upload(request: Request) -> bytes:
        content = await request.body()
        if not content:
            raise ValidationError("Send the file as the request body.")
        return content

    @api.get("/kris/overview", tags=["kris"])
    @figures
    def kri_overview(as_of: Optional[str] = None, months: int = 12):
        """Every KRI now and month by month back, its status, and the driver levels the KRIs suggest."""
        return svc.kri_overview(as_of, months)

    @api.get("/time-to-close", tags=["kris"])
    @figures
    def time_to_close(kind: str = "vulnerabilities", days: List[float] = Query([14, 30, 90])):
        """
        The share of the vulnerabilities (or kind=findings) closed within some days, by severity, with those still open
        counted (Kaplan-Meier). `said`: the result in sentences. Not stored.
        """
        return svc.time_to_close(kind, days)

    @api.get("/kris/unusual-months", tags=["kris"])
    @figures
    def unusual_kri_months(as_of: Optional[str] = None):
        """The months where the KRIs together were unlike the others (an isolation forest). Not stored."""
        return svc.unusual_kri_months(as_of)

    @api.get("/kris/{kri_id}/outlook", tags=["kris"])
    @figures
    def kri_outlook(kri_id: str, as_of: Optional[str] = None):
        """
        A KRI's trend (linear regression), its forecast by the method that has been closest on its own past, how each
        method did, and whether incidents follow it (Poisson regression). `said`: the result in sentences. Not stored.
        """
        return svc.kri_outlook(kri_id, as_of)

    @api.get("/kris", tags=["kris"])
    async def list_kris():
        return [x.to_dict() for x in svc.list_kris()]

    @api.post("/kris", status_code=201, tags=["kris"])
    async def create_kri(body: s.KriCreate):
        d = body.model_dump()
        return svc.create_kri(d.pop("name"), d.pop("metric"), **d).to_dict()

    @api.patch("/kris/{kri_id}", tags=["kris"])
    async def update_kri(kri_id: str, body: s.KriUpdate):
        return svc.update_kri(kri_id, **_changes(body)).to_dict()

    @api.delete("/kris/{kri_id}", status_code=204, tags=["kris"])
    async def delete_kri(kri_id: str):
        svc.delete_kri(kri_id)

    @api.get("/kris/{kri_id}/readings", tags=["kris"])
    async def list_kri_readings(kri_id: str):
        return [r.to_dict() for r in svc.list_kri_readings(kri_id)]

    @api.post("/kris/{kri_id}/readings", status_code=201, tags=["kris"])
    async def create_kri_reading(kri_id: str, body: s.KriReadingCreate):
        return svc.create_kri_reading(kri_id, **body.model_dump()).to_dict()

    @api.delete("/kri-readings/{reading_id}", status_code=204, tags=["kris"])
    async def delete_kri_reading(reading_id: str):
        svc.delete_kri_reading(reading_id)

    @api.post("/drivers/{driver_id}/apply-kris", tags=["kris"])
    async def apply_kri_suggestion(driver_id: str):
        """Sets the driver's level to what its KRIs suggest."""
        return svc.apply_kri_suggestion(driver_id).to_dict()

    @api.get("/findings", tags=["kris"])
    async def list_findings(status: Optional[str] = None, source_type: Optional[str] = None,
                            control_id: Optional[str] = None):
        return [f.to_dict() for f in svc.list_findings(status, source_type, control_id)]

    @api.post("/findings", status_code=201, tags=["kris"])
    async def create_finding(body: s.FindingCreate):
        d = body.model_dump()
        return svc.create_finding(d.pop("title"), d.pop("found_at"), **d).to_dict()

    @api.patch("/findings/{finding_id}", tags=["kris"])
    async def update_finding(finding_id: str, body: s.FindingUpdate):
        return svc.update_finding(finding_id, **_changes(body)).to_dict()

    @api.delete("/findings/{finding_id}", status_code=204, tags=["kris"])
    async def delete_finding(finding_id: str):
        svc.delete_finding(finding_id)

    # -- suppliers' assurance reports (ISAE 3402, SOC 2) --------------------------------

    @api.post("/assurance-reports/extract", tags=["third parties"])
    async def extract_assurance_report(request: Request, filename: str = "report.pdf"):
        """
        Reads an assurance report (the PDF as the request body) into a draft to review: nothing is stored.
        Every field says the page it came from and whether the reading is sure.
        """
        return svc.extract_assurance_report(await _upload(request), filename)

    @api.post("/assurance-reports/preview", tags=["third parties"])
    async def preview_assurance_report(request: Request):
        """What a reviewed draft (the JSON body) gives and what is wrong with it. Nothing is stored."""
        return svc.preview_assurance_report(await _upload(request))

    @api.post("/assurance-reports/import", status_code=201, tags=["third parties"])
    async def import_assurance_report(request: Request, sha256: Optional[str] = None,
                                      pdf_filename: str = "report.pdf"):
        """
        Stores a reviewed draft. Body: {"draft": {...}, "pdf_b64": "..." (optional: the PDF it was read
        from, archived)}. sha256 (required): from the preview of the same draft.
        """
        import base64
        import json as json_module
        if not (sha256 or "").strip():
            raise ValidationError("Check the draft first (POST /api/assurance-reports/preview) and send its sha256.")
        try:
            body = json_module.loads(await _upload(request))
            draft = json_module.dumps(body["draft"]).encode() if isinstance(body.get("draft"), dict) else None
            pdf = base64.b64decode(body["pdf_b64"], validate=True) if body.get("pdf_b64") else None
        except (ValueError, TypeError, AttributeError, KeyError) as e:
            raise ValidationError(f"The body must be {{\"draft\": {{...}}, \"pdf_b64\": \"...\"}}: {e}") from e
        if draft is None:
            raise ValidationError("The body has no draft.")
        return svc.import_assurance_report(draft, pdf, pdf_filename, sha256).to_dict()

    @api.get("/assurance-reports/overview", tags=["third parties"])
    def assurance_overview():
        """Per report: coverage, opinion, deviation rate and what a review would ask; suppliers without one."""
        return svc.assurance_overview()

    @api.get("/assurance-reports", tags=["third parties"])
    def list_assurance_reports(supplier_id: Optional[str] = None):
        return [r.to_dict() for r in svc.list_assurance_reports(supplier_id)]

    @api.get("/assurance-reports/{report_id}", tags=["third parties"])
    def get_assurance_report(report_id: str):
        return svc.get_assurance_report(report_id).to_dict()

    @api.patch("/assurance-reports/{report_id}", tags=["third parties"])
    async def update_assurance_report(report_id: str, request: Request):
        """Change the status, the bridge letter, the CUECs' controls ... (a JSON object of the fields)."""
        import json as json_module
        try:
            changes = json_module.loads(await _upload(request))
        except ValueError as e:
            raise ValidationError(f"The body must be a JSON object: {e}") from e
        if not isinstance(changes, dict) or set(changes) & {"id", "created_at", "updated_at", "import_file_id"}:
            raise ValidationError("The body must be a JSON object of the fields to change.")
        return svc.update_assurance_report(report_id, **changes).to_dict()

    @api.delete("/assurance-reports/{report_id}", status_code=204, tags=["third parties"])
    async def delete_assurance_report(report_id: str):
        svc.delete_assurance_report(report_id)

    @api.post("/findings/preview", tags=["kris"])
    async def preview_findings(request: Request, filename: str = "findings.csv", source_type: str = "AUDIT",
                               report_date: Optional[str] = None, closed_fill: Optional[str] = None):
        """
        What a findings list (the request body) gives, nothing stored: its rows, the report it is from as the
        title above the headers says (name, year, solution, customer), rows closed by their grey background,
        and warnings.
        """
        return svc.preview_findings(await _upload(request), filename, source_type, report_date, closed_fill)

    @api.post("/findings/import", tags=["kris"])
    async def import_findings(request: Request, filename: str = "findings.csv", source: Optional[str] = None,
                              source_type: str = "AUDIT", report_date: Optional[str] = None,
                              report_name: Optional[str] = None, report_year: Optional[int] = None,
                              service_id: Optional[str] = None, customer_id: Optional[str] = None,
                              default_status: Optional[str] = None, closed_fill: Optional[str] = None):
        """
        Upload a findings list (CSV or .xlsx as the request body). It is archived as received. The report's
        name, year, solution and customer: as given, else as the title above the column headers says.
        """
        return svc.import_findings(await _upload(request), filename, source, source_type, report_date, report_name,
                                   report_year, service_id, customer_id, default_status, closed_fill)

    # -- an organisation's own assessment sheet (docs/SHEET_IMPORT.md) -------------------------

    def _sheet_columns(columns: Optional[str]) -> Optional[Dict[str, str]]:
        if not columns:
            return None
        value = jsonfile.loads_object(columns.encode(), "columns")
        return {str(k): str(v) for k, v in value.items()}

    @api.post("/sheet-import/preview", tags=["data"])
    async def preview_sheet(request: Request, filename: str = "sheet.xlsx", sheet: Optional[str] = None,
                            columns: Optional[str] = Query(None, description='JSON, e.g. {"likelihood": "S"}'),
                            mapping: Optional[str] = None, business_unit_id: Optional[str] = None):
        """What an assessment sheet (.xlsx as the request body) would do; nothing is stored."""
        return svc.public_preview(svc.preview_sheet(await _upload(request), filename, sheet, _sheet_columns(columns),
                                                    mapping, business_unit_id))

    @api.post("/sheet-import", tags=["data"])
    async def import_sheet(request: Request, filename: str = "sheet.xlsx", sheet: Optional[str] = None,
                           columns: Optional[str] = Query(None, description='JSON, e.g. {"likelihood": "S"}'),
                           mapping: Optional[str] = None, business_unit_id: Optional[str] = None,
                           confirm_scale: bool = False, source: Optional[str] = None,
                           received_at: Optional[str] = None):
        """Imports an assessment sheet as the preview shows it. Levels 1-5 need confirm_scale=true."""
        return svc.import_sheet(await _upload(request), filename, sheet, _sheet_columns(columns), mapping,
                                business_unit_id, confirm_scale, source, received_at)

    @api.get("/sheet-import/mappings", tags=["data"])
    async def sheet_mappings():
        return svc.sheet_mappings()

    @api.get("/sheet-import/drafts", tags=["data"])
    async def sheet_drafts():
        """Rows with only a combined score or a colour: to be assessed."""
        return svc.sheet_drafts()

    @api.get("/sheet-import/template.xlsx", tags=["data"])
    def assessment_template(business_unit_id: Optional[str] = None):
        """A workbook to send out and import again: the department's risks with drop-down lists and the scale."""
        return Response(svc.assessment_template(business_unit_id),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="risk-assessment.xlsx"'})

    @api.get("/vulnerabilities/exploitable", tags=["kris"])
    async def exploitable_vulnerabilities(limit: int = 50):
        return svc.exploitable_vulnerabilities(limit)

    @api.get("/vulnerabilities", tags=["kris"])
    async def list_vulnerabilities(status: Optional[str] = None, severity: Optional[str] = None,
                                   host: Optional[str] = None, limit: int = 500):
        return [v.to_dict() for v in svc.list_vulnerabilities(status, severity, host)[:max(1, min(limit, 5000))]]

    @api.post("/vulnerabilities/import", tags=["kris"])
    async def import_scan(request: Request, filename: str = "scan.csv", source: Optional[str] = None,
                          scan_date: Optional[str] = None, full_scan: bool = False,
                          business_unit_id: Optional[str] = None):
        """Upload a vulnerability scan export (CSV as the request body). It is archived as received."""
        return svc.import_scan(await _upload(request), filename, source, scan_date, full_scan, business_unit_id)

    @api.post("/vulnerabilities/rebuild", tags=["kris"])
    @needs("admin")
    async def rebuild_vulnerabilities():
        """Reads every archived scan again (admin)."""
        return svc.rebuild_vulnerabilities()

    @api.get("/import-files", tags=["kris"])
    async def list_import_files(file_kind: Optional[str] = None):
        """The raw archive: every imported scan and findings list, with its SHA-256."""
        return svc.list_import_files(file_kind)

    @api.get("/import-files/{file_id}/content", tags=["kris"])
    async def import_file_content(file_id: str):
        name, data = svc.import_file_content(file_id)
        safe = re.sub(r'[^A-Za-z0-9._ -]', "_", name)
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{safe}"'})

    # -- reference data ------------------------------------------------------------------

    @api.get("/reference-data", tags=["reference data"])
    @figures
    def list_reference_data():
        """Each set of reference data with its versions (the newest data first)."""
        return svc.list_reference_data()

    @api.post("/reference-data/preview", tags=["reference data"])
    async def preview_reference_data(request: Request, filename: str = "reference.json", name: Optional[str] = None,
                                     data_date: Optional[str] = None):
        """Checks a JSON file (the request body): errors, warnings and what would change. Nothing is stored."""
        return svc.preview_reference_data(await _upload(request), filename, name, data_date)

    @api.post("/reference-data/import", status_code=201, tags=["reference data"])
    async def import_reference_data(request: Request, filename: str = "reference.json", name: Optional[str] = None,
                                    source: Optional[str] = None, data_date: Optional[str] = None,
                                    sha256: Optional[str] = None):
        """
        Archives a JSON file without errors as a new version. It changes no risk or calculation.
        sha256 (required): from the preview, so that only the file that was checked is stored.
        """
        if not (sha256 or "").strip():
            raise ValidationError("Check the file first (POST /api/reference-data/preview) and send its sha256, "
                                  "so that only the file that was checked is stored.")
        return svc.import_reference_data(await _upload(request), filename, name, source, data_date, sha256)

    @api.post("/reference-data/fetch/{kind}", tags=["reference data"])
    @needs("admin")
    def fetch_reference_data(kind: str):
        """
        Fetches the newest EPSS scores (`epss`) or KEV catalogue (`kev`) from the addresses in [reference]
        (else where they are published) and stores them when they have changed. The address cannot be
        given here: the server only fetches from where its settings say.
        """
        return svc.fetch_reference_data(kind)

    @api.get("/reference-data/{file_id}", tags=["reference data"])
    @figures
    def get_reference_data(file_id: str):
        """One version: what it has, what to be aware of, and what changed since the version before it."""
        return svc.get_reference_data(file_id)

    @api.get("/control-failure-rates", tags=["kris"])  # not under /controls/{id}, which is matched first
    async def control_failure_rates(years: float = 3.0, by_reference: bool = False):
        """
        Per control: tests and findings, and the share of the time it fails. by_reference: findings without a
        control also count by their ISO reference (not for detective controls).
        """
        return svc.control_failure_rates(years, by_reference)

    @api.post("/controls/{control_id}/apply-failure-rate", tags=["kris"])
    async def apply_failure_rate(control_id: str, years: float = 3.0):
        return svc.apply_failure_rate(control_id, years).to_dict()

    # -- what a customer fetches itself (services/customer_access.py) ---------------------------------
    # A router of its own, without authorize(): these three addresses are all a customer's token opens, and an
    # API token or a login does not open them.

    async def customer_token(request: Request, authorization: Optional[str] = Header(None),
                             x_api_key: Optional[str] = Header(None)) -> m.CustomerToken:
        if not auth_on:
            raise NotFoundError("Customers can fetch their report here only when RiskMesh runs with a login.")
        if workspaces.split(current_ws.get())[1] is not None:   # a sandbox has its workspace's users, not this
            raise AuthenticationError("The token is not valid (any more).")
        record = svc.resolve_customer_token(_token_from(authorization, x_api_key))
        svc.source, svc.reason = "api:customer", None
        svc.actor = f"customer token {record.name}"[:200]
        return record

    def _released(request: Request, record: m.CustomerToken) -> m.CustomerRelease:
        release = svc.fetch_customer_release(record)
        security_log.info("Customer fetched report %s: token=%r %s", release.number, record.name, _who(request))
        return release
    customer = APIRouter(prefix="/api/customer-report", tags=["a customer's own report"])

    @customer.get("")
    @needs("customer")
    def released_report(request: Request, record: m.CustomerToken = Depends(customer_token)):
        """The report released to the token's customer, as data."""
        r = _released(request, record)
        return {"number": r.number, "released_at": r.released_at, "report": r.report_data}

    @customer.get(".html")
    @needs("customer")
    def released_report_html(request: Request, record: m.CustomerToken = Depends(customer_token), language: str = "en"):
        """The same as a page to print; `language` en or da."""
        r = _released(request, record)
        return Response(svc.customer_release_html(r.id, language), media_type="text/html; charset=utf-8")

    @customer.get(".docx")
    @needs("customer")
    def released_report_docx(request: Request, record: m.CustomerToken = Depends(customer_token), language: str = "en"):
        """The same as a Word document; `language` en or da."""
        r = _released(request, record)
        return Response(svc.customer_release_docx(r.id, language), media_type=WORD,
                        headers={"Content-Disposition": f'attachment; filename="report-{r.number}.docx"'})

    app.include_router(auth)
    app.include_router(customer)
    app.include_router(api)
    return app
