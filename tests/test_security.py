"""Unit tests for password hashing, policy, secret encryption, tokens and throttling."""
import pytest
from fastapi import HTTPException

from app import security as sec
from app.config import settings
from app.db import SessionLocal, User


def test_hash_is_argon2id_and_salted():
    h1, h2 = sec.hash_password("Correct-Horse-9"), sec.hash_password("Correct-Horse-9")
    assert h1.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert h1 != h2  # random salt
    assert "Correct-Horse-9" not in h1


def test_verify_password():
    h = sec.hash_password("Correct-Horse-9")
    assert sec.verify_password(h, "Correct-Horse-9")
    assert not sec.verify_password(h, "correct-horse-9")
    assert not sec.verify_password("not-a-hash", "anything")


def test_needs_rehash_for_weaker_parameters():
    from argon2 import PasswordHasher
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("x")
    assert sec.needs_rehash(weak)
    assert not sec.needs_rehash(sec.hash_password("x"))
    assert sec.needs_rehash("garbage")


@pytest.mark.parametrize("pw,ok", [
    ("Str0ng-Password!", True),
    ("alllowercaseletters1!", True),   # 3 classes
    ("short1!A", False),               # too short
    ("alllowercaselettersonly", False),  # 1 class
    ("lowercaseanddigits123", False),  # 2 classes
    ("x" * 300 + "A1!", False),        # too long
])
def test_password_policy(pw, ok):
    assert (sec.password_problems(pw) == []) is ok


def test_password_must_not_contain_username():
    assert "must not contain the username" in sec.password_problems("Alice-Str0ng-Pass!", "alice")
    with pytest.raises(HTTPException) as e:
        sec.check_password_policy("Alice-Str0ng-Pass!", "alice")
    assert e.value.status_code == 400


def test_encrypt_round_trip_and_randomized():
    c1, c2 = sec.encrypt("s3cret"), sec.encrypt("s3cret")
    assert c1 != c2 and "s3cret" not in c1
    assert sec.decrypt(c1) == "s3cret"
    assert sec.encrypt(None) is None and sec.encrypt("") == ""
    assert sec.decrypt(None) is None


def test_decrypt_with_different_key_fails(monkeypatch):
    token = sec.encrypt("s3cret")
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", "a-completely-different-key")
    with pytest.raises(RuntimeError, match="ENCRYPTION_KEY"):
        sec.decrypt(token)


def test_raw_fernet_key_accepted(monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    assert sec.decrypt(sec.encrypt("abc")) == "abc"


def _admin():
    s = SessionLocal()
    return s, s.query(User).filter_by(username="admin").one()


def test_session_token_round_trip_and_tamper():
    s, user = _admin()
    try:
        tok = sec.create_session_token(user)
        assert sec.user_from_token(tok, s).id == user.id
        assert sec.user_from_token(tok[:-2] + ("AA" if tok[-2:] != "AA" else "BB"), s) is None
        assert sec.user_from_token(None, s) is None
        assert sec.user_from_token("not.a.jwt", s) is None
    finally:
        s.close()


def test_token_invalidated_by_version_bump_and_deactivation():
    s, user = _admin()
    try:
        tok = sec.create_session_token(user)
        user.token_version += 1
        s.commit()
        assert sec.user_from_token(tok, s) is None
        tok = sec.create_session_token(user)
        user.is_active = False
        s.commit()
        assert sec.user_from_token(tok, s) is None
    finally:
        s.close()


def test_token_without_expiry_rejected():
    import jwt as pyjwt
    s, user = _admin()
    try:
        tok = pyjwt.encode({"sub": str(user.id), "ver": 0}, sec._signing_key(), algorithm="HS256")
        assert sec.user_from_token(tok, s) is None
    finally:
        s.close()


def test_token_with_alg_none_rejected():
    import jwt as pyjwt
    s, user = _admin()
    try:
        tok = pyjwt.encode({"sub": str(user.id), "ver": 0, "iat": 0, "exp": 9999999999}, None, algorithm="none")
        assert sec.user_from_token(tok, s) is None
    finally:
        s.close()


def test_signing_key_is_32_bytes(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "short")
    assert len(sec._signing_key()) == 32


def test_token_signed_with_other_secret_rejected(monkeypatch):
    s, user = _admin()
    try:
        tok = sec.create_session_token(user)
        monkeypatch.setattr(settings, "SECRET_KEY", "another-secret")
        assert sec.user_from_token(tok, s) is None
    finally:
        s.close()


def test_login_throttle_locks_after_max_failures():
    t = sec.LoginThrottle(max_failures=3, window=60, lockout=60)
    for _ in range(2):
        t.fail("k")
    t.check("k")  # still allowed
    t.fail("k")
    with pytest.raises(HTTPException) as e:
        t.check("k")
    assert e.value.status_code == 429
    t.check("other")  # other keys unaffected
    t.success("k")
    t.check("k")


def test_index_assets_are_cache_busted(client):
    import re
    r = client.get("/")
    assert r.headers["cache-control"] == "no-cache"
    assets = re.findall(r'/static/[\w.]+\?v=([0-9a-f]{12})', r.text)
    assert len(assets) == 5
    assert client.get("/static/app.js").status_code == 200


def test_secure_cookie_over_http_logs_a_hint(client, monkeypatch, caplog):
    from app import security
    from .conftest import login
    monkeypatch.setattr(security.settings, "COOKIE_SECURE", True)
    with caplog.at_level("WARNING", logger="rcm"):
        login(client)
    assert "COOKIE_SECURE=false" in caplog.text


def test_unopenable_sqlite_gives_a_short_message(tmp_path):
    import subprocess
    import sys
    env = {**__import__("os").environ, "DATABASE_URL": f"sqlite:///{tmp_path}/missing/dir/rcm.db"}
    r = subprocess.run([sys.executable, "-c", "from app.db import init_db; init_db()"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 1 and "Cannot open the SQLite database" in r.stderr
    assert "Traceback" not in r.stderr
