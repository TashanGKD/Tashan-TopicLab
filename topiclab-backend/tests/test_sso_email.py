"""Exercise the auth router with a disposable DB. No messages leave the process."""
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
import secrets
import smtplib
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import auth, sso
from app.services import sso_service as service, sso_email as email
from app.storage.database.postgres_client import init_auth_tables, get_db_session


@pytest.fixture
def flow(monkeypatch):
    init_auth_tables()
    app = FastAPI()
    app.include_router(sso.router, prefix="/auth")
    client = TestClient(app)
    address = f"{secrets.token_hex(8)}@example.org"
    origin = "https://" + secrets.token_hex(8) + ".example.org"
    monkeypatch.setenv("SSO_MAIL_REQUIRED_ORIGINS", origin)
    monkeypatch.setenv("SSO_MAIL_CODE_SECRET", secrets.token_hex(32))
    delivered = []
    monkeypatch.setattr(email, "deliver", lambda addr, code, origin: delivered.append((addr, code)))
    cfg = service.create_client("Gaia", origin)
    with get_db_session() as db:
        uid = db.execute(text("""INSERT INTO users(phone, password, username, handle, is_guest)
                         VALUES (:id,'test','Test',:id,false) RETURNING id"""),
                         {"id": secrets.token_hex(10)}).scalar_one()
    headers = {"Authorization": "Bearer " + auth.create_jwt_token(uid, "test")}
    verifier = secrets.token_urlsafe(32)
    auth_body = dict(client_id=cfg["client_id"], redirect_uri=cfg["redirect_uri"],
                     state=secrets.token_urlsafe(32), code_challenge=service.challenge(verifier),
                     code_challenge_method="S256")
    send_body = dict(**auth_body, email=address, profile_version=1)

    def post(path, body=None, **overrides):
        req = auth_body if path == "authorize" else send_body
        return client.post("/auth/sso/" + path, json={**(req if body is None else body), **overrides}, headers=headers)

    return post, delivered, uid, cfg, verifier, address, client, send_body


def test_required_after_login_existing_address_not_assumed_verified(flow):
    post, letters, uid, cfg, verifier, address, *_ = flow
    r = post("authorize")
    assert r.status_code == 428 and r.headers["cache-control"] == "no-store"
    assert r.json()["detail"] == {"code": "EMAIL_VERIFICATION_REQUIRED", "profile_version": 1, "email": ""}
    with get_db_session() as db:
        db.execute(text("INSERT INTO user_profiles(user_id,email) VALUES (:uid,:email)"), dict(uid=uid,email=address))
    assert post("authorize").json()["detail"]["email"] == address
    r = post("email/send")
    assert r.status_code == 200 and len(letters) == 1
    dest, code = letters[0]
    assert dest == address and len(code) == 6 and code.isdigit()
    assert set(r.json()) == {"challenge_id","resend_after","expires_in"}
    challenge = r.json()["challenge_id"]
    assert post("email/send").status_code == 429
    assert post("authorize").status_code == 428
    assert post("email/verify", challenge_id=challenge, code=code, state="s"*43).status_code == 400
    assert post("email/verify", challenge_id=challenge, code=code, email="other@example.org").status_code == 400
    assert post("email/verify", challenge_id=challenge, code=code).json() == {"ok": True}
    assert post("email/verify", challenge_id=challenge, code=code).status_code == 409
    grant = post("authorize").json()
    user = service.exchange(cfg["client_id"], cfg["client_secret"], grant["code"], cfg["redirect_uri"], verifier)
    assert user["user"]["profile"]["email"] == address
    assert user["user"]["profile"]["version"] == 2
    session = (cfg["client_id"], cfg["client_secret"], user["session_token"])
    assert service.validate_session(*session)["active"]
    service.update_profile(cfg["client_id"], cfg["client_secret"], user["session_token"], 2, "key", {"email":"new@example.org"})
    assert post("authorize").status_code == 428
    assert service.validate_session(*session) == {"active": False}


def test_eligibility_and_malformed_addresses(flow):
    post, letters, uid, cfg, verifier, address, client, body = flow
    assert client.post("/auth/sso/email/send", json=body).status_code in [401,403]
    assert post("email/send", redirect_uri="https://other.example.org").status_code == 403
    assert post("email/send", profile_version=2).status_code == 409
    for bad in ["Doe <me@example.org>", "ab\nBcc: other@example.org", "a@.test", "a@b,c.org", "a..b@c.org"]:
        assert post("email/send", email=bad).status_code == 422
    other = service.create_client("Other","https://" + secrets.token_hex(8) + ".example.org")
    params = {"client_id":other["client_id"],"redirect_uri":other["redirect_uri"]}
    assert post("email/send", **params).status_code == 403
    assert post("authorize", **params).status_code == 200
    client.app.dependency_overrides[auth.get_current_user] = lambda: {"sub":str(uid), "auth_type":"openclaw"}
    assert post("email/send").status_code == 403
    assert not letters


def test_attempts_expiry_and_resend(flow, monkeypatch):
    post, letters, uid, *_ = flow
    now = email.time.time()
    challenge = post("email/send").json()["challenge_id"]
    code = letters[0][1]
    wrong = "000000" if code != "000000" else "123456"
    for _ in range(email.MAX_ATTEMPTS):
        assert post("email/verify", challenge_id=challenge, code=wrong).status_code == 400
    assert post("email/verify", challenge_id=challenge, code=code).status_code == 400
    monkeypatch.setattr(email.time, "time", lambda: now + 65)
    next_id = post("email/send").json()["challenge_id"]
    monkeypatch.setattr(email.time, "time", lambda: now + 135)
    latest = post("email/send").json()["challenge_id"]
    assert post("email/verify", challenge_id=next_id, code=letters[1][1]).status_code == 400
    monkeypatch.setattr(email.time, "time", lambda: now + 800)
    assert post("email/verify", challenge_id=latest, code=letters[2][1]).status_code == 400
    assert post("authorize").status_code == 428


def test_sender_failure(flow, monkeypatch):
    post, letters, uid, *_ = flow
    def reject(*args):
        raise smtplib.SMTPException("private")
    monkeypatch.setattr(email, "deliver", reject)
    result = post("email/send")
    assert result.status_code == 503 and "private" not in result.text
    with get_db_session() as db:
        assert db.execute(text("SELECT code_mac FROM sso_email_challenges WHERE user_id=:uid"), {"uid":uid}).scalar_one() is None
    assert post("authorize").status_code == 428


def test_profile_optimistic_lock(flow):
    post, letters, uid, *_ = flow
    cid = post("email/send").json()["challenge_id"]
    with get_db_session() as db:
        db.execute(text("INSERT INTO user_profiles(user_id,version,email) VALUES (:uid,2,'recent@example.org')"), {"uid":uid})
    assert post("email/verify", code=letters[0][1], challenge_id=cid).status_code == 409
    assert post("authorize").json()["detail"]["email"] == "recent@example.org"


@pytest.mark.parametrize("origin,expected", [
    ("https://gaia.tashan.ac.cn", "星语 · 盖亚太空望远镜科学发现 AI 挑战赛"),
    ("https://gaia.tashan.ac.cn.example.org", "他山统一认证"),
])
def test_smtp_ssl_only(monkeypatch, origin, expected):
    monkeypatch.setenv("SSO_MAIL_SENDER","sender@example.org")
    monkeypatch.setenv("SSO_MAIL_PASSWORD","not-secret")
    with patch.object(smtplib,"SMTP_SSL") as connection:
        email.deliver("recipient@example.org", "123456", origin)
        assert connection.call_args.args == ("smtpdm.aliyun.com",465)
        assert connection.call_args.kwargs["context"].check_hostname
        smtp = connection.return_value.__enter__.return_value
        smtp.login.assert_called_once()
        msg = smtp.send_message.call_args.args[0]
        assert msg["To"] == "recipient@example.org" and "123456" in msg.get_content()
        wire = BytesParser(policy=policy.default).parsebytes(msg.as_bytes(policy=policy.SMTP))
        assert wire["From"].addresses[0].display_name == expected
        assert wire["From"].addresses[0].addr_spec == "sender@example.org"
        assert wire["Subject"] == f"【{expected}】邮箱验证码"
        assert expected in wire.get_content()
        assert "123456" not in wire["Subject"]


def test_disabled_and_preexisting_session(flow, monkeypatch):
    post, letters, uid, cfg, verifier, *_ = flow
    monkeypatch.delenv("SSO_MAIL_REQUIRED_ORIGINS")
    assert post("email/send").status_code == 403
    grant = post("authorize").json()
    args = (cfg["client_id"], cfg["client_secret"])
    user = service.exchange(*args, grant["code"], cfg["redirect_uri"], verifier)
    assert service.validate_session(*args, user["session_token"])["active"]
    monkeypatch.setenv("SSO_MAIL_REQUIRED_ORIGINS", cfg["origin"])
    assert service.validate_session(*args, user["session_token"]) == {"active": False}
    assert post("authorize").status_code == 428
    assert not letters


def test_failed_resend_preserves_original_code(flow, monkeypatch):
    post, letters, *_ = flow
    first = post("email/send").json()["challenge_id"]
    now = email.time.time()
    monkeypatch.setattr(email.time, "time", lambda: now + 65)
    with patch.object(email, "deliver", side_effect=smtplib.SMTPException):
        result = post("email/send")
        assert result.status_code == 503 and result.headers["retry-after"] == "60"
        assert post("email/send").status_code == 429
    assert post("email/verify", challenge_id=first, code=letters[0][1]).status_code == 200


def test_concurrent_new_profile(flow):
    post, letters, uid, cfg, verifier, address, *_ = flow
    with ThreadPoolExecutor(max_workers=2) as pool:
        sends = list(pool.map(lambda _: post("email/send"), range(2)))
        assert sorted(r.status_code for r in sends) == [200, 429]
        assert len(letters) == 1
        cid = next(r.json()["challenge_id"] for r in sends if r.status_code == 200)
        def redeem(_):
            return post("email/verify", challenge_id=cid, code=letters[0][1]).status_code
        statuses = sorted(pool.map(redeem, range(2)))
        assert statuses in ([200, 400], [200, 409])
    assert post("authorize").status_code == 200
    with get_db_session() as db:
        assert tuple(db.execute(text("SELECT email,version FROM user_profiles WHERE user_id=:uid"),
                                {"uid":uid}).one()) == (address, 2)
