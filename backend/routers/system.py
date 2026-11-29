"""Health check and sign-in configuration endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from backend.auth import issue_session_token

from backend.config import GOOGLE_AUTH_ENABLED, GOOGLE_CLIENT_ID


router = APIRouter()


@router.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/api/auth/config")
def get_auth_config() -> dict[str, Any]:
    return {
        "enabled": GOOGLE_AUTH_ENABLED,
        "client_id": GOOGLE_CLIENT_ID if GOOGLE_AUTH_ENABLED else "",
    }


@router.post("/api/auth/session")
def create_auth_session(request: Request) -> dict[str, Any]:
    """Exchange the current sign-in (a Google ID token, or an existing app
    session) for a fresh app session lasting SESSION_DAYS."""
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict):
        raise HTTPException(status_code=400, detail="Sign-in is not enabled")
    session = issue_session_token(user)
    if not session:
        raise HTTPException(status_code=503, detail="Sessions are not configured")
    return session


@router.get("/api/auth/me")
def get_auth_user(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict):
        return {"authenticated": False, "role": "full"}
    return {
        "authenticated": True,
        "email": user.get("email") or "",
        "name": user.get("name") or "",
        "picture": user.get("picture") or "",
        "role": user.get("role") or "full",
    }
