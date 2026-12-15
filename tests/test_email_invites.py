"""Email delivery settings, SMTP sending, and email invitations for new users."""
import re

import pytest
from fastapi.testclient import TestClient

from app import mailer
from app.db import AppSetting, SessionLocal, User
from app.main import app

from .conftest import CSRF, login, make_user

SMTP = {"enabled": True, "host": "smtp.example.test", "port": 587, "security": "starttls", "verify_tls": True,
        "username": "mailer", "password": "smtp-secret", "from_address": "rcm@example.test",
        "from_name": "RCM", "base_url": "https://rcm.example.test/", "invite_hours": 48}


@pytest.fixture
def outbox(monkeypatch):
    sent = []

    def fake_send(cfg, msg):
        if cfg["host"] == "down.example.test":
            raise mailer.MailError("Could not connect to down.example.test:587: refused")
        sent.append(msg)

    monkeypatch.setattr(mailer, "_send_sync", fake_send)
    return sent


@pytest.fixture
def smtp(admin, outbox):
    r = admin.put("/api/admin/email", json=SMTP)
    assert r.status_code == 200, r.text
    return outbox


def body_text(msg):
    return msg.get_body(("plain",)).get_content()


def token_from(msg):
    return re.search(r"#/invite/([\w-]+)", body_text(msg)).group(1)


# ---------------------------------------------------------------- settings
def test_settings_roundtrip_hides_password(admin, outbox):
    st = admin.get("/api/admin/email").json()
    assert st["enabled"] is False and st["configured"] is False and st["password_set"] is False
    st = admin.put("/api/admin/email", json=SMTP).json()
    assert st["configured"] and st["password_set"] and st["base_url"] == "https://rcm.example.test"
    assert "smtp-secret" not in admin.get("/api/admin/email").text
    with SessionLocal() as db:
        raw = db.get(AppSetting, "smtp").value
        assert "smtp-secret" not in raw and "password_enc" in raw
    # password omitted -> kept; "" -> cleared
    assert admin.put("/api/admin/email", json={**SMTP, "password": None}).json()["password_set"] is True
    assert admin.put("/api/admin/email", json={**SMTP, "password": ""}).json()["password_set"] is False
    assert admin.get("/api/audit").json()[0]["action"] == "email_settings_changed"


@pytest.mark.parametrize("change,msg", [({"host": ""}, "server"), ({"from_address": "not-an-email"}, "Invalid email"),
                                        ({"base_url": "rcm.example.test"}, "http"), ({"security": "ssl3"}, "")])
def test_settings_validation(admin, change, msg):
    r = admin.put("/api/admin/email", json={**SMTP, **change})
    assert r.status_code in (400, 422) and msg in str(r.json()["detail"])


def test_settings_admin_only(admin):
    make_user(admin, "op", role="operator")
    op = TestClient(app)
    op.headers.update(CSRF)
    login(op, "op", "Str0ng-Password!")
    assert op.get("/api/admin/email").status_code == 403
    assert op.post("/api/admin/email/test", json={"to": "a@b.co"}).status_code == 403


def test_test_email(admin, smtp):
    r = admin.post("/api/admin/email/test", json={"to": "ops@example.test"})
    assert r.status_code == 200
    msg = smtp[0]
    assert msg["To"] == "ops@example.test" and msg["From"] == "RCM <rcm@example.test>"
    assert "admin" in body_text(msg) and msg.get_body(("html",)) is not None
    admin.put("/api/admin/email", json={**SMTP, "host": "down.example.test"})
    r = admin.post("/api/admin/email/test", json={"to": "ops@example.test"})
    assert r.status_code == 502 and "refused" in r.json()["detail"]
    assert admin.get("/api/audit").json()[0]["action"] == "email_test_failed"


def test_sending_requires_configuration(admin, outbox):
    r = admin.post("/api/admin/email/test", json={"to": "ops@example.test"})
    assert r.status_code == 502 and "not set up" in r.json()["detail"]


# ---------------------------------------------------------------- SMTP protocol use
class FakeSMTP:
    log = []

    def __init__(self, host, port, timeout=None, context=None):
        self.log.append(("connect", type(self).__name__, host, port))
        self.starttls_offered = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.log.append(("quit",))

    def ehlo(self):
        self.log.append(("ehlo",))

    def has_extn(self, name):
        return self.starttls_offered

    def starttls(self, context=None):
        self.log.append(("starttls", context.verify_mode.name))

    def login(self, user, password):
        self.log.append(("login", user, password))

    def send_message(self, msg):
        self.log.append(("send", msg["To"]))


class FakeSMTP_SSL(FakeSMTP):
    pass


@pytest.mark.parametrize("security,verify,expected", [
    ("starttls", True, [("connect", "FakeSMTP", "h", 587), ("ehlo",), ("starttls", "CERT_REQUIRED"), ("ehlo",),
                        ("login", "u", "p"), ("send", "x@y.z"), ("quit",)]),
    ("tls", False, [("connect", "FakeSMTP_SSL", "h", 587), ("ehlo",), ("login", "u", "p"), ("send", "x@y.z"), ("quit",)]),
    ("none", True, [("connect", "FakeSMTP", "h", 587), ("ehlo",), ("login", "u", "p"), ("send", "x@y.z"), ("quit",)]),
])
def test_smtp_sequence(monkeypatch, security, verify, expected):
    from email.message import EmailMessage
    from app import security as sec
    FakeSMTP.log = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP_SSL)
    msg = EmailMessage()
    msg["To"] = "x@y.z"
    cfg = {**mailer.DEFAULTS, "host": "h", "port": 587, "security": security, "verify_tls": verify,
           "username": "u", "password_enc": sec.encrypt("p")}
    mailer._send_sync(cfg, msg)
    assert FakeSMTP.log == expected


def test_starttls_missing_is_an_error(monkeypatch):
    from email.message import EmailMessage

    class NoTLS(FakeSMTP):
        def has_extn(self, name):
            return False

    monkeypatch.setattr(mailer.smtplib, "SMTP", NoTLS)
    with pytest.raises(mailer.MailError, match="STARTTLS"):
        mailer._send_sync({**mailer.DEFAULTS, "host": "h"}, EmailMessage())


# ---------------------------------------------------------------- invitations
def test_invite_flow(admin, smtp):
    r = admin.post("/api/users", json={"username": "newbie", "email": "newbie@example.test", "role": "operator",
                                       "send_invite": True})
    assert r.status_code == 201, r.text
    u = r.json()
    assert u["invite_pending"] and u["email"] == "newbie@example.test" and not u["must_change_password"]
    msg = smtp[-1]
    assert msg["To"] == "newbie@example.test" and "newbie" in body_text(msg) and "48 hours" in body_text(msg)
    assert "https://rcm.example.test/#/invite/" in body_text(msg)
    token = token_from(msg)
    with SessionLocal() as db:  # only a hash is stored
        assert token not in (db.query(User).filter_by(username="newbie").one().invite_token_hash or "")

    anon = TestClient(app)
    anon.headers.update(CSRF)
    # can't sign in before accepting
    assert anon.post("/api/auth/login", json={"username": "newbie", "password": ""}).status_code in (401, 422)
    info = anon.post("/api/invites/lookup", json={"token": token}).json()
    assert info["username"] == "newbie" and info["role"] == "operator"
    r = anon.post("/api/invites/accept", json={"token": token, "password": "short"})
    assert r.status_code == 400  # password policy
    r = anon.post("/api/invites/accept", json={"token": token, "password": "Brand-New-Passw0rd"})
    assert r.status_code == 200 and r.json()["invite_pending"] is False
    assert anon.get("/api/me").json()["username"] == "newbie"  # signed in
    # single use
    assert anon.post("/api/invites/lookup", json={"token": token}).status_code == 404
    login(TestClient(app), "newbie", "Brand-New-Passw0rd")
    actions = [a["action"] for a in admin.get("/api/audit").json()]
    assert "invite_accepted" in actions and "user_created" in actions


def test_invite_requires_email_and_configuration(admin, outbox):
    r = admin.post("/api/users", json={"username": "x1", "send_invite": True})
    assert r.status_code == 400 and "email address" in r.json()["detail"]
    r = admin.post("/api/users", json={"username": "x1", "email": "x1@example.test", "send_invite": True})
    assert r.status_code == 400 and "not set up" in r.json()["detail"]


def test_failed_invite_does_not_create_user(admin, smtp):
    admin.put("/api/admin/email", json={**SMTP, "host": "down.example.test"})
    r = admin.post("/api/users", json={"username": "ghost", "email": "g@example.test", "send_invite": True})
    assert r.status_code == 502 and "not created" in r.json()["detail"]
    assert "ghost" not in [u["username"] for u in admin.get("/api/users").json()]


def test_resend_replaces_previous_link(admin, smtp):
    uid = admin.post("/api/users", json={"username": "re", "email": "re@example.test", "send_invite": True}).json()["id"]
    first = token_from(smtp[-1])
    r = admin.post(f"/api/users/{uid}/invite")
    assert r.status_code == 200
    second = token_from(smtp[-1])
    anon = TestClient(app)
    anon.headers.update(CSRF)
    assert anon.post("/api/invites/lookup", json={"token": first}).status_code == 404
    assert anon.post("/api/invites/lookup", json={"token": second}).status_code == 200


def test_reset_link_for_existing_user(admin, smtp):
    uid = make_user(admin, "old", role="viewer")["id"]
    assert admin.post(f"/api/users/{uid}/invite").status_code == 400  # no email yet
    assert admin.patch(f"/api/users/{uid}", json={"email": "old@example.test"}).json()["email"] == "old@example.test"
    assert admin.patch(f"/api/users/{uid}", json={"email": "bad"}).status_code == 400
    assert admin.post(f"/api/users/{uid}/invite").status_code == 200
    # old password keeps working until the link is used
    other = TestClient(app)
    other.headers.update(CSRF)
    login(other, "old", "Str0ng-Password!")
    anon = TestClient(app)
    anon.headers.update(CSRF)
    anon.post("/api/invites/accept", json={"token": token_from(smtp[-1]), "password": "Another-Passw0rd!"})
    assert other.get("/api/me").status_code == 401  # other sessions signed out
    login(TestClient(app), "old", "Another-Passw0rd!")


def test_expired_invite(admin, smtp):
    from datetime import timedelta
    from app.db import utcnow
    admin.post("/api/users", json={"username": "late", "email": "late@example.test", "send_invite": True})
    token = token_from(smtp[-1])
    with SessionLocal() as db:
        u = db.query(User).filter_by(username="late").one()
        u.invite_expires = utcnow() - timedelta(minutes=1)
        db.commit()
    anon = TestClient(app)
    anon.headers.update(CSRF)
    r = anon.post("/api/invites/lookup", json={"token": token})
    assert r.status_code == 410 and "expired" in r.json()["detail"]
    assert next(u for u in admin.get("/api/users").json() if u["username"] == "late")["invite_expired"]


def test_invite_endpoints_need_csrf_header_and_throttle(admin, smtp):
    anon = TestClient(app)
    assert anon.post("/api/invites/lookup", json={"token": "x" * 43}).status_code == 403
    anon.headers.update(CSRF)
    codes = [anon.post("/api/invites/lookup", json={"token": f"{i:043d}"}).status_code for i in range(7)]
    assert codes[:5] == [404] * 5 and codes[-1] == 429


def test_disabled_user_cannot_accept(admin, smtp):
    uid = admin.post("/api/users", json={"username": "dis", "email": "d@example.test", "send_invite": True}).json()["id"]
    token = token_from(smtp[-1])
    admin.patch(f"/api/users/{uid}", json={"is_active": False})
    anon = TestClient(app)
    anon.headers.update(CSRF)
    assert anon.post("/api/invites/lookup", json={"token": token}).status_code == 404


def test_rename_user(admin):
    uid = make_user(admin, "alice", role="viewer")["id"]
    make_user(admin, "bob", role="viewer")
    assert admin.patch(f"/api/users/{uid}", json={"username": "bob"}).status_code == 409
    assert admin.patch(f"/api/users/{uid}", json={"username": "bad name"}).status_code == 422
    r = admin.patch(f"/api/users/{uid}", json={"username": "alice2"})
    assert r.status_code == 200 and r.json()["username"] == "alice2"
    c = TestClient(app)
    c.headers.update(CSRF)
    login(c, "alice2", "Str0ng-Password!")
    assert any("renamed alice→alice2" in (a["detail"] or "") for a in admin.get("/api/audit").json())


def test_rename_self_keeps_session(admin):
    me = admin.get("/api/me").json()
    assert admin.patch(f"/api/users/{me['id']}", json={"username": "root"}).status_code == 200
    assert admin.get("/api/me").json()["username"] == "root"


def test_user_changes_own_email(admin):
    make_user(admin, "carol", role="viewer")
    c = TestClient(app)
    c.headers.update(CSRF)
    login(c, "carol", "Str0ng-Password!")
    assert c.patch("/api/me", json={"email": "carol@example.test"}).json()["email"] == "carol@example.test"
    assert c.patch("/api/me", json={"email": "nope"}).status_code == 400
    assert c.patch("/api/me", json={"email": ""}).json()["email"] is None
    assert c.patch("/api/users/1", json={"email": "x@example.test"}).status_code == 403


def test_reset_link_wording_for_existing_user(admin, smtp):
    uid = make_user(admin, "dave", role="viewer")["id"]
    login(TestClient(app), "dave", "Str0ng-Password!")  # has signed in before
    admin.patch(f"/api/users/{uid}", json={"email": "dave@example.test"})
    admin.post(f"/api/users/{uid}/invite")
    msg = smtp[-1]
    assert "Reset your" in msg["Subject"] and "current password keeps working" in body_text(msg)
    anon = TestClient(app)
    anon.headers.update(CSRF)
    assert anon.post("/api/invites/lookup", json={"token": token_from(msg)}).json()["reset"] is True
    assert admin.get("/api/audit").json()[0]["action"] == "password_reset_sent"
