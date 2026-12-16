"""Database models and session handling (SQLite or PostgreSQL via SQLAlchemy)."""
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint,
    create_engine, event, inspect, text,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import settings

log = logging.getLogger("rcm.db")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="viewer")  # admin|operator|viewer
    theme: Mapped[str] = mapped_column(String(8), default="system")  # light|dark|system
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Bumped on password change / deactivation to invalidate existing sessions.
    token_version: Mapped[int] = mapped_column(Integer, default=0)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    # Pending email invitation: SHA-256 of the single-use token, and when it expires.
    invite_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    invite_expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Cluster(Base):
    __tablename__ = "clusters"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    seed_host: Mapped[str] = mapped_column(String(255))
    seed_port: Mapped[int] = mapped_column(Integer, default=6379)
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)  # Redis ACL user
    password_enc: Mapped[str] = mapped_column(Text)
    tls_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    tls_verify: Mapped[bool] = mapped_column(Boolean, default=True)
    tls_ca_cert: Mapped[str | None] = mapped_column(Text, nullable=True)
    tls_client_cert: Mapped[str | None] = mapped_column(Text, nullable=True)
    tls_client_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Optional "announced_host:port = reachable_host:port" lines for NAT/Docker setups
    address_map: Mapped[str | None] = mapped_column(Text, nullable=True)
    # production | test | development, or unset: colours the cluster in the UI
    environment: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # seconds between polls; None means POLL_INTERVAL
    poll_interval: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    nodes: Mapped[list["ClusterNode"]] = relationship(
        back_populates="cluster", cascade="all, delete-orphan"
    )


class ClusterNode(Base):
    """Nodes learned through discovery; used as fallback seeds if the seed node dies."""
    __tablename__ = "cluster_nodes"
    __table_args__ = (UniqueConstraint("cluster_id", "host", "port"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cluster_id: Mapped[int] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    node_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    cluster: Mapped[Cluster] = relationship(back_populates="nodes")


class AppSetting(Base):
    """Server-wide settings edited in the UI (web certificate, email delivery). Values are JSON."""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)


_url = settings.database_url()
_kwargs = {"pool_pre_ping": True}
if _url.startswith("sqlite"):
    _kwargs["connect_args"] = {"check_same_thread": False}
engine = create_engine(_url, **_kwargs)

if _url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(conn, _):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def _sqlite_open_error(err: Exception) -> SystemExit:
    """A short explanation instead of a long traceback when the database file can't be opened."""
    import os
    path = engine.url.database or ""
    folder = os.path.dirname(os.path.abspath(path)) or "."
    try:
        st = os.stat(folder)
        where = f"owner {st.st_uid}:{st.st_gid}, mode {st.st_mode & 0o777:o}"
    except OSError as e:
        where = f"not accessible ({e.strerror})"
    uid = os.getuid() if hasattr(os, "getuid") else "?"
    msg = (f"Cannot open the SQLite database {path} ({err.__cause__ or err}). It runs as uid {uid}; the folder "
           f"{folder} is {where}. Make the folder writable for that user: set PUID/PGID, or chown it on the host. "
           "On an NFS/SMB share, use a Docker named volume or PostgreSQL instead.")
    logging.getLogger("rcm").error(msg)
    return SystemExit(msg)


def init_db() -> None:
    try:
        with engine.connect():
            pass
    except OperationalError as e:
        if engine.url.get_backend_name() == "sqlite":
            raise _sqlite_open_error(e) from None
        raise
    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Minimal forward migration: add nullable columns that newer versions introduced.

    create_all() creates new tables but never alters existing ones."""
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have or not col.nullable:
                continue
            ddl = col.type.compile(dialect=engine.dialect)
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl}'))
            log.info("Database upgraded: added column %s.%s", table.name, col.name)


def get_setting(db, key: str, default=None):
    row = db.get(AppSetting, key)
    return json.loads(row.value) if row else default


def put_setting(db, key: str, value, username: str | None = None) -> None:
    row = db.get(AppSetting, key)
    if value is None:
        if row:
            db.delete(row)
    elif row:
        row.value, row.updated_by = json.dumps(value), username
    else:
        db.add(AppSetting(key=key, value=json.dumps(value), updated_by=username))
    db.commit()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def db_session():
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def audit(db, username: str | None, action: str, detail: str = "", ip: str | None = None):
    db.add(AuditLog(username=username, action=action, detail=detail, ip=ip))
    db.commit()


def backend_name() -> str:
    return engine.dialect.name
