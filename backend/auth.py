"""Google sign-in and access rules for the API.

require_google_auth is registered as HTTP middleware in main.py. It verifies the
Google ID token, stores the signed-in user on request.state.user, and blocks
view-only (limited) users from the private paths listed below. The helper
functions read request.state.user.

The path lists must use exactly the same URLs as the routers; a renamed URL
that is missing here would be open to view-only users.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from backend.config import (
    ALLOWED_USER_EMAILS,
    AUTHORIZED_USER_EMAILS,
    GOOGLE_AUTH_ENABLED,
    GOOGLE_CLIENT_ID,
    PRICE_IMPORT_SECRET,
    SESSION_DAYS,
    SESSION_SECRET,
)

SESSION_ISSUER = "stock-monitor"


def _session_key() -> bytes | None:
    if SESSION_SECRET:
        return SESSION_SECRET.encode("utf-8")
    if PRICE_IMPORT_SECRET:
        return hmac.new(PRICE_IMPORT_SECRET.encode("utf-8"), b"stock-monitor-session-v1", hashlib.sha256).digest()
    return None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_session_token(user: dict[str, Any], now: float | None = None) -> dict[str, Any] | None:
    """A signed token (JWT, HS256) that keeps the user signed in for
    SESSION_DAYS. Returns None when no signing key is configured."""
    key = _session_key()
    if not key:
        return None
    issued = int(now if now is not None else time.time())
    claims = {
        "iss": SESSION_ISSUER,
        "email": user.get("email") or "",
        "name": user.get("name") or "",
        "picture": user.get("picture") or "",
        "iat": issued,
        "exp": issued + SESSION_DAYS * 86400,
    }
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    signature = _b64(hmac.new(key, f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return {"token": f"{header}.{payload}.{signature}", "expires_at": claims["exp"]}


def verify_session_token(token: str, now: float | None = None) -> dict[str, Any] | None:
    """Claims of a valid, unexpired session token; None for anything else
    (including Google ID tokens)."""
    key = _session_key()
    parts = str(token or "").split(".")
    if not key or len(parts) != 3:
        return None
    try:
        header = json.loads(_unb64(parts[0]))
        if header.get("alg") != "HS256":
            return None
        expected = hmac.new(key, f"{parts[0]}.{parts[1]}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(parts[2])):
            return None
        claims = json.loads(_unb64(parts[1]))
    except (ValueError, TypeError):
        return None
    if claims.get("iss") != SESSION_ISSUER:
        return None
    if float(claims.get("exp") or 0) <= (now if now is not None else time.time()):
        return None
    return claims


def current_user_role(request: Request | None) -> str:
    if not request:
        return "full"
    user = getattr(request.state, "user", None)
    if isinstance(user, dict):
        return str(user.get("role") or "full")
    return "full"


def has_full_access(request: Request | None) -> bool:
    return current_user_role(request) == "full"


def current_user_email(request: Request | None) -> str:
    if not request:
        return ""
    user = getattr(request.state, "user", None)
    if isinstance(user, dict):
        return str(user.get("email") or "").strip().casefold()
    return ""


PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/config",
    "/api/prices/import",
    "/api/prices/intraday/sample",
    "/api/forecasts/quarterly-snapshot",
    "/api/fundamentals/online-projections/refresh",
    "/api/accounts/merge",
    # The scheduled news task: checked against the price-import secret.
    "/api/news/context",
    "/api/news/ingest",
    "/api/news/what-if",
    "/api/news/movers",
}

FULL_ACCESS_ONLY_EXACT_PATHS = {
    "/api/accounts",
    "/api/management",
    "/api/management/allocation",
    "/api/compensation",
    "/api/performance/portfolio",
    "/api/prices/intraday/refresh",
    "/api/portfolio/controls",
    "/api/sheets/tickers/sync",
    "/api/tickers/archive",
    "/api/tickers/restore",
    "/api/tickers/watchlist",
}

FULL_ACCESS_ONLY_PREFIXES = (
    "/api/news",
    "/api/position/",
    "/api/transactions",
)

FULL_ACCESS_ONLY_WRITE_EXACT_PATHS = {
    "/api/portfolio",
}

FULL_ACCESS_ONLY_WRITE_PREFIXES = (
    "/api/stock/",
)


async def require_google_auth(request: Request, call_next):
    if (
        not GOOGLE_AUTH_ENABLED
        or request.method == "OPTIONS"
        or not request.url.path.startswith("/api")
        or request.url.path in PUBLIC_API_PATHS
    ):
        return await call_next(request)

    if not GOOGLE_CLIENT_ID or not AUTHORIZED_USER_EMAILS:
        return JSONResponse(
            status_code=503,
            content={"detail": "Google authentication is not fully configured"},
        )

    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return JSONResponse(status_code=401, content={"detail": "Sign in required"})

    # The app's own 30-day session first; otherwise a Google ID token. The
    # allowed-email check below applies to both, so removing an email from
    # the lists still signs that person out.
    claims = verify_session_token(token)
    if claims is None:
        try:
            claims = id_token.verify_oauth2_token(
                token,
                google_requests.Request(),
                GOOGLE_CLIENT_ID,
            )
        except ValueError:
            return JSONResponse(status_code=401, content={"detail": "Invalid sign-in token"})

    email = str(claims.get("email") or "").strip().casefold()
    if not email or email not in AUTHORIZED_USER_EMAILS:
        return JSONResponse(status_code=403, content={"detail": "Email is not allowed"})

    role = "full" if email in ALLOWED_USER_EMAILS else "limited"
    request.state.user = {
        "email": email,
        "name": claims.get("name") or "",
        "picture": claims.get("picture") or "",
        "role": role,
    }

    write_method = request.method.upper() not in {"GET", "HEAD"}
    if role != "full" and (
        request.url.path in FULL_ACCESS_ONLY_EXACT_PATHS
        or any(request.url.path.startswith(prefix) for prefix in FULL_ACCESS_ONLY_PREFIXES)
        or (
            write_method
            and (
                request.url.path in FULL_ACCESS_ONLY_WRITE_EXACT_PATHS
                or any(
                    request.url.path.startswith(prefix)
                    for prefix in FULL_ACCESS_ONLY_WRITE_PREFIXES
                )
            )
        )
    ):
        return JSONResponse(
            status_code=403,
            content={"detail": "Private portfolio data is not available for this account"},
        )

    return await call_next(request)
