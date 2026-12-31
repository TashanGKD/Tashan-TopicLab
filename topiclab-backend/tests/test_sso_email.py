"""Exercise the auth router with a disposable DB. No messages leave the process."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
import secrets
import smtplib
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import auth, sso
from app.services import sso_service as service, sso_email as email
from app.storage.database.postgres_client import init_auth_tables, get_db_session
from app.services.sso_email import deliver as real_deliver


@pytest.fixture
def flow(monkeypatch):
    init_auth_tables()
    app = FastAPI()
    app.include_router(sso.router, prefix="/auth")
    app.include_router(auth.router, prefix="/auth")
    client = TestClient(app)
    address = f"{secrets.token_hex(8)}@example.org"
    origin = "https://" + secrets.token_hex(8) + ".example.org"
    monkeypatch.setenv("SSO_MAIL_REQUIRED_ORIGINS", origin)
    monkeypatch.setenv("SSO_MAIL_CODE_SECRET", secrets.token_hex(32))
    delivered = []
    monkeypatch.setattr(email, "deliver", lambda *args: delivered.append(args))
    cfg = service.create_client("Gaia", origin)
    phone = secrets.token_hex(10)
    with get_db_session() as db:
        uid = db.execute(text("""INSERT INTO users(phone, password, username, handle, is_guest)
                         VALUES (:id,'test','Test',:id,false) RETURNING id"""),
                         {"id": phone}).scalar_one()
    headers = {"Authorization": "Bearer " + auth.create_jwt_token(uid, phone)}
    verifier = secrets.token_urlsafe(32)
    auth_body = dict(client_id=cfg["client_id"], redirect_uri=cfg["redirect_uri"],
                     state=secrets.token_urlsafe(32), code_challenge=service.challenge(verifier),
                     code_challenge_method="S256")
    send_body = dict(**auth_body, email=address, profile_version=1)

    def post(path, body=None, **overrides):
        req = auth_body if path == "authorize" else send_body
        return client.post("/auth/sso/" + path, json={**(req if body is None else body), **overrides}, headers=headers)

    return post, delivered, uid, cfg, verifier, address, client, send_body


def test_save_authorize_and_exchange_without_otp(flow):
    post, letters, uid, cfg, verifier, address, *_ = flow
    r = post("authorize")
    assert r.status_code == 428 and r.headers["cache-control"] == "no-store"
    assert r.json()["detail"] == {"code": "EMAIL_REQUIRED", "email": "", "profile_version": 1}
    assert not letters
    assert post("email", email=address.replace("example.org", "EXAMPLE.ORG")).json() == {"ok": True}
    with get_db_session() as db:
        assert db.execute(text("""SELECT source_updated_at FROM profile_hub_provenance
            WHERE owner_key=:key AND field='email'"""), {"key": f"central:{uid}"}).scalar()
    assert len(letters) == 1
    dest, kind, subject, content = letters[0]
    assert (dest, kind, subject) == (address, "welcome", "欢迎来到他山")
    assert "他山" in content and "验证码" not in content and "挑战赛" not in content
    assert post("email").status_code == 409
    assert post("email", profile_version=2, email="other@example.org").status_code == 409
    grant = post("authorize").json()
    args = (cfg["client_id"], cfg["client_secret"])
    user = service.exchange(*args, grant["code"], cfg["redirect_uri"], verifier)
    assert user["user"]["profile"]["email"] == address
    assert user["user"]["profile"]["version"] == 2
    session = (*args, user["session_token"])
    assert service.validate_session(*session)["active"]
    service.update_profile(*session, 2, "key", {"email":"new@example.org"})
    assert service.validate_session(*session)["active"]
    assert post("authorize").status_code == 200
    service.update_profile(*session, 3, "again", {"email":""})
    assert service.validate_session(*session) == {"active": False}
    assert post("authorize").status_code == 428
    assert post("email", profile_version=4).status_code == 200
    assert len(letters) == 1


def test_existing_address_never_needs_proof_or_greeting(flow):
    post, letters, uid, cfg, verifier, address, *_ = flow
    with get_db_session() as db:
        db.execute(text("INSERT INTO user_profiles(user_id,email) VALUES (:uid,:email)"), dict(uid=uid,email=address))
    assert post("authorize").status_code == 200
    assert post("email").status_code == 409
    assert not letters


def test_eligibility_and_malformed_addresses(flow):
    post, letters, uid, cfg, verifier, address, client, body = flow
    assert client.post("/auth/sso/email", json=body).status_code in (401,403)
    assert post("email/send").status_code == post("email/verify").status_code == 404
    assert post("email", redirect_uri="https://other.example.org").status_code == 403
    assert post("email", profile_version=2).status_code == 409
    assert post("email", subject="untrusted").status_code == 422
    for bad in ["", "Doe <me@example.org>", "ab\nBcc: other@example.org", "a@.test", "a@b,c.org", "a..b@c.org"]:
        assert post("email", email=bad).status_code == 422
    other = service.create_client("Other","https://" + secrets.token_hex(8) + ".example.org")
    params = {"client_id":other["client_id"],"redirect_uri":other["redirect_uri"]}
    assert post("email", **params).status_code == 403
    assert post("authorize", **params).status_code == 200
    client.app.dependency_overrides[auth.get_current_user] = lambda: {"sub":str(uid), "auth_type":"openclaw"}
    assert post("email").status_code == 403
    assert not letters


def test_mail_failure_does_not_block_login(flow, caplog):
    post, letters, uid, *_ = flow
    with patch.object(email, "deliver", side_effect=smtplib.SMTPException("private details")):
        assert post("email").status_code == 200
    assert post("authorize").status_code == 200
    assert "private details" not in caplog.text
    with get_db_session() as db:
        assert db.execute(text("SELECT status FROM sso_welcome_mail WHERE user_id=:uid"), {"uid":uid}).scalar() == "failed"


def test_concurrent_new_profile(flow):
    post, letters, uid, cfg, verifier, address, *_ = flow
    with ThreadPoolExecutor(max_workers=2) as pool:
        sends = list(pool.map(lambda _: post("email"), range(2)))
    assert sorted(r.status_code for r in sends) == [200, 409]
    assert len(letters) == 1
    assert post("authorize").status_code == 200
    with get_db_session() as db:
        assert tuple(db.execute(text("SELECT email,version FROM user_profiles WHERE user_id=:uid"),
                                {"uid":uid}).one()) == (address, 2)


def test_welcome_deduplicates_mailboxes(flow):
    post, letters, uid, cfg, verifier, address, *_ = flow
    assert post("email").status_code == 200
    with get_db_session() as db:
        uid2 = db.execute(text("""INSERT INTO users(phone,password,username,handle,is_guest)
                         VALUES (:id,'test','Test',:id,false) RETURNING id"""), {"id":secrets.token_hex(10)}).scalar()
        db.execute(text("INSERT INTO user_profiles(user_id,email) VALUES (:uid,:email)"),
                   dict(uid=uid2, email=address.upper()))
    email.welcome(uid2, address.upper())
    assert len(letters) == 1


def test_disabled_and_preexisting_session(flow, monkeypatch):
    post, letters, uid, cfg, verifier, *_ = flow
    monkeypatch.delenv("SSO_MAIL_REQUIRED_ORIGINS")
    assert post("email").status_code == 403
    grant = post("authorize").json()
    args = (cfg["client_id"], cfg["client_secret"])
    user = service.exchange(*args, grant["code"], cfg["redirect_uri"], verifier)
    assert service.validate_session(*args, user["session_token"])["active"]
    monkeypatch.setenv("SSO_MAIL_REQUIRED_ORIGINS", cfg["origin"])
    assert service.validate_session(*args, user["session_token"]) == {"active": False}
    assert post("authorize").status_code == 428
    assert not letters


def test_separate_competition_content_and_member_scope(flow):
    post, letters, uid, cfg, verifier, address, *_ = flow
    with patch.object(email, "get_db_session") as get_db, patch.object(service, "_user", return_value={"email":address}):
        db = get_db.return_value.__enter__.return_value
        db.execute.return_value.scalar.return_value = None
        with pytest.raises(ValueError):
            email.send_gaia_notice(uid, "赛程更新", "请查看新的赛程。")
        assert not letters
        db.execute.return_value.scalar.return_value = 1
        with pytest.raises(ValueError):
            email.send_gaia_notice(uid, "比赛\nBcc:other@example.org", "请查看新的赛程。")
        email.send_gaia_notice(uid, "赛程更新", "请查看新的赛程。")
    dest, kind, subject, content = letters[0]
    assert dest == address and kind == "gaia"
    name = email.GAIA_TITLE
    assert subject == f"【{name}】赛程更新" and "请查看新的赛程。" in content and name in content


@pytest.fixture
def sender_config(monkeypatch):
    monkeypatch.setenv("SSO_MAIL_SENDER", "welcome@auth.tashan.ac.cn")
    monkeypatch.setenv("SSO_MAIL_PASSWORD", "test-welcome")
    monkeypatch.setenv("GAIA_MAIL_SENDER", "notice@gaia.tashan.ac.cn")
    monkeypatch.setenv("GAIA_MAIL_PASSWORD", "test-gaia")


def assert_delivery(connection, sender, password, name, recipient):
    assert connection.call_args.args == ("smtpdm.aliyun.com", 465)
    assert connection.call_args.kwargs["context"].check_hostname
    smtp = connection.return_value.__enter__.return_value
    smtp.login.assert_called_once_with(sender, password)
    smtp.send_message.assert_called_once()
    assert smtp.send_message.call_args.kwargs == {"from_addr": sender, "to_addrs": [recipient]}
    msg = smtp.send_message.call_args.args[0]
    wire = BytesParser(policy=policy.default).parsebytes(msg.as_bytes(policy=policy.SMTP))
    assert wire["From"].addresses[0].display_name == name
    assert wire["From"].addresses[0].addr_spec == sender
    assert wire["To"] == recipient
    assert wire["Message-ID"].endswith("@" + sender.split("@")[1] + ">")
    return wire


def test_gaia_notice_uses_own_envelope_and_credentials(sender_config):
    with patch.object(email, "get_db_session") as sessions, patch.object(
            service, "_user", return_value={"email": "recipient@example.org"}), patch.object(
            smtplib, "SMTP_SSL") as smtp:
        sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = 1
        email.send_gaia_notice(1, "赛程更新", "请查看新的赛程。")
    wire = assert_delivery(smtp, "notice@gaia.tashan.ac.cn", "test-gaia", email.GAIA_TITLE, "recipient@example.org")
    assert wire["Subject"] == f"【{email.GAIA_TITLE}】赛程更新"
    assert not wire.is_multipart() and "请查看新的赛程。" in wire.get_content()


@pytest.mark.parametrize("kind,prefix,wrong", [
    ("welcome", "SSO_MAIL", "notice@gaia.tashan.ac.cn"),
    ("gaia", "GAIA_MAIL", "welcome@auth.tashan.ac.cn"),
])
def test_no_sender_fallback(sender_config, monkeypatch, kind, prefix, wrong):
    with patch.object(smtplib, "SMTP_SSL") as smtp:
        monkeypatch.setenv(prefix + "_SENDER", wrong)
        with pytest.raises(ValueError):
            email.deliver("recipient@example.org", kind, "test", "body")
        monkeypatch.delenv(prefix + "_PASSWORD")
        with pytest.raises(KeyError):
            email.deliver("recipient@example.org", kind, "test", "body")
        smtp.assert_not_called()


@pytest.fixture
def registration(flow, monkeypatch):
    post, letters, uid, cfg, verifier, address, client, body = flow
    monkeypatch.setattr(auth, "register_sms_bypass_active", lambda: False)
    phone = "139" + str(secrets.randbelow(10**8)).zfill(8)
    code = str(secrets.randbelow(10**6)).zfill(6)
    with get_db_session() as db:
        db.execute(text("""INSERT INTO verification_codes(phone,code,type,expires_at)
                        VALUES (:phone,:code,'register',:expires)"""),
                   dict(phone=phone, code=code, expires=datetime.now(timezone.utc) + timedelta(minutes=5)))

    def signup(**extras):
        payload = dict(phone=phone, code=code, username="Test", password=secrets.token_urlsafe(12))
        return client.post("/auth/register", json={**payload, **extras})

    def authorize(result):
        assert result.status_code == 200
        headers = {"Authorization": "Bearer " + result.json()["token"]}
        fields = {k: v for k, v in body.items() if k not in ("email", "profile_version")}
        return client.post("/auth/sso/authorize", json=fields, headers=headers)

    return signup, authorize, phone


def test_optional_registration_contact_and_direct_gaia_return(flow, registration):
    _, letters, _, cfg, verifier, address, *_ = flow
    signup, authorize, phone = registration
    assert signup(email=address, code="").status_code == 400
    assert signup(email="invalid").status_code == 422
    assert not letters
    with get_db_session() as db:
        assert not db.execute(text("SELECT 1 FROM users WHERE phone=:p"), {"p":phone}).scalar()
    result = signup(email="  " + address.replace("example.org", "EXAMPLE.ORG") + "  ")
    grant = authorize(result)
    assert grant.status_code == 200
    assert address not in result.text
    user = service.exchange(cfg["client_id"], cfg["client_secret"], grant.json()["code"], cfg["redirect_uri"], verifier)
    assert user["user"]["profile"]["email"] == address
    assert signup(email="other@example.org").status_code == 400
    assert authorize(result).status_code == 200
    assert len(letters) == 1 and letters[0][:3] == (address, "welcome", "欢迎来到他山")


@pytest.mark.parametrize("extras", [{}, {"email": None}, {"email": "   "}])
def test_can_register_without_email_then_fill_for_gaia(flow, registration, extras):
    _, letters, _, cfg, verifier, address, client, body = flow
    signup, authorize, _ = registration
    result = signup(**extras)
    grant = authorize(result)
    assert grant.status_code == 428 and grant.json()["detail"]["code"] == "EMAIL_REQUIRED"
    assert not letters
    headers = {"Authorization": "Bearer " + result.json()["token"]}
    assert client.post("/auth/sso/email", json=body, headers=headers).status_code == 200
    assert authorize(result).status_code == 200
    assert len(letters) == 1 and letters[0][0] == address


def test_registration_survives_unavailable_mail(flow, registration):
    signup, authorize, _ = registration
    with patch.object(email, "deliver", side_effect=smtplib.SMTPException("mail unavailable")):
        result = signup(email=flow[5])
    assert authorize(result).status_code == 200


def test_welcome_has_plain_text_and_inline_branded_html(flow, registration, monkeypatch, sender_config):
    from app.services import welcome_mail

    signup, authorize, _ = registration
    # The flow fixture intercepts deliver. Exercise the full MIME path here,
    # replacing only the final SMTP connection.
    monkeypatch.setattr(email, "deliver", real_deliver)
    with patch.object(smtplib, "SMTP_SSL") as connection:
        assert authorize(signup(email=flow[5])).status_code == 200
        wire = assert_delivery(connection, "welcome@auth.tashan.ac.cn", "test-welcome", "他山", flow[5])
    assert wire["Subject"] == "欢迎来到他山" and wire["From"].addresses[0].display_name == "他山"
    assert wire.get_content_type() == "multipart/alternative"
    text_body = wire.get_body(("plain",)).get_content()
    html_body = wire.get_body(("html",)).get_content()
    for body in (text_body, html_body):
        assert "他山科学智能社区" in body and welcome_mail.URL in body
        assert "验证码" not in body and "挑战赛" not in body
        assert flow[5] not in body
    images = [part for part in wire.walk() if part.get_content_maintype() == "image"]
    assert len(images) == 1
    banner = images[0]
    assert banner.get_content_type() == "image/png"
    assert banner.get_content_disposition() == "inline"
    cid = banner["Content-ID"][1:-1]
    assert f'<img src="cid:{cid}"' in html_body
    assert 'alt="他山科学智能社区"' in html_body
    assert welcome_mail.GREETING in text_body and f">{welcome_mail.GREETING}</h1>" in html_body
    assert "bgcolor=" not in html_body and "background-color:" not in html_body
    assert "background-image" not in html_body and 'background="cid:' not in html_body
    png = banner.get_payload(decode=True)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert int.from_bytes(png[16:20], "big") == 1120
    assert int.from_bytes(png[20:24], "big") == 168
    assert png[25] == 6  # RGBA letterhead blends with light and dark reading panes.
    assert 'src="https:' not in html_body and not list(wire.iter_attachments())
