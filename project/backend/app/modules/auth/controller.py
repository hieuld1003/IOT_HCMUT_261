from __future__ import annotations

import ipaddress
import threading
import time
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database.session import get_db
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schema import (
    ChangePasswordRequest,
    LoginRequest,
    MeResponse,
    OkResponse,
    ResetPasswordRequest,
    StreamTokenResponse,
    TokenResponse,
)
from app.modules.auth.security import create_access_token, create_stream_token
from app.modules.auth.service import authenticate, change_password, get_user_token_version, reset_password

router = APIRouter(prefix="/auth", tags=["auth"])

# Rate limit chống brute-force cho /login và /reset-password - 2 endpoint duy nhất không
# yêu cầu Bearer token có sẵn. In-memory (đủ dùng vì backend chạy 1 process/instance, xem
# app/database/session.py không có kiến trúc multi-worker) - reset khi restart là chấp
# nhận được, không cần Redis chỉ cho việc này.
_RATE_LIMIT_WINDOW_SECONDS = 60
_RATE_LIMIT_MAX_ATTEMPTS = 8
_rate_lock = threading.Lock()
_attempt_log: dict[str, list[float]] = defaultdict(list)


def _prune_attempts_locked(now: float) -> None:
    window_start = now - _RATE_LIMIT_WINDOW_SECONDS
    stale_keys: list[str] = []
    for k, times in _attempt_log.items():
        fresh = [t for t in times if t >= window_start]
        if fresh:
            _attempt_log[k] = fresh
        else:
            stale_keys.append(k)
    for k in stale_keys:
        _attempt_log.pop(k, None)


def _check_rate_limit_blocked(key: str) -> None:
    now = time.monotonic()
    with _rate_lock:
        if len(_attempt_log) > 256:
            _prune_attempts_locked(now)
        window_start = now - _RATE_LIMIT_WINDOW_SECONDS
        attempts = [t for t in _attempt_log.get(key, []) if t >= window_start]
        if attempts:
            _attempt_log[key] = attempts
        else:
            _attempt_log.pop(key, None)
        if len(attempts) >= _RATE_LIMIT_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many attempts, please try again later")


def _record_failure(key: str) -> None:
    now = time.monotonic()
    with _rate_lock:
        window_start = now - _RATE_LIMIT_WINDOW_SECONDS
        attempts = [t for t in _attempt_log.get(key, []) if t >= window_start]
        attempts.append(now)
        _attempt_log[key] = attempts


def _clear_failures(key: str) -> None:
    with _rate_lock:
        _attempt_log.pop(key, None)


def _is_private_or_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


@router.post("/login", response_model=TokenResponse)
def login_endpoint(payload: LoginRequest, request: Request, db: Session = Depends(get_db)) -> TokenResponse:
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"login:{client_ip}"
    _check_rate_limit_blocked(rate_key)
    user = authenticate(db, payload.username, payload.password)
    if not user:
        _record_failure(rate_key)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    _clear_failures(rate_key)
    token, expires_in = create_access_token(user.username, token_version=user.token_version or 1)
    return TokenResponse(access_token=token, expires_in=expires_in, username=user.username)


@router.get("/me", response_model=MeResponse)
def me_endpoint(username: str = Depends(get_current_user)) -> MeResponse:
    return MeResponse(username=username)


@router.post("/stream-token", response_model=StreamTokenResponse)
def issue_stream_token_endpoint(
    username: str = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamTokenResponse:
    settings = get_settings()
    tv = get_user_token_version(username, db) or 1
    token, expires_in = create_stream_token(
        username,
        ttl_seconds=settings.stream_token_ttl_seconds,
        token_version=tv,
    )
    return StreamTokenResponse(stream_token=token, expires_in=expires_in)


@router.post("/change-password", response_model=OkResponse)
def change_password_endpoint(
    payload: ChangePasswordRequest,
    username: str = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OkResponse:
    ok = change_password(db, username, payload.old_password, payload.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    return OkResponse(message="Password changed successfully")


@router.post("/reset-password", response_model=OkResponse)
def reset_password_endpoint(payload: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)) -> OkResponse:
    client_ip = request.client.host if request.client else None
    if not _is_private_or_loopback(client_ip):
        raise HTTPException(status_code=403, detail="Password reset is only allowed from the local network")
    rate_key = f"reset:{client_ip}"
    _check_rate_limit_blocked(rate_key)

    ok = reset_password(db, payload.username, payload.new_password)
    if not ok:
        _record_failure(rate_key)
        raise HTTPException(status_code=404, detail="Account not found")
    _clear_failures(rate_key)
    return OkResponse(message="Password reset successfully")
