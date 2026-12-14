"""Use isolated PostgreSQL sessions and synthetic accounts to test browser access."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

CONFIG = "/api/v1/auth/config"
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
LOCAL = "/api/v1/demo/session"
ME = "/api/v1/me"
PROJECTS = "/api/v1/projects"
ORIGIN = "http://localhost:3000"


@pytest.fixture
def account(api, monkeypatch):
    from app import auth
    from app.db import engine

    monkeypatch.setattr(auth, "mode", "password")
    credentials = {"username": "tech-" + uuid4().hex[:12], "password": uuid4().hex}
    with engine.begin() as db:
        user = auth.set_password(db, **credentials, display_name="Учебный технолог")
    return credentials, user


def sign_in(client, account):
    data, user = account
    client.headers["Origin"] = str(client.base_url).rstrip("/")
    response = client.post(LOGIN, json=data)
    assert response.status_code == 200 and response.json() == user
    assert set(response.json()) == {"id", "display_name"}
    assert "no-store" in response.headers["cache-control"]
    return client.cookies["session"]


def assert_unauthenticated(response):
    assert response.status_code == 401
    assert "www-authenticate" not in response.headers
    assert "no-store" in response.headers["cache-control"]


def test_local_mode_requires_explicit_opt_in_and_only_loopback_origins(api, monkeypatch):
    from app import auth

    monkeypatch.delenv("AUTH_MODE", raising=False)
    assert auth.configured_mode() == "password"
    monkeypatch.setenv("AUTH_MODE", "local")
    assert auth.configured_mode() == "local"
    monkeypatch.setattr(auth, "origins", {ORIGIN, "https://demo.invalid"})
    assert auth.configured_mode() == "password"
    monkeypatch.setattr(auth, "origins", {ORIGIN})
    monkeypatch.setattr(auth, "demo_mode", False)
    assert auth.configured_mode() == "password"


def test_local_sessions_and_shortcut_are_not_valid_in_password_mode(client, monkeypatch):
    from app import auth

    client.headers["Origin"] = ORIGIN
    assert client.get(CONFIG).json() == {"mode": "local"}
    assert client.post(LOCAL).status_code == 200
    assert client.get(ME).status_code == 200
    monkeypatch.setattr(auth, "mode", "password")
    assert client.get(CONFIG).json() == {"mode": "password"}
    assert client.post(LOCAL).status_code == 404
    for path in (ME, PROJECTS, PROJECTS + "/demo/cards", PROJECTS + "/demo/evidence/unknown/image"):
        assert_unauthenticated(client.get(path))


def test_one_sign_in_survives_multiple_requests_and_logout_revokes_it(client, account):
    from app.db import engine
    from app.http import fingerprint

    token = sign_in(client, account)
    with engine.connect() as db:
        stored = db.scalar(
            text("SELECT token_hash FROM sessions WHERE user_id = :user"),
            {"user": account[1]["id"]},
        )
    assert stored == fingerprint(token) and stored != token
    for _ in range(2):
        assert client.get(ME).json() == account[1]
        assert client.get(PROJECTS).json()["items"]
        assert client.get(PROJECTS + "/demo/documents").status_code == 200
    assert client.cookies["session"] == token
    members = client.get(PROJECTS + "/demo/members?limit=1").json()
    assert members["items"][0]["user"] == account[1]
    assert "username" not in str(members) and "password" not in str(members)
    assert client.get(PROJECTS + "/other/cards").status_code == 404
    assert client.post(LOGOUT).status_code == 204
    assert "session" not in client.cookies
    assert client.post(LOGOUT).status_code == 204
    assert_unauthenticated(client.get(ME, headers={"Cookie": f"session={token}"}))


def test_cookie_attributes_behind_https_proxy(api, account, monkeypatch):
    from app import main

    origin = "https://demo.invalid"
    monkeypatch.setattr(main, "origins", {origin})
    with TestClient(api, base_url=origin, headers={"Origin": origin}) as browser:
        response = browser.post(LOGIN, json=account[0])
        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        for attribute in ("httponly", "samesite=strict", "path=/api/v1", "secure", "max-age="):
            assert attribute in cookie
        assert "domain=" not in cookie
        assert browser.get(ME).json() == account[1]
        assert browser.post(LOGOUT).status_code == 204
        assert "session" not in browser.cookies


def test_sign_in_and_logout_require_allowed_origin(client, account):
    for headers in ({}, {"Origin": "https://other.invalid"}):
        assert client.post(LOGIN, json=account[0], headers=headers).status_code == 403
    token = sign_in(client, account)
    del client.headers["Origin"]
    for headers in ({}, {"Origin": "https://other.invalid"}):
        assert client.post(LOGOUT, headers=headers).status_code == 403
    assert client.cookies["session"] == token and client.get(ME).json() == account[1]


def test_failed_sign_in_is_generic_and_throttled(client, account):
    data, _ = account
    client.headers["Origin"] = ORIGIN
    bad = data | {"password": uuid4().hex}
    unknown = bad | {"username": "other-" + uuid4().hex[:12]}
    results = [client.post(LOGIN, json=entry) for entry in (unknown, bad)]
    for response, entry in zip(results, (unknown, bad), strict=True):
        assert_unauthenticated(response)
        assert all(value not in response.text for value in entry.values())
        assert "session" not in client.cookies
    for key in ("code", "message"):
        assert results[0].json()["error"][key] == results[1].json()["error"][key]
    for _ in range(6):
        response = client.post(LOGIN, json=bad)
        if response.status_code == 429:
            break
        assert_unauthenticated(response)
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert "session" not in client.cookies
    assert_unauthenticated(client.get(ME))


def test_login_body_rejects_identity_override_and_oversized_password(client, account):
    data, _ = account
    client.headers["Origin"] = ORIGIN
    for payload in (data | {"user_id": "anna"}, data | {"password": data["password"] * 9}):
        response = client.post(LOGIN, json=payload)
        assert response.status_code == 422
        assert data["password"] not in response.text
        assert "session" not in client.cookies


def test_activity_renews_idle_deadline_without_extending_absolute_lifetime(client, account):
    from app.db import engine
    from app.http import fingerprint

    params = {"token": fingerprint(sign_in(client, account))}
    with engine.begin() as db:
        before = db.execute(
            text("""UPDATE sessions SET idle_until=now()+interval '1 minute'
                    WHERE token_hash=:token RETURNING expires_at, idle_until"""),
            params,
        ).one()
    assert client.get(ME).json() == account[1]
    with engine.connect() as db:
        after = db.execute(
            text("SELECT expires_at, idle_until FROM sessions WHERE token_hash=:token"), params
        ).one()
    assert after.expires_at == before.expires_at
    assert after.idle_until > before.idle_until


@pytest.mark.parametrize("column", ["idle_until", "expires_at"])
def test_both_server_side_expiry_limits_reject_existing_cookie(client, account, column):
    from app.db import engine
    from app.http import fingerprint

    token = sign_in(client, account)
    with engine.begin() as db:
        db.execute(
            text(f"UPDATE sessions SET {column}=now()-interval '1 second' WHERE token_hash=:token"),
            {"token": fingerprint(token)},
        )
    assert_unauthenticated(client.get(PROJECTS))
    assert_unauthenticated(client.get(ME))


def test_new_login_rotates_only_the_presented_session(client, account):
    first = sign_in(client, account)
    client.cookies.clear()
    second = sign_in(client, account)
    third = sign_in(client, account)
    assert len({first, second, third}) == 3
    client.cookies.clear()
    assert_unauthenticated(client.get(ME, headers={"Cookie": f"session={second}"}))
    for active in (first, third):
        assert client.get(ME, headers={"Cookie": f"session={active}"}).json() == account[1]


def test_password_change_revokes_every_session_and_disabling_blocks_login(client, account):
    from app import auth
    from app.db import engine

    credentials, user = account
    old = sign_in(client, account)
    client.cookies.clear()
    sign_in(client, account)
    new = credentials | {"password": uuid4().hex}
    with engine.begin() as db:
        updated = auth.set_password(db, **new, display_name=user["display_name"])
    assert updated == user
    assert_unauthenticated(client.get(ME))
    client.cookies.clear()
    assert_unauthenticated(client.get(ME, headers={"Cookie": f"session={old}"}))
    assert_unauthenticated(client.post(LOGIN, json=credentials))
    sign_in(client, (new, updated))
    with engine.begin() as db:
        auth.disable(db, credentials["username"])
    assert_unauthenticated(client.get(ME))
    assert_unauthenticated(client.post(LOGIN, json=new))
