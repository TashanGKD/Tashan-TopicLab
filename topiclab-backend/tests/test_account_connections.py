"""User-controlled SSO associations, including migration and revocation."""
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.services import sso_service as sso
from app.storage.database import postgres_client as database
from app.storage.database.postgres_client import get_db_session, init_auth_tables


def create_user():
    with get_db_session() as db:
        return db.execute(text("""INSERT INTO users(phone,password,username,handle)
            VALUES (:p,'unused','Account',:p) RETURNING id"""), {'p': secrets.token_hex(10)}).scalar_one()


def create_site():
    return sso.create_client('Test site', f'https://{secrets.token_hex(8)}.example')


@pytest.fixture
def account(tmp_path, monkeypatch):
    # In-memory SQLite gives each worker thread a different database.
    use_file = os.getenv('DATABASE_URL', '').startswith('sqlite')
    if use_file:
        monkeypatch.setenv('DATABASE_URL', f"sqlite:///{tmp_path / 'connections.sqlite'}")
        monkeypatch.setattr(database, '_engine', None)
        monkeypatch.setattr(database, '_SessionLocal', None)
    init_auth_tables()
    yield create_user(), create_site()
    if use_file:
        database.reset_db_state()


def grant(uid, site):
    verifier = secrets.token_urlsafe(32)
    code = sso.authorize(uid, site['client_id'], site['redirect_uri'], sso.challenge(verifier))
    return site['client_id'], site['client_secret'], code['code'], site['redirect_uri'], verifier


def login(uid, site):
    return sso.exchange(*grant(uid, site))['session_token']


def active(site, token):
    return sso.validate_session(site['client_id'], site['client_secret'], token)['active']


def test_only_successful_exchanges_count_and_history_survives_logout(account, monkeypatch):
    uid, site = account
    pending = grant(uid, site)
    with pytest.raises(HTTPException):
        sso.exchange(*pending[:-1], 'x' * 43)
    assert sso.list_connections(uid) == []
    result = sso.exchange(*pending)
    last_login = result['expires_at'] - sso.SESSION_TTL
    row = dict(client_id=site['client_id'], origin=site['origin'], name=site['name'],
               linked=True, enabled=True, active_sessions=1, last_login_at=last_login)
    assert sso.list_connections(uid) == [row]
    sso.revoke_session(site['client_id'], site['client_secret'], result['session_token'])
    assert sso.list_connections(uid) == [{**row, 'active_sessions': 0}]
    monkeypatch.setattr(sso.time, 'time', lambda: last_login + 10)
    login(uid, site)
    assert sso.list_connections(uid) == [{**row, 'last_login_at': last_login + 10}]
    monkeypatch.setattr(sso.time, 'time', lambda: last_login + 11 + sso.SESSION_TTL)
    grant(uid, create_site())  # Cleans expired sessions.
    assert sso.list_connections(uid) == [{**row, 'last_login_at': last_login + 10, 'active_sessions': 0}]


def test_disconnect_is_scoped_and_reconnecting_requires_a_fresh_login(account):
    uid, site = account
    cid = site['client_id']
    other, second = create_user(), create_site()
    other_token = login(other, site)
    for linked in (True, False):
        with pytest.raises(HTTPException) as error:
            sso.set_connection(uid, cid, linked)
        assert error.value.status_code == 404
    tokens = [login(uid, site), login(uid, site)]
    assert sso.list_connections(uid)[0]['active_sessions'] == 2
    pending = grant(uid, site)
    second_token = login(uid, second)
    for _ in range(2):
        assert not sso.set_connection(uid, cid, False)['linked']
    rows = {row['client_id']: row for row in sso.list_connections(uid)}
    assert set(rows) == {cid, second['client_id']}
    assert not rows[cid]['linked'] and rows[cid]['active_sessions'] == 0
    assert all(not active(site, t) for t in tokens)
    with pytest.raises(HTTPException) as error:
        grant(uid, site)
    assert error.value.status_code == 403
    assert active(site, other_token) and active(second, second_token)
    assert sso.set_connection(uid, cid, True)['linked']
    with pytest.raises(HTTPException):
        sso.exchange(*pending)
    assert all(not active(site, t) for t in tokens)
    with pytest.raises(HTTPException) as error:
        sso.update_profile(cid, site['client_secret'], tokens[0], 1, 'retry', {'city': 'Test'})
    assert error.value.status_code == 401
    fresh = login(uid, site)
    sso.set_connection(uid, cid, True)
    assert active(site, fresh)


def test_migration_only_uses_confirmed_history_and_never_restores_a_disconnect(account):
    uid, site = account
    expired, prior = create_site(), create_site()
    token = login(uid, site)
    login(uid, expired)
    old = login(uid, prior)
    sso.update_profile(prior['client_id'], prior['client_secret'], old, 1, 'user-edit', {'city': 'Test'})
    sso.revoke_session(prior['client_id'], prior['client_secret'], old)
    with get_db_session() as db:
        db.execute(text('UPDATE sso_sessions_v2 SET expires_at=0 WHERE client_id=:id'), {'id': expired['client_id']})
        db.execute(text('DELETE FROM sso_connections WHERE user_id=:uid'), {'uid': uid})
        sso.apply_schema(db)
    assert active(site, token)
    rows = {row['client_id']: row for row in sso.list_connections(uid)}
    assert set(rows) == {site['client_id'], prior['client_id']}
    assert all(row['last_login_at'] is None for row in rows.values())
    sso.set_connection(uid, prior['client_id'], False)
    with get_db_session() as db:
        sso.apply_schema(db)
    assert not next(r for r in sso.list_connections(uid) if r['client_id'] == prior['client_id'])['linked']


def test_counts_reflect_admin_policy_and_site_revocation(account):
    uid, site = account
    login(uid, site)
    sso.user_policy(uid, False)
    assert sso.list_connections(uid)[0]['active_sessions'] == 0
    sso.user_policy(uid, True)
    assert sso.list_connections(uid)[0]['active_sessions'] == 0
    login(uid, site)
    sso.update_client(site['client_id'], False)
    row = sso.list_connections(uid)[0]
    assert row['linked'] and not row['enabled'] and row['active_sessions'] == 0
    sso.set_connection(uid, site['client_id'], False)
    sso.update_client(site['client_id'], True)
    with pytest.raises(HTTPException):
        grant(uid, site)


def test_racing_exchange_cannot_survive_disconnect(account):
    uid, site = account
    login(uid, site)
    pending = grant(uid, site)
    barrier = Barrier(2)

    def exchange():
        barrier.wait(timeout=5)
        try:
            return sso.exchange(*pending)['session_token']
        except HTTPException as error:
            assert error.status_code in (400, 403)

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(exchange)
        barrier.wait(timeout=5)
        sso.set_connection(uid, site['client_id'], False)
        token = result.result(timeout=10)
    sso.set_connection(uid, site['client_id'], True)
    assert not token or not active(site, token)
    assert sso.list_connections(uid)[0]['active_sessions'] == 0
