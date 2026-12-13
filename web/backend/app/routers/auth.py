from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..config import AppConfig
from ..db import Database, dumps, merged_auth_state
from ..schemas import AccountUpdateRequest, AuthAccountResponse, AuthAccountUpdateResponse, AuthStatusResponse, BootstrapRequest, LoginRequest
from ..security import create_admin_token, hash_password, require_admin, verify_password_hash
from ..timeutil import iso_now

router = APIRouter(prefix="/api/auth", tags=["auth"])


LOGIN_WINDOW_SECONDS = 300
LOGIN_ATTEMPT_LIMIT = 5
# Throttled attempts run one at a time; a caller waiting longer than this gets 429.
LOGIN_QUEUE_SECONDS = 20
logger = logging.getLogger("ssl_sync.auth")
_proxy_warning_sent = False


def _login_bucket(address: str) -> str:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return f"ip:{address}"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return f"ip:{ip.ipv4_mapped}"
        return f"ip:{ipaddress.ip_network((ip, 64), strict=False)}"
    return f"ip:{ip}"


def _reserve_login_attempt(db: Database, bucket: str) -> tuple[float, int | None]:
    """Count an attempt and return (delay, retry_after). retry_after is set when the IP is blocked."""
    now = int(time.time())
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM login_attempts WHERE expires_at <= ?", (now,))
        blocked = conn.execute(
            "SELECT expires_at FROM login_attempts WHERE bucket = ? AND attempts >= ?",
            (bucket, LOGIN_ATTEMPT_LIMIT),
        ).fetchone()
        if blocked is None:
            conn.execute(
                "INSERT INTO login_attempts VALUES (?, 1, ?) "
                "ON CONFLICT(bucket) DO UPDATE SET attempts = attempts + 1",
                (bucket, now + LOGIN_WINDOW_SECONDS),
            )
        # This installation has one admin. Count across peers without storing submitted names.
        attempts = conn.execute(
            "INSERT INTO login_attempts VALUES ('account:admin', 1, ?) "
            "ON CONFLICT(bucket) DO UPDATE SET attempts = attempts + 1 RETURNING attempts",
            (now + LOGIN_WINDOW_SECONDS,),
        ).fetchone()[0]
    delay = 0.0 if attempts <= LOGIN_ATTEMPT_LIMIT else min(2.0, 0.25 * 2 ** min(3, attempts - LOGIN_ATTEMPT_LIMIT - 1))
    if blocked is not None:
        # A blocked address may still sign in with the right password, but only through the slow lane.
        return max(delay, 1.0), max(1, blocked[0] - now)
    return delay, None


async def _pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _check_credentials(auth_state: dict[str, object], username: str, password: str) -> bool:
    stored_username = str(auth_state.get("username") or "")
    valid_username = secrets.compare_digest(username.encode("utf-8"), stored_username.encode("utf-8"))
    valid_password = verify_password_hash(str(auth_state.get("passwordHash") or ""), password)
    return valid_username and valid_password


def _warn_untrusted_proxy(request: Request) -> None:
    global _proxy_warning_sent
    if _proxy_warning_sent or not request.headers.get("x-forwarded-for") or os.getenv("FORWARDED_ALLOW_IPS", "").strip():
        return
    _proxy_warning_sent = True
    logger.warning(
        "Login request carries X-Forwarded-For from %s but FORWARDED_ALLOW_IPS is unset; "
        "every client behind this proxy shares one login limit.",
        request.client.host if request.client else "unknown",
    )


def _load_auth_state(db: Database) -> dict[str, object]:
    row = db.query_one("SELECT value FROM app_settings WHERE key = 'auth'")
    return merged_auth_state(row["value"] if row else None)


def _build_status(state: dict[str, object]) -> AuthStatusResponse:
    initialized = bool(state.get("initialized"))
    return AuthStatusResponse(initialized=initialized, setupRequired=not initialized)


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(request: Request) -> AuthStatusResponse:
    db: Database = request.app.state.db
    return _build_status(_load_auth_state(db))


@router.get("/account", response_model=AuthAccountResponse)
async def auth_account(
    request: Request,
    _admin: dict[str, object] = Depends(require_admin),
) -> AuthAccountResponse:
    db: Database = request.app.state.db
    state = _load_auth_state(db)
    return AuthAccountResponse(username=str(state.get("username") or ""))


@router.post("/bootstrap")
async def bootstrap(payload: BootstrapRequest, request: Request) -> dict[str, str]:
    db: Database = request.app.state.db
    config: AppConfig = request.app.state.config
    current = _load_auth_state(db)
    if bool(current.get("initialized")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "Initial setup has already been completed", "setupRequired": False},
        )

    username = payload.username.strip()
    password = payload.password
    if not username:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"error": "Username is required"})
    if len(password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "Password must be at least 8 characters long"},
        )

    now = iso_now()
    auth_state = {
        "initialized": True,
        "username": username,
        "passwordHash": hash_password(password),
        "createdAt": now,
        "updatedAt": now,
    }
    with db.connect() as conn:
        changed = conn.execute(
            "UPDATE app_settings SET value = ?, updated_at = ? WHERE key = 'auth' "
            "AND NOT json_extract(value, '$.initialized')",
            (dumps(auth_state), now),
        ).rowcount
    if not changed:
        raise HTTPException(status_code=409, detail={"error": "Initial setup has already been completed", "setupRequired": False})
    request.state.audit_actor = username
    return {"token": create_admin_token(config, auth_state)}


@router.patch("/account", response_model=AuthAccountUpdateResponse)
async def update_account(
    payload: AccountUpdateRequest,
    request: Request,
    _admin: dict[str, object] = Depends(require_admin),
) -> AuthAccountUpdateResponse:
    db: Database = request.app.state.db
    auth_state = _load_auth_state(db)
    if not bool(auth_state.get("initialized")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "Initial setup is required", "setupRequired": True},
        )

    username = payload.username.strip()
    current_password = payload.currentPassword
    new_password = payload.newPassword
    if not username:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"error": "Username is required"})
    if not current_password:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"error": "Current password is required"})

    stored_username = str(auth_state.get("username") or "")
    stored_password_hash = str(auth_state.get("passwordHash") or "")
    if not verify_password_hash(stored_password_hash, current_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "Current password is incorrect"},
        )

    if not new_password and username == stored_username:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "No account changes were provided"},
        )

    if new_password and len(new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "New password must be at least 8 characters long"},
        )

    now = iso_now()
    auth_state.update(
        {
            "initialized": True,
            "username": username,
            "passwordHash": hash_password(new_password) if new_password else stored_password_hash,
            "updatedAt": now,
        }
    )
    if not auth_state.get("createdAt"):
        auth_state["createdAt"] = now
    with db.connect() as conn:
        changed = conn.execute(
            "UPDATE app_settings SET value = ?, updated_at = ? WHERE key = 'auth' "
            "AND json_extract(value, '$.username') = ? AND json_extract(value, '$.passwordHash') = ?",
            (dumps(auth_state), now, stored_username, stored_password_hash),
        ).rowcount
    if not changed:
        raise HTTPException(status_code=409, detail={"error": "Account changed. Sign in again and retry."})
    return AuthAccountUpdateResponse(username=username, token=create_admin_token(request.app.state.config, auth_state))


@router.post("/login")
async def login(payload: LoginRequest, request: Request) -> dict[str, str]:
    db: Database = request.app.state.db
    config: AppConfig = request.app.state.config
    auth_state = await asyncio.to_thread(_load_auth_state, db)
    if not bool(auth_state.get("initialized")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "Initial setup is required", "setupRequired": True},
        )

    _warn_untrusted_proxy(request)
    username = payload.username.strip()
    address = request.client.host if request.client else "unknown"
    bucket = _login_bucket(address)
    delay, retry_after = await asyncio.to_thread(_reserve_login_attempt, db, bucket)
    if delay:
        # Serialise throttled attempts so parallel guessing gains nothing, without holding worker threads.
        gate = getattr(request.app.state, "login_gate", None)
        if gate is None:
            gate = request.app.state.login_gate = asyncio.Lock()
        try:
            await asyncio.wait_for(gate.acquire(), LOGIN_QUEUE_SECONDS)
        except asyncio.TimeoutError:
            raise HTTPException(
                status_code=429,
                detail={"error": "Too many login attempts. Try again in a few minutes."},
                headers={"Retry-After": str(retry_after or LOGIN_QUEUE_SECONDS)},
            ) from None
        try:
            await _pause(delay)
            valid = await asyncio.to_thread(_check_credentials, auth_state, username, payload.password)
        finally:
            gate.release()
    else:
        valid = await asyncio.to_thread(_check_credentials, auth_state, username, payload.password)
    if not valid:
        if retry_after is not None:
            raise HTTPException(
                status_code=429,
                detail={"error": "Too many login attempts. Try again in a few minutes."},
                headers={"Retry-After": str(retry_after)},
            )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"error": "Invalid credentials"})
    await asyncio.to_thread(db.execute, "DELETE FROM login_attempts WHERE bucket IN (?, 'account:admin')", (bucket,))
    request.state.audit_actor = str(auth_state.get("username") or "")
    return {"token": create_admin_token(config, auth_state)}
