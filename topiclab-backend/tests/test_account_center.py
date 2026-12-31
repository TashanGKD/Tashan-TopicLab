"""Exercise the browser-facing self-service endpoints on both supported databases."""
import os
import secrets

import bcrypt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import admin, auth, sso
from app.services import profile_hub_service as hub, sso_service as service
from app.storage.database import postgres_client as db

BASE = "/auth/sso/account"
SHARED = BASE + "/shared-profile"


@pytest.fixture
def account(tmp_path, monkeypatch):
    local = os.environ["DATABASE_URL"].startswith("sqlite")
    if local:
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'center.sqlite'}")
        monkeypatch.setattr(db, "_engine", None)
        monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.delenv("ADMIN_PHONE_NUMBERS", raising=False)
    db.init_auth_tables()
    phone = "138" + str(secrets.randbelow(100000000)).zfill(8)
    password = bcrypt.hashpw(b"fixture-only", bcrypt.gensalt(rounds=4)).decode()
    with db.get_db_session() as session:
        uid = session.execute(text("""INSERT INTO users(phone,username,password,handle)
            VALUES (:phone,'Old',:password,:phone) RETURNING id"""), dict(phone=phone, password=password)).scalar_one()
    app = FastAPI()
    app.include_router(sso.router, prefix="/auth")
    app.include_router(auth.router, prefix="/auth")
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + auth.create_jwt_token(uid, phone)
    yield client, uid, phone
    if local:
        db.reset_db_state()


def test_only_real_person_sessions_and_no_secret_echo(account):
    client, uid, phone = account
    for token in ["tloc_test", admin._create_admin_panel_token(), auth.create_jwt_token(uid, "stale")]:
        assert client.get(BASE, headers={"Authorization": "Bearer " + token}).status_code == 401
        assert client.post(SHARED, json=dict(expected_version=1, changes={"city": "Test"}),
                           headers={"Authorization": "Bearer " + token}).status_code == 401
    resp = client.post(BASE + "/phone/code", json={"phone": phone, "password": "X" * 270})
    assert resp.status_code == 422 and "X" * 20 not in resp.text
    assert resp.headers["cache-control"] == "no-store"
    with db.get_db_session() as session:
        session.execute(text("UPDATE users SET is_guest=true WHERE id=:uid"), dict(uid=uid))
    assert client.get(BASE).status_code == 403
    assert client.post(SHARED, json=dict(expected_version=1, changes={"city": "Test"})).status_code == 403
    assert client.post(BASE + "/profile", json=dict(field="email", value="test@example.org", expected_version=1)).status_code == 403


def _connected_site(uid):
    site = service.create_client("Example", f"https://{secrets.token_hex(8)}.example")
    cid, secret, uri = site["client_id"], site["client_secret"], site["redirect_uri"]
    verifier = secrets.token_urlsafe(32)
    code = service.authorize(uid, cid, uri, service.challenge(verifier))["code"]
    session = service.exchange(cid, secret, code, uri, verifier)["session_token"]
    return cid, secret, session


def test_profile_shared_with_existing_session_and_protected_against_stale_write(account):
    client, uid, phone = account
    cid, secret, session = _connected_site(uid)
    response = client.get(BASE)
    assert response.headers["cache-control"] == "no-store" and "secret" not in response.text
    assert [c["client_id"] for c in response.json()["connections"]] == [cid]

    def edit(field, value, version=1, **extra):
        return client.post(BASE + "/profile", json=dict(field=field, value=value, expected_version=version, **extra))

    assert edit("username", "   ").status_code == 422
    assert edit("email", "a@example.org\nb@other.org").status_code == 422
    assert edit("phone", phone).status_code == 422
    assert edit("username", "Name", user_id=uid+1).status_code == 422
    assert edit("username", " 新昵称 ").json()["version"] == 2
    assert edit("email", "old@example.org").status_code == 409
    assert edit("email", "contact@EXAMPLE.ORG", 2).json()["version"] == 3
    profile = service.validate_session(cid, secret, session)["user"]["profile"]
    assert (profile["display_name"], profile["email"], profile["version"]) == ("新昵称", "contact@example.org", 3)
    body = dict(client_id=cid, linked=False)
    assert client.post(BASE + "/connection", json={**body, "user_id": 7}).status_code == 422
    assert client.post(BASE + "/connection", json=body).json()["linked"] is False
    assert client.get(BASE).json()["connections"][0]["linked"] is False
    assert client.post(BASE + "/connection", json=dict(client_id=cid, linked=True)).json()["linked"]
    assert not service.validate_session(cid, secret, session)["active"]


def test_shared_profile_rejects_invalid_or_privileged_changes_atomically(account):
    client, uid, phone = account
    original = client.get(BASE).json()
    for changes in [
        {}, {"city": None}, {"identities": None}, {"bio": "x" * 201},
        {"identities": ["学生", "学生"]}, {"identities": [" "]},
        {"role": "admin"}, {"user_id": uid + 1}, {"phone": phone}, {"email": "test@example.org"},
        {"display_name": "Name"}, {"username": "Name"}, {"city": "Test", "unknown": "not-echoed"},
        *({field: "  "} for field in hub.PROFILE_FIELDS),
    ]:
        response = client.post(SHARED, json=dict(expected_version=1, changes=changes))
        assert response.status_code == 422, changes
        assert "not-echoed" not in response.text
    assert client.post(SHARED, json=dict(expected_version=1, changes={"city": "Test"}, user_id=uid+1)).status_code == 422
    assert client.get(BASE).json() == original


def test_shared_profile_round_trip_with_sites_and_revocation(account):
    client, uid, _ = account
    camp = _connected_site(uid)
    community = _connected_site(uid)
    fields = set(sso.ProfileChanges.model_fields) - {"display_name", "email"}
    empty = dict.fromkeys(fields)
    empty["identities"] = []
    assert client.get(BASE).json()["shared_profile"] == empty
    changes = {name: "示例" + name for name in fields}
    changes["identities"] = ["学生", "硕士研究生"]
    response = client.post(SHARED, json=dict(expected_version=1, changes=changes))
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    saved = response.json()
    assert saved["version"] == 2 and saved["shared_profile"] == changes
    assert {c["client_id"] for c in saved["connections"]} == {camp[0], community[0]}
    for site in (camp, community):
        profile = service.validate_session(*site)["user"]["profile"]
        assert {field: profile[field] for field in fields} == changes

    service.update_profile(*camp, 2, "camp-update", {"department": "新院系"})
    assert client.post(SHARED, json=dict(expected_version=2, changes={"department": "旧院系"})).status_code == 409
    assert client.get(BASE).json()["shared_profile"] == {**changes, "department": "新院系"}
    cleared = client.post(SHARED, json=dict(expected_version=3, changes={"city": "", "identities": []})).json()
    assert cleared["version"] == 4
    assert cleared["shared_profile"]["identities"] == [] and not cleared["shared_profile"]["city"]
    assert cleared["shared_profile"]["department"] == "新院系"

    assert client.post(BASE + "/connection", json=dict(client_id=camp[0], linked=False)).is_success
    assert not service.validate_session(*camp)["active"]
    blocked = client.post("/auth/sso/profile/update", json=dict(
        client_id=camp[0], client_secret=camp[1], session_token=camp[2], expected_version=4,
        idempotency_key="after-disconnect", changes={"department": "失效写入"}))
    assert blocked.status_code == 401
    assert service.validate_session(*community)["user"]["profile"]["department"] == "新院系"


def test_shared_profile_edits_survive_late_import_of_older_registration(account):
    client, uid, phone = account
    current = dict(real_name="示例姓名", organization="示例单位", major="物理", research_direction="光学")
    assert client.post(SHARED, json=dict(expected_version=1, changes=current)).is_success
    synced = hub.sync_by_identity(phone, "panshi-camp", {
        "subject": f"topiclab:{uid}", "event_id": secrets.token_hex(16),
        "source_updated_at": "2020-01-01T00:00:00Z", "changes": dict.fromkeys(current, "旧资料"),
    })
    assert synced["profile"] == current
    assert client.get(BASE).json()["version"] == 2


def test_login_after_phone_change_issues_new_session(account, monkeypatch):
    client, uid, phone = account
    target = "139" + phone[3:]
    outbox = []

    async def sms(number, code):
        assert number == target
        outbox.append(code)
        return True, "ok"

    async def captcha(scene, proof):
        assert scene in ("sms", "login") and proof == "local"

    monkeypatch.setattr(auth, "send_sms", sms)
    monkeypatch.setattr(auth, "require_captcha", captcha)
    payload = dict(phone=target, password="fixture-only", captcha_verify_param="local")
    sent = client.post(BASE + "/phone/code", json=payload)
    assert sent.status_code == 200 and outbox[0] not in sent.text
    assert client.post(BASE + "/phone", json=dict(phone=target, code=outbox[0], expected_version=1)).status_code == 200
    assert client.get(BASE).status_code == 401
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/login", json={**payload, "phone": phone}).status_code == 400
    fresh = client.post("/auth/login", json=payload).json()
    client.headers["Authorization"] = "Bearer " + fresh["token"]
    current = client.get(BASE).json()
    assert current["id"] == uid and current["phone"] == target and current["version"] == 2
