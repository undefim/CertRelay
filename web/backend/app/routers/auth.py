from __future__ import annotations

import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..config import AppConfig
from ..db import Database, dumps, merged_auth_state
from ..schemas import AccountUpdateRequest, AuthAccountResponse, AuthAccountUpdateResponse, AuthStatusResponse, BootstrapRequest, LoginRequest
from ..security import create_admin_token, hash_password, hash_secret, require_admin, verify_password_hash
from ..timeutil import iso_now

router = APIRouter(prefix="/api/auth", tags=["auth"])


LOGIN_WINDOW_SECONDS = 300
LOGIN_ATTEMPT_LIMIT = 5


def _reserve_login_attempt(db: Database, buckets: tuple[str, str]) -> None:
    now = int(time.time())
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM login_attempts WHERE expires_at <= ?", (now,))
        blocked = conn.execute(
            "SELECT MAX(expires_at) FROM login_attempts WHERE bucket IN (?, ?) AND attempts >= ?",
            (*buckets, LOGIN_ATTEMPT_LIMIT),
        ).fetchone()[0]
        if blocked is not None:
            raise HTTPException(
                status_code=429,
                detail={"error": "Too many login attempts. Try again in a few minutes."},
                headers={"Retry-After": str(blocked - now)},
            )
        conn.executemany(
            "INSERT INTO login_attempts VALUES (?, 1, ?) "
            "ON CONFLICT(bucket) DO UPDATE SET attempts = attempts + 1",
            [(bucket, now + LOGIN_WINDOW_SECONDS) for bucket in buckets],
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
def login(payload: LoginRequest, request: Request) -> dict[str, str]:
    db: Database = request.app.state.db
    config: AppConfig = request.app.state.config
    auth_state = _load_auth_state(db)
    if not bool(auth_state.get("initialized")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "Initial setup is required", "setupRequired": True},
        )

    stored_username = str(auth_state.get("username") or "")
    stored_password_hash = str(auth_state.get("passwordHash") or "")
    username = payload.username.strip()
    from .node import _observed_client_ip

    address = _observed_client_ip(request) or (request.client.host if request.client else "unknown")
    buckets = (f"ip:{address}", f"user:{hash_secret(username.casefold())}")
    _reserve_login_attempt(db, buckets)
    valid_username = secrets.compare_digest(username.encode("utf-8"), stored_username.encode("utf-8"))
    valid_password = verify_password_hash(stored_password_hash, payload.password)
    if not (valid_username and valid_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"error": "Invalid credentials"})
    db.execute("DELETE FROM login_attempts WHERE bucket IN (?, ?)", buckets)
    return {"token": create_admin_token(config, auth_state)}
