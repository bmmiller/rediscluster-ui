"""API tests: login, sessions, CSRF, theme, passwords, user management, RBAC, audit."""
from app import __version__
from app.db import SessionLocal, User
from app.security import COOKIE_NAME

from .conftest import ADMIN_PW, login, make_user


# ---------------------------------------------------------------- bootstrap & login
def test_bootstrap_admin_created_with_hashed_password():
    s = SessionLocal()
    try:
        users = s.query(User).all()
        assert [u.username for u in users] == ["admin"]
        assert users[0].role == "admin"
        assert users[0].password_hash.startswith("$argon2id$")
        assert ADMIN_PW not in users[0].password_hash
        assert users[0].must_change_password is False  # password came from ADMIN_PASSWORD
    finally:
        s.close()


def test_login_success_sets_secure_cookie(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 200
    assert r.json()["username"] == "admin"
    assert "password_hash" not in r.json()
    cookie = r.headers["set-cookie"]
    assert COOKIE_NAME in cookie and "HttpOnly" in cookie and "samesite=strict" in cookie.lower()


def test_login_wrong_password_and_unknown_user(client):
    for body in ({"username": "admin", "password": "wrong"}, {"username": "ghost", "password": "x"}):
        r = client.post("/api/auth/login", json=body)
        assert r.status_code == 401
        assert r.json()["detail"] == "Invalid username or password"  # no user enumeration


def test_login_lockout_after_repeated_failures(client):
    for _ in range(5):
        assert client.post("/api/auth/login", json={"username": "admin", "password": "bad"}).status_code == 401
    r = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 429  # locked even with the right password


def test_disabled_user_cannot_login(admin):
    u = make_user(admin, "bob")
    admin.patch(f"/api/users/{u['id']}", json={"is_active": False})
    admin.cookies.clear()
    r = admin.post("/api/auth/login", json={"username": "bob", "password": "Str0ng-Password!"})
    assert r.status_code == 401


def test_successful_login_records_last_login(admin):
    me = admin.get("/api/users").json()[0]
    assert me["last_login"] is not None


def test_unauthenticated_requests_rejected(client):
    for method, path in [("GET", "/api/me"), ("GET", "/api/clusters"), ("GET", "/api/users"),
                         ("GET", "/api/audit"), ("GET", "/api/stream")]:
        assert client.request(method, path).status_code == 401, path


def test_logout_clears_cookie(admin):
    assert admin.get("/api/me").status_code == 200
    admin.post("/api/auth/logout")
    assert admin.get("/api/me").status_code == 401


def test_me_reports_sqlite_backend(admin):
    me = admin.get("/api/me").json()
    assert me["db_backend"] == "sqlite" and me["version"] == __version__
    assert me["role"] == "admin"


# ---------------------------------------------------------------- CSRF
def test_mutations_require_csrf_header(admin):
    del admin.headers["X-Requested-With"]
    assert admin.patch("/api/me", json={"theme": "dark"}).status_code == 403
    assert admin.post("/api/users", json={"username": "x", "password": "Str0ng-Password!"}).status_code == 403
    assert admin.get("/api/me").status_code == 200  # reads are fine


# ---------------------------------------------------------------- theme
def test_theme_saved_per_user(admin):
    assert admin.get("/api/me").json()["theme"] == "system"
    assert admin.patch("/api/me", json={"theme": "dark"}).json()["theme"] == "dark"
    make_user(admin, "bob")
    login(admin, "bob", "Str0ng-Password!")
    assert admin.get("/api/me").json()["theme"] == "system"  # bob has his own
    admin.patch("/api/me", json={"theme": "light"})
    assert login(admin)["theme"] == "dark"  # admin's survives a new login
    assert login(admin, "bob", "Str0ng-Password!")["theme"] == "light"


def test_invalid_theme_rejected(admin):
    assert admin.patch("/api/me", json={"theme": "purple"}).status_code == 422


# ---------------------------------------------------------------- own password
def test_change_password_flow(admin):
    r = admin.post("/api/me/password", json={"current_password": "wrong", "new_password": "N3w-Password-Ok!"})
    assert r.status_code == 400 and "incorrect" in r.json()["detail"]
    r = admin.post("/api/me/password", json={"current_password": ADMIN_PW, "new_password": "weak"})
    assert r.status_code == 400 and "must be at least 12 characters" in r.json()["detail"]
    r = admin.post("/api/me/password", json={"current_password": ADMIN_PW, "new_password": ADMIN_PW})
    assert r.status_code == 400
    r = admin.post("/api/me/password", json={"current_password": ADMIN_PW, "new_password": "N3w-Password-Ok!"})
    assert r.status_code == 200
    assert admin.get("/api/me").status_code == 200  # fresh cookie issued
    admin.cookies.clear()
    assert admin.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW}).status_code == 401
    login(admin, "admin", "N3w-Password-Ok!")


def test_password_change_revokes_other_sessions(admin):
    old_token = admin.cookies.get(COOKIE_NAME)
    admin.post("/api/me/password", json={"current_password": ADMIN_PW, "new_password": "N3w-Password-Ok!"})
    admin.cookies.clear()
    admin.cookies.set(COOKIE_NAME, old_token)
    assert admin.get("/api/me").status_code == 401


def test_must_change_password_enforced_by_server(admin):
    make_user(admin, "newhire", role="admin", password="Temp0rary-Pass!", must_change=True)
    me = login(admin, "newhire", "Temp0rary-Pass!")
    assert me["must_change_password"] is True
    # Everything except /api/me, theme, password change and logout is refused
    assert admin.get("/api/clusters").status_code == 403
    assert admin.get("/api/users").status_code == 403
    assert admin.get("/api/stream").status_code == 403
    assert admin.get("/api/me").status_code == 200
    assert admin.patch("/api/me", json={"theme": "dark"}).status_code == 200
    r = admin.post("/api/me/password", json={"current_password": "Temp0rary-Pass!", "new_password": "My-Own-Passw0rd!"})
    assert r.status_code == 200
    assert admin.get("/api/me").json()["must_change_password"] is False
    assert admin.get("/api/clusters").status_code == 200


# ---------------------------------------------------------------- user management
def test_create_list_update_delete_user(admin):
    u = make_user(admin, "carol", role="operator", must_change=True)
    assert u["role"] == "operator" and u["must_change_password"] is True and u["is_active"]
    assert [x["username"] for x in admin.get("/api/users").json()] == ["admin", "carol"]
    assert admin.patch(f"/api/users/{u['id']}", json={"role": "viewer"}).json()["role"] == "viewer"
    assert admin.delete(f"/api/users/{u['id']}").status_code == 200
    assert [x["username"] for x in admin.get("/api/users").json()] == ["admin"]
    assert admin.delete(f"/api/users/{u['id']}").status_code == 404


def test_create_user_validation(admin):
    make_user(admin, "dave")
    r = admin.post("/api/users", json={"username": "dave", "password": "Str0ng-Password!"})
    assert r.status_code == 409
    r = admin.post("/api/users", json={"username": "eve", "password": "weakpass"})
    assert r.status_code == 400
    r = admin.post("/api/users", json={"username": "bad name!", "password": "Str0ng-Password!"})
    assert r.status_code == 422
    r = admin.post("/api/users", json={"username": "frank", "password": "Str0ng-Password!", "role": "root"})
    assert r.status_code == 422


def test_stored_user_password_is_argon2_not_plaintext(admin):
    r = admin.post("/api/users", json={"username": "gina", "password": "Gina-Secret-123!"})
    assert r.status_code == 400 and r.json()["detail"] == "Password must not contain the username"
    make_user(admin, "gina", password="Hidden-Secret-123!")
    s = SessionLocal()
    try:
        h = s.query(User).filter_by(username="gina").one().password_hash
        assert h.startswith("$argon2id$") and "Hidden-Secret-123!" not in h
    finally:
        s.close()


def test_admin_password_reset_forces_change_and_revokes_sessions(admin):
    u = make_user(admin, "hank")
    login(admin, "hank", "Str0ng-Password!")
    hank_token = admin.cookies.get(COOKIE_NAME)
    login(admin)
    r = admin.patch(f"/api/users/{u['id']}", json={"password": "Reset-Passw0rd-1!"})
    assert r.json()["must_change_password"] is True
    admin.cookies.clear()
    admin.cookies.set(COOKIE_NAME, hank_token)
    assert admin.get("/api/me").status_code == 401
    assert login(admin, "hank", "Reset-Passw0rd-1!")["must_change_password"] is True


def test_disabling_user_revokes_session(admin):
    u = make_user(admin, "ivan")
    login(admin, "ivan", "Str0ng-Password!")
    ivan_token = admin.cookies.get(COOKIE_NAME)
    login(admin)
    admin.patch(f"/api/users/{u['id']}", json={"is_active": False})
    admin.cookies.clear()
    admin.cookies.set(COOKIE_NAME, ivan_token)
    assert admin.get("/api/me").status_code == 401


def test_last_admin_is_protected(admin):
    me = admin.get("/api/me").json()
    assert admin.patch(f"/api/users/{me['id']}", json={"role": "viewer"}).status_code == 400
    assert admin.patch(f"/api/users/{me['id']}", json={"is_active": False}).status_code == 400
    assert admin.delete(f"/api/users/{me['id']}").status_code == 400  # can't delete yourself
    other = make_user(admin, "admin2", role="admin")
    login(admin, "admin2", "Str0ng-Password!")
    assert admin.delete(f"/api/users/{me['id']}").status_code == 200  # two admins: allowed
    assert admin.patch(f"/api/users/{other['id']}", json={"role": "operator"}).status_code == 400


# ---------------------------------------------------------------- RBAC
def test_viewer_permissions(admin):
    make_user(admin, "viewer1", role="viewer")
    login(admin, "viewer1", "Str0ng-Password!")
    assert admin.get("/api/clusters").status_code == 200
    assert admin.get("/api/users").status_code == 403
    assert admin.get("/api/audit").status_code == 403
    body = {"name": "x", "seed": "10.0.0.1:6379", "password": "p"}
    assert admin.post("/api/clusters", json=body).status_code == 403
    assert admin.post("/api/clusters/test", json=body).status_code == 403
    assert admin.delete("/api/clusters/1").status_code == 403
    assert admin.post("/api/clusters/1/nodes/abc/failover", json={}).status_code == 403


def test_operator_permissions(admin):
    make_user(admin, "op1", role="operator")
    login(admin, "op1", "Str0ng-Password!")
    assert admin.get("/api/users").status_code == 403
    assert admin.post("/api/users", json={"username": "z", "password": "Str0ng-Password!"}).status_code == 403
    assert admin.get("/api/audit").status_code == 403
    # Operators may reach cluster endpoints (404 = authorised, cluster just doesn't exist)
    assert admin.delete("/api/clusters/999").status_code == 404
    assert admin.post("/api/clusters/999/nodes/abc/failover", json={}).status_code == 404


# ---------------------------------------------------------------- audit
def test_audit_log_records_actions(admin):
    admin.cookies.clear()
    admin.post("/api/auth/login", json={"username": "admin", "password": "nope"})
    login(admin)
    u = make_user(admin, "jill")
    admin.patch(f"/api/users/{u['id']}", json={"role": "operator"})
    admin.delete(f"/api/users/{u['id']}")
    rows = admin.get("/api/audit").json()
    actions = [r["action"] for r in rows]
    assert actions[:5] == ["user_deleted", "user_updated", "user_created", "login", "login_failed"]
    assert "viewer→operator" in rows[1]["detail"]
    assert all(r["ip"] for r in rows)


# ---------------------------------------------------------------- static & headers
def test_spa_and_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200 and "<div id=\"app\">" in r.text
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/cluster/5").status_code == 200  # deep links served by the SPA
    assert client.get("/api/nope").status_code == 404
    assert client.get("/static/app.js").status_code == 200
    health = client.get("/healthz").json()
    assert health["ok"] is True and health["version"] == __version__


def test_api_responses_not_cached(admin):
    assert admin.get("/api/me").headers["cache-control"] == "no-store"


def test_version_comes_from_app_version_env():
    import subprocess
    import sys
    run = lambda env: subprocess.run([sys.executable, "-c", "import app; print(app.__version__)"],
                                     capture_output=True, text=True, env=env).stdout.strip()
    import os
    base = {k: v for k, v in os.environ.items() if k != "APP_VERSION"}
    assert run(base) == "dev"
    assert run({**base, "APP_VERSION": "v2026.12.7"}) == "2026.12.7"


def test_env_admin_ignored_once_users_exist(client, monkeypatch, caplog):
    from app import main
    monkeypatch.setattr(main.settings, "ADMIN_PASSWORD", "Another-Passw0rd!!")
    with caplog.at_level("INFO", logger="rcm"):
        main.bootstrap_admin()
    assert "ADMIN_PASSWORD_RESET" in caplog.text
    assert client.post("/api/auth/login", json={"username": "admin", "password": "Another-Passw0rd!!"}).status_code == 401
    login(client)  # original password still works


def test_admin_password_reset_from_env(admin, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from .conftest import CSRF
    me = admin.get("/api/me").json()
    admin.patch(f"/api/users/{me['id']}", json={"username": "boss"})  # someone renamed it
    monkeypatch.setattr(main.settings, "ADMIN_PASSWORD", "Recovered-Passw0rd!")
    monkeypatch.setattr(main.settings, "ADMIN_PASSWORD_RESET", True)
    main.bootstrap_admin()  # 'admin' no longer exists: it is created again
    c = TestClient(main.app)
    c.headers.update(CSRF)
    login(c, "admin", "Recovered-Passw0rd!")
    assert c.get("/api/me").json()["role"] == "admin"
    assert admin.get("/api/me").status_code == 200  # boss untouched
    # an existing, disabled admin is re-enabled and its sessions end
    admin.patch(f"/api/users/{c.get('/api/me').json()['id']}", json={"is_active": False})
    main.bootstrap_admin()
    c2 = TestClient(main.app)
    c2.headers.update(CSRF)
    login(c2, "admin", "Recovered-Passw0rd!")
    assert "admin_password_reset" in [a["action"] for a in admin.get("/api/audit").json()]


def test_only_admins_can_change_roles(admin):
    """Operators and viewers can't change anyone's role, their own included, by any route."""
    from fastapi.testclient import TestClient
    from app.main import app
    from .conftest import CSRF
    make_user(admin, "op", role="operator")
    make_user(admin, "vw", role="viewer")
    ids = {u["username"]: u["id"] for u in admin.get("/api/users").json()}
    for name in ("op", "vw"):
        c = TestClient(app)
        c.headers.update(CSRF)
        login(c, name, "Str0ng-Password!")
        for target in ("op", "vw", "admin"):
            assert c.patch(f"/api/users/{ids[target]}", json={"role": "admin"}).status_code == 403
        assert c.post("/api/users", json={"username": "x", "password": "Str0ng-Password!", "role": "admin"}).status_code == 403
        c.patch("/api/me", json={"role": "admin"})  # not a field of /api/me: ignored
        assert c.get("/api/me").json()["role"] == name.replace("op", "operator").replace("vw", "viewer")
    roles = {u["username"]: u["role"] for u in admin.get("/api/users").json()}
    assert roles == {"admin": "admin", "op": "operator", "vw": "viewer"}
    assert admin.patch(f"/api/users/{ids['op']}", json={"role": "viewer"}).status_code == 200
