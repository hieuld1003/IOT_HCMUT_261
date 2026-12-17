from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt

from app.core.config import get_settings

settings = get_settings()


def create_access_token(username: str, token_version: int = 1) -> tuple[str, int]:
    """Trả (token, expires_in_seconds). `JWT_EXPIRE_MINUTES=0` (.env) => token KHÔNG BAO GIỜ
    hết hạn - bỏ hẳn claim "exp" (PyJWT chỉ kiểm tra hết hạn khi claim "exp" CÓ MẶT trong
    payload; thiếu claim này thì decode_token không bao giờ raise ExpiredSignatureError,
    không cần tự set 1 mốc "xa vô tận" giả). Khác 0 => hết hạn đúng sau số phút đã cấu hình
    như cũ."""
    now = datetime.now(timezone.utc)
    payload: dict = {"sub": username, "tv": int(token_version), "iat": now}
    if settings.jwt_expire_minutes > 0:
        expires_in = settings.jwt_expire_minutes * 60
        payload["exp"] = now + timedelta(seconds=expires_in)
    else:
        expires_in = 0
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, expires_in


def create_stream_token(username: str, ttl_seconds: int | None = None, token_version: int = 1) -> tuple[str, int]:
    """Issue short-lived JWT scoped strictly to WebSocket / WebRTC video streaming."""
    ttl = max(30, int(ttl_seconds or settings.stream_token_ttl_seconds))
    now = datetime.now(timezone.utc)
    payload = {
        "sub": username,
        "scope": "stream",
        "tv": int(token_version),
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, ttl


def decode_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except Exception:
        return None


def create_snapshot_token(path: str, ttl_seconds: int) -> str:
    """Token ngắn hạn CHỈ mở được đúng 1 file snapshot (claim "path"), không có "sub" nên
    không dùng được như JWT đăng nhập (get_current_user đòi "sub"). Dùng để nhúng sẵn vào
    image_url trả về từ API, thay cho việc gắn thẳng JWT đăng nhập lên URL ảnh - xem
    get_snapshot_access (auth/dependencies.py) và Settings.snapshot_token_ttl_seconds."""
    now = datetime.now(timezone.utc)
    payload = {
        "scope": "snapshot",
        "path": path,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
