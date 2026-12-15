"""Shared fixtures. The app is configured for a throwaway SQLite database
*before* any app module is imported, because settings and the engine are
created at import time."""
import os
import shutil
import tempfile

_TMP = tempfile.mkdtemp(prefix="rcm-tests-")
ADMIN_PW = "Adm1n-Test-Passw0rd!"

os.environ.pop("DATABASE_URL", None)
os.environ.update(
    DB_BACKEND="sqlite",
    SQLITE_PATH=os.path.join(_TMP, "rcm-test.db"),
    SECRET_KEY="unit-test-secret-key-not-for-production",
    ENCRYPTION_KEY="",
    ADMIN_USERNAME="admin",
    ADMIN_PASSWORD=ADMIN_PW,
    POLL_INTERVAL="0.2",
    REDIS_TIMEOUT="0.5",
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db as dbmod  # noqa: E402
from app import security as sec  # noqa: E402
from app.main import app, bootstrap_admin  # noqa: E402
from app.redis_monitor import manager  # noqa: E402

CSRF = {"X-Requested-With": "rcm"}


def pytest_sessionfinish(session, exitstatus):
    dbmod.engine.dispose()
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def fresh_state():
    """Empty database (plus the bootstrap admin) and clean in-memory state per test."""
    dbmod.Base.metadata.drop_all(dbmod.engine)
    dbmod.Base.metadata.create_all(dbmod.engine)
    bootstrap_admin()
    sec.throttle._fails.clear()
    sec.throttle._locked.clear()
    manager.monitors.clear()
    manager._known.clear()
    yield
    manager.monitors.clear()


@pytest.fixture
def client():
    with TestClient(app) as c:
        c.headers.update(CSRF)
        yield c


def login(c, username="admin", password=ADMIN_PW):
    c.cookies.clear()
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def make_user(c, username, role="viewer", password="Str0ng-Password!", must_change=False):
    r = c.post("/api/users", json={"username": username, "password": password, "role": role,
                                   "must_change_password": must_change})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def admin(client):
    login(client)
    return client
