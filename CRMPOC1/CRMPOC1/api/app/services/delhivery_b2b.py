"""Delhivery B2B (LTL) API: login, pincode serviceability and LR tracking. Read only; nothing is booked here.

Delhivery locks the user ID for 10 minutes after a wrong password and asks clients not to log in for every call, so
the token (valid 24 hours) is kept in memory and a failed login is not retried for 10 minutes."""

from __future__ import annotations

import time

import requests

from app.config import settings

HOSTS = {"test": "https://ltl-clients-api-dev.delhivery.com", "live": "https://ltl-clients-api.delhivery.com"}
TOKEN_SECONDS = 23 * 3600
LOCK_SECONDS = 10 * 60

_token: tuple[str, float] | None = None
_blocked_until = 0.0


class DelhiveryError(Exception):
    pass


def environment() -> str:
    return "live" if settings.delhivery_b2b_env.strip().lower() == "live" else "test"


def configured() -> bool:
    return bool(settings.delhivery_b2b_username.strip() and settings.delhivery_b2b_password)


def _find_token(data) -> str | None:
    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower() in {"jwt", "token", "access_token"} and isinstance(value, str) and value:
                return value
        for value in data.values():
            found = _find_token(value)
            if found:
                return found
    return None


def _login() -> str:
    global _token, _blocked_until
    if not configured():
        raise DelhiveryError("Delhivery is not set up yet: the username and password are missing on the server.")
    if _token and time.time() < _token[1]:
        return _token[0]
    if time.time() < _blocked_until:
        raise DelhiveryError("The last Delhivery login failed. Wait 10 minutes before trying again, or the account gets locked.")
    try:
        response = requests.post(
            f"{HOSTS[environment()]}/ums/login",
            json={"username": settings.delhivery_b2b_username.strip(), "password": settings.delhivery_b2b_password},
            timeout=20,
        )
    except requests.RequestException as exc:
        raise DelhiveryError(f"Could not reach Delhivery: {type(exc).__name__}") from exc
    try:
        token = _find_token(response.json())
    except ValueError:
        token = None
    if not response.ok or not token:
        _blocked_until = time.time() + LOCK_SECONDS
        raise DelhiveryError(f"Delhivery login failed (HTTP {response.status_code}). Check the username, password and test/live setting.")
    _token = (token, time.time() + TOKEN_SECONDS)
    return token


def _get(path: str, params: dict | None = None):
    global _token
    for attempt in (1, 2):
        token = _login()
        try:
            response = requests.get(f"{HOSTS[environment()]}{path}", params=params,
                                    headers={"Authorization": f"Bearer {token}"}, timeout=20)
        except requests.RequestException as exc:
            raise DelhiveryError(f"Could not reach Delhivery: {type(exc).__name__}") from exc
        if response.status_code == 401 and attempt == 1:
            _token = None
            continue
        try:
            data = response.json()
        except ValueError:
            data = {"message": response.text[:500]}
        if not response.ok:
            message = data.get("message") or data.get("error") if isinstance(data, dict) else None
            raise DelhiveryError(f"Delhivery said (HTTP {response.status_code}): {str(message or data)[:300]}")
        return data


def pincode_serviceability(pincode: str):
    return _get(f"/pincode-service/{pincode}")


def track_lr(lr_number: str):
    return _get("/lrn/track", {"lrnum": lr_number})
