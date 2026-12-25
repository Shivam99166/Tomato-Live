from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import hmac
from typing import Callable

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt

from app.core.config import settings
from app.core.errors import AppError


class Role(str, Enum):
    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


bearer_scheme = HTTPBearer(auto_error=False)


def create_access_token(subject: str, role: Role, expires_minutes: int | None = None) -> str:
    expire_delta = timedelta(minutes=expires_minutes or settings.JWT_EXPIRE_MINUTES)
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "role": role.value,
        "iat": int(now.timestamp()),
        "exp": int((now + expire_delta).timestamp()),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise AppError("TOKEN_EXPIRED", "Access token has expired", status_code=401) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError("INVALID_TOKEN", "Invalid access token", status_code=401) from exc


def get_current_actor(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict:
    if credentials is None or not credentials.credentials:
        raise AppError("UNAUTHORIZED", "Missing bearer token", status_code=401)
    payload = decode_access_token(credentials.credentials)
    if "sub" not in payload or "role" not in payload:
        raise AppError("INVALID_TOKEN", "Token missing required claims", status_code=401)
    return {"id": payload["sub"], "role": Role(payload["role"])}


def require_roles(*allowed_roles: Role) -> Callable:
    def _dependency(actor: dict = Depends(get_current_actor)) -> dict:
        if actor["role"] not in allowed_roles:
            raise AppError("FORBIDDEN", "Insufficient role permissions", status_code=403)
        return actor

    return _dependency


def verify_hmac_signature(secret: str, timestamp: str, raw_body: bytes, signature_v1: str) -> bool:
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_v1)
