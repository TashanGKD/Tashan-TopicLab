"""Self-service account fields shared with the existing SSO profile."""
import re

from fastapi import HTTPException
from sqlalchemy import text

from app.services import sso_email
from app.storage.database.postgres_client import get_db_session


def _profile(db, uid: int) -> dict:
    row = db.execute(text("""SELECT u.id, u.username, u.phone, p.email,
            COALESCE(p.version, 1) AS version, COALESCE(s.enabled, 1) AS sso_enabled
        FROM users u LEFT JOIN user_profiles p ON p.user_id=u.id
        LEFT JOIN sso_user_policy s ON s.user_id=u.id
        WHERE u.id=:uid AND u.is_guest=false"""), {"uid": uid}).mappings().first()
    if not row:
        raise HTTPException(403, "请使用正式他山账号登录")
    phone = row["phone"]
    return {
        "id": uid, "username": row["username"], "email": row["email"],
        "version": row["version"], "sso_enabled": bool(row["sso_enabled"]),
        "phone": phone if re.fullmatch(r"(?:\+86)?1[3-9][0-9]{9}", phone or "") else None,
    }


def profile(uid: int) -> dict:
    with get_db_session() as db:
        return _profile(db, uid)


def edit(uid: int, expected_version: int, field: str, value: str) -> dict:
    if field == "email":
        # Existing notification address. This never changes the login identity.
        value = sso_email.normalize(value)
    elif field == "username":
        value = value.strip()
        if not value or len(value) > 80 or not value.isprintable():
            raise HTTPException(422, "昵称请填写 1 至 80 个可见字符")
    else:
        raise HTTPException(422, "不支持修改此字段")
    with get_db_session() as db:
        _profile(db, uid)
        args = {"uid": uid, "version": expected_version, "value": value}
        db.execute(text("""INSERT INTO user_profiles(user_id) VALUES (:uid)
            ON CONFLICT(user_id) DO NOTHING"""), args)
        changed = db.execute(text("""UPDATE user_profiles SET version=version+1,
            email=CASE WHEN :edit_email THEN :value ELSE email END
            WHERE user_id=:uid AND version=:version RETURNING version"""),
            {**args, "edit_email": field == "email"}).scalar()
        if changed is None:
            raise HTTPException(409, "资料已在其他页面更新，请刷新后重试")
        if field == "username":
            db.execute(text("UPDATE users SET username=:value WHERE id=:uid"), args)
        return _profile(db, uid)
