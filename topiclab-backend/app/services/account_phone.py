"""Password-confirmed phone replacement for the signed-in account only."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

import bcrypt
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api import auth
from app.services import profile_hub_service as hub
from app.storage.database.postgres_client import get_db_session

TTL = 300
COOLDOWN = 60
MAX_ATTEMPTS = 5


def apply_schema(db):
    # Keep these challenges separate from public registration and password reset.
    db.execute(text("""CREATE TABLE IF NOT EXISTS account_phone_codes (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        proof VARCHAR(64) NOT NULL, created_at BIGINT NOT NULL,
        delivered BOOLEAN NOT NULL DEFAULT FALSE, attempts INTEGER NOT NULL DEFAULT 0)"""))
    db.execute(text("""CREATE TABLE IF NOT EXISTS account_phone_limits (
        bucket VARCHAR(64) PRIMARY KEY, started_at BIGINT NOT NULL,
        last_at BIGINT NOT NULL, attempts INTEGER NOT NULL)"""))
    db.execute(text("""CREATE TABLE IF NOT EXISTS account_phone_versions (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        version INTEGER NOT NULL)"""))


def _digest(value):
    return hmac.new(auth.JWT_SECRET.encode(), ("phone-change:" + value).encode(), hashlib.sha256).hexdigest()


def _limit(db, key, now, window, cooldown=0):
    # Conditional upsert serializes reservations across workers, including first use.
    reserved = db.execute(text("""INSERT INTO account_phone_limits(bucket,started_at,last_at,attempts)
        VALUES (:key,:now,:now,1) ON CONFLICT(bucket) DO UPDATE SET
          attempts=CASE WHEN account_phone_limits.started_at<=:since THEN 1 ELSE account_phone_limits.attempts+1 END,
          started_at=CASE WHEN account_phone_limits.started_at<=:since THEN :now ELSE account_phone_limits.started_at END,
          last_at=:now
        WHERE account_phone_limits.last_at<=:ready
          AND (account_phone_limits.started_at<=:since OR account_phone_limits.attempts<:maximum)
        RETURNING attempts"""), dict(key=_digest(key), now=now, since=now-window, ready=now-cooldown,
                                    maximum=MAX_ATTEMPTS)).scalar()
    if not reserved:
        raise HTTPException(429, "验证过于频繁，请稍后再试")


def _account(db, uid):
    account = db.execute(text("SELECT id,phone,password FROM users WHERE id=:uid AND is_guest=false"),
                         {"uid": uid}).first()
    if not account or not hub.normalize_phone(account.phone):
        raise HTTPException(403, "此账号暂不支持自助换绑手机号")
    return account


def _check_target(db, account, phone):
    old = hub.normalize_phone(account.phone)
    if not hub.PHONE.fullmatch(phone):
        raise HTTPException(422, "请输入正确的新手机号")
    if old == phone:
        raise HTTPException(400, "新手机号与当前号码相同")
    reserved = {hub.normalize_phone(p) for p in auth._split_csv_env("ADMIN_PHONE_NUMBERS")}
    if old in reserved or phone in reserved:
        raise HTTPException(403, "该号码不支持自助换绑，请联系管理员")
    if db.execute(text("""SELECT 1 FROM profile_hub_external_profiles WHERE phone=:old
        UNION ALL SELECT 1 FROM profile_hub_candidates WHERE phone=:old
            AND user_id<>:uid AND (phone_verified IS NULL OR phone_verified=true)
        LIMIT 1"""), dict(old=old, uid=account.id)).first():
        raise HTTPException(409, "当前号码还关联其他资料，请联系管理员核对")
    # The hub resolves external profiles and candidates by phone, even without a user ID.
    if db.execute(text("""SELECT 1 FROM users WHERE phone IN (:phone,:plus,:intl)
        UNION ALL SELECT 1 FROM profile_hub_external_profiles WHERE phone=:phone
        UNION ALL SELECT 1 FROM profile_hub_candidates WHERE phone=:phone
            AND (user_id IS NULL OR user_id<>:uid) AND (phone_verified IS NULL OR phone_verified=true)
        LIMIT 1"""), dict(phone=phone, plus="+86"+phone, intl="0086"+phone, uid=account.id)).first():
        raise HTTPException(409, "该手机号已关联其他账号或资料，无法自助换绑")


def _proof(account, phone, code, now):
    # A password reset or another phone change invalidates the prior proof.
    return _digest(f"{account.id}:{account.phone}:{account.password}:{phone}:{code}:{now}")


def _prepare(uid, phone, password, code):
    now = int(time.time())
    with get_db_session() as db:
        db.execute(text("DELETE FROM account_phone_limits WHERE last_at<=:cutoff"), {"cutoff": now-3600})
        _limit(db, f"password:{uid}", now, 600)
        account = _account(db, uid)
    try:
        valid = bcrypt.checkpw(password.encode(), account.password.encode())
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise HTTPException(400, "当前密码不正确")
    proof = _proof(account, phone, code, now)
    with get_db_session() as db:
        _check_target(db, account, phone)
        _limit(db, f"user:{uid}", now, 3600, COOLDOWN)
        _limit(db, f"target:{phone}", now, 3600, COOLDOWN)
        db.execute(text("""INSERT INTO account_phone_codes(user_id,proof,created_at) VALUES (:uid,:proof,:now)
            ON CONFLICT(user_id) DO UPDATE SET proof=:proof,created_at=:now,delivered=false,attempts=0"""),
                   dict(uid=uid, proof=proof, now=now))
    return proof


def _activate(uid, proof):
    with get_db_session() as db:
        updated = db.execute(text("""UPDATE account_phone_codes SET delivered=true
            WHERE user_id=:uid AND proof=:proof RETURNING user_id"""), dict(uid=uid, proof=proof)).scalar()
        if not updated:
            raise HTTPException(409, "验证码已失效，请使用最新验证码")


async def send_code(user_id: int, phone: str, password: str, captcha_verify_param: str | None) -> dict:
    await auth.require_captcha("sms", captcha_verify_param)
    code = str(secrets.randbelow(900000) + 100000)
    proof = await run_in_threadpool(_prepare, user_id, phone, password, code)
    success, message = await auth.send_sms(phone, code)
    if not success:
        raise HTTPException(400, message)
    await run_in_threadpool(_activate, user_id, proof)
    return {"message": "验证码发送成功", "expires_in": TTL, "retry_after": COOLDOWN}


def _replace(db, account, phone, expected_version):
    old = hub.normalize_phone(account.phone)
    if db.bind.dialect.name == "postgresql":
        # Same locks as profile hub sync and SSO profile writes, in a fixed order.
        for number in sorted((old, phone)):
            key = int.from_bytes(hashlib.sha256(number.encode()).digest()[:8], "big", signed=True)
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    _check_target(db, account, phone)
    params = dict(uid=account.id, old=old, current=account.phone, phone=phone,
                  password=account.password, version=expected_version)
    db.execute(text("INSERT INTO user_profiles(user_id) VALUES (:uid) ON CONFLICT(user_id) DO NOTHING"), params)
    if not db.execute(text("""UPDATE user_profiles SET version=version+1
            WHERE user_id=:uid AND version=:version RETURNING version"""), params).first():
        raise HTTPException(409, "统一资料已更新，请刷新后重试")
    if not db.execute(text("""UPDATE users SET phone=:phone WHERE id=:uid AND phone=:current
            AND password=:password AND is_guest=false RETURNING id"""), params).first():
        raise HTTPException(409, "账号信息已变化，请重新验证")
    # Retain source history by user ID without exposing it through a recycled number.
    db.execute(text("""UPDATE profile_hub_candidates SET phone=NULL,phone_verified=false
        WHERE user_id=:uid AND phone=:old"""), params)
    # Imports before account creation may have no user_id. Keep their source
    # records private when the phone number is released to another person.
    db.execute(text("""UPDATE profile_hub_candidates SET phone_verified=false
        WHERE user_id IS NULL AND phone=:old"""), params)
    db.execute(text("DELETE FROM verification_codes WHERE phone IN (:old,:phone)"), params)
    db.execute(text("DELETE FROM account_phone_codes WHERE user_id=:uid"), params)
    invalidate_sessions(db, account.id)


def invalidate_sessions(db, uid: int):
    """Rotate local JWT and SSO generations together with a credential change."""
    params = {"uid": uid}
    db.execute(text("""INSERT INTO account_phone_versions(user_id,version) VALUES (:uid,1)
        ON CONFLICT(user_id) DO UPDATE SET version=account_phone_versions.version+1"""), params)
    # Stale sessions and outstanding authorization codes both carry the old policy version.
    db.execute(text("""INSERT INTO sso_user_policy(user_id,version) VALUES (:uid,2)
        ON CONFLICT(user_id) DO UPDATE SET version=sso_user_policy.version+1"""), params)


def change_phone(user_id: int, phone: str, code: str, expected_version: int) -> None:
    try:
        with get_db_session() as db:
            challenge = db.execute(text("""UPDATE account_phone_codes SET attempts=attempts+1
                WHERE user_id=:uid AND delivered=true AND attempts<:maximum AND created_at>:cutoff
                RETURNING proof,created_at"""),
                dict(uid=user_id, maximum=MAX_ATTEMPTS, cutoff=int(time.time())-TTL)).first()
            if challenge:
                account = _account(db, user_id)
                proof = _proof(account, phone, code, challenge.created_at)
                if hmac.compare_digest(challenge.proof, proof):
                    _replace(db, account, phone, expected_version)
                    return
    except IntegrityError as exc:
        if auth._is_phone_unique_violation(exc):
            raise HTTPException(409, "该手机号已注册") from None
        raise
    # Raise after the transaction commits to preserve the failed attempt counter.
    raise HTTPException(400, "短信验证码错误或已失效，请重新获取")
