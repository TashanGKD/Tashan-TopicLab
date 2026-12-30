"""Phone change service using a private SQLite file and intercepted SMS."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import bcrypt
import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api import auth
from app.services import account_phone as service, profile_hub_service as hub, sso_service as sso
from app.storage.database import postgres_client as database
from app.storage.database.postgres_client import get_db_session

OLD = "13900004101"
NEW = "13900004102"
OTHER = "13900004103"
PASSWORD = "local-test-only"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'phone.sqlite'}")
    monkeypatch.setattr(database, "_engine", None)
    monkeypatch.setattr(database, "_SessionLocal", None)
    monkeypatch.setattr(auth, "DATABASE_CONFIGURED", True)
    monkeypatch.delenv("ADMIN_PHONE_NUMBERS", raising=False)
    monkeypatch.delenv("SSO_MAIL_REQUIRED_ORIGINS", raising=False)
    database.init_auth_tables()
    hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
    with get_db_session() as db:
        service.apply_schema(db)
        for number in (OLD, OTHER):
            db.execute(text("""INSERT INTO users(phone,password,username,handle)
                VALUES (:number,:hashed,'Test',:number)"""), dict(number=number, hashed=hashed))
    messages = []

    async def sms(number, code):
        messages.append((number, code))
        return True, "OK"

    async def captcha(scene, value):
        assert scene == "sms"
        if value != "captcha":
            raise HTTPException(428, "CAPTCHA")

    monkeypatch.setattr(auth, "send_sms", sms)
    monkeypatch.setattr(auth, "require_captcha", captcha)
    clock = SimpleNamespace(now=1790000000)
    monkeypatch.setattr(service, "time", SimpleNamespace(time=lambda: clock.now))
    yield messages, clock
    database.get_engine().dispose()


def send(uid=1, phone=NEW, password=PASSWORD, captcha="captcha"):
    return asyncio.run(service.send_code(uid, phone, password, captcha))


def test_change_preserves_identity_revokes_sessions_and_removes_old_lookup(setup):
    messages, clock = setup
    old_jwt = auth.create_jwt_token(1, OLD)
    assert auth.verify_access_token(old_jwt)
    with get_db_session() as db:
        db.execute(text("INSERT INTO user_profiles(user_id,real_name) VALUES (1,'Example')"))
        hub.upsert_candidate(db, user_id=1, source_system="tashan-world", source_user_id="event",
                             field="real_name", value="Example", batch_id="test", source_updated_at=None, phone=OLD)
        db.execute(text("""INSERT INTO verification_codes(phone,code,type,expires_at)
            VALUES (:old,'111111','reset_password','2100-01-01'),(:new,'222222','register','2100-01-01')"""),
                   dict(old=OLD, new=NEW))
    site = sso.create_client("Example", "https://example.test")
    cid, secret, uri = site["client_id"], site["client_secret"], site["redirect_uri"]
    verifier = "a"*43
    grant = sso.authorize(1, cid, uri, sso.challenge(verifier))["code"]
    token = sso.exchange(cid, secret, grant, uri, verifier)["session_token"]
    pending = sso.authorize(1, cid, uri, sso.challenge(verifier))["code"]
    assert send() == {"message": "验证码发送成功", "expires_in": 300, "retry_after": 60}
    number, code = messages[0]
    assert number == NEW and len(code) == 6 and code.isdigit()
    with pytest.raises(HTTPException) as error:
        service.change_phone(1, NEW, code, 2)
    assert error.value.status_code == 409
    service.change_phone(1, NEW, code, 1)
    with pytest.raises(HTTPException):
        service.change_phone(1, NEW, code, 2)
    assert not auth.verify_access_token(old_jwt)
    assert not sso.validate_session(cid, secret, token)["active"]
    with pytest.raises(HTTPException):
        sso.exchange(cid, secret, pending, uri, verifier)
    assert not hub.lookup_by_phone(OLD, "tashan-world")["found"]
    with get_db_session() as db:
        assert db.execute(text("SELECT id,phone,handle FROM users ORDER BY id")).all() == [(1, NEW, OLD), (2, OTHER, OTHER)]
        assert db.execute(text("SELECT real_name,version FROM user_profiles")).one() == ("Example", 2)
        assert db.execute(text("SELECT count(*) FROM verification_codes")).scalar() == 0
        assert db.execute(text("SELECT user_id,phone FROM profile_hub_candidates")).one() == (1, None)
    clock.now += 61
    send(phone=OLD)
    service.change_phone(1, OLD, messages[-1][1], 2)
    assert not auth.verify_access_token(old_jwt)
    assert auth.verify_access_token(auth.create_jwt_token(1, OLD, phone_version=2))


@pytest.mark.parametrize("target", [OLD, OTHER, "100", "1390000410０"])
def test_invalid_target_rejected_before_send(setup, target):
    with pytest.raises(HTTPException):
        send(phone=target)
    assert not setup[0]


@pytest.mark.parametrize("reserved", [OLD, "+86"+NEW])
def test_admin_phones_cannot_be_assigned_or_released(setup, reserved, monkeypatch):
    monkeypatch.setenv("ADMIN_PHONE_NUMBERS", reserved)
    with pytest.raises(HTTPException) as error:
        send()
    assert error.value.status_code == 403
    assert not setup[0]


@pytest.mark.parametrize("conflict", ["registered", "external", "candidate", "reset"])
def test_reject_identity_change_after_send(setup, conflict):
    send()
    with get_db_session() as db:
        if conflict == "registered":
            db.execute(text("UPDATE users SET phone=:p WHERE id=2"), {"p": NEW})
        if conflict == "external":
            db.execute(text("INSERT INTO profile_hub_external_profiles(id,phone) VALUES ('x',:p)"), {"p": NEW})
        if conflict == "candidate":
            hub.upsert_candidate(db, user_id=None, source_system="panshi-camp", source_user_id="other",
                                 field="real_name", value="Other", batch_id="test", source_updated_at=None, phone=NEW)
        if conflict == "reset":
            db.execute(text("UPDATE users SET password='reset' WHERE id=1"))
    with pytest.raises(HTTPException):
        service.change_phone(1, NEW, setup[0][0][1], 1)
    with get_db_session() as db:
        assert db.execute(text("SELECT phone FROM users WHERE id=1")).scalar() == OLD
        assert db.execute(text("SELECT count(*) FROM account_phone_versions")).scalar() == 0


def test_requires_captcha_and_limits_password_checks(setup):
    with pytest.raises(HTTPException) as error:
        send(captcha=None)
    assert error.value.status_code == 428
    for _ in range(5):
        with pytest.raises(HTTPException) as error:
            send(password="incorrect")
        assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        send()
    assert error.value.status_code == 429
    assert not setup[0]


def test_bound_to_user_target_attempts_ttl_and_latest_delivery(setup, monkeypatch):
    messages, clock = setup
    send()
    code = messages[0][1]
    for uid, target in [(1, "13900004104"), (2, NEW)]:
        with pytest.raises(HTTPException) as error:
            send(uid=uid, phone=target)
        assert error.value.status_code == 429
        with pytest.raises(HTTPException):
            service.change_phone(uid, target, code, 1)
    for _ in range(4):
        with pytest.raises(HTTPException):
            service.change_phone(1, NEW, "000000", 1)
    with pytest.raises(HTTPException):
        service.change_phone(1, NEW, code, 1)
    clock.now += 60
    send()
    clock.now += 300
    with pytest.raises(HTTPException):
        service.change_phone(1, NEW, messages[-1][1], 1)

    async def failed(phone, code):
        messages.append((phone, code))
        return False, "Delivery failed"

    monkeypatch.setattr(auth, "send_sms", failed)
    with pytest.raises(HTTPException):
        send()
    with pytest.raises(HTTPException):
        service.change_phone(1, NEW, messages[-1][1], 1)


def test_concurrent_submissions_only_replace_once(setup):
    send()
    code = setup[0][0][1]

    def attempt(_):
        try:
            service.change_phone(1, NEW, code, 1)
            return True
        except HTTPException:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(attempt, range(2))) == 1


def test_phone_reuse_cannot_adopt_pre_registration_import(setup):
    with get_db_session() as db:
        hub.upsert_candidate(db, user_id=None, source_system="panshi-camp", source_user_id="prior",
                             field="real_name", value="Previous owner", batch_id="before",
                             source_updated_at=None, phone=OLD, phone_verified=True)
    adopted = hub.sync_by_identity(OLD, "tashan-world", {"subject": "topiclab:1"})
    assert adopted["profile"]["real_name"] == "Previous owner"
    send()
    service.change_phone(1, NEW, setup[0][0][1], adopted["version"])
    assert not hub.lookup_by_phone(OLD, "tashan-world")["found"]
    with get_db_session() as db:
        db.execute(text("INSERT INTO users(phone,password,handle) VALUES (:old,'test','next')"), {"old": OLD})
    assert not hub.sync_by_identity(OLD, "tashan-world", {"subject": "topiclab:3"})["profile"]
    assert hub.lookup_by_phone(NEW, "tashan-world")["confirmed"]["fields"]["real_name"] == "Previous owner"
