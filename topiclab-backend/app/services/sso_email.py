"""Notification email for first-party SSO. No mailbox is an account identifier."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import logging
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import text

from app.storage.database.postgres_client import get_db_session
from app.services import welcome_mail

GAIA_ORIGIN = "https://gaia.tashan.ac.cn"
GAIA_TITLE = "星语 · 盖亚太空望远镜科学发现 AI 挑战赛"
logger = logging.getLogger(__name__)


def apply_schema(db):
    # No ownership claim is made for a self-reported contact address.
    db.execute(text("""CREATE TABLE IF NOT EXISTS sso_welcome_mail (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        address_key VARCHAR(64) NOT NULL UNIQUE, created_at BIGINT NOT NULL,
        status VARCHAR(12) NOT NULL)"""))
    db.execute(text("CREATE INDEX IF NOT EXISTS sso_welcome_created ON sso_welcome_mail(created_at)"))


def required(client):
    origins = os.getenv("SSO_MAIL_REQUIRED_ORIGINS", "").split(",")
    return client["origin"] in {origin.strip() for origin in origins if origin.strip()}


def has_contact(user):
    try:
        normalize(user["email"] or "")
        return True
    except HTTPException:
        return False


def require_contact(db, client, user):
    if required(client) and not has_contact(user):
        raise HTTPException(428, {"code": "EMAIL_REQUIRED", "email": user["email"] or "",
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


def save_contact(uid, req):
    from app.services.sso_service import _client, _user, record_profile_source

    address = normalize(req.email)
    with get_db_session() as db:
        client = _client(db, req.client_id)
        if req.redirect_uri != client["redirect_uri"] or not required(client):
            raise HTTPException(403, "该网站未启用邮箱补填")
        user = _user(db, uid)
        if user["profile_version"] != req.profile_version or has_contact(user):
            raise HTTPException(409, "统一资料已更新，请重新确认")
        db.execute(text("INSERT INTO user_profiles(user_id) VALUES (:uid) ON CONFLICT(user_id) DO NOTHING"),
                   {"uid": uid})
        written = db.execute(text("""UPDATE user_profiles SET email=:email, version=version+1
                                  WHERE user_id=:uid AND version=:version RETURNING version"""),
                             dict(uid=uid, email=address, version=req.profile_version)).scalar()
        if not written:
            raise HTTPException(409, "统一资料已更新，请重新确认")
        record_profile_source(db, uid, None, {"email": address}, "tashan-world", None)
    return address


def deliver(address: str, kind: Literal["welcome", "gaia"], subject: str, body: str):
    # The server chooses each identity. Never fall back to another domain.
    if kind == "welcome":
        prefix, name, expected = "SSO_MAIL", "他山", "welcome@auth.tashan.ac.cn"
    elif kind == "gaia":
        prefix, name, expected = "GAIA_MAIL", GAIA_TITLE, "notice@gaia.tashan.ac.cn"
    else:
        raise ValueError("Unknown mail kind")
    sender = os.environ[f"{prefix}_SENDER"]
    password = os.environ[f"{prefix}_PASSWORD"]
    if sender != expected or not password:
        raise ValueError("Invalid mail sender configuration")
    recipient = normalize(address)
    msg = EmailMessage()
    msg["From"] = formataddr((name, sender))
    msg["To"] = recipient
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    msg.set_content(body)
    if kind == "welcome":
        welcome_mail.add_html(msg)
    with smtplib.SMTP_SSL("smtpdm.aliyun.com", 465, timeout=8, context=ssl.create_default_context()) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg, from_addr=sender, to_addrs=[recipient])


def _reserve_welcome(uid, address):
    # Reuse the server-only secret for a non-reversible deduplication key.
    key = hmac.new(os.environ["SSO_MAIL_CODE_SECRET"].encode(),
                   ("welcome:" + address.casefold()).encode(), hashlib.sha256).hexdigest()
    now = int(time.time())
    with get_db_session() as db:
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(472021, 1)"))
        return db.execute(text("""INSERT INTO sso_welcome_mail (user_id,address_key,created_at,status)
            SELECT :uid,:key,:now,'pending' FROM user_profiles
            WHERE user_id=:uid AND email=:email
              AND (SELECT count(*) FROM sso_welcome_mail WHERE created_at>:minute) < 60
            ON CONFLICT DO NOTHING RETURNING user_id"""),
            dict(uid=uid, key=key, now=now, minute=now-60, email=address)).scalar() is not None


def welcome(uid: int, address: str):
    """Post-response, at most once per user and mailbox. Never delay or gate SSO."""
    try:
        if not _reserve_welcome(uid, address):
            return
        status = "failed"
        try:
            deliver(address, "welcome", welcome_mail.SUBJECT, welcome_mail.TEXT)
            status = "accepted"
        finally:
            with get_db_session() as db:
                db.execute(text("UPDATE sso_welcome_mail SET status=:status WHERE user_id=:uid"),
                           dict(uid=uid, status=status))
    except Exception as exc:
        # Do not log provider responses, which can contain addresses or credentials.
        logger.warning("Welcome mail unavailable (%s)", type(exc).__name__)


def send_gaia_notice(uid: int, subject: str, content: str):
    """Internal dispatch for one selected Gaia member. No public send endpoint."""
    from app.services.sso_service import _user

    if not subject.strip() or not content.strip() or any(ch in subject for ch in "\r\n"):
        raise ValueError("请填写赛事邮件标题和正文")
    with get_db_session() as db:
        if not db.execute(text("""SELECT 1 FROM gaia.members
                               WHERE provider='topiclab' AND topiclab_user_id=:uid"""), {"uid": uid}).scalar():
            raise ValueError("该用户不是 Gaia 成员")
        address = normalize(_user(db, uid)["email"] or "")
    deliver(address, "gaia", f"【{GAIA_TITLE}】{subject.strip()}",
            f"{content.strip()}\n\n{GAIA_TITLE}\n{GAIA_ORIGIN}/")
