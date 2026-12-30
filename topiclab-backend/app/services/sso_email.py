"""Verified contact email for first-party SSO. No mailbox is an account identifier."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from fastapi import HTTPException
from sqlalchemy import text

from app.storage.database.postgres_client import get_db_session

GAIA_ORIGIN = "https://gaia.tashan.ac.cn"
GAIA_TITLE = "星语 · 盖亚太空望远镜科学发现 AI 挑战赛"
TTL = 600
RESEND_AFTER = 60
MAX_ATTEMPTS = 5


def apply_schema(db):
    for ddl in (
        """CREATE TABLE IF NOT EXISTS sso_verified_emails (
          user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
          email_hash VARCHAR(64) NOT NULL, verified_at BIGINT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS sso_email_challenges (
          id VARCHAR(64) PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          email_hash VARCHAR(64) NOT NULL, flow_hash VARCHAR(64) NOT NULL,
          code_mac VARCHAR(64), created_at BIGINT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS sso_email_created ON sso_email_challenges(created_at)",
        "CREATE INDEX IF NOT EXISTS sso_email_user ON sso_email_challenges(user_id,created_at)",
        "CREATE INDEX IF NOT EXISTS sso_email_address ON sso_email_challenges(email_hash,created_at)",
    ):
        db.execute(text(ddl))


def required(client):
    origins = os.getenv("SSO_MAIL_REQUIRED_ORIGINS", "").split(",")
    return client["origin"] in {origin.strip() for origin in origins if origin.strip()}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def verified(db, user):
    if not user["email"]:
        return False
    value = db.execute(text("SELECT email_hash FROM sso_verified_emails WHERE user_id=:uid"),
                       {"uid": user["id"]}).scalar()
    return value == digest(user["email"])


def require_contact(db, client, user):
    if required(client) and not verified(db, user):
        raise HTTPException(428, {"code": "EMAIL_VERIFICATION_REQUIRED", "email": user["email"] or "",
                                  "profile_version": user["profile_version"]})


def normalize(raw: str) -> str:
    # Accept a single SMTP mailbox. No display name, lists, quoted control
    # characters or literal addresses. Preserve local-part case.
    local, _, domain = raw.strip(" ").rpartition("@")
    if (len(local) > 64 or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+/=?^_{}|~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_{}|~-]+)*", local)
            or "." not in domain or domain.split(".")[-1].isdigit()
            or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                       for part in domain.split(".")) or len(raw) > 180):
        raise HTTPException(422, "请输入有效的邮箱地址")
    return local + "@" + domain.lower()


def _secret(key):
    value = os.getenv(key)
    if not value:
        raise HTTPException(503, "邮箱验证暂不可用，请稍后重试")
    return value


def _mac(challenge, code):
    key = _secret("SSO_MAIL_CODE_SECRET").encode()
    return hmac.new(key, f"{challenge}:{code}".encode(), hashlib.sha256).hexdigest()


def deliver(address: str, code: str, origin: str):
    # Mail headers come only from the registered client origin, never user input.
    name = GAIA_TITLE if origin == GAIA_ORIGIN else "他山统一认证"
    purpose = f"你正在为「{GAIA_TITLE}」验证赛事通知邮箱。" if origin == GAIA_ORIGIN else "你正在为他山账号验证通知邮箱。"
    sender = _secret("SSO_MAIL_SENDER")
    password = _secret("SSO_MAIL_PASSWORD")
    msg = EmailMessage()
    msg["From"] = formataddr((name, sender))
    msg["To"] = address
    msg["Subject"] = f"【{name}】邮箱验证码"
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    msg.set_content(
        f"你好，\n\n{purpose}\n\n验证码为 {code}，10 分钟内有效，仅可使用一次。\n"
        "请在他山统一认证页面输入验证码，不要转发或告知他人。\n\n如非本人操作，请忽略本邮件。\n"
    )
    with smtplib.SMTP_SSL("smtpdm.aliyun.com", 465, timeout=8, context=ssl.create_default_context()) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg)


def _context(db, uid, req):
    from app.services.sso_service import _client, _user

    client = _client(db, req.client_id)
    if req.redirect_uri != client["redirect_uri"] or not required(client):
        raise HTTPException(403, "该网站未启用邮箱验证")
    user = _user(db, uid)
    if user["profile_version"] != req.profile_version or verified(db, user):
        raise HTTPException(409, "统一资料已更新，请重新确认")
    flow = digest("|".join([req.client_id, str(client["version"]), str(uid), str(user["version"]),
                            str(req.profile_version), req.code_challenge, req.state]))
    return flow, client["origin"]


def _reserve(db, uid, email_hash, now):
    # Serialize reservations including requests from other backend workers.
    # SQLite has already acquired its write lock at the first DELETE.
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(472021, 1)"))
    db.execute(text("DELETE FROM sso_email_challenges WHERE created_at <= :old"), {"old": now-86400})
    db.execute(text("UPDATE sso_email_challenges SET code_mac=NULL WHERE created_at<=:old AND code_mac IS NOT NULL"),
               {"old": now-TTL})
    row = db.execute(text("""SELECT MAX(created_at) AS latest, COUNT(*) AS daily,
                       COUNT(CASE WHEN created_at>:hour THEN 1 END) AS hourly
                       FROM sso_email_challenges WHERE user_id=:uid OR email_hash=:address"""),
                     dict(uid=uid, address=email_hash, hour=now-3600)).mappings().one()
    if row["latest"] is not None and now-row["latest"] < RESEND_AFTER:
        wait = RESEND_AFTER - (now - row["latest"])
        raise HTTPException(429, "请稍后再发送验证码", headers={"Retry-After": str(wait)})
    if row["hourly"] >= 5 or row["daily"] >= 10:
        raise HTTPException(429, "验证码请求过于频繁，请稍后再试")
    if db.execute(text("SELECT COUNT(*) FROM sso_email_challenges WHERE created_at>:minute"),
                  {"minute": now-60}).scalar() >= 60:
        raise HTTPException(429, "当前验证请求较多，请稍后再试")


def send_code(uid, req):
    address = normalize(req.email)
    email_hash = digest(address)
    challenge = secrets.token_hex(24)
    code = f"{secrets.randbelow(1000000):06d}"
    now = int(time.time())
    with get_db_session() as db:
        flow, origin = _context(db, uid, req)
        _reserve(db, uid, email_hash, now)
        db.execute(text("""INSERT INTO sso_email_challenges
                       (id,user_id,email_hash,flow_hash,code_mac,created_at)
                       VALUES (:id,:uid,:email,:flow,:mac,:now)"""),
                   dict(id=challenge, uid=uid, email=email_hash, flow=flow, mac=_mac(challenge, code), now=now))
    # Release the database connection and locks before calling the provider.
    try:
        deliver(address, code, origin)
    except (OSError, smtplib.SMTPException, HTTPException, ValueError):
        with get_db_session() as db:
            db.execute(text("UPDATE sso_email_challenges SET code_mac=NULL WHERE id=:id"), {"id": challenge})
        raise HTTPException(503, "本次验证码发送失败，请稍后重试",
                            headers={"Retry-After": str(RESEND_AFTER)}) from None
    # A failed resend must not revoke the previous usable code. Never
    # invalidate a newer delivery if this SMTP request took exceptionally long.
    with get_db_session() as db:
        db.execute(text("""UPDATE sso_email_challenges SET code_mac=NULL
                        WHERE user_id=:uid AND created_at<:now AND code_mac IS NOT NULL"""),
                   {"uid": uid, "now": now})
    return {"challenge_id": challenge, "expires_in": TTL, "resend_after": RESEND_AFTER}


def verify_code(uid, req):
    address = normalize(req.email)
    now = int(time.time())
    with get_db_session() as db:
        flow, _ = _context(db, uid, req)
        params = dict(uid=uid, id=req.challenge_id, address=digest(address), flow=flow,
                      oldest=now-TTL, attempts=MAX_ATTEMPTS)
        proof = db.execute(text("""UPDATE sso_email_challenges SET attempts=attempts+1
                           WHERE id=:id AND user_id=:uid AND email_hash=:address AND flow_hash=:flow
                           AND created_at>:oldest AND attempts<:attempts AND code_mac IS NOT NULL
                           RETURNING code_mac"""), params).scalar()
        if proof and hmac.compare_digest(proof, _mac(req.challenge_id, req.code)):
            db.execute(text("UPDATE sso_email_challenges SET code_mac=NULL WHERE id=:id"), params)
            db.execute(text("INSERT INTO user_profiles(user_id) VALUES (:uid) ON CONFLICT(user_id) DO NOTHING"), params)
            if not db.execute(text("""UPDATE user_profiles SET email=:email, version=version+1
                                  WHERE user_id=:uid AND version=:version RETURNING version"""),
                              dict(uid=uid, email=address, version=req.profile_version)).scalar():
                raise HTTPException(409, "统一资料已更新，请重新确认")
            db.execute(text("""INSERT INTO sso_verified_emails(user_id,email_hash,verified_at)
                          VALUES (:uid,:address,:now) ON CONFLICT(user_id) DO UPDATE SET
                          email_hash=excluded.email_hash, verified_at=excluded.verified_at"""), {**params, "now": now})
            return {"ok": True}
    # Failed attempts must be committed, not rolled back by an exception.
    raise HTTPException(400, "验证码错误或已失效，请检查后重试")
