"""Self-service account fields shared with the existing SSO profile."""
import json
import logging
import re
import time

import bcrypt

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.services import account_phone, profile_hub_service as hub, sso_email, sso_service
from app.storage.database.postgres_client import get_db_session


# Explicit projection. Site-specific columns, credentials and imported candidates
# stay outside the account response even when the database has additional fields.
SHARED_FIELDS = ("real_name", "organization", "identities", "city", "bio", *sso_service.EXTENDED_PROFILE_FIELDS)
_COLUMNS = ", ".join("p." + name for name in SHARED_FIELDS)


def _profile(db, uid: int) -> dict:
    row = db.execute(text(f"""SELECT u.id, u.username, u.phone, p.email, {_COLUMNS},
            COALESCE(p.version, 1) AS version, COALESCE(s.enabled, 1) AS sso_enabled
        FROM users u LEFT JOIN user_profiles p ON p.user_id=u.id
        LEFT JOIN sso_user_policy s ON s.user_id=u.id
        WHERE u.id=:uid AND u.is_guest=false"""), {"uid": uid}).mappings().first()
    if not row:
        raise HTTPException(403, "请使用正式他山账号登录")
    shared = {key: row[key] for key in SHARED_FIELDS}
    shared["identities"] = json.loads(row["identities"] or "[]")
    phone = row["phone"]
    return {
        "shared_profile": shared,
        "id": uid, "username": row["username"], "email": row["email"],
        "version": row["version"], "sso_enabled": bool(row["sso_enabled"]),
        "phone": phone if re.fullmatch(r"(?:\+86)?1[3-9][0-9]{9}", phone or "") else None,
    }


# Only historical stores within the original account database. Never infer
# identity from matching numeric IDs in OpenBrain's independent database.
_HISTORY_SOURCES = {
    "openbrain": ("user_profiles", "conversations"),
    "org_builder": ("setup_sessions", "organizations", "tasks", "api_keys"),
}


def _account_history(db, uid: int) -> list[str]:
    history = []
    if db.execute(text("""SELECT 1 FROM oauth_accounts
            WHERE user_id=:uid AND provider='watcha' LIMIT 1"""), {"uid": uid}).first():
        history.append("watcha")
    if db.get_bind().dialect.name != "postgresql":
        return history

    # Historical schemas are optional. A partial migration or permission
    # change must not prevent users from managing their current account.
    try:
        with db.begin_nested():
            available = set(db.execute(text("""
                SELECT table_schema, table_name FROM information_schema.columns
                WHERE table_schema IN ('openbrain', 'org_builder')
                  AND column_name IN ('user_id', 'created_at')
                GROUP BY table_schema, table_name HAVING count(*)=2
            """)).all())
    except SQLAlchemyError:
        logging.getLogger(__name__).warning("Account history catalog unavailable")
        return history

    for schema, tables in _HISTORY_SOURCES.items():
        for table in tables:
            if (schema, table) not in available:
                continue
            # Identifiers come exclusively from the static allowlist. Some
            # early Org Builder records have no corresponding user. Seeded
            # OpenBrain NPCs have both a reserved handle and a synthetic phone.
            try:
                with db.begin_nested():
                    matched = db.execute(text(f"""
                        SELECT 1 FROM {schema}.{table} h JOIN public.users u ON u.id=h.user_id
                        WHERE u.id=:uid AND NOT u.is_guest AND h.created_at>=u.created_at
                        AND NOT (u.handle LIKE 'npc-%' AND u.phone ILIKE 'npc%') LIMIT 1
                    """), {"uid": uid}).first()
            except SQLAlchemyError:
                logging.getLogger(__name__).warning("Unavailable history source %s.%s", schema, table)
                continue
            if matched:
                history.append(schema)
                break
    return history


def profile(uid: int) -> dict:
    with get_db_session() as db:
        current = _profile(db, uid)
        return {**current, "account_history": _account_history(db, uid)}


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
        else:
            sso_service.record_profile_source(db, uid, None, {"email": value}, "tashan-world", None)
        return _profile(db, uid)


def _clean_shared(changes: dict) -> dict:
    if not changes or not changes.keys() <= set(SHARED_FIELDS) or None in changes.values():
        raise HTTPException(422, "请提交需要修改的个人资料")
    cleaned = {}
    for field, value in changes.items():
        if field == "identities":
            labels = [label.strip() for label in value]
            if len(set(labels)) != len(labels) or any(not label or not label.isprintable() for label in labels):
                raise HTTPException(422, "身份标签不能为空或重复")
            cleaned[field] = labels
        else:
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
                raise HTTPException(422, "资料中包含不支持的字符")
            value = value.strip()
            if field in hub.PROFILE_FIELDS and not value:
                raise HTTPException(422, hub.FIELD_LABELS[field] + "不能为空")
            cleaned[field] = value
    return cleaned


def edit_shared(uid: int, expected_version: int, changes: dict) -> dict:
    cleaned = _clean_shared(changes)
    with get_db_session() as db:
        current = _profile(db, uid)
        phone = hub.normalize_phone(current["phone"])
        sso_service.lock_profile_phone(db, phone)
        args = {"uid": uid, "version": expected_version}
        db.execute(text("""INSERT INTO user_profiles(user_id) VALUES (:uid)
            ON CONFLICT(user_id) DO NOTHING"""), args)
        # Serialize with other profile editors, including editors without a phone.
        if not db.execute(text("""UPDATE user_profiles SET version=version
                WHERE user_id=:uid AND version=:version RETURNING version"""), args).first():
            raise HTTPException(409, "资料已在其他页面更新，请刷新后重试")
        current = _profile(db, uid)
        if hub.normalize_phone(current["phone"]) != phone:
            raise HTTPException(409, "账号信息已变化，请刷新后重试")
        changed = {k: v for k, v in cleaned.items() if current["shared_profile"][k] != v}
        if not changed:
            return current
        # Only identifiers from SHARED_FIELDS can reach this statement.
        assignments = ", ".join(f"{key}=:{key}" for key in changed)
        values = {k: json.dumps(v, ensure_ascii=False) if k == "identities" else v for k, v in changed.items()}
        db.execute(text(f"""UPDATE user_profiles SET {assignments}, version=version+1
            WHERE user_id=:uid"""), {**values, "uid": uid})
        event = sso_service.digest(f"account-center:{uid}:{expected_version}")
        sso_service.record_profile_source(db, uid, phone, changed, "tashan-world", event)
        return _profile(db, uid)


def change_password(uid: int, session_version: int, current: str, new: str, expected_version: int):
    if not new.strip() or len(new) < 8 or len(new.encode()) > 72:
        raise HTTPException(422, "新密码至少 8 个字符，不能全为空白或超过 72 字节")
    if current == new:
        raise HTTPException(400, "新密码不能与当前密码相同")

    # Share the current-password attempt budget with phone replacement.
    # Commit the reservation before verification and do expensive hashing outside locks.
    with get_db_session() as db:
        account = db.execute(text("""SELECT u.password, u.phone FROM users u
            LEFT JOIN account_phone_versions v ON v.user_id=u.id
            WHERE u.id=:uid AND u.is_guest=false AND COALESCE(v.version,0)=:generation"""),
            dict(uid=uid, generation=session_version)).first()
        if not account:
            raise HTTPException(403, "请使用本人正式账号重新登录")
        account_phone._limit(db, f"password:{uid}", int(time.time()), 600)
    try:
        valid = bcrypt.checkpw(current.encode(), account.password.encode())
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise HTTPException(400, "当前密码不正确")
    hashed = bcrypt.hashpw(new.encode(), bcrypt.gensalt()).decode()
    with get_db_session() as db:
        params = dict(uid=uid, version=expected_version, phone=account.phone, old=account.password, new=hashed)
        # Same lock order as phone replacement. One concurrent writer can succeed.
        db.execute(text("INSERT INTO user_profiles(user_id) VALUES (:uid) ON CONFLICT(user_id) DO NOTHING"), params)
        if not db.execute(text("""UPDATE user_profiles SET version=version+1
                WHERE user_id=:uid AND version=:version RETURNING version"""), params).first():
            raise HTTPException(409, "统一资料已更新，请刷新后重试")
        if not db.execute(text("""UPDATE users SET password=:new
                WHERE id=:uid AND phone=:phone AND password=:old AND is_guest=false RETURNING id"""), params).first():
            raise HTTPException(409, "账号信息已变化，请重新验证")
        db.execute(text("DELETE FROM verification_codes WHERE phone=:phone AND type='reset_password'"), params)
        account_phone.invalidate_sessions(db, uid)
