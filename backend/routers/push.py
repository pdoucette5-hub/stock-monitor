"""Turning price-move push alerts on and off for the signed-in user."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from backend import push_alerts
from backend.auth import current_user_email

router = APIRouter()


def _public_key() -> str:
    try:
        return push_alerts.public_key()
    except RuntimeError as exc:  # no signing key configured
        raise HTTPException(status_code=503, detail="Price alerts are not set up on this server") from exc


def _full_user(request: Request) -> str:
    """The signed-in email; alerts are about the managed portfolio, so only
    full users can turn them on."""
    user = getattr(request.state, "user", None)
    if isinstance(user, dict) and user.get("role") != "full":
        raise HTTPException(status_code=403, detail="Price alerts are for full users")
    return current_user_email(request)


@router.get("/api/push/config")
def push_config(request: Request, endpoint: str | None = None) -> dict[str, Any]:
    email = _full_user(request)
    return {
        "public_key": _public_key(),
        "subscribed": push_alerts.user_subscribed(email, endpoint) if endpoint else False,
        "step_pct": push_alerts.STEP_PCT,
    }


@router.post("/api/push/subscribe")
def push_subscribe(request: Request, subscription: dict[str, Any] = Body(...)) -> dict[str, Any]:
    email = _full_user(request)
    _public_key()
    try:
        push_alerts.add_subscription(email, subscription)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok", **push_alerts.send_test(email)}


@router.post("/api/push/unsubscribe")
def push_unsubscribe(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, str]:
    email = _full_user(request)
    push_alerts.remove_subscription(email, str(body.get("endpoint") or ""))
    return {"status": "ok"}
