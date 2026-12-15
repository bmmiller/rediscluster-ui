"""SQLite backend behaviour and database URL configuration."""
import os

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.db import AuditLog, Cluster, ClusterNode, SessionLocal, User, backend_name, engine


def test_backend_is_sqlite_file_from_env():
    assert backend_name() == "sqlite"
    assert engine.url.database == os.path.abspath(os.environ["SQLITE_PATH"])
    assert os.path.exists(os.environ["SQLITE_PATH"])


def test_schema_created():
    tables = set(inspect(engine).get_table_names())
    assert {"users", "clusters", "cluster_nodes", "audit_log"} <= tables


def test_sqlite_pragmas_enabled():
    with engine.connect() as c:
        assert c.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_username_unique():
    s = SessionLocal()
    try:
        s.add(User(username="admin", password_hash="x"))
        with pytest.raises(IntegrityError):
            s.commit()
    finally:
        s.rollback()
        s.close()


def test_cluster_delete_cascades_to_nodes():
    s = SessionLocal()
    try:
        c = Cluster(name="c1", seed_host="h", seed_port=1, password_enc="x")
        c.nodes = [ClusterNode(host="h", port=1), ClusterNode(host="h", port=2)]
        s.add(c)
        s.commit()
        assert s.query(ClusterNode).count() == 2
        s.delete(c)
        s.commit()
        assert s.query(ClusterNode).count() == 0
    finally:
        s.close()


def test_duplicate_node_address_per_cluster_rejected():
    s = SessionLocal()
    try:
        c = Cluster(name="c2", seed_host="h", seed_port=1, password_enc="x")
        s.add(c)
        s.commit()
        s.add_all([ClusterNode(cluster_id=c.id, host="h", port=1), ClusterNode(cluster_id=c.id, host="h", port=1)])
        with pytest.raises(IntegrityError):
            s.commit()
    finally:
        s.rollback()
        s.close()


def test_timestamps_and_defaults():
    s = SessionLocal()
    try:
        u = User(username="def", password_hash="x")
        s.add(u)
        s.add(AuditLog(action="test"))
        s.commit()
        assert u.role == "viewer" and u.theme == "system" and u.is_active and u.token_version == 0
        assert u.created_at is not None
        assert s.query(AuditLog).one().ts is not None
    finally:
        s.close()


# ---------------------------------------------------------------- URL selection
def _settings(**kw):
    s = Settings()
    for k, v in {"DATABASE_URL": "", "DB_BACKEND": "sqlite", **kw}.items():
        setattr(s, k, v)
    return s


def test_sqlite_url_from_path(tmp_path):
    p = tmp_path / "sub" / "x.db"
    url = _settings(SQLITE_PATH=str(p)).database_url()
    assert url == f"sqlite:///{os.path.abspath(p)}"
    assert p.parent.exists()  # directory created


def test_postgres_url_from_parts_escapes_password():
    url = _settings(DB_BACKEND="postgres", POSTGRES_HOST="db", POSTGRES_PORT="5433", POSTGRES_DB="rcm",
                    POSTGRES_USER="rcm", POSTGRES_PASSWORD="p@ss:w/rd").database_url()
    assert url == "postgresql+psycopg://rcm:p%40ss%3Aw%2Frd@db:5433/rcm"


def test_database_url_overrides_everything():
    assert _settings(DATABASE_URL="sqlite:///:memory:", DB_BACKEND="postgres").database_url() == "sqlite:///:memory:"


def test_upgrade_adds_new_nullable_columns(tmp_path, monkeypatch):
    """Databases created by older versions get new columns (users.email etc.) on startup."""
    from sqlalchemy import create_engine, inspect, text
    from app import db as dbmod
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(64), password_hash VARCHAR(255), "
                       "role VARCHAR(16), theme VARCHAR(8), is_active BOOLEAN, token_version INTEGER, "
                       "must_change_password BOOLEAN, created_at DATETIME, last_login DATETIME)"))
        c.execute(text("INSERT INTO users (username, password_hash, role) VALUES ('old', 'x', 'admin')"))
    monkeypatch.setattr(dbmod, "engine", eng)
    dbmod.init_db()
    cols = {c["name"] for c in inspect(eng).get_columns("users")}
    assert {"email", "invite_token_hash", "invite_expires"} <= cols
    assert inspect(eng).has_table("app_settings")
    with eng.connect() as c:
        assert c.execute(text("SELECT username, email FROM users")).all() == [("old", None)]
    dbmod.init_db()  # idempotent


def test_settings_store(client):
    from app.db import SessionLocal, get_setting, put_setting
    with SessionLocal() as db:
        assert get_setting(db, "k", {"d": 1}) == {"d": 1}
        put_setting(db, "k", {"a": [1, 2]}, "me")
        put_setting(db, "k", {"a": 3}, "me")
        assert get_setting(db, "k") == {"a": 3}
        put_setting(db, "k", None)
        assert get_setting(db, "k") is None
