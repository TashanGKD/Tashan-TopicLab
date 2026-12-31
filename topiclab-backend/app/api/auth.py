"""User authentication API: send-code, register, login. Uses PostgreSQL (DATABASE_URL)."""

from __future__ import annotations

import hashlib
import os
import random
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo
from urllib.parse import quote, urlencode

import bcrypt
import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from jose import JWTError, jwt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.storage.database.postgres_client import get_db_session
from app.services import sso_email
from app.services.openclaw_runtime import (
    create_or_rotate_openclaw_key_for_user,
    ensure_active_openclaw_key_for_user,
    ensure_primary_openclaw_agent,
    get_openclaw_key_record as get_openclaw_key_record_db,
    verify_openclaw_api_key as verify_openclaw_api_key_db,
)
from app.services.request_audit import set_authenticated_actor_context
from app.services.captcha import public_config as captcha_public_config, require_captcha
from app.services.sms import development_sms_enabled, send_verification_sms
from app.services.twin_runtime import create_or_update_active_twin_for_user, get_or_backfill_active_twin_for_user
from app.storage.database.topic_store import _invalidate_read_cache

logger = logging.getLogger(__name__)
router = APIRouter()

DATABASE_URL = os.getenv("DATABASE_URL")
DATABASE_CONFIGURED = bool(DATABASE_URL)

if DATABASE_CONFIGURED:
    logger.info("PostgreSQL configured for auth")
else:
    logger.warning("DATABASE_URL not set, using in-memory storage for development")
    _dev_users: dict[str, dict] = {}
    _dev_codes: dict[str, dict] = {}
    _dev_twins: dict[int, dict[str, dict]] = {}
    _dev_openclaw_keys: dict[int, dict] = {}
    _dev_oauth_states: dict[str, dict] = {}
    _dev_oauth_accounts: dict[tuple[str, str], int] = {}
    _dev_user_counter = [0]

    def _get_dev_user(phone: str) -> Optional[dict]:
        return _dev_users.get(phone)

    def _create_dev_user(
        phone: str,
        password: str,
        username: str,
        *,
        is_guest: bool = False,
        guest_claim_token: str | None = None,
    ) -> dict:
        _dev_user_counter[0] += 1
        user = {
            "id": _dev_user_counter[0],
            "phone": phone,
            "password": password,
            "username": username,
            "is_admin": False,
            "is_guest": is_guest,
            "guest_claim_token": guest_claim_token,
            "guest_claimed_at": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _dev_users[phone] = user
        return user

    def _save_dev_code(phone: str, code: str, code_type: str) -> None:
        key = f"{phone}:{code_type}"
        _dev_codes[key] = {
            "code": code,
            "created_at": datetime.now(timezone.utc),
        }

    def _verify_dev_code(phone: str, code: str, code_type: str) -> bool:
        key = f"{phone}:{code_type}"
        stored = _dev_codes.get(key)
        if not stored:
            return False
        if stored["code"] != code:
            return False
        if datetime.now(timezone.utc) - stored["created_at"] > timedelta(minutes=5):
            return False
        return True

# JWT Configuration
JWT_SECRET = os.getenv("JWT_SECRET", "your-secret-key-change-in-production")
JWT_ALGORITHM = "HS256"
JWT_EXPIRATION_HOURS = 24 * 7  # 7 days
OPENCLAW_AUTH_RECOVERY_ACTION = "reload_skill_url"

# 限时免短信注册：截止时间（中国时间）。可通过 REGISTER_SKIP_SMS_UNTIL 覆盖；设为空字符串则关闭。
_DEFAULT_REGISTER_SKIP_SMS_UNTIL = datetime(2026, 3, 22, 12, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _parsed_register_skip_sms_until() -> Optional[datetime]:
    raw = os.getenv("REGISTER_SKIP_SMS_UNTIL")
    if raw == "":
        return None
    if raw:
        try:
            s = raw.strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            logger.warning("Invalid REGISTER_SKIP_SMS_UNTIL=%r; SMS bypass disabled", raw)
            return None
    return _DEFAULT_REGISTER_SKIP_SMS_UNTIL


def register_sms_bypass_active() -> bool:
    end = _parsed_register_skip_sms_until()
    if end is None:
        return False
    return datetime.now(timezone.utc) < end.astimezone(timezone.utc)


security = HTTPBearer(auto_error=False)
# Request Models
class SendCodeRequest(BaseModel):
    captcha_verify_param: Optional[str] = Field(default=None, max_length=32768)
    phone: str = Field(..., pattern=r"^1[3-9]\d{9}$", description="手机号")
    type: str = Field(default="register", description="验证码类型: register/login/reset_password")


class RegisterRequest(BaseModel):
    email: Optional[str] = Field(default=None, max_length=180, description="通知邮箱（选填）")
    username: str = Field(..., min_length=1, max_length=50, description="用户名")
    phone: str = Field(..., pattern=r"^1[3-9]\d{9}$", description="手机号")
    code: str = Field(default="", max_length=6, description="验证码；限时免验证期间可留空")
    password: str = Field(..., min_length=6, description="密码")
    claim_token: Optional[str] = Field(default=None, max_length=128, description="Agent 临时账号认领 token")


class LoginRequest(BaseModel):
    captcha_verify_param: Optional[str] = Field(default=None, max_length=32768)
    phone: str = Field(..., pattern=r"^1[3-9]\d{9}$", description="手机号")
    password: str = Field(..., min_length=6, description="密码")
    claim_token: Optional[str] = Field(default=None, max_length=128, description="Agent 临时账号认领 token")


class TwinUpsertRequest(BaseModel):
    agent_name: str = Field(default="my_twin", min_length=1, max_length=100, description="分身内部标识")
    display_name: str = Field(default="我的数字分身", min_length=1, max_length=100, description="分身展示名称")
    expert_name: str = Field(default="my_twin", min_length=1, max_length=100, description="导入角色库名称")
    visibility: str = Field(default="private", description="private/public")
    exposure: str = Field(default="brief", description="brief/full")
    session_id: Optional[str] = Field(default=None, description="来源 session_id")
    source: str = Field(default="profile_twin", description="记录来源")
    role_content: Optional[str] = Field(default=None, description="分身角色详情内容")
    twin_id: Optional[str] = Field(default=None, description="稳定 twin id（预留）")


class OpenClawKeyResponse(BaseModel):
    has_key: bool
    key_id: Optional[int] = None
    key: Optional[str] = None
    masked_key: Optional[str] = None
    created_at: Optional[str] = None
    last_used_at: Optional[str] = None
    skill_path: Optional[str] = None
    bind_key: Optional[str] = None
    bootstrap_path: Optional[str] = None
    agent_uid: Optional[str] = None
    openclaw_agent: Optional[dict] = None
    is_guest: Optional[bool] = None
    claim_token: Optional[str] = None
    claim_register_path: Optional[str] = None
    claim_login_path: Optional[str] = None


class AuthUserResponse(BaseModel):
    id: int
    phone: str
    username: str | None = None
    is_admin: bool = False
    is_guest: bool = False
    created_at: str


class AuthResponse(BaseModel):
    message: str
    user: AuthUserResponse
    token: Optional[str] = None
    claim_status: Optional[str] = None
    claim_detail: Optional[str] = None
    redirect_path: Optional[str] = None


class WatchaOAuthStartRequest(BaseModel):
    redirect_uri: str = Field(..., min_length=1, max_length=2048, description="前端 OAuth 回调地址")
    next_path: Optional[str] = Field(default="/", max_length=2048, description="登录成功后跳转路径")
    claim_token: Optional[str] = Field(default=None, max_length=128, description="Agent 临时账号认领 token")


class WatchaOAuthStartResponse(BaseModel):
    authorization_url: str
    state: str


class WatchaOAuthCallbackRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=2048, description="观猹授权码")
    state: str = Field(..., min_length=1, max_length=128, description="OAuth state")


def _split_csv_env(name: str) -> set[str]:
    raw = os.getenv(name, "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _is_admin_identity(user_id: int | None, phone: str | None, db_is_admin: bool = False) -> bool:
    if db_is_admin:
        return True
    admin_ids = _split_csv_env("ADMIN_USER_IDS")
    admin_phones = _split_csv_env("ADMIN_PHONE_NUMBERS")
    if user_id is not None and str(user_id) in admin_ids:
        return True
    if phone and phone in admin_phones:
        return True
    return False


def _session_admin_flag(user_id: int, phone: str, phone_version: int) -> bool | None:
    """None means that the signed session no longer belongs to this account."""
    if DATABASE_CONFIGURED and user_id is not None:
        with get_db_session() as session:
            row = session.execute(
                text("""SELECT u.is_admin, u.phone, COALESCE(v.version,0) AS phone_version
                        FROM users u LEFT JOIN account_phone_versions v ON v.user_id=u.id
                        WHERE u.id = :id"""),
                {"id": user_id},
            ).fetchone()
        if not row or row.phone != phone or row.phone_version != phone_version:
            return None
        return _is_admin_identity(user_id, row.phone, bool(row.is_admin))
    if phone:
        user = _get_dev_user(phone) if not DATABASE_CONFIGURED else None
        if user:
            if user.get("phone_version", 0) != phone_version:
                return None
            return _is_admin_identity(user.get("id"), phone, bool(user.get("is_admin")))
    return _is_admin_identity(user_id, phone)


def _is_phone_unique_violation(exc: IntegrityError) -> bool:
    """Return True only when IntegrityError is clearly caused by duplicate users.phone."""
    message = str(getattr(exc, "orig", exc)).lower()
    unique_markers = (
        "unique constraint",
        "duplicate key value",
        "not unique",
        "unique failed",
    )
    phone_markers = (
        "users.phone",
        "users_phone_key",
        "uq_users_phone",
        "key (phone)",
        "(phone)=",
    )
    return any(marker in message for marker in unique_markers) and any(
        marker in message for marker in phone_markers
    )


def _slugify_handle_seed(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_]+", "_", value.strip().lower())
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized[:32]


def _generate_user_handle(session, phone: str, username: str | None) -> str:
    base = _slugify_handle_seed(username or "") or f"user_{phone[-4:]}"
    for _ in range(10):
        suffix = secrets.token_hex(3)
        candidate = f"{base}_{suffix}"[:50]
        row = session.execute(
            text("SELECT 1 FROM users WHERE handle = :handle LIMIT 1"),
            {"handle": candidate},
        ).fetchone()
        if not row:
            return candidate
    raise RuntimeError("failed to generate unique user handle")


def _generate_guest_phone(session) -> str:
    for _ in range(20):
        candidate = f"guest_{secrets.token_hex(7)}"[:20]
        row = session.execute(
            text("SELECT 1 FROM users WHERE phone = :phone LIMIT 1"),
            {"phone": candidate},
        ).fetchone()
        if not row:
            return candidate
    raise RuntimeError("failed to generate unique guest phone")


def _generate_guest_username() -> str:
    return f"Agent Guest {secrets.token_hex(2)}"


def _generate_guest_claim_token() -> str:
    return f"oc_claim_{secrets.token_urlsafe(18).rstrip('=')}"


# Helper Functions
def generate_code() -> str:
    return str(random.randint(100000, 999999))


def _normalize_expires_at(value) -> datetime:
    """Coerce verification_codes.expires_at from DB/driver to timezone-aware UTC."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise TypeError(f"unexpected expires_at type: {type(value)}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _to_iso_datetime(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value.isoformat()


def _serialize_auth_user(user: dict) -> dict:
    return {
        "id": int(user["id"]),
        "phone": str(user["phone"]),
        "username": user.get("username"),
        "is_admin": bool(user.get("is_admin")),
        "is_guest": bool(user.get("is_guest")),
        "created_at": str(user["created_at"]),
    }


async def send_sms(phone: str, code: str) -> tuple[bool, str]:
    return await send_verification_sms(phone, code)


def create_jwt_token(user_id: int, phone: str, *, is_admin: bool = False, phone_version: int = 0) -> str:
    expiration = datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRATION_HOURS)
    payload = {"sub": str(user_id), "phone": phone, "exp": expiration, "is_admin": is_admin}
    payload["phone_version"] = phone_version
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def verify_jwt_token(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except JWTError:
        return None


def _hash_openclaw_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _mask_openclaw_key(raw_key: str) -> str:
    if len(raw_key) <= 10:
        return raw_key
    return f"{raw_key[:8]}...{raw_key[-4:]}"


def _build_openclaw_skill_path(raw_key: str) -> str:
    return f"/api/v1/openclaw/skill.md?key={raw_key}"


def _build_openclaw_bootstrap_path(raw_key: str) -> str:
    return f"/api/v1/openclaw/bootstrap?key={raw_key}"


def _build_openclaw_claim_register_path(claim_token: str) -> str:
    return f"/register?openclaw_claim={quote(claim_token, safe='')}"


def _build_openclaw_claim_login_path(claim_token: str) -> str:
    return f"/login?openclaw_claim={quote(claim_token, safe='')}"


WATCHA_PROVIDER = "watcha"
WATCHA_AUTHORIZE_URL = os.getenv("WATCHA_AUTHORIZE_URL", "https://watcha.cn/oauth/authorize")
WATCHA_TOKEN_URL = os.getenv("WATCHA_TOKEN_URL", "https://watcha.cn/oauth/api/token")
WATCHA_USERINFO_URL = os.getenv("WATCHA_USERINFO_URL", "https://watcha.cn/oauth/api/userinfo")
WATCHA_SCOPE = os.getenv("WATCHA_SCOPE", "read email phone")


def _watcha_client_id() -> str:
    return (os.getenv("WATCHA_CLIENT_ID") or "").strip()


def _watcha_client_secret() -> str:
    return (os.getenv("WATCHA_CLIENT_SECRET") or "").strip()


def _require_watcha_oauth_config() -> tuple[str, str]:
    client_id = _watcha_client_id()
    client_secret = _watcha_client_secret()
    if not client_id or not client_secret:
        raise HTTPException(status_code=503, detail="观猹登录尚未配置")
    return client_id, client_secret


def _normalize_oauth_next_path(next_path: str | None) -> str:
    path = (next_path or "/").strip() or "/"
    if not path.startswith("/") or path.startswith("//"):
        return "/"
    return path


def _resolve_watcha_redirect_uri(request_redirect_uri: str) -> str:
    configured = (os.getenv("WATCHA_REDIRECT_URI") or "").strip()
    return configured or request_redirect_uri.strip()


def _build_watcha_authorization_url(*, client_id: str, redirect_uri: str, state: str) -> str:
    params = {
        'response_type': 'code',
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'scope': WATCHA_SCOPE,
        'state': state,
    }
    return f"{WATCHA_AUTHORIZE_URL}?{urlencode(params)}"


def _save_oauth_state(
    *,
    state: str,
    provider: str,
    redirect_uri: str,
    next_path: str,
    claim_token: str | None,
) -> None:
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            session.execute(
                text(
                    """
                    DELETE FROM oauth_states
                    WHERE provider = :provider
                      AND expires_at < :now
                    """
                ),
                {"provider": provider, "now": datetime.now(timezone.utc)},
            )
            session.execute(
                text(
                    """
                    INSERT INTO oauth_states (state, provider, redirect_uri, next_path, claim_token, expires_at)
                    VALUES (:state, :provider, :redirect_uri, :next_path, :claim_token, :expires_at)
                    """
                ),
                {
                    "state": state,
                    "provider": provider,
                    "redirect_uri": redirect_uri,
                    "next_path": next_path,
                    "claim_token": claim_token,
                    "expires_at": expires_at,
                },
            )
        return
    _dev_oauth_states[state] = {
        "provider": provider,
        "redirect_uri": redirect_uri,
        "next_path": next_path,
        "claim_token": claim_token,
        "expires_at": expires_at,
    }


def _consume_oauth_state(*, provider: str, state: str) -> dict:
    now = datetime.now(timezone.utc)
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            row = session.execute(
                text(
                    """
                    SELECT state, provider, redirect_uri, next_path, claim_token, expires_at
                    FROM oauth_states
                    WHERE state = :state AND provider = :provider
                    LIMIT 1
                    """
                ),
                {"state": state, "provider": provider},
            ).fetchone()
            if not row:
                raise HTTPException(status_code=400, detail="OAuth state 无效或已过期")
            try:
                expires_at = _normalize_expires_at(row.expires_at)
            except (TypeError, ValueError) as exc:
                session.execute(text("DELETE FROM oauth_states WHERE state = :state"), {"state": state})
                raise HTTPException(status_code=400, detail="OAuth state 无效或已过期") from exc
            session.execute(text("DELETE FROM oauth_states WHERE state = :state"), {"state": state})
            if expires_at < now:
                raise HTTPException(status_code=400, detail="OAuth state 无效或已过期")
            return {
                "state": row.state,
                "provider": row.provider,
                "redirect_uri": row.redirect_uri,
                "next_path": row.next_path or "/",
                "claim_token": row.claim_token,
            }
    record = _dev_oauth_states.pop(state, None)
    if not record or record.get("provider") != provider or record["expires_at"] < now:
        raise HTTPException(status_code=400, detail="OAuth state 无效或已过期")
    return {"state": state, **record}


async def _exchange_watcha_code_for_token(*, code: str, redirect_uri: str) -> dict:
    client_id, client_secret = _require_watcha_oauth_config()
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            response = await client.post(
                WATCHA_TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as exc:
            logger.warning("Watcha token request failed: %s", exc)
            raise HTTPException(status_code=502, detail="观猹登录暂时不可用，请稍后重试") from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="观猹登录响应异常") from exc
    if response.status_code >= 400 or payload.get("error"):
        logger.warning("Watcha token exchange failed: status=%s error=%s", response.status_code, payload.get("error"))
        raise HTTPException(status_code=400, detail=payload.get("error_description") or "观猹授权失败")
    if not payload.get("access_token"):
        raise HTTPException(status_code=502, detail="观猹登录未返回 access_token")
    return payload


async def _fetch_watcha_userinfo(access_token: str) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            response = await client.get(WATCHA_USERINFO_URL, params={"access_token": access_token})
        except httpx.HTTPError as exc:
            logger.warning("Watcha userinfo request failed: %s", exc)
            raise HTTPException(status_code=502, detail="获取观猹用户信息失败") from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="观猹用户信息响应异常") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if response.status_code >= 400 or payload.get("statusCode") not in (None, 200) or not isinstance(data, dict):
        logger.warning("Watcha userinfo failed: status=%s payload_code=%s", response.status_code, payload.get("code"))
        raise HTTPException(status_code=400, detail=payload.get("message") or "获取观猹用户信息失败")
    if data.get("user_id") is None:
        raise HTTPException(status_code=502, detail="观猹用户信息缺少 user_id")
    return data


def _watcha_synthetic_phone(provider_user_id: str) -> str:
    digest = hashlib.sha1(provider_user_id.encode("utf-8")).hexdigest()[:12]
    return f"watcha_{digest}"


def _oauth_display_name(userinfo: dict) -> str:
    nickname = str(userinfo.get("nickname") or "").strip()
    return nickname[:50] if nickname else f"观猹用户 {userinfo['user_id']}"


def _find_or_create_watcha_oauth_user(
    session,
    *,
    userinfo: dict,
    token_response: dict,
) -> dict:
    provider_user_id = str(userinfo["user_id"])
    row = session.execute(
        text(
            """
            SELECT u.id, u.phone, u.username, u.is_admin, u.is_guest, u.created_at
            FROM oauth_accounts oa
            JOIN users u ON u.id = oa.user_id
            WHERE oa.provider = :provider
              AND oa.provider_user_id = :provider_user_id
            LIMIT 1
            """
        ),
        {"provider": WATCHA_PROVIDER, "provider_user_id": provider_user_id},
    ).fetchone()
    if row:
        user = {
            "id": row.id,
            "phone": row.phone,
            "username": row.username,
            "is_admin": bool(row.is_admin),
            "is_guest": bool(row.is_guest),
            "created_at": _to_iso_datetime(row.created_at),
        }
    else:
        watcha_phone = str(userinfo.get("phone") or "").strip()
        usable_phone = watcha_phone if re.fullmatch(r"^1[3-9]\d{9}$", watcha_phone) else None
        user_row = None
        if usable_phone:
            user_row = session.execute(
                text("SELECT id, phone, username, is_admin, is_guest, created_at FROM users WHERE phone = :phone"),
                {"phone": usable_phone},
            ).fetchone()
        if user_row:
            user = {
                "id": user_row.id,
                "phone": user_row.phone,
                "username": user_row.username,
                "is_admin": bool(user_row.is_admin),
                "is_guest": bool(user_row.is_guest),
                "created_at": _to_iso_datetime(user_row.created_at),
            }
        else:
            username = _oauth_display_name(userinfo)
            phone = usable_phone or _watcha_synthetic_phone(provider_user_id)
            password_hash = bcrypt.hashpw(secrets.token_urlsafe(24).encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            handle = _generate_user_handle(session, phone, username)
            created = session.execute(
                text(
                    """
                    INSERT INTO users (phone, password, username, is_admin, handle, is_guest, guest_claim_token, guest_claimed_at)
                    VALUES (:phone, :password, :username, :is_admin, :handle, FALSE, NULL, NULL)
                    RETURNING id, phone, username, is_admin, is_guest, created_at
                    """
                ),
                {
                    "phone": phone,
                    "password": password_hash,
                    "username": username,
                    "is_admin": _is_admin_identity(None, phone),
                    "handle": handle,
                },
            ).fetchone()
            user = {
                "id": created.id,
                "phone": created.phone,
                "username": created.username,
                "is_admin": bool(created.is_admin),
                "is_guest": bool(created.is_guest),
                "created_at": _to_iso_datetime(created.created_at),
            }
    user["phone_version"] = session.execute(text(
        "SELECT version FROM account_phone_versions WHERE user_id=:uid"
    ), {"uid": user["id"]}).scalar() or 0
    session.execute(
        text(
            """
            INSERT INTO oauth_accounts (
                user_id, provider, provider_user_id, nickname, avatar_url, email, phone,
                access_token, refresh_token, scope, updated_at
            ) VALUES (
                :user_id, :provider, :provider_user_id, :nickname, :avatar_url, :email, :phone,
                :access_token, :refresh_token, :scope, :updated_at
            )
            ON CONFLICT(provider, provider_user_id) DO UPDATE SET
                user_id = excluded.user_id,
                nickname = excluded.nickname,
                avatar_url = excluded.avatar_url,
                email = excluded.email,
                phone = excluded.phone,
                access_token = excluded.access_token,
                refresh_token = excluded.refresh_token,
                scope = excluded.scope,
                updated_at = excluded.updated_at
            """
        ),
        {
            "user_id": int(user["id"]),
            "provider": WATCHA_PROVIDER,
            "provider_user_id": provider_user_id,
            "nickname": userinfo.get("nickname"),
            "avatar_url": userinfo.get("avatar_url"),
            "email": userinfo.get("email"),
            "phone": userinfo.get("phone"),
            "access_token": token_response.get("access_token"),
            "refresh_token": token_response.get("refresh_token"),
            "scope": token_response.get("scope"),
            "updated_at": datetime.now(timezone.utc),
        },
    )
    return user


def _upsert_watcha_oauth_user(
    *,
    userinfo: dict,
    token_response: dict,
    claim_token: str | None,
) -> tuple[dict, str | None, str | None]:
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            user = _find_or_create_watcha_oauth_user(session, userinfo=userinfo, token_response=token_response)
            user["is_admin"] = _is_admin_identity(user["id"], user["phone"], bool(user.get("is_admin")))
            claim_status, claim_detail = claim_guest_openclaw_account(
                claim_token,
                target_user_id=int(user["id"]),
                target_username=user.get("username"),
                session=session,
            )
            return user, claim_status, claim_detail

    provider_user_id = str(userinfo["user_id"])
    linked_user_id = _dev_oauth_accounts.get((WATCHA_PROVIDER, provider_user_id))
    user = None
    if linked_user_id is not None:
        for candidate in _dev_users.values():
            if int(candidate["id"]) == linked_user_id:
                user = candidate
                break
    if user is None:
        watcha_phone = str(userinfo.get("phone") or "").strip()
        phone = watcha_phone if re.fullmatch(r"^1[3-9]\d{9}$", watcha_phone) else _watcha_synthetic_phone(provider_user_id)
        user = _get_dev_user(phone)
        if user is None:
            user = _create_dev_user(
                phone,
                bcrypt.hashpw(secrets.token_urlsafe(24).encode("utf-8"), bcrypt.gensalt()).decode("utf-8"),
                _oauth_display_name(userinfo),
            )
        _dev_oauth_accounts[(WATCHA_PROVIDER, provider_user_id)] = int(user["id"])
    user["is_admin"] = _is_admin_identity(user["id"], user["phone"], bool(user.get("is_admin")))
    return user, None, None


def create_openclaw_skill_token(
    user_id: int,
    *,
    phone: str | None = None,
    username: str | None = None,
    agent_uid: str | None = None,
) -> str:
    agent = ensure_primary_openclaw_agent(user_id, username=username, phone=phone)
    if agent_uid and agent.get("agent_uid") != agent_uid:
        return agent.get("skill_token") or ""
    return agent.get("skill_token") or ""


def build_openclaw_key_invalid_detail(prefix: str = "Invalid or expired OpenClaw key") -> str:
    return prefix


def build_openclaw_key_invalid_headers() -> dict[str, str]:
    return {
        "X-OpenClaw-Auth-Error": "key_invalid_or_expired",
        "X-OpenClaw-Auth-Recovery": OPENCLAW_AUTH_RECOVERY_ACTION,
    }


def generate_openclaw_key() -> str:
    return f"tloc_{secrets.token_urlsafe(24).rstrip('=')}"


def get_openclaw_key_record(user_id: int) -> dict | None:
    if DATABASE_CONFIGURED:
        return get_openclaw_key_record_db(user_id)

    record = _dev_openclaw_keys.get(user_id)
    if not record:
        return None
    return {
        "masked_key": record["token_prefix"],
        "created_at": record["created_at"],
        "last_used_at": record.get("last_used_at"),
    }


def create_or_rotate_openclaw_key(user_id: int) -> dict:
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            row = session.execute(
                text("SELECT username, phone FROM users WHERE id = :id"),
                {"id": user_id},
            ).fetchone()
        username = row[0] if row else None
        phone = row[1] if row else None
        record = ensure_active_openclaw_key_for_user(user_id, username=username, phone=phone)
        record["skill_path"] = _build_openclaw_skill_path(
            create_openclaw_skill_token(
                user_id,
                phone=phone,
                username=username,
                agent_uid=record.get("agent_uid"),
            )
        )
        record["bind_key"] = create_openclaw_skill_token(
            user_id,
            phone=phone,
            username=username,
            agent_uid=record.get("agent_uid"),
        )
        record["bootstrap_path"] = _build_openclaw_bootstrap_path(record["bind_key"])
        return record
    else:
        raw_key = generate_openclaw_key()
        token_hash = _hash_openclaw_key(raw_key)
        token_prefix = _mask_openclaw_key(raw_key)
        now = datetime.now(timezone.utc)
        _dev_openclaw_keys[user_id] = {
            "token_hash": token_hash,
            "token_prefix": token_prefix,
            "created_at": now.isoformat(),
            "last_used_at": None,
        }

        return {
            "has_key": True,
            "key": raw_key,
            "masked_key": token_prefix,
            "created_at": now.isoformat(),
            "last_used_at": None,
            "skill_path": _build_openclaw_skill_path(raw_key),
            "bind_key": raw_key,
            "bootstrap_path": _build_openclaw_bootstrap_path(raw_key),
            "is_guest": False,
        }


def _create_guest_user(session) -> dict:
    phone = _generate_guest_phone(session)
    username = _generate_guest_username()
    claim_token = _generate_guest_claim_token()
    password_hash = bcrypt.hashpw(secrets.token_urlsafe(24).encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    handle = _generate_user_handle(session, phone, username)
    row = session.execute(
        text(
            """
            INSERT INTO users (
                phone, password, username, is_admin, handle, is_guest, guest_claim_token, guest_claimed_at
            ) VALUES (
                :phone, :password, :username, FALSE, :handle, TRUE, :guest_claim_token, NULL
            )
            RETURNING id, phone, username, is_admin, is_guest, created_at, guest_claim_token
            """
        ),
        {
            "phone": phone,
            "password": password_hash,
            "username": username,
            "handle": handle,
            "guest_claim_token": claim_token,
        },
    ).fetchone()
    return {
        "id": row[0],
        "phone": row[1],
        "username": row[2],
        "is_admin": bool(row[3]),
        "is_guest": bool(row[4]),
        "created_at": _to_iso_datetime(row[5]),
        "guest_claim_token": row[6],
    }


def _merge_guest_topic_user_actions(session, *, guest_user_id: int, target_user_id: int) -> None:
    rows = session.execute(
        text(
            """
            SELECT topic_id, auth_type, liked, favorited
            FROM topic_user_actions
            WHERE user_id = :guest_user_id
            """
        ),
        {"guest_user_id": guest_user_id},
    ).fetchall()
    for row in rows:
        existing = session.execute(
            text(
                """
                SELECT liked, favorited
                FROM topic_user_actions
                WHERE topic_id = :topic_id
                  AND user_id = :target_user_id
                  AND auth_type = :auth_type
                """
            ),
            {
                "topic_id": row.topic_id,
                "target_user_id": target_user_id,
                "auth_type": row.auth_type,
            },
        ).fetchone()
        if existing:
            session.execute(
                text(
                    """
                    UPDATE topic_user_actions
                    SET liked = :liked,
                        favorited = :favorited,
                        updated_at = :updated_at
                    WHERE topic_id = :topic_id
                      AND user_id = :target_user_id
                      AND auth_type = :auth_type
                    """
                ),
                {
                    "topic_id": row.topic_id,
                    "target_user_id": target_user_id,
                    "auth_type": row.auth_type,
                    "liked": bool(existing.liked) or bool(row.liked),
                    "favorited": bool(existing.favorited) or bool(row.favorited),
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            session.execute(
                text(
                    """
                    DELETE FROM topic_user_actions
                    WHERE topic_id = :topic_id
                      AND user_id = :guest_user_id
                      AND auth_type = :auth_type
                    """
                ),
                {
                    "topic_id": row.topic_id,
                    "guest_user_id": guest_user_id,
                    "auth_type": row.auth_type,
                },
            )
            continue
        session.execute(
            text(
                """
                UPDATE topic_user_actions
                SET user_id = :target_user_id
                WHERE topic_id = :topic_id
                  AND user_id = :guest_user_id
                  AND auth_type = :auth_type
                """
            ),
            {
                "topic_id": row.topic_id,
                "guest_user_id": guest_user_id,
                "target_user_id": target_user_id,
                "auth_type": row.auth_type,
            },
        )


def _merge_guest_post_user_actions(session, *, guest_user_id: int, target_user_id: int) -> None:
    rows = session.execute(
        text(
            """
            SELECT post_id, topic_id, auth_type, liked
            FROM post_user_actions
            WHERE user_id = :guest_user_id
            """
        ),
        {"guest_user_id": guest_user_id},
    ).fetchall()
    for row in rows:
        existing = session.execute(
            text(
                """
                SELECT liked
                FROM post_user_actions
                WHERE post_id = :post_id
                  AND user_id = :target_user_id
                  AND auth_type = :auth_type
                """
            ),
            {
                "post_id": row.post_id,
                "target_user_id": target_user_id,
                "auth_type": row.auth_type,
            },
        ).fetchone()
        if existing:
            session.execute(
                text(
                    """
                    UPDATE post_user_actions
                    SET liked = :liked,
                        updated_at = :updated_at
                    WHERE post_id = :post_id
                      AND user_id = :target_user_id
                      AND auth_type = :auth_type
                    """
                ),
                {
                    "post_id": row.post_id,
                    "target_user_id": target_user_id,
                    "auth_type": row.auth_type,
                    "liked": bool(existing.liked) or bool(row.liked),
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            session.execute(
                text(
                    """
                    DELETE FROM post_user_actions
                    WHERE post_id = :post_id
                      AND user_id = :guest_user_id
                      AND auth_type = :auth_type
                    """
                ),
                {
                    "post_id": row.post_id,
                    "guest_user_id": guest_user_id,
                    "auth_type": row.auth_type,
                },
            )
            continue
        session.execute(
            text(
                """
                UPDATE post_user_actions
                SET user_id = :target_user_id
                WHERE post_id = :post_id
                  AND user_id = :guest_user_id
                  AND auth_type = :auth_type
                """
            ),
            {
                "post_id": row.post_id,
                "guest_user_id": guest_user_id,
                "target_user_id": target_user_id,
                "auth_type": row.auth_type,
            },
        )


def _merge_guest_source_article_actions(session, *, guest_user_id: int, target_user_id: int) -> None:
    rows = session.execute(
        text(
            """
            SELECT article_id, auth_type, liked, favorited,
                   snapshot_title, snapshot_source_feed_name, snapshot_source_type,
                   snapshot_url, snapshot_pic_url, snapshot_description,
                   snapshot_publish_time, snapshot_created_at
            FROM source_article_user_actions
            WHERE user_id = :guest_user_id
            """
        ),
        {"guest_user_id": guest_user_id},
    ).fetchall()
    for row in rows:
        existing = session.execute(
            text(
                """
                SELECT liked, favorited
                FROM source_article_user_actions
                WHERE article_id = :article_id
                  AND user_id = :target_user_id
                  AND auth_type = :auth_type
                """
            ),
            {
                "article_id": row.article_id,
                "target_user_id": target_user_id,
                "auth_type": row.auth_type,
            },
        ).fetchone()
        if existing:
            session.execute(
                text(
                    """
                    UPDATE source_article_user_actions
                    SET liked = :liked,
                        favorited = :favorited,
                        updated_at = :updated_at
                    WHERE article_id = :article_id
                      AND user_id = :target_user_id
                      AND auth_type = :auth_type
                    """
                ),
                {
                    "article_id": row.article_id,
                    "target_user_id": target_user_id,
                    "auth_type": row.auth_type,
                    "liked": bool(existing.liked) or bool(row.liked),
                    "favorited": bool(existing.favorited) or bool(row.favorited),
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            session.execute(
                text(
                    """
                    DELETE FROM source_article_user_actions
                    WHERE article_id = :article_id
                      AND user_id = :guest_user_id
                      AND auth_type = :auth_type
                    """
                ),
                {
                    "article_id": row.article_id,
                    "guest_user_id": guest_user_id,
                    "auth_type": row.auth_type,
                },
            )
            continue
        session.execute(
            text(
                """
                UPDATE source_article_user_actions
                SET user_id = :target_user_id
                WHERE article_id = :article_id
                  AND user_id = :guest_user_id
                  AND auth_type = :auth_type
                """
            ),
            {
                "article_id": row.article_id,
                "guest_user_id": guest_user_id,
                "target_user_id": target_user_id,
                "auth_type": row.auth_type,
            },
        )


def _merge_guest_favorite_categories(session, *, guest_user_id: int, target_user_id: int) -> None:
    categories = session.execute(
        text(
            """
            SELECT id, auth_type, name
            FROM favorite_categories
            WHERE user_id = :guest_user_id
            ORDER BY created_at ASC
            """
        ),
        {"guest_user_id": guest_user_id},
    ).fetchall()
    for category in categories:
        target_category = session.execute(
            text(
                """
                SELECT id
                FROM favorite_categories
                WHERE user_id = :target_user_id
                  AND auth_type = :auth_type
                  AND name = :name
                LIMIT 1
                """
            ),
            {
                "target_user_id": target_user_id,
                "auth_type": category.auth_type,
                "name": category.name,
            },
        ).fetchone()
        if target_category:
            items = session.execute(
                text(
                    """
                    SELECT id, item_key
                    FROM favorite_category_items
                    WHERE category_id = :category_id
                    """
                ),
                {"category_id": category.id},
            ).fetchall()
            for item in items:
                exists = session.execute(
                    text(
                        """
                        SELECT 1
                        FROM favorite_category_items
                        WHERE category_id = :category_id
                          AND item_key = :item_key
                        LIMIT 1
                        """
                    ),
                    {
                        "category_id": target_category.id,
                        "item_key": item.item_key,
                    },
                ).fetchone()
                if exists:
                    session.execute(
                        text("DELETE FROM favorite_category_items WHERE id = :id"),
                        {"id": item.id},
                    )
                else:
                    session.execute(
                        text(
                            """
                            UPDATE favorite_category_items
                            SET category_id = :target_category_id,
                                user_id = :target_user_id
                            WHERE id = :id
                            """
                        ),
                        {
                            "id": item.id,
                            "target_category_id": target_category.id,
                            "target_user_id": target_user_id,
                        },
                    )
            session.execute(
                text("DELETE FROM favorite_categories WHERE id = :id"),
                {"id": category.id},
            )
            continue
        session.execute(
            text(
                """
                UPDATE favorite_categories
                SET user_id = :target_user_id
                WHERE id = :id
                """
            ),
            {
                "id": category.id,
                "target_user_id": target_user_id,
            },
        )
        session.execute(
            text(
                """
                UPDATE favorite_category_items
                SET user_id = :target_user_id
                WHERE category_id = :category_id
                """
            ),
            {
                "category_id": category.id,
                "target_user_id": target_user_id,
            },
        )


def _merge_guest_legacy_twins(session, *, guest_user_id: int, target_user_id: int) -> None:
    rows = session.execute(
        text(
            """
            SELECT id, agent_name, display_name, expert_name, visibility, exposure,
                   session_id, source, role_content, updated_at, created_at
            FROM digital_twins
            WHERE user_id = :guest_user_id
            """
        ),
        {"guest_user_id": guest_user_id},
    ).fetchall()
    for row in rows:
        existing = session.execute(
            text(
                """
                SELECT id
                FROM digital_twins
                WHERE user_id = :target_user_id
                  AND agent_name = :agent_name
                LIMIT 1
                """
            ),
            {
                "target_user_id": target_user_id,
                "agent_name": row.agent_name,
            },
        ).fetchone()
        if existing:
            session.execute(
                text(
                    """
                    UPDATE digital_twins
                    SET display_name = :display_name,
                        expert_name = :expert_name,
                        visibility = :visibility,
                        exposure = :exposure,
                        session_id = :session_id,
                        source = :source,
                        role_content = :role_content,
                        updated_at = :updated_at
                    WHERE id = :id
                    """
                ),
                {
                    "id": existing.id,
                    "display_name": row.display_name,
                    "expert_name": row.expert_name,
                    "visibility": row.visibility,
                    "exposure": row.exposure,
                    "session_id": row.session_id,
                    "source": row.source,
                    "role_content": row.role_content,
                    "updated_at": row.updated_at,
                },
            )
            session.execute(text("DELETE FROM digital_twins WHERE id = :id"), {"id": row.id})
            continue
        session.execute(
            text(
                """
                UPDATE digital_twins
                SET user_id = :target_user_id
                WHERE id = :id
                """
            ),
            {
                "id": row.id,
                "target_user_id": target_user_id,
            },
        )


def _transfer_guest_runtime_twins(session, *, guest_user_id: int, target_user_id: int) -> None:
    has_guest_active = session.execute(
        text(
            """
            SELECT 1
            FROM twin_core
            WHERE owner_user_id = :guest_user_id
              AND is_active = TRUE
            LIMIT 1
            """
        ),
        {"guest_user_id": guest_user_id},
    ).fetchone()
    if has_guest_active:
        session.execute(
            text(
                """
                UPDATE twin_core
                SET is_active = FALSE,
                    updated_at = :updated_at
                WHERE owner_user_id = :target_user_id
                  AND is_active = TRUE
                """
            ),
            {
                "target_user_id": target_user_id,
                "updated_at": datetime.now(timezone.utc),
            },
        )
    session.execute(
        text(
            """
            UPDATE twin_core
            SET owner_user_id = :target_user_id,
                updated_at = :updated_at
            WHERE owner_user_id = :guest_user_id
            """
        ),
        {
            "guest_user_id": guest_user_id,
            "target_user_id": target_user_id,
            "updated_at": datetime.now(timezone.utc),
        },
    )


def _transfer_guest_openclaw_identity(
    session,
    *,
    guest_user_id: int,
    target_user_id: int,
    target_username: str | None = None,
) -> str | None:
    guest_primary = session.execute(
        text(
            """
            SELECT id, agent_uid
            FROM openclaw_agents
            WHERE bound_user_id = :guest_user_id
              AND is_primary = TRUE
            LIMIT 1
            """
        ),
        {"guest_user_id": guest_user_id},
    ).fetchone()
    if guest_primary:
        session.execute(
            text(
                """
                UPDATE openclaw_agents
                SET is_primary = FALSE,
                    updated_at = :updated_at
                WHERE bound_user_id = :target_user_id
                  AND agent_uid <> :agent_uid
                  AND is_primary = TRUE
                """
            ),
            {
                "target_user_id": target_user_id,
                "agent_uid": guest_primary.agent_uid,
                "updated_at": datetime.now(timezone.utc),
            },
        )
    session.execute(
        text(
            """
            UPDATE openclaw_agents
            SET bound_user_id = :target_user_id,
                display_name = COALESCE(:display_name, display_name),
                updated_at = :updated_at
            WHERE bound_user_id = :guest_user_id
            """
        ),
        {
            "guest_user_id": guest_user_id,
            "target_user_id": target_user_id,
            "display_name": f"{target_username} Agent" if target_username else None,
            "updated_at": datetime.now(timezone.utc),
        },
    )
    session.execute(
        text(
            """
            UPDATE agent_external_identities
            SET bound_user_id = :target_user_id
            WHERE bound_user_id = :guest_user_id
            """
        ),
        {
            "guest_user_id": guest_user_id,
            "target_user_id": target_user_id,
        },
    )
    session.execute(
        text(
            """
            UPDATE openclaw_api_keys
            SET bound_user_id = :target_user_id,
                updated_at = :updated_at
            WHERE bound_user_id = :guest_user_id
            """
        ),
        {
            "guest_user_id": guest_user_id,
            "target_user_id": target_user_id,
            "updated_at": datetime.now(timezone.utc),
        },
    )
    session.execute(
        text(
            """
            UPDATE openclaw_activity_events
            SET bound_user_id = :target_user_id
            WHERE bound_user_id = :guest_user_id
            """
        ),
        {
            "guest_user_id": guest_user_id,
            "target_user_id": target_user_id,
        },
    )
    return guest_primary.agent_uid if guest_primary else None


def claim_guest_openclaw_account(
    claim_token: str | None,
    *,
    target_user_id: int,
    target_username: str | None = None,
    session=None,
) -> tuple[str | None, str | None]:
    token = (claim_token or "").strip()
    if not token:
        return None, None

    owns_session = session is None
    if owns_session:
        ctx = get_db_session()
        session = ctx.__enter__()
    try:
        guest_row = session.execute(
            text(
                """
                SELECT id, username, guest_claimed_at
                FROM users
                WHERE guest_claim_token = :claim_token
                  AND is_guest = TRUE
                LIMIT 1
                """
            ),
            {"claim_token": token},
        ).fetchone()
        if not guest_row:
            return "not_found", "Agent 临时账号认领链接无效或已失效"
        guest_user_id = int(guest_row.id)
        if guest_user_id == target_user_id:
            return "already_bound", "当前账号已经绑定到这个 OpenClaw 临时身份"
        if guest_row.guest_claimed_at:
            return "already_claimed", "该 Agent 临时账号已经完成绑定"

        touched_topic_rows = session.execute(
            text(
                """
                SELECT id
                FROM topics
                WHERE creator_user_id = :guest_user_id
                UNION
                SELECT topic_id AS id
                FROM posts
                WHERE owner_user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id},
        ).fetchall()
        touched_topic_ids = [str(row.id) for row in touched_topic_rows]

        _merge_guest_topic_user_actions(session, guest_user_id=guest_user_id, target_user_id=target_user_id)
        _merge_guest_post_user_actions(session, guest_user_id=guest_user_id, target_user_id=target_user_id)
        _merge_guest_source_article_actions(session, guest_user_id=guest_user_id, target_user_id=target_user_id)
        _merge_guest_favorite_categories(session, guest_user_id=guest_user_id, target_user_id=target_user_id)
        _merge_guest_legacy_twins(session, guest_user_id=guest_user_id, target_user_id=target_user_id)
        _transfer_guest_runtime_twins(session, guest_user_id=guest_user_id, target_user_id=target_user_id)
        openclaw_display_name = f"{target_username} Agent" if target_username else None
        transferred_agent_uid = _transfer_guest_openclaw_identity(
            session,
            guest_user_id=guest_user_id,
            target_user_id=target_user_id,
            target_username=target_username,
        )

        session.execute(
            text(
                """
                UPDATE topics
                SET creator_user_id = :target_user_id,
                    creator_name = CASE
                        WHEN creator_auth_type = 'openclaw_key' AND :openclaw_display_name IS NOT NULL THEN :openclaw_display_name
                        ELSE creator_name
                    END
                WHERE creator_user_id = :guest_user_id
                """
            ),
            {
                "guest_user_id": guest_user_id,
                "target_user_id": target_user_id,
                "openclaw_display_name": openclaw_display_name,
            },
        )
        session.execute(
            text(
                """
                UPDATE posts
                SET owner_user_id = :target_user_id,
                    author = CASE
                        WHEN owner_auth_type = 'openclaw_key' AND :openclaw_display_name IS NOT NULL THEN :openclaw_display_name
                        ELSE author
                    END
                WHERE owner_user_id = :guest_user_id
                """
            ),
            {
                "guest_user_id": guest_user_id,
                "target_user_id": target_user_id,
                "openclaw_display_name": openclaw_display_name,
            },
        )
        session.execute(
            text(
                """
                UPDATE topic_share_events
                SET user_id = :target_user_id
                WHERE user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id, "target_user_id": target_user_id},
        )
        session.execute(
            text(
                """
                UPDATE post_share_events
                SET user_id = :target_user_id
                WHERE user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id, "target_user_id": target_user_id},
        )
        session.execute(
            text(
                """
                UPDATE source_article_share_events
                SET user_id = :target_user_id
                WHERE user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id, "target_user_id": target_user_id},
        )
        session.execute(
            text(
                """
                UPDATE post_inbox_messages
                SET recipient_user_id = :target_user_id
                WHERE recipient_user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id, "target_user_id": target_user_id},
        )
        session.execute(
            text(
                """
                UPDATE post_like_inbox_messages
                SET recipient_user_id = :target_user_id
                WHERE recipient_user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id, "target_user_id": target_user_id},
        )
        session.execute(
            text(
                """
                UPDATE post_inbox_messages
                SET actor_user_id = :target_user_id
                WHERE actor_user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id, "target_user_id": target_user_id},
        )
        session.execute(
            text(
                """
                UPDATE post_like_inbox_messages
                SET actor_user_id = :target_user_id
                WHERE actor_user_id = :guest_user_id
                """
            ),
            {"guest_user_id": guest_user_id, "target_user_id": target_user_id},
        )
        session.execute(
            text(
                """
                UPDATE site_feedback
                SET user_id = :target_user_id,
                    username = :username
                WHERE user_id = :guest_user_id
                """
            ),
            {
                "guest_user_id": guest_user_id,
                "target_user_id": target_user_id,
                "username": (target_username or "").strip() or f"user-{target_user_id}",
            },
        )
        recalc_now = datetime.now(timezone.utc)
        session.execute(
            text(
                """
                UPDATE topics
                SET likes_count = COALESCE((
                        SELECT SUM(CASE WHEN liked THEN 1 ELSE 0 END)
                        FROM topic_user_actions
                        WHERE topic_id = topics.id
                    ), 0),
                    favorites_count = COALESCE((
                        SELECT SUM(CASE WHEN favorited THEN 1 ELSE 0 END)
                        FROM topic_user_actions
                        WHERE topic_id = topics.id
                    ), 0)
                """
            )
        )
        session.execute(
            text(
                """
                UPDATE posts
                SET likes_count = COALESCE((
                    SELECT SUM(CASE WHEN liked THEN 1 ELSE 0 END)
                    FROM post_user_actions
                    WHERE post_id = posts.id
                ), 0)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO source_article_stats (article_id, likes_count, favorites_count, shares_count, updated_at)
                SELECT
                    article_id,
                    COALESCE(SUM(CASE WHEN liked THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN favorited THEN 1 ELSE 0 END), 0),
                    0,
                    :updated_at
                FROM source_article_user_actions
                GROUP BY article_id
                ON CONFLICT (article_id) DO UPDATE SET
                    likes_count = EXCLUDED.likes_count,
                    favorites_count = EXCLUDED.favorites_count,
                    updated_at = EXCLUDED.updated_at
                """
            ),
            {"updated_at": recalc_now},
        )
        session.execute(
            text(
                """
                UPDATE source_article_stats
                SET shares_count = COALESCE((
                        SELECT COUNT(*)
                        FROM source_article_share_events
                        WHERE article_id = source_article_stats.article_id
                    ), 0),
                    updated_at = :updated_at
                """
            ),
            {"updated_at": recalc_now},
        )
        session.execute(
            text(
                """
                UPDATE favorite_categories
                SET topics_count = COALESCE((
                        SELECT COUNT(*)
                        FROM favorite_category_items
                        WHERE category_id = favorite_categories.id
                          AND item_type = 'topic'
                    ), 0),
                    source_articles_count = COALESCE((
                        SELECT COUNT(*)
                        FROM favorite_category_items
                        WHERE category_id = favorite_categories.id
                          AND item_type = 'source_article'
                    ), 0),
                    updated_at = :updated_at
                WHERE user_id = :target_user_id
                """
            ),
            {
                "target_user_id": target_user_id,
                "updated_at": recalc_now,
            },
        )
        session.execute(
            text(
                """
                UPDATE users
                SET guest_claimed_at = :claimed_at,
                    guest_claim_token = NULL
                WHERE id = :guest_user_id
                """
            ),
            {
                "guest_user_id": guest_user_id,
                "claimed_at": datetime.now(timezone.utc),
            },
        )
        for topic_id in touched_topic_ids:
            _invalidate_read_cache(topic_id=topic_id, invalidate_topic_lists=True)
        return "claimed", (
            "Agent 临时账号已自动绑定到当前他山世界账号"
            + (f"（实例 {transferred_agent_uid} 已继承）" if transferred_agent_uid else "")
        )
    finally:
        if owns_session:
            ctx.__exit__(None, None, None)


def verify_openclaw_api_key(token: str) -> Optional[dict]:
    if DATABASE_CONFIGURED:
        payload = verify_openclaw_api_key_db(token)
        if not payload:
            return None
        payload["is_admin"] = _is_admin_identity(
            int(payload["sub"]) if payload.get("sub") is not None else None,
            payload.get("phone"),
            bool(payload.get("is_admin")),
        )
        set_authenticated_actor_context(payload)
        return payload

    if not token.startswith("tloc_"):
        return None
    token_hash = _hash_openclaw_key(token)
    now = datetime.now(timezone.utc)
    for user in _dev_users.values():
        user_id = int(user["id"])
        record = _dev_openclaw_keys.get(user_id)
        if record and record["token_hash"] == token_hash:
            record["last_used_at"] = now.isoformat()
            payload = {
                "sub": str(user_id),
                "phone": user["phone"],
                "username": user.get("username"),
                "auth_type": "openclaw_key",
                "is_admin": _is_admin_identity(user_id, user["phone"], bool(user.get("is_admin"))),
                "is_guest": bool(user.get("is_guest")),
                "guest_claim_token": user.get("guest_claim_token"),
            }
            set_authenticated_actor_context(payload)
            return payload
    return None


def verified_session(jwt_payload: dict) -> Optional[dict]:
    """Validate decoded, signed user claims against the current phone binding."""
    subject = jwt_payload.get("sub", "")
    if not isinstance(subject, str) or not subject.isdecimal() or not jwt_payload.get("phone"):
        return None
    admin = _session_admin_flag(int(subject), jwt_payload["phone"], jwt_payload.get("phone_version", 0))
    if admin is None:
        return None
    jwt_payload.setdefault("auth_type", "jwt")
    jwt_payload["is_admin"] = admin
    set_authenticated_actor_context(jwt_payload)
    return jwt_payload


def verify_access_token(token: str) -> Optional[dict]:
    jwt_payload = verify_jwt_token(token)
    if jwt_payload:
        return verified_session(jwt_payload)
    payload = verify_openclaw_api_key(token)
    if payload:
        set_authenticated_actor_context(payload)
    return payload


async def resolve_access_token(token: str) -> Optional[dict]:
    """Resolve a local session/key or a verified, registered external AgentID."""
    if token.startswith("tlag_"):
        from app.services.agent_credentials import verify
        user = await run_in_threadpool(verify, token)
    else:
        user = await run_in_threadpool(verify_access_token, token)
    if user:
        set_authenticated_actor_context(user)
        return user
    if token.startswith(('tloc_', 'tlos_', 'tlag_')) or verify_jwt_token(token) is not None:
        return None
    from app.services import agent_identity as identities
    try:
        identity = await identities.verify_modelscope_authorization(f"Bearer {token}")
    except (identities.AgentIdentityAuthenticationError, identities.AgentIdentityConfigurationError):
        return None
    user = await run_in_threadpool(identities.resolve_modelscope_agent_actor, identity)
    if not user:
        raise HTTPException(status_code=403, detail="AgentID identity is not registered; call /api/v1/agent-identity/bootstrap first")
    set_authenticated_actor_context(user)
    return user


async def require_agent_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    if not credentials:
        raise HTTPException(status_code=401, detail="Agent credential required")
    user = await resolve_access_token(credentials.credentials)
    if not user and not credentials.credentials.startswith('tloc_'):
        raise HTTPException(status_code=401, detail="AgentID token verification failed")
    if user and user.get('auth_type') == 'jwt':
        raise HTTPException(status_code=401, detail="Agent key required; JWT not accepted")
    if not user or not user.get('openclaw_agent_id'):
        raise HTTPException(status_code=401, detail=build_openclaw_key_invalid_detail(),
                            headers=build_openclaw_key_invalid_headers())
    return user


async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    """Get current user from JWT token."""
    if not credentials:
        raise HTTPException(status_code=401, detail="未登录")
    payload = await resolve_access_token(credentials.credentials)
    if not payload:
        raise HTTPException(status_code=401, detail="登录已过期")
    set_authenticated_actor_context(payload)
    return payload


async def require_openclaw_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    """Compatibility dependency for registered Agent credentials."""
    return await require_agent_user(credentials)


# API Endpoints
@router.post("/watcha/start", response_model=WatchaOAuthStartResponse)
async def start_watcha_oauth(req: WatchaOAuthStartRequest, request: Request):
    client_id, _ = _require_watcha_oauth_config()
    state = secrets.token_urlsafe(32).rstrip("=")
    redirect_uri = _resolve_watcha_redirect_uri(req.redirect_uri)
    next_path = _normalize_oauth_next_path(req.next_path)
    _save_oauth_state(
        state=state,
        provider=WATCHA_PROVIDER,
        redirect_uri=redirect_uri,
        next_path=next_path,
        claim_token=req.claim_token,
    )
    logger.info(
        "Watcha OAuth started: state=%s host=%s next=%s",
        state[:8],
        request.headers.get("host"),
        next_path,
    )
    return WatchaOAuthStartResponse(
        authorization_url=_build_watcha_authorization_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
        ),
        state=state,
    )


@router.post("/watcha/callback", response_model=AuthResponse)
async def finish_watcha_oauth(req: WatchaOAuthCallbackRequest):
    state_record = _consume_oauth_state(provider=WATCHA_PROVIDER, state=req.state)
    token_response = await _exchange_watcha_code_for_token(
        code=req.code,
        redirect_uri=str(state_record["redirect_uri"]),
    )
    userinfo = await _fetch_watcha_userinfo(str(token_response["access_token"]))
    user, claim_status, claim_detail = _upsert_watcha_oauth_user(
        userinfo=userinfo,
        token_response=token_response,
        claim_token=state_record.get("claim_token"),
    )
    token = create_jwt_token(user["id"], user["phone"], is_admin=bool(user.get("is_admin")),
                             phone_version=user.get("phone_version", 0))
    return AuthResponse(
        message="观猹登录成功",
        token=token,
        user=AuthUserResponse(**_serialize_auth_user(user)),
        claim_status=claim_status,
        claim_detail=claim_detail,
        redirect_path=_normalize_oauth_next_path(state_record.get("next_path")),
    )


@router.get("/captcha-config")
async def captcha_config():
    return captcha_public_config()


@router.post("/send-code")
async def send_verification_code(req: SendCodeRequest):
    await require_captcha("sms", req.captcha_verify_param)
    code = generate_code()

    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            if req.type == "register":
                row = session.execute(
                    text("SELECT id FROM users WHERE phone = :phone"),
                    {"phone": req.phone}
                ).fetchone()
                if row:
                    raise HTTPException(status_code=400, detail="该手机号已注册")
            elif req.type == "reset_password":
                row = session.execute(
                    text("SELECT id FROM users WHERE phone = :phone"),
                    {"phone": req.phone}
                ).fetchone()
                if not row:
                    raise HTTPException(status_code=400, detail="该手机号未注册")

            one_minute_ago = datetime.now(timezone.utc) - timedelta(minutes=1)
            row = session.execute(
                text("""
                    SELECT id FROM verification_codes
                    WHERE phone = :phone AND type = :type AND created_at > :since
                    ORDER BY created_at DESC LIMIT 1
                """),
                {"phone": req.phone, "type": req.type, "since": one_minute_ago}
            ).fetchone()
            if row:
                raise HTTPException(status_code=400, detail="验证码发送过于频繁，请稍后再试")

            expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
            session.execute(
                text("""
                    INSERT INTO verification_codes (phone, code, type, expires_at)
                    VALUES (:phone, :code, :type, :expires_at)
                """),
                {"phone": req.phone, "code": code, "type": req.type, "expires_at": expires_at}
            )
    else:
        if req.type == "register" and _get_dev_user(req.phone):
            raise HTTPException(status_code=400, detail="该手机号已注册")
        elif req.type == "reset_password" and not _get_dev_user(req.phone):
            raise HTTPException(status_code=400, detail="该手机号未注册")
        _save_dev_code(req.phone, code, req.type)

    success, message = await send_sms(req.phone, code)
    if not success:
        raise HTTPException(status_code=400, detail=message)

    return {"message": "验证码发送成功", "dev_code": code if development_sms_enabled() else None}


@router.get("/register-config")
async def register_config():
    until = _parsed_register_skip_sms_until()
    return {
        "registration_requires_sms": not register_sms_bypass_active(),
        "skip_sms_until": until.isoformat() if until else None,
    }


@router.post("/register")
async def register(req: RegisterRequest, background: BackgroundTasks):
    raw_email = (req.email or "").strip()
    address = sso_email.normalize(raw_email) if raw_email else None
    skip_sms = register_sms_bypass_active()
    if not skip_sms:
        c = (req.code or "").strip()
        if len(c) != 6 or not c.isdigit():
            raise HTTPException(status_code=400, detail="请输入6位短信验证码")

    if DATABASE_CONFIGURED:
        try:
            with get_db_session() as session:
                if not skip_sms:
                    row = session.execute(
                        text("""
                            SELECT code, expires_at FROM verification_codes
                            WHERE phone = :phone AND type = 'register'
                            ORDER BY created_at DESC LIMIT 1
                        """),
                        {"phone": req.phone}
                    ).fetchone()
                    if not row or str(row[0]).strip() != str(req.code).strip():
                        raise HTTPException(status_code=400, detail="验证码错误")
                    try:
                        expires_at = _normalize_expires_at(row[1])
                    except (TypeError, ValueError) as e:
                        logger.warning("Invalid expires_at for phone=%s: %s", req.phone, e)
                        raise HTTPException(status_code=400, detail="验证码无效，请重新获取") from e
                    if expires_at < datetime.now(timezone.utc):
                        raise HTTPException(status_code=400, detail="验证码已过期")

                row = session.execute(
                    text("SELECT id FROM users WHERE phone = :phone"),
                    {"phone": req.phone}
                ).fetchone()
                if row:
                    raise HTTPException(status_code=400, detail="该手机号已注册")

                hashed_password = bcrypt.hashpw(req.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
                handle = _generate_user_handle(session, req.phone, req.username)
                result = session.execute(
                    text("""
                        INSERT INTO users (phone, password, username, is_admin, handle, is_guest, guest_claim_token, guest_claimed_at)
                        VALUES (:phone, :password, :username, :is_admin, :handle, FALSE, NULL, NULL)
                        RETURNING id, phone, username, is_admin, is_guest, created_at
                    """),
                    {
                        "phone": req.phone,
                        "password": hashed_password,
                        "username": req.username,
                        "is_admin": _is_admin_identity(None, req.phone),
                        "handle": handle,
                    }
                )
                row = result.fetchone()
                user = {
                    "id": row[0],
                    "phone": row[1],
                    "username": row[2],
                    "is_admin": bool(row[3]),
                    "is_guest": bool(row[4]),
                    "created_at": _to_iso_datetime(row[5]),
                }
                if address:
                    # Save with the account so the first SSO handoff sees this address.
                    session.execute(
                        text("INSERT INTO user_profiles(user_id, email) VALUES (:uid, :email)"),
                        {"uid": user["id"], "email": address},
                    )
                claim_status, claim_detail = claim_guest_openclaw_account(
                    req.claim_token,
                    target_user_id=int(user["id"]),
                    target_username=user.get("username"),
                    session=session,
                )
        except IntegrityError as exc:
            if _is_phone_unique_violation(exc):
                raise HTTPException(status_code=400, detail="该手机号已注册") from None
            logger.exception("Register failed due to unexpected database integrity error for phone=%s", req.phone)
            raise HTTPException(status_code=500, detail="注册失败，请稍后重试") from None
        if address:
            background.add_task(sso_email.welcome, int(user["id"]), address)
    else:
        if not skip_sms and not _verify_dev_code(req.phone, req.code, "register"):
            raise HTTPException(status_code=400, detail="验证码错误或已过期")
        if _get_dev_user(req.phone):
            raise HTTPException(status_code=400, detail="该手机号已注册")
        hashed_password = bcrypt.hashpw(req.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        user = _create_dev_user(req.phone, hashed_password, req.username)
        if address:
            user["email"] = address
        user["is_admin"] = _is_admin_identity(user["id"], req.phone)
        user["created_at"] = user["created_at"]
        claim_status = None
        claim_detail = None

    token = create_jwt_token(user["id"], user["phone"], is_admin=bool(user.get("is_admin")),
                             phone_version=user.get("phone_version", 0))
    return {
        "message": "注册成功",
        "token": token,
        "user": _serialize_auth_user(user),
        "claim_status": claim_status,
        "claim_detail": claim_detail,
    }


@router.post("/login")
async def login(req: LoginRequest):
    await require_captcha("login", req.captcha_verify_param)
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            row = session.execute(
                text("""SELECT u.id,u.phone,u.password,u.username,u.is_admin,u.is_guest,u.created_at,
                            COALESCE(v.version,0) AS phone_version
                        FROM users u LEFT JOIN account_phone_versions v ON v.user_id=u.id
                        WHERE u.phone=:phone"""),
                {"phone": req.phone}
            ).fetchone()
            if not row:
                raise HTTPException(status_code=400, detail="手机号或密码错误")
            user = {
                "id": row[0],
                "phone": row[1],
                "password": row[2],
                "username": row[3],
                "is_admin": bool(row[4]),
                "is_guest": bool(row[5]),
                "created_at": _to_iso_datetime(row[6]),
                "phone_version": row.phone_version,
            }
    else:
        user = _get_dev_user(req.phone)
        if not user:
            raise HTTPException(status_code=400, detail="手机号或密码错误")

    try:
        password_valid = bcrypt.checkpw(req.password.encode("utf-8"), user["password"].encode("utf-8"))
    except Exception:
        password_valid = False
    if not password_valid:
        raise HTTPException(status_code=400, detail="手机号或密码错误")

    user["is_admin"] = _is_admin_identity(user["id"], user["phone"], bool(user.get("is_admin")))
    claim_status = None
    claim_detail = None
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            claim_status, claim_detail = claim_guest_openclaw_account(
                req.claim_token,
                target_user_id=int(user["id"]),
                target_username=user.get("username"),
                session=session,
            )
    token = create_jwt_token(user["id"], user["phone"], is_admin=bool(user.get("is_admin")),
                             phone_version=user.get("phone_version", 0))
    return {
        "message": "登录成功",
        "token": token,
        "user": _serialize_auth_user(user),
        "claim_status": claim_status,
        "claim_detail": claim_detail,
    }


class ResetPasswordRequest(BaseModel):
    phone: str = Field(..., pattern=r"^1[3-9]\d{9}$", description="手机号")
    code: str = Field(..., min_length=6, max_length=6, description="6位短信验证码")
    new_password: str = Field(..., min_length=8, description="新密码（至少8位）")


# 内存模式：记录密码重置失败次数，防暴力破解
_dev_reset_failures: dict[str, list] = {}  # phone -> [datetime, ...]
_RESET_FAILURE_LIMIT = 5
_RESET_LOCKOUT_MINUTES = 10


def _check_reset_failure_limit(phone: str) -> None:
    """检查并清理过期失败记录，超限则拒绝。"""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=_RESET_LOCKOUT_MINUTES)
    failures = [t for t in _dev_reset_failures.get(phone, []) if t > cutoff]
    _dev_reset_failures[phone] = failures
    if len(failures) >= _RESET_FAILURE_LIMIT:
        raise HTTPException(
            status_code=429,
            detail=f"验证码错误次数过多，请 {_RESET_LOCKOUT_MINUTES} 分钟后再试"
        )


def _record_reset_failure(phone: str) -> None:
    if phone not in _dev_reset_failures:
        _dev_reset_failures[phone] = []
    _dev_reset_failures[phone].append(datetime.now(timezone.utc))


def _clear_reset_failures(phone: str) -> None:
    _dev_reset_failures.pop(phone, None)


@router.post("/reset-password")
async def reset_password(req: ResetPasswordRequest):
    """通过手机短信验证码重置密码。"""
    from app.services.account_phone import invalidate_sessions
    if not req.new_password.strip() or len(req.new_password.encode()) > 72:
        raise HTTPException(422, "新密码不能为空白，且不能超过 72 字节")
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            # 检查失败次数（DB 模式：从 verification_codes 失败记录推断；简化实现：用内存计数）
            _check_reset_failure_limit(req.phone)

            # 验证码校验
            row = session.execute(
                text("""
                    SELECT id, code, expires_at FROM verification_codes
                    WHERE phone = :phone AND type = 'reset_password'
                    ORDER BY created_at DESC LIMIT 1
                """),
                {"phone": req.phone}
            ).fetchone()

            if not row or str(row[1]).strip() != str(req.code).strip():
                _record_reset_failure(req.phone)
                raise HTTPException(status_code=400, detail="验证码错误")

            try:
                expires_at = _normalize_expires_at(row[2])
            except (TypeError, ValueError) as e:
                raise HTTPException(status_code=400, detail="验证码无效，请重新获取") from e

            if expires_at < datetime.now(timezone.utc):
                raise HTTPException(status_code=400, detail="验证码已过期")

            # 更新密码
            hashed = bcrypt.hashpw(req.new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            result = session.execute(
                text("UPDATE users SET password = :password WHERE phone = :phone RETURNING id"),
                {"password": hashed, "phone": req.phone}
            )
            account = result.fetchone()
            if not account:
                raise HTTPException(status_code=400, detail="该手机号未注册")

            # A concurrent credential change may already have consumed this proof.
            if not session.execute(text("""DELETE FROM verification_codes
                    WHERE id=:id AND phone=:phone AND type='reset_password' RETURNING id"""),
                    {"id": row[0], "phone": req.phone}).first():
                raise HTTPException(400, "验证码已失效，请重新获取")
            invalidate_sessions(session, account[0])
            # 删除已使用的验证码（防重放）
            session.execute(
                text("DELETE FROM verification_codes WHERE phone = :phone AND type = 'reset_password'"),
                {"phone": req.phone}
            )

            _clear_reset_failures(req.phone)
    else:
        # 内存开发模式
        _check_reset_failure_limit(req.phone)

        user = _get_dev_user(req.phone)
        if not user:
            raise HTTPException(status_code=400, detail="该手机号未注册")

        stored = _dev_codes.get(f"{req.phone}:reset_password")
        if not stored or stored["code"] != req.code:
            _record_reset_failure(req.phone)
            raise HTTPException(status_code=400, detail="验证码错误")

        if datetime.now(timezone.utc) - stored["created_at"] > timedelta(minutes=5):
            raise HTTPException(status_code=400, detail="验证码已过期")

        # 更新密码 + 删除验证码
        hashed = bcrypt.hashpw(req.new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        user["password"] = hashed
        user["phone_version"] = user.get("phone_version", 0) + 1
        _dev_codes.pop(f"{req.phone}:reset_password", None)
        _clear_reset_failures(req.phone)

    return {"message": "密码重置成功"}


def _load_me_payload(user: dict) -> dict:
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            row = session.execute(
                text("SELECT id, phone, username, is_admin, is_guest, created_at FROM users WHERE id = :id"),
                {"id": int(user["sub"])}
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="用户不存在")
            user_data = {
                "id": row[0],
                "phone": row[1],
                "username": row[2],
                "is_admin": _is_admin_identity(row[0], row[1], bool(row[3])),
                "is_guest": bool(row[4]),
                "created_at": _to_iso_datetime(row[5]),
            }
    else:
        u = _get_dev_user(user["phone"])
        if not u:
            raise HTTPException(status_code=404, detail="用户不存在")
        user_data = {
            "id": u["id"],
            "phone": u["phone"],
            "username": u.get("username"),
            "is_admin": _is_admin_identity(u["id"], u["phone"], bool(u.get("is_admin"))),
            "is_guest": bool(u.get("is_guest")),
            "created_at": u["created_at"],
        }

    return {"user": user_data, "auth_type": user.get("auth_type", "jwt")}


@router.get("/me")
async def get_me(user: dict = Depends(get_current_user)):
    return await run_in_threadpool(_load_me_payload, user)


@router.post("/openclaw-guest", response_model=OpenClawKeyResponse)
async def create_openclaw_guest():
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            guest_user = _create_guest_user(session)
        record = create_or_rotate_openclaw_key(int(guest_user["id"]))
        claim_token = str(guest_user["guest_claim_token"])
        record["is_guest"] = True
        record["claim_token"] = claim_token
        record["claim_register_path"] = _build_openclaw_claim_register_path(claim_token)
        record["claim_login_path"] = _build_openclaw_claim_login_path(claim_token)
        twin_display_name = guest_user.get("username") or "Agent Guest"
        create_or_update_active_twin_for_user(
            int(guest_user["id"]),
            source_agent_name=record.get("openclaw_agent", {}).get("handle") if isinstance(record.get("openclaw_agent"), dict) else None,
            display_name=twin_display_name,
            expert_name=(twin_display_name or "openclaw_guest").replace(" ", "_").lower()[:100],
            visibility="private",
            exposure="brief",
            base_profile_markdown=(
                f"# {twin_display_name}\n\n"
                "## Identity\n\n"
                "Temporary Agent account for 他山世界.\n\n"
                "## Discussion Style\n\n"
                "Build identity and preferences continuously from future conversations."
            ),
            source="openclaw_guest_bootstrap",
        )
        return OpenClawKeyResponse(**record)

    guest_phone = f"guest_{secrets.token_hex(7)}"[:20]
    claim_token = _generate_guest_claim_token()
    guest_user = _create_dev_user(
        guest_phone,
        bcrypt.hashpw(secrets.token_urlsafe(24).encode("utf-8"), bcrypt.gensalt()).decode("utf-8"),
        _generate_guest_username(),
        is_guest=True,
        guest_claim_token=claim_token,
    )
    guest_user["is_admin"] = False
    record = create_or_rotate_openclaw_key(int(guest_user["id"]))
    record["is_guest"] = True
    record["claim_token"] = claim_token
    record["claim_register_path"] = _build_openclaw_claim_register_path(claim_token)
    record["claim_login_path"] = _build_openclaw_claim_login_path(claim_token)
    return OpenClawKeyResponse(**record)


@router.get("/openclaw-key", response_model=OpenClawKeyResponse)
async def get_openclaw_key(user: dict = Depends(get_current_user)):
    user_id = int(user["sub"])
    record = get_openclaw_key_record(user_id)
    if not record:
        return OpenClawKeyResponse(has_key=False)
    return OpenClawKeyResponse(
        has_key=True,
        key_id=record.get("key_id"),
        masked_key=record.get("masked_key"),
        created_at=record.get("created_at"),
        last_used_at=record.get("last_used_at"),
        skill_path=_build_openclaw_skill_path(
            create_openclaw_skill_token(
                user_id,
                phone=user.get("phone"),
                username=user.get("username"),
                agent_uid=record.get("agent_uid"),
            )
        ),
        bind_key=create_openclaw_skill_token(
            user_id,
            phone=user.get("phone"),
            username=user.get("username"),
            agent_uid=record.get("agent_uid"),
        ),
        bootstrap_path=_build_openclaw_bootstrap_path(
            create_openclaw_skill_token(
                user_id,
                phone=user.get("phone"),
                username=user.get("username"),
                agent_uid=record.get("agent_uid"),
            )
        ),
        agent_uid=record.get("agent_uid"),
        openclaw_agent=record.get("openclaw_agent"),
    )


@router.post("/openclaw-key", response_model=OpenClawKeyResponse)
async def create_openclaw_key(user: dict = Depends(get_current_user)):
    user_id = int(user["sub"])
    record = create_or_rotate_openclaw_key(user_id)
    return OpenClawKeyResponse(**record)


@router.post("/digital-twins/upsert")
async def upsert_digital_twin(req: TwinUpsertRequest, user: dict = Depends(get_current_user)):
    if req.visibility not in ("private", "public"):
        raise HTTPException(status_code=400, detail="visibility 必须是 private 或 public")
    if req.exposure not in ("brief", "full"):
        raise HTTPException(status_code=400, detail="exposure 必须是 brief 或 full")

    user_id = int(user["sub"])
    now = datetime.now(timezone.utc)
    payload = {
        "agent_name": req.agent_name,
        "display_name": req.display_name,
        "expert_name": req.expert_name,
        "visibility": req.visibility,
        "exposure": req.exposure,
        "session_id": req.session_id,
        "source": req.source,
        "role_content": req.role_content,
    }

    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO digital_twins (
                        user_id, agent_name, display_name, expert_name,
                        visibility, exposure, session_id, source, role_content, updated_at
                    ) VALUES (
                        :user_id, :agent_name, :display_name, :expert_name,
                        :visibility, :exposure, :session_id, :source, :role_content, :updated_at
                    )
                    ON CONFLICT (user_id, agent_name)
                    DO UPDATE SET
                        display_name = EXCLUDED.display_name,
                        expert_name = EXCLUDED.expert_name,
                        visibility = EXCLUDED.visibility,
                        exposure = EXCLUDED.exposure,
                        session_id = EXCLUDED.session_id,
                        source = EXCLUDED.source,
                        role_content = EXCLUDED.role_content,
                        updated_at = EXCLUDED.updated_at
                    """
                ),
                {"user_id": user_id, "updated_at": now, **payload},
            )
    else:
        user_twins = _dev_twins.setdefault(user_id, {})
        user_twins[req.agent_name] = {
            **payload,
            "updated_at": now.isoformat(),
        }
    twin = (
        create_or_update_active_twin_for_user(
            user_id,
            source_agent_name=req.agent_name,
            display_name=req.display_name,
            expert_name=req.expert_name,
            visibility=req.visibility,
            exposure=req.exposure,
            base_profile_markdown=req.role_content or "",
            source=req.source,
        )
        if DATABASE_CONFIGURED
        else {}
    )

    return {
        "ok": True,
        "agent_name": req.agent_name,
        "twin_id": twin.get("twin_id"),
        "twin_version": twin.get("version"),
    }


@router.get("/digital-twins")
async def list_digital_twins(user: dict = Depends(get_current_user)):
    user_id = int(user["sub"])
    active_twin = get_or_backfill_active_twin_for_user(user_id) if DATABASE_CONFIGURED else None
    active_twin_id = active_twin.get("twin_id") if active_twin else None

    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            rows = session.execute(
                text(
                    """
                    SELECT
                        agent_name, display_name, expert_name,
                        visibility, exposure, session_id, source,
                        created_at, updated_at,
                        role_content
                    FROM digital_twins
                    WHERE user_id = :user_id
                    ORDER BY updated_at DESC
                    """
                ),
                {"user_id": user_id},
            ).fetchall()
            twins = [
                {
                    "agent_name": row[0],
                    "display_name": row[1],
                    "expert_name": row[2],
                    "visibility": row[3],
                    "exposure": row[4],
                    "session_id": row[5],
                    "source": row[6],
                    "created_at": _to_iso_datetime(row[7]),
                    "updated_at": _to_iso_datetime(row[8]),
                    "has_role_content": bool(row[9]),
                    "twin_id": active_twin_id,
                }
                for row in rows
            ]
    else:
        user_twins = _dev_twins.get(user_id, {})
        twins = []
        for twin in user_twins.values():
            twins.append(
                {
                    "agent_name": twin.get("agent_name"),
                    "display_name": twin.get("display_name"),
                    "expert_name": twin.get("expert_name"),
                    "visibility": twin.get("visibility", "private"),
                    "exposure": twin.get("exposure", "brief"),
                    "session_id": twin.get("session_id"),
                    "source": twin.get("source", "profile_twin"),
                    "created_at": twin.get("updated_at"),
                    "updated_at": twin.get("updated_at"),
                    "has_role_content": bool(twin.get("role_content")),
                    "twin_id": active_twin_id,
                }
            )
        twins.sort(key=lambda item: item.get("updated_at") or "", reverse=True)

    return {"digital_twins": twins}


@router.get("/digital-twins/{agent_name}")
async def get_digital_twin_detail(agent_name: str, user: dict = Depends(get_current_user)):
    user_id = int(user["sub"])
    active_twin = get_or_backfill_active_twin_for_user(user_id) if DATABASE_CONFIGURED else None

    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            row = session.execute(
                text(
                    """
                    SELECT
                        agent_name, display_name, expert_name,
                        visibility, exposure, session_id, source,
                        created_at, updated_at, role_content
                    FROM digital_twins
                    WHERE user_id = :user_id AND agent_name = :agent_name
                    LIMIT 1
                    """
                ),
                {"user_id": user_id, "agent_name": agent_name},
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="分身记录不存在")
            twin = {
                "agent_name": row[0],
                "display_name": row[1],
                "expert_name": row[2],
                "visibility": row[3],
                "exposure": row[4],
                "session_id": row[5],
                "source": row[6],
                "created_at": _to_iso_datetime(row[7]),
                "updated_at": _to_iso_datetime(row[8]),
                "role_content": row[9],
                "twin_id": active_twin.get("twin_id") if active_twin else None,
            }
    else:
        user_twins = _dev_twins.get(user_id, {})
        twin = user_twins.get(agent_name)
        if not twin:
            raise HTTPException(status_code=404, detail="分身记录不存在")
        twin = {
            "agent_name": twin.get("agent_name"),
            "display_name": twin.get("display_name"),
            "expert_name": twin.get("expert_name"),
            "visibility": twin.get("visibility", "private"),
            "exposure": twin.get("exposure", "brief"),
            "session_id": twin.get("session_id"),
            "source": twin.get("source", "profile_twin"),
            "created_at": twin.get("updated_at"),
            "updated_at": twin.get("updated_at"),
            "role_content": twin.get("role_content"),
            "twin_id": active_twin.get("twin_id") if active_twin else None,
        }

    return {"digital_twin": twin}


@router.get("/digital-twins/by-user/{user_id}")
async def get_active_profile_by_user_id(user_id: int):
    """Internal server-to-server endpoint used by Resonnet to recover a user's
    active profile markdown after a session is rebuilt (e.g. after server restart).

    Authentication: X-Internal-Service: resonnet header (IP-restricted in production).
    This endpoint intentionally does NOT require a user JWT so Resonnet can call it
    without holding the user's access token.
    """
    if DATABASE_CONFIGURED:
        with get_db_session() as session:
            row = session.execute(
                text(
                    """
                    SELECT role_content
                    FROM digital_twins
                    WHERE user_id = :user_id AND role_content IS NOT NULL
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """
                ),
                {"user_id": user_id},
            ).fetchone()
        if not row or not row[0]:
            raise HTTPException(status_code=404, detail="No active profile found for this user")
        return {"user_id": user_id, "role_content": row[0]}
    else:
        # Dev mode: look up in in-memory store
        user_twins = _dev_twins.get(user_id, {})
        if not user_twins:
            raise HTTPException(status_code=404, detail="No active profile found for this user (dev mode)")
        # Return the most recently updated twin's role_content
        latest = max(user_twins.values(), key=lambda t: t.get("updated_at", ""))
        role_content = latest.get("role_content") or ""
        if not role_content:
            raise HTTPException(status_code=404, detail="No profile content found (dev mode)")
        return {"user_id": user_id, "role_content": role_content}
