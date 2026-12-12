"""Push alerts for big price moves in the managed holdings.

The 15-minute price job passes in each holding's latest price and the close
it is measured from (the previous close in the regular session; the last
official close in pre-market and after hours). A stock that has moved 5% or
more gets an alert, and another each time it passes a further 5% (10%,
15%, ...) in the same direction. Alerts are sent from 7 AM to 8 PM New York
time on weekdays; a move that happens overnight is sent at 7 AM if it still
stands.

Alerts go to the browsers and installed apps of full users who turned them
on (Web Push, signed with a VAPID key derived from PRICE_IMPORT_SECRET unless
PUSH_VAPID_PRIVATE_KEY is set).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from backend.config import ALLOWED_USER_EMAILS, BASE_DIR, GOOGLE_AUTH_ENABLED, PRICE_IMPORT_SECRET
from backend.state_store import load_json_file, save_json_file

SUBSCRIPTIONS_FILE = BASE_DIR / "cache" / "push_subscriptions.json"
ALERT_LOG_FILE = BASE_DIR / "cache" / "push_alert_log.json"
STEP_PCT = 5.0
SEND_FROM_MINUTES = 7 * 60
SEND_UNTIL_MINUTES = 20 * 60
# More stocks than this crossing at once (a market-wide move) are sent as
# one summary instead of a notification each.
MAX_SEPARATE_ALERTS = 3
LOG_KEEP_DAYS = 5
LOCAL_USER = "local"
NEW_YORK = ZoneInfo("America/New_York")

_lock = threading.Lock()


# --- Signing key -------------------------------------------------------------

def _vapid_private_key():
    from cryptography.hazmat.primitives.asymmetric import ec

    configured = os.getenv("PUSH_VAPID_PRIVATE_KEY", "").strip()
    if configured:
        raw = base64.urlsafe_b64decode(configured + "=" * (-len(configured) % 4))
        return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
    if not PRICE_IMPORT_SECRET:
        raise RuntimeError("Push alerts need PRICE_IMPORT_SECRET or PUSH_VAPID_PRIVATE_KEY")
    # A fixed key from the secret, so subscriptions survive restarts and
    # deploys without another setting to manage.
    digest = hmac.new(PRICE_IMPORT_SECRET.encode(), b"stock-monitor-vapid", hashlib.sha256).digest()
    order = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
    return ec.derive_private_key(int.from_bytes(digest, "big") % (order - 1) + 1, ec.SECP256R1())


def public_key() -> str:
    """The key browsers subscribe with (applicationServerKey), base64url."""
    from cryptography.hazmat.primitives import serialization

    point = _vapid_private_key().public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return base64.urlsafe_b64encode(point).decode().rstrip("=")


# --- Subscriptions -----------------------------------------------------------

def _user_key(email: str) -> str:
    return email or LOCAL_USER


def load_subscriptions() -> dict[str, list[dict[str, Any]]]:
    raw = load_json_file(SUBSCRIPTIONS_FILE, {})
    return {
        str(user): [sub for sub in subs if isinstance(sub, dict) and sub.get("endpoint")]
        for user, subs in raw.items()
        if isinstance(subs, list)
    }


def user_subscribed(email: str, endpoint: str | None = None) -> bool:
    subs = load_subscriptions().get(_user_key(email), [])
    return any(sub["endpoint"] == endpoint for sub in subs) if endpoint else bool(subs)


def add_subscription(email: str, subscription: dict[str, Any]) -> None:
    endpoint = str(subscription.get("endpoint") or "")
    keys = subscription.get("keys") or {}
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("Not a push subscription")
    with _lock:
        data = load_subscriptions()
        subs = [sub for sub in data.get(_user_key(email), []) if sub["endpoint"] != endpoint]
        subs.append({
            "endpoint": endpoint,
            "keys": {"p256dh": str(keys["p256dh"]), "auth": str(keys["auth"])},
            "added_at": datetime.now(timezone.utc).isoformat(),
        })
        data[_user_key(email)] = subs
        save_json_file(SUBSCRIPTIONS_FILE, data)


def remove_subscription(email: str | None, endpoint: str) -> None:
    """Remove one subscription (for one user, or whoever has it)."""
    with _lock:
        data = load_subscriptions()
        changed = False
        for user, subs in list(data.items()):
            if email is not None and user != _user_key(email):
                continue
            kept = [sub for sub in subs if sub["endpoint"] != endpoint]
            if len(kept) != len(subs):
                changed = True
                if kept:
                    data[user] = kept
                else:
                    del data[user]
        if changed:
            save_json_file(SUBSCRIPTIONS_FILE, data)


def _recipients(data: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Subscriptions of full users only: the alerts are about the managed
    portfolio. With sign-in off (local), everyone who subscribed."""

    return [
        sub
        for user, subs in data.items()
        if not GOOGLE_AUTH_ENABLED or user in ALLOWED_USER_EMAILS
        for sub in subs
    ]


# --- Sending -----------------------------------------------------------------

def _claims() -> dict[str, str]:
    site = os.getenv("PUSH_CONTACT", "https://stock-monitor-us-jrjyn3mbiq-uc.a.run.app")
    return {"sub": site if site.startswith(("https://", "mailto:")) else f"https://{site}"}


def send_to(subscriptions: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, int]:
    """Send one notification to each subscription. Ones the push service
    says are gone (404/410) are removed."""
    from py_vapid import Vapid02
    from pywebpush import WebPushException, webpush

    vapid = Vapid02(private_key=_vapid_private_key())
    sent = failed = 0
    for sub in subscriptions:
        try:
            webpush(
                subscription_info={"endpoint": sub["endpoint"], "keys": sub["keys"]},
                data=json.dumps(payload),
                vapid_private_key=vapid,
                vapid_claims=dict(_claims()),
                ttl=4 * 60 * 60,
                headers={"Urgency": "high"},
                timeout=10,
            )
            sent += 1
        except WebPushException as exc:
            failed += 1
            status = getattr(exc.response, "status_code", None)
            if status in (404, 410):
                remove_subscription(None, sub["endpoint"])
            else:
                print(f"Push to {sub['endpoint'][:40]}... failed: {exc}")
        except Exception as exc:  # network errors
            failed += 1
            print(f"Push to {sub['endpoint'][:40]}... failed: {exc}")
    return {"sent": sent, "failed": failed}


def send_test(email: str) -> dict[str, int]:
    subs = load_subscriptions().get(_user_key(email), [])
    return send_to(subs, {
        "title": "Price alerts are on",
        "body": f"You'll get an alert when a holding moves {STEP_PCT:g}% or more.",
        "url": "/",
        "tag": "test",
    })


# --- Move check --------------------------------------------------------------

def sending_hours(now: datetime) -> bool:
    local = now.astimezone(NEW_YORK)
    minutes = local.hour * 60 + local.minute
    return local.weekday() < 5 and SEND_FROM_MINUTES <= minutes < SEND_UNTIL_MINUTES


def _level(pct: float) -> int:
    """How many 5% steps the move has passed, signed (+1 = up 5-10%)."""
    steps = int(abs(pct) // STEP_PCT)
    return steps if pct >= 0 else -steps


def find_alerts(
    quotes: list[dict[str, Any]],
    log: dict[str, Any],
    now: datetime,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Which quotes cross a new 5% step since the close they are measured
    from. Each quote: ticker, price, reference_close, session. Returns the
    alerts and the updated log (key: ticker and close -> highest step sent
    each way)."""
    alerts: list[dict[str, Any]] = []
    log = {key: dict(value) for key, value in log.items()}
    for quote in quotes:
        price = float(quote.get("price") or 0)
        close = float(quote.get("reference_close") or 0)
        if price <= 0 or close <= 0:
            continue
        pct = (price / close - 1) * 100
        level = _level(pct)
        if level == 0:
            continue
        key = f"{quote['ticker']}|{close:.4f}"
        entry = log.setdefault(key, {"at": now.isoformat()})
        side = "up" if level > 0 else "down"
        if abs(level) <= int(entry.get(side, 0)):
            continue
        entry[side] = abs(level)
        entry["at"] = now.isoformat()
        alerts.append({**quote, "pct": round(pct, 2)})
    cutoff = (now - timedelta(days=LOG_KEEP_DAYS)).isoformat()
    log = {key: value for key, value in log.items() if str(value.get("at", "")) >= cutoff}
    return alerts, log


SESSION_NOTES = {"pre_market": "pre-market", "after_hours": "after hours"}


def _money(value: float) -> str:
    return f"${value:,.2f}"


def notification_for(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(alerts) > MAX_SEPARATE_ALERTS:
        ordered = sorted(alerts, key=lambda alert: -abs(alert["pct"]))
        listed = ", ".join(f"{alert['ticker']} {alert['pct']:+.1f}%" for alert in ordered)
        return [{"title": f"{len(alerts)} holdings moved {STEP_PCT:g}%+", "body": listed, "url": "/", "tag": "moves"}]
    payloads = []
    for alert in alerts:
        direction = "up" if alert["pct"] > 0 else "down"
        note = SESSION_NOTES.get(str(alert.get("session") or ""))
        since = "today's close" if alert.get("session") == "after_hours" else "the last close"
        payloads.append({
            "title": f"{alert['ticker']} {direction} {abs(alert['pct']):.1f}%",
            "body": f"{_money(alert['price'])}{f' {note}' if note else ''} · {since} {_money(alert['reference_close'])}",
            "url": f"/?ticker={alert['ticker']}",
            "tag": f"move-{alert['ticker']}",
        })
    return payloads


def check_and_send(quotes: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    """Called after each price sample. Sends nothing (and records nothing)
    outside sending hours or when nobody subscribed."""
    now = now or datetime.now(timezone.utc)
    if not sending_hours(now):
        return {"checked": 0, "alerts": [], "reason": "outside sending hours"}
    recipients = _recipients(load_subscriptions())
    if not recipients:
        return {"checked": 0, "alerts": [], "reason": "no subscriptions"}
    with _lock:
        saved = load_json_file(ALERT_LOG_FILE, {})
        alerts, log = find_alerts(quotes, saved, now)
        if log != saved:
            save_json_file(ALERT_LOG_FILE, log)
    result = {"sent": 0, "failed": 0}
    for payload in notification_for(alerts):
        outcome = send_to(recipients, payload)
        result = {key: result[key] + outcome[key] for key in result}
    return {"checked": len(quotes), "alerts": [f"{a['ticker']} {a['pct']:+.1f}%" for a in alerts], **result}
