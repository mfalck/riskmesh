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

from typing import Any, Dict, Optional

from coremesh import oidc as _core
from coremesh.oidc import STATE_TTL, OidcConfig, PendingLogin

from ..config import Settings, is_secure_url
from ..domain.errors import AuthenticationError


class OidcClient(_core.OidcClient):
    """The CoreMesh client with RiskMesh's settings and roles."""

    def __init__(self, settings: Settings):
        if not is_secure_url(settings.oidc_issuer):
            raise ValueError(f"auth.oidc.issuer must be an https address (got {settings.oidc_issuer!r})")
        super().__init__(OidcConfig(
            issuer=settings.oidc_issuer or "", client_id=settings.oidc_client_id or "",
            redirect_uri=settings.oidc_redirect_uri, client_secret=settings.oidc_client_secret,
            scopes=tuple(settings.oidc_scopes), cookie_name="riskmesh-login",
            username_claim=settings.oidc_username_claim))
        self.s = settings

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


__all__ = ["STATE_TTL", "OidcClient", "PendingLogin"]
