"""
Single sign-on with OpenID Connect (Microsoft Entra ID, Google, Keycloak, ...).

Flow (authorization code + PKCE, handled by the API so the client secret
never reaches the browser):
  1. GET /api/auth/oidc/login     -> redirect to the provider (state, nonce, PKCE)
  2. provider -> GET /api/auth/oidc/callback?code=...&state=...
  3. the API exchanges the code, validates the ID token (signature via the
     provider's JWKS, issuer, audience, expiry, nonce), maps the role claim
     to a RiskMesh role, creates/updates the user and issues a RiskMesh
     session token
  4. redirect to <frontend_url>/login#token=...&start=... (a URL fragment is never
     sent to servers or written to their logs)

What belongs to a login (state, nonce, PKCE verifier, workspace) is in a cookie in the
browser that started it. So nobody can finish their own login in someone else's browser,
and any worker can handle the callback. `start` is a random value from the web app: it
only accepts a token that comes back with the value it made in the same tab. Without
that, a link with someone else's token would log the user in as them.

The provider's metadata is trusted only as far as it agrees with the configuration: its
issuer must be the configured one (so tokens are checked against that, not against what
the metadata says), and every address in it - like the issuer - must be https (plain http
only for a provider on this computer). Answers from the provider are never written to the
log, only their HTTP status and OAuth error code.

Entra ID: register an app, add the redirect URI, create app roles
RiskMesh.Admin / RiskMesh.Editor / RiskMesh.Viewer and assign them; the ID
token then carries them in the "roles" claim.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

from ..config import Settings, is_secure_url
from ..domain.errors import AuthenticationError

log = logging.getLogger(__name__)
STATE_TTL = 600  # seconds a login may take
START = re.compile(r"[A-Za-z0-9_-]{16,100}")  # the web app's random value
ENDPOINTS = ("authorization_endpoint", "token_endpoint", "jwks_uri")
ERROR_CODE = re.compile(r"[a-z_]{1,40}")  # an OAuth error code such as invalid_grant
UNUSABLE = "Single sign-on is not available: the identity provider's configuration could not be used."
NOT_STARTED_HERE = ("The login expired or was not started in this browser. Please try again. "
                    "(The web app must use the API address that redirect_uri has.)")


@dataclass
class PendingLogin:
    """A login that has been started; kept in a cookie in the browser."""
    state: str
    nonce: str
    verifier: str
    created: float
    context: str = ""  # what the login is for (the workspace)
    start: str = ""    # the web app's random value

    def to_cookie(self) -> str:
        return base64.urlsafe_b64encode(json.dumps(asdict(self)).encode()).decode()

    @classmethod
    def from_cookie(cls, cookie: Optional[str], state: Optional[str]) -> "PendingLogin":
        """The login in the cookie, if `state` (from the provider) belongs to it."""
        try:
            login = cls(**json.loads(base64.urlsafe_b64decode((cookie or "").encode())))
            if not all(isinstance(v, str) for k, v in asdict(login).items() if k != "created"):
                raise TypeError
            age = time.time() - float(login.created)
        except (ValueError, TypeError, RecursionError):  # no cookie, or not one of ours
            raise AuthenticationError(NOT_STARTED_HERE) from None
        if not (login.state and login.nonce and login.verifier and -60 <= age <= STATE_TTL
                and hmac.compare_digest(login.state.encode(), (state or "").encode())):
            raise AuthenticationError(NOT_STARTED_HERE)
        if not START.fullmatch(login.start):
            login.start = ""
        return login


def _json(response: Any, url: str) -> Dict[str, Any]:
    try:
        value = response.json()
    except ValueError:
        value = None
    if not isinstance(value, dict):
        log.warning("The identity provider's answer from %s is not a JSON object", url)
        raise AuthenticationError(UNUSABLE)
    return value


class OidcClient:

    def __init__(self, settings: Settings):
        if not is_secure_url(settings.oidc_issuer):
            raise ValueError(f"auth.oidc.issuer must be an https address (got {settings.oidc_issuer!r})")
        self.s = settings
        self._discovery: Optional[Dict[str, Any]] = None
        self._jwks: Optional[Dict[str, Any]] = None
        self.secure = settings.oidc_redirect_uri.lower().startswith("https:")
        # browsers only accept __Host- cookies from the host itself, over https (not from a subdomain)
        self.cookie = "__Host-riskmesh-login" if self.secure else "riskmesh-login"

    # -- HTTP (separate methods so tests can replace them) ---------------------

    def _http_get(self, url: str) -> Dict[str, Any]:
        import httpx
        try:
            r = httpx.get(url, timeout=10)
        except httpx.HTTPError as e:
            log.warning("The identity provider could not be reached (%s): %s", url, type(e).__name__)
            raise AuthenticationError(UNUSABLE) from None
        if r.status_code >= 400:
            log.warning("The identity provider answered HTTP %s for %s", r.status_code, url)
            raise AuthenticationError(UNUSABLE)
        return _json(r, url)

    def _http_post(self, url: str, data: Dict[str, str]) -> Dict[str, Any]:
        import httpx
        try:
            r = httpx.post(url, data=data, timeout=10, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            log.warning("The identity provider could not be reached (%s): %s", url, type(e).__name__)
            raise AuthenticationError("The identity provider could not be reached.") from None
        if r.status_code >= 400:
            # only the OAuth error code: the rest of the answer may repeat what was sent (codes, secrets)
            try:
                code = r.json().get("error")
            except (ValueError, AttributeError):
                code = None
            log.warning("The identity provider refused a login: HTTP %s, error %s", r.status_code,
                        code if isinstance(code, str) and ERROR_CODE.fullmatch(code) else "(not given)")
            raise AuthenticationError("The identity provider refused the login.")
        return _json(r, url)

    # -- provider metadata ----------------------------------------------------------

    def discovery(self) -> Dict[str, Any]:
        if self._discovery is None:
            configured = (self.s.oidc_issuer or "").rstrip("/")
            found = self._http_get(configured + "/.well-known/openid-configuration")
            issuer = found.get("issuer")
            # only a trailing slash may differ; tokens are then checked against the provider's exact value
            if not isinstance(issuer, str) or issuer.rstrip("/") != configured:
                log.warning("The identity provider names the issuer %.200r, not the configured %r", issuer, configured)
                raise AuthenticationError(UNUSABLE)
            for name in ENDPOINTS:
                if not isinstance(found.get(name), str) or not is_secure_url(found[name]):
                    log.warning("The identity provider's %s is missing or not https: %.200r", name, found.get(name))
                    raise AuthenticationError(UNUSABLE)
            self._discovery = found
        return self._discovery

    def _signing_key(self, kid: Optional[str]):
        import jwt
        for attempt in range(2):  # refresh once: the provider may have rotated its keys
            if self._jwks is None or attempt:
                self._jwks = self._http_get(self.discovery()["jwks_uri"])
            keys = self._jwks.get("keys", [])
            # a token that does not say which key was used is only accepted when there is only one
            found = [key for key in keys if key.get("kid") == kid] if kid is not None else keys
            if len(found) == 1 or (kid is not None and found):
                return jwt.PyJWK(found[0]).key
        raise AuthenticationError("The ID token was signed with an unknown key.")

    # -- flow ---------------------------------------------------------------------------

    def begin(self, context: str = "", start: str = "") -> Tuple[str, str]:
        """Starts a login: (the provider's address, the value of the cookie `self.cookie`)."""
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)  # 64 characters: PKCE needs at least 43
        login = PendingLogin(state, nonce, verifier, time.time(), context, start if START.fullmatch(start) else "")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {
            "response_type": "code", "client_id": self.s.oidc_client_id, "redirect_uri": self.s.oidc_redirect_uri,
            "scope": " ".join(self.s.oidc_scopes), "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
        }
        return self.discovery()["authorization_endpoint"] + "?" + urlencode(params), login.to_cookie()

    def complete(self, code: str, login: PendingLogin) -> Dict[str, Any]:
        """Exchanges the code and returns the verified ID-token claims."""
        import jwt
        nonce, verifier = login.nonce, login.verifier
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.s.oidc_redirect_uri,
                "client_id": self.s.oidc_client_id or "", "code_verifier": verifier}
        if self.s.oidc_client_secret:
            data["client_secret"] = self.s.oidc_client_secret
        tokens = self._http_post(self.discovery()["token_endpoint"], data)
        id_token = tokens.get("id_token")
        if not id_token:
            raise AuthenticationError("The identity provider did not return an ID token.")
        try:
            header = jwt.get_unverified_header(id_token)
            claims = jwt.decode(id_token, self._signing_key(header.get("kid")),
                                algorithms=["RS256", "RS384", "RS512", "ES256", "PS256"],
                                audience=self.s.oidc_client_id, issuer=self.discovery()["issuer"],
                                options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.PyJWTError as e:
            log.warning("An ID token was not valid: %s", e)
            raise AuthenticationError("The ID token is not valid.") from e
        if not hmac.compare_digest(str(claims.get("nonce") or "").encode(), nonce.encode()):
            raise AuthenticationError("The ID token does not belong to this login (nonce).")
        return claims

    def role_for(self, claims: Dict[str, Any], settings: Optional[Settings] = None) -> str:
        """Highest RiskMesh role among the mapped claim values, else the default role (of the workspace)."""
        s = settings or self.s
        values = claims.get(self.s.oidc_role_claim) or []
        if isinstance(values, str):
            values = [values]
        order = ("viewer", "editor", "admin")
        roles = [s.oidc_role_map[v] for v in values if v in s.oidc_role_map]
        if roles:
            return max(roles, key=order.index)
        if s.oidc_default_role:
            return s.oidc_default_role
        raise AuthenticationError("Your account has no RiskMesh role. Ask an administrator for access.")

    def identity(self, claims: Dict[str, Any], settings: Optional[Settings] = None) -> Dict[str, Any]:
        username = (claims.get(self.s.oidc_username_claim) or claims.get("email") or claims["sub"])
        return {"external_id": f"{claims['iss']}|{claims['sub']}", "username": str(username),
                "display_name": claims.get("name"), "email": claims.get("email"), "role": self.role_for(claims, settings)}
