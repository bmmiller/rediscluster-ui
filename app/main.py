"""FastAPI application: REST API, live event stream and static SPA."""
import asyncio
import hashlib
import json
import re
import logging
import secrets
from contextlib import asynccontextmanager
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from . import __version__
from . import security as sec
from .config import settings
from .db import AuditLog, Cluster, ClusterNode, User, audit, backend_name, db_session, get_db, init_db, utcnow
from . import data_tools, mailer, node_config, webtls
from .redis_monitor import HISTORY_FIELDS, ConnConfig, manager, parse_address_map, probe, public

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("rcm")
STATIC = Path(__file__).parent / "static"


# ------------------------------------------------------------------ helpers
def cluster_to_cfg(c: Cluster) -> ConnConfig:
    return ConnConfig(
        cluster_id=c.id, name=c.name, seed_host=c.seed_host, seed_port=c.seed_port,
        password=sec.decrypt(c.password_enc) or "", username=c.username,
        tls_enabled=c.tls_enabled, tls_verify=c.tls_verify, tls_ca_cert=c.tls_ca_cert,
        tls_client_cert=c.tls_client_cert, tls_client_key=sec.decrypt(c.tls_client_key_enc),
        address_map=parse_address_map(c.address_map),
        known_nodes=[(n.host, n.port) for n in c.nodes],
        poll_interval=c.poll_interval,
    )


def persist_topology(cluster_id: int, addrs: list[tuple[str, int, str]]):
    with db_session() as db:
        existing = {(n.host, n.port): n for n in db.scalars(
            select(ClusterNode).where(ClusterNode.cluster_id == cluster_id))}
        seen = set()
        for host, port, node_id in addrs:
            seen.add((host, port))
            n = existing.get((host, port))
            if n:
                n.node_id, n.last_seen = node_id, utcnow()
            else:
                db.add(ClusterNode(cluster_id=cluster_id, host=host, port=port, node_id=node_id))
        for key, n in existing.items():
            if key not in seen:
                db.delete(n)


def _env_password_hints(pw: str) -> None:
    if pw != pw.strip():
        log.warning("ADMIN_PASSWORD starts or ends with whitespace; it is used exactly as given.")
    if len(pw) >= 2 and pw[0] == pw[-1] and pw[0] in "'\"":
        log.warning("ADMIN_PASSWORD is wrapped in quotes, which are part of the password. In Portainer "
                    "and docker run, give the value without quotes.")


def bootstrap_admin():
    with db_session() as db:
        if db.scalar(select(User).limit(1)):
            name, pw = settings.ADMIN_USERNAME, settings.ADMIN_PASSWORD
            if settings.ADMIN_PASSWORD_RESET and pw:
                _env_password_hints(pw)
                u = db.scalar(select(User).where(User.username == name))
                if u is None:
                    u = User(username=name, role="admin")
                    db.add(u)
                u.password_hash = sec.hash_password(pw)
                u.role, u.is_active, u.must_change_password = "admin", True, False
                u.token_version = (u.token_version or 0) + 1
                u.invite_token_hash = u.invite_expires = None
                audit(db, None, "admin_password_reset", f"{name}: from ADMIN_PASSWORD_RESET at startup")
                log.warning("=" * 70)
                log.warning("ADMIN_PASSWORD_RESET: set the password of admin '%s' from ADMIN_PASSWORD.", name)
                log.warning("Remove ADMIN_PASSWORD_RESET now, or it happens again at every start.")
                log.warning("=" * 70)
            elif settings.ADMIN_PASSWORD_RESET:
                log.warning("ADMIN_PASSWORD_RESET is set but ADMIN_PASSWORD is empty: nothing changed.")
            elif pw:
                log.info("Users already exist, so ADMIN_USERNAME/ADMIN_PASSWORD were not used: they only "
                         "create the first admin on an empty database. To reset that admin's password, "
                         "start once with ADMIN_PASSWORD_RESET=true.")
            return
        pw = settings.ADMIN_PASSWORD
        if pw:
            _env_password_hints(pw)
        generated = not pw
        if generated:
            pw = secrets.token_urlsafe(18)
        db.add(User(username=settings.ADMIN_USERNAME, password_hash=sec.hash_password(pw), role="admin",
                    must_change_password=generated))
        if generated:
            log.warning("=" * 70)
            log.warning("Created initial admin user '%s' with password: %s", settings.ADMIN_USERNAME, pw)
            log.warning("You will be asked to change it at first login.")
            log.warning("=" * 70)
        else:
            log.info("Created initial admin user '%s'", settings.ADMIN_USERNAME)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    bootstrap_admin()
    manager.on_topology = persist_topology
    with db_session() as db:
        for c in db.scalars(select(Cluster)):
            try:
                manager.set(cluster_to_cfg(c))
            except Exception as e:  # noqa: BLE001
                log.error("Cannot load cluster %s: %s", c.name, e)
    manager.start()
    try:  # serve HTTPS with the certificate installed on the Certificates page, if any
        with db_session() as db:
            await webtls.apply(webtls.load(db))
    except Exception as e:  # noqa: BLE001 - a bad certificate must not stop the app; HTTP still works
        log.error("Could not enable HTTPS with the stored certificate: %s", e)
    log.info("Redis Cluster Manager %s started (database: %s)", __version__, backend_name())
    yield
    await manager.stop()


app = FastAPI(title="Redis Cluster Manager", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    rt = webtls.runtime
    if (rt.redirect_http and rt.https_running and request.url.scheme == "http"
            and request.url.path != "/healthz" and request.method in ("GET", "HEAD")):
        host = (request.url.hostname or "localhost")
        host = f"[{host}]" if ":" in host else host
        port = "" if rt.https_public_port == 443 else f":{rt.https_public_port}"
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"https://{host}{port}{request.url.path}{query}", status_code=308)
    # No HSTS here: HTTP and HTTPS listen on different ports of the same host, and HSTS
    # would make browsers try HTTPS on the HTTP port too. Set it on a reverse proxy if wanted.
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'")
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _aware(t: datetime | None) -> datetime | None:
    return t.replace(tzinfo=timezone.utc) if t is not None and t.tzinfo is None else t  # SQLite drops tz


def user_out(u: User) -> dict:
    pending = bool(u.invite_token_hash)
    return {"id": u.id, "username": u.username, "role": u.role, "theme": u.theme, "email": u.email,
            "invite_pending": pending,
            "invite_expires": _aware(u.invite_expires).isoformat() if pending and u.invite_expires else None,
            "invite_expired": bool(pending and u.invite_expires and _aware(u.invite_expires) < utcnow()),
            "is_active": u.is_active, "must_change_password": u.must_change_password,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login": u.last_login.isoformat() if u.last_login else None}


# ------------------------------------------------------------------ auth
class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    key = f"{client_ip(request)}|{body.username.lower()}"
    sec.throttle.check(key)
    user = db.scalar(select(User).where(User.username == body.username))
    if not user:
        sec.dummy_verify(body.password)
    if not user or not user.is_active or not sec.verify_password(user.password_hash, body.password):
        sec.throttle.fail(key)
        audit(db, body.username, "login_failed", "", client_ip(request))
        raise HTTPException(401, "Invalid username or password")
    sec.throttle.success(key)
    if sec.needs_rehash(user.password_hash):
        user.password_hash = sec.hash_password(body.password)
    user.last_login = utcnow()
    db.commit()
    audit(db, user.username, "login", "", client_ip(request))
    sec.set_session_cookie(response, sec.create_session_token(user), request)
    return user_out(user)


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(sec.COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/me")
def me(user: User = Depends(sec.current_user)):
    def allowed(role: str) -> bool:
        return role in sec.ROLES and sec.ROLES.index(user.role) >= sec.ROLES.index(role)
    return {**user_out(user), "db_backend": backend_name(), "version": __version__,
            "features": {"console": allowed(settings.CONSOLE_ROLE), "explorer": allowed(settings.EXPLORER_ROLE),
                         "config_edit": allowed(settings.CONFIG_EDIT_ROLE)}}


class MeUpdate(BaseModel):
    theme: str | None = Field(default=None, pattern="^(light|dark|system)$")
    email: str | None = Field(default=None, max_length=254)  # "" clears it


@app.patch("/api/me")
def update_me(body: MeUpdate, user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    if body.theme:
        u.theme = body.theme
    if body.email is not None and (_clean_email(body.email) or None) != u.email:
        u.email = _clean_email(body.email)
        audit(db, u.username, "email_changed", u.email or "removed", None)
    db.commit()
    return user_out(u)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


@app.post("/api/me/password")
def change_password(body: PasswordChange, request: Request, response: Response,
                    user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    if not sec.verify_password(u.password_hash, body.current_password):
        raise HTTPException(400, "Current password is incorrect")
    if body.new_password == body.current_password:
        raise HTTPException(400, "New password must differ from the current one")
    sec.check_password_policy(body.new_password, u.username)
    u.password_hash = sec.hash_password(body.new_password)
    u.token_version += 1  # log out other sessions
    u.must_change_password = False
    db.commit()
    audit(db, u.username, "password_changed", "", client_ip(request))
    sec.set_session_cookie(response, sec.create_session_token(u), request)
    return {"ok": True}


# ------------------------------------------------------------------ users (admin)
EMAIL_RE = r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+$"


class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(default="", max_length=256)
    role: str = Field(default="viewer", pattern="^(viewer|operator|admin)$")
    must_change_password: bool = True
    email: str | None = Field(default=None, max_length=254)
    send_invite: bool = False  # email a link where the user sets their own password


class UserUpdate(BaseModel):
    username: str | None = Field(default=None, min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    email: str | None = Field(default=None, max_length=254)  # "" clears it
    role: str | None = Field(default=None, pattern="^(viewer|operator|admin)$")
    is_active: bool | None = None
    password: str | None = Field(default=None, max_length=256)
    must_change_password: bool | None = None


@app.get("/api/users")
def list_users(_: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@app.post("/api/users", status_code=201)
async def create_user(body: UserIn, request: Request, admin: User = Depends(sec.require_role("admin")),
                db: Session = Depends(get_db)):
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(409, "Username already exists")
    email = _clean_email(body.email)
    if body.send_invite:
        if not email:
            raise HTTPException(400, "Enter an email address to send the invitation to")
        if not mailer.public_view(mailer.load(db))["configured"]:
            raise HTTPException(400, "Email delivery is not set up yet (Administration > Email delivery)")
        # No usable password until the invitation is accepted.
        u = User(username=body.username, password_hash=sec.hash_password(secrets.token_urlsafe(32)),
                 role=body.role, must_change_password=False, email=email)
    else:
        sec.check_password_policy(body.password, body.username)
        u = User(username=body.username, password_hash=sec.hash_password(body.password), role=body.role,
                 must_change_password=body.must_change_password, email=email)
    db.add(u)
    db.commit()
    if body.send_invite:
        try:
            await _send_invite(db, u, admin, request)
        except mailer.MailError as e:
            db.delete(u)
            db.commit()
            raise HTTPException(502, f"The user was not created because the invitation could not be sent: {e}")
    audit(db, admin.username, "user_created", f"{u.username} ({u.role})" + (f", invited at {email}" if body.send_invite else ""),
          client_ip(request))
    return user_out(u)


def _clean_email(email: str | None) -> str | None:
    import re as _re
    email = (email or "").strip()
    if not email:
        return None
    if not _re.match(EMAIL_RE, email):
        raise HTTPException(400, "Invalid email address")
    return email


def _is_reset(u: User) -> bool:
    """A link for someone who has signed in before is a password reset, not an invitation."""
    return u.last_login is not None


def _invite_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def _send_invite(db, u: User, admin: User, request: Request) -> None:
    cfg = mailer.load(db)
    token = secrets.token_urlsafe(32)
    hours = int(cfg.get("invite_hours") or 72)
    u.invite_token_hash = _invite_hash(token)
    u.invite_expires = utcnow() + timedelta(hours=hours)
    db.commit()
    base = cfg["base_url"] or str(request.base_url).rstrip("/")
    link = f"{base}/#/invite/{token}"  # in the fragment: never sent to servers or proxies, or logged
    if _is_reset(u):
        subject, text, body = mailer.reset_message(u.username, admin.username, link, hours)
    else:
        subject, text, body = mailer.invite_message(u.username, admin.username, u.role, link, hours)
    try:
        await mailer.send(cfg, u.email, subject, text, body)
    except mailer.MailError:
        u.invite_token_hash = u.invite_expires = None
        db.commit()
        raise


@app.post("/api/users/{user_id}/invite")
async def resend_invite(user_id: int, request: Request, admin: User = Depends(sec.require_role("admin")),
                        db: Session = Depends(get_db)):
    """Send a (new) invitation link. Earlier links stop working. Also usable to let an existing
    user set a new password."""
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if not u.email:
        raise HTTPException(400, "This user has no email address")
    if not u.is_active:
        raise HTTPException(400, "Enable the user first")
    try:
        await _send_invite(db, u, admin, request)
    except mailer.MailError as e:
        raise HTTPException(502, str(e))
    audit(db, admin.username, "password_reset_sent" if _is_reset(u) else "user_invited", f"{u.username} at {u.email}",
          client_ip(request))
    return user_out(u)


class InviteToken(BaseModel):
    token: str = Field(min_length=20, max_length=128)


class InviteAccept(InviteToken):
    password: str = Field(max_length=256)


def _invite_user(body: InviteToken, request: Request, db: Session) -> User:
    if request.headers.get("x-requested-with") != "rcm":
        raise HTTPException(403, "Missing CSRF header")
    key = f"invite|{client_ip(request)}"
    sec.throttle.check(key)
    u = db.scalar(select(User).where(User.invite_token_hash == _invite_hash(body.token)))
    if not u or not u.is_active:
        sec.throttle.fail(key)
        raise HTTPException(404, "This invitation link is not valid. It may have been used already or replaced "
                                 "by a newer one; ask your administrator to send a new invitation.")
    if not u.invite_expires or _aware(u.invite_expires) < utcnow():
        raise HTTPException(410, "This invitation has expired. Ask your administrator to send a new one.")
    return u


@app.post("/api/invites/lookup")
def invite_lookup(body: InviteToken, request: Request, db: Session = Depends(get_db)):
    u = _invite_user(body, request, db)
    return {"username": u.username, "role": u.role, "expires": _aware(u.invite_expires).isoformat(),
            "reset": _is_reset(u)}


@app.post("/api/invites/accept")
def invite_accept(body: InviteAccept, request: Request, response: Response, db: Session = Depends(get_db)):
    u = _invite_user(body, request, db)
    sec.check_password_policy(body.password, u.username)
    u.password_hash = sec.hash_password(body.password)
    u.invite_token_hash = u.invite_expires = None
    u.must_change_password = False
    u.token_version += 1  # sign out any other sessions
    u.last_login = utcnow()
    db.commit()
    sec.throttle.success(f"invite|{client_ip(request)}")
    audit(db, u.username, "invite_accepted", "", client_ip(request))
    sec.set_session_cookie(response, sec.create_session_token(u), request)
    return user_out(u)


def _active_admins(db) -> int:
    return len(list(db.scalars(select(User).where(User.role == "admin", User.is_active.is_(True)))))


@app.patch("/api/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, request: Request,
                admin: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    changes = []
    if body.username and body.username != u.username:
        if db.scalar(select(User).where(User.username == body.username, User.id != u.id)):
            raise HTTPException(409, "Username already exists")
        changes.append(f"renamed {u.username}→{body.username}")
        u.username = body.username
    if body.email is not None and (_clean_email(body.email) or None) != u.email:
        u.email = _clean_email(body.email)
        changes.append(f"email {u.email or 'removed'}")
    demoting = (body.role and body.role != "admin") or body.is_active is False
    if u.role == "admin" and u.is_active and demoting and _active_admins(db) <= 1:
        raise HTTPException(400, "Cannot remove the last active admin")
    if body.role and body.role != u.role:
        changes.append(f"role {u.role}→{body.role}")
        u.role = body.role
    if body.is_active is not None and body.is_active != u.is_active:
        u.is_active = body.is_active
        u.token_version += 1
        changes.append("enabled" if body.is_active else "disabled")
    if body.password:
        sec.check_password_policy(body.password, u.username)
        u.password_hash = sec.hash_password(body.password)
        u.token_version += 1
        u.must_change_password = True if body.must_change_password is None else body.must_change_password
        changes.append("password reset")
    elif body.must_change_password is not None:
        u.must_change_password = body.must_change_password
    db.commit()
    audit(db, admin.username, "user_updated", f"{u.username}: {', '.join(changes) or 'no change'}", client_ip(request))
    return user_out(u)


@app.delete("/api/users/{user_id}")
def delete_user(user_id: int, request: Request, admin: User = Depends(sec.require_role("admin")),
                db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if u.id == admin.id:
        raise HTTPException(400, "You cannot delete yourself")
    if u.role == "admin" and u.is_active and _active_admins(db) <= 1:
        raise HTTPException(400, "Cannot delete the last active admin")
    db.delete(u)
    db.commit()
    audit(db, admin.username, "user_deleted", u.username, client_ip(request))
    return {"ok": True}


@app.get("/api/audit")
def audit_log(limit: int = 200, _: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 1000)))
    return [{"ts": r.ts.isoformat(), "username": r.username, "action": r.action, "detail": r.detail, "ip": r.ip}
            for r in rows]


# ------------------------------------------------------------------ clusters
class ClusterIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    seed: str = Field(min_length=3, max_length=300, description="host:port of any node")
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=512)  # required on create
    tls_enabled: bool = False
    tls_verify: bool = True
    tls_ca_cert: str | None = None
    tls_client_cert: str | None = None
    tls_client_key: str | None = None
    address_map: str | None = None
    environment: Literal["production", "test", "development"] | None = None


def _split_seed(seed: str) -> tuple[str, int]:
    seed = seed.strip()
    if seed.startswith("rediss://") or seed.startswith("redis://"):
        seed = seed.split("://", 1)[1].split("@")[-1].rstrip("/")
    host, _, port = seed.rpartition(":")
    if not host:
        host, port = seed, "6379"
    host = host.strip("[]")
    if not port.isdigit() or not (0 < int(port) < 65536):
        raise HTTPException(400, "Seed must be host:port")
    return host, int(port)


def cluster_out(c: Cluster) -> dict:
    return {"id": c.id, "name": c.name, "seed": f"{c.seed_host}:{c.seed_port}", "username": c.username,
            "tls_enabled": c.tls_enabled, "tls_verify": c.tls_verify, "has_ca_cert": bool(c.tls_ca_cert),
            "has_client_cert": bool(c.tls_client_cert), "address_map": c.address_map or "",
            "environment": c.environment,
            "poll_interval": c.poll_interval or settings.POLL_INTERVAL,
            "known_nodes": [f"{n.host}:{n.port}" for n in c.nodes],
            "created_at": c.created_at.isoformat() if c.created_at else None, "created_by": c.created_by}


def _cfg_from_body(body: ClusterIn, existing: Cluster | None = None) -> ConnConfig:
    host, port = _split_seed(body.seed)
    password = body.password if body.password else (sec.decrypt(existing.password_enc) if existing else None)
    if not password:
        raise HTTPException(400, "Password is required")
    return ConnConfig(
        cluster_id=existing.id if existing else 0, name=body.name, seed_host=host, seed_port=port,
        password=password, username=body.username or None, tls_enabled=body.tls_enabled,
        tls_verify=body.tls_verify,
        tls_ca_cert=body.tls_ca_cert if body.tls_ca_cert else (existing.tls_ca_cert if existing else None),
        tls_client_cert=body.tls_client_cert if body.tls_client_cert else (existing.tls_client_cert if existing else None),
        tls_client_key=body.tls_client_key if body.tls_client_key else (
            sec.decrypt(existing.tls_client_key_enc) if existing else None),
        address_map=parse_address_map(body.address_map),
    )


# Production, then test, then development, then unset; by name (ignoring case) within each
CLUSTER_ORDER = (case({"production": 0, "test": 1, "development": 2}, value=Cluster.environment, else_=3),
                 func.lower(Cluster.name), Cluster.name)


@app.get("/api/clusters")
def list_clusters(_: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    out = []
    for c in db.scalars(select(Cluster).order_by(*CLUSTER_ORDER)):
        mon = manager.get(c.id)
        out.append({**cluster_out(c), "summary": mon.summary() if mon else None})
    return out


@app.post("/api/clusters/test")
async def test_cluster(body: ClusterIn, _: User = Depends(sec.require_role("operator"))):
    cfg = _cfg_from_body(body)
    try:
        return await probe(cfg)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Discovery failed: {e}")


@app.post("/api/clusters", status_code=201)
async def create_cluster(body: ClusterIn, request: Request, user: User = Depends(sec.require_role("operator")),
                         db: Session = Depends(get_db)):
    if db.scalar(select(Cluster).where(Cluster.name == body.name)):
        raise HTTPException(409, "A cluster with that name already exists")
    cfg = _cfg_from_body(body)
    try:
        result = await probe(cfg)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Discovery failed: {e}")
    c = Cluster(name=body.name, seed_host=cfg.seed_host, seed_port=cfg.seed_port, username=cfg.username,
                password_enc=sec.encrypt(cfg.password), tls_enabled=cfg.tls_enabled, tls_verify=cfg.tls_verify,
                tls_ca_cert=cfg.tls_ca_cert, tls_client_cert=cfg.tls_client_cert,
                tls_client_key_enc=sec.encrypt(cfg.tls_client_key), address_map=body.address_map,
                environment=body.environment, created_by=user.username)
    db.add(c)
    db.commit()
    for n in result["nodes"]:
        h, _, p = n["addr"].rpartition(":")
        if p.isdigit() and int(p):
            db.add(ClusterNode(cluster_id=c.id, host=h, port=int(p)))
    db.commit()
    db.refresh(c)
    manager.set(cluster_to_cfg(c))
    audit(db, user.username, "cluster_added", f"{c.name} via {cfg.seed_host}:{cfg.seed_port}, "
          f"{len(result['nodes'])} nodes discovered", client_ip(request))
    return {**cluster_out(c), "discovered": result}


@app.put("/api/clusters/{cluster_id}")
async def update_cluster(cluster_id: int, body: ClusterIn, request: Request,
                         user: User = Depends(sec.require_role("operator")), db: Session = Depends(get_db)):
    c = db.get(Cluster, cluster_id)
    if not c:
        raise HTTPException(404, "Cluster not found")
    cfg = _cfg_from_body(body, c)
    try:
        await probe(cfg)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Discovery failed: {e}")
    c.name, c.seed_host, c.seed_port, c.username = body.name, cfg.seed_host, cfg.seed_port, cfg.username
    c.password_enc = sec.encrypt(cfg.password)
    c.tls_enabled, c.tls_verify = cfg.tls_enabled, cfg.tls_verify
    c.tls_ca_cert, c.tls_client_cert = cfg.tls_ca_cert, cfg.tls_client_cert
    c.tls_client_key_enc = sec.encrypt(cfg.tls_client_key)
    c.address_map = body.address_map
    c.environment = body.environment
    db.commit()
    db.refresh(c)
    manager.set(cluster_to_cfg(c))
    audit(db, user.username, "cluster_updated", c.name, client_ip(request))
    return cluster_out(c)


@app.delete("/api/clusters/{cluster_id}")
async def delete_cluster(cluster_id: int, request: Request, user: User = Depends(sec.require_role("operator")),
                         db: Session = Depends(get_db)):
    c = db.get(Cluster, cluster_id)
    if not c:
        raise HTTPException(404, "Cluster not found")
    name = c.name
    db.delete(c)
    db.commit()
    await manager.remove(cluster_id)
    audit(db, user.username, "cluster_removed", name, client_ip(request))
    return {"ok": True}


def _monitor(cluster_id: int):
    mon = manager.get(cluster_id)
    if not mon:
        raise HTTPException(404, "Cluster not found")
    return mon


@app.get("/api/clusters/{cluster_id}/state")
def cluster_state(cluster_id: int, _: User = Depends(sec.current_user)):
    mon = _monitor(cluster_id)
    return {"summary": mon.summary(), "state": mon.state}


@app.get("/api/clusters/{cluster_id}/history")
def cluster_history(cluster_id: int, node: str | None = None, _: User = Depends(sec.current_user)):
    return _monitor(cluster_id).history_payload(node)


@app.get("/api/history")
def all_history(_: User = Depends(sec.current_user)):
    """Recent totals of every cluster, for the charts on the overview."""
    return {"fields": ["ts", *HISTORY_FIELDS],
            "clusters": {cid: list(m.cluster_history) for cid, m in manager.monitors.items()}}


@app.get("/api/clusters/{cluster_id}/nodes/{node_id}")
async def node_details(cluster_id: int, node_id: str, _: User = Depends(sec.current_user)):
    try:
        return await _monitor(cluster_id).node_details(node_id)
    except ValueError as e:
        raise HTTPException(404, str(e))


class FailoverIn(BaseModel):
    mode: str = Field(default="", pattern="^(|force|takeover)$")


@app.post("/api/clusters/{cluster_id}/nodes/{node_id}/failover")
async def failover(cluster_id: int, node_id: str, body: FailoverIn, request: Request,
                   user: User = Depends(sec.require_role("operator")), db: Session = Depends(get_db)):
    mon = _monitor(cluster_id)
    node = mon.find_node(node_id)
    addr = node["addr"] if node else node_id
    try:
        result = await mon.failover(node_id, body.mode)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        audit(db, user.username, "failover_failed", f"{mon.cfg.name}: {addr} ({body.mode or 'graceful'}): {e}",
              client_ip(request))
        raise HTTPException(502, f"Failover failed: {e}")
    audit(db, user.username, "failover", f"{mon.cfg.name}: {addr} ({body.mode or 'graceful'}): {result['message']}",
          client_ip(request))
    return result


class KeepCopyIn(BaseModel):
    slot: int
    key_b64: str = Field(max_length=4096)
    addr: str = Field(max_length=300)


class OpenSlotsFixIn(BaseModel):
    slots: list[int] | None = None  # default: every stuck slot that is safe to clear
    keep: list[KeepCopyIn] = []     # for stray keys whose copies differ: whose copy to keep


@app.get("/api/clusters/{cluster_id}/open-slots")
async def open_slots_plan(cluster_id: int, _: User = Depends(sec.require_role("operator"))):
    """Stuck (importing/migrating) slots, where their keys are, and what clearing them would do."""
    return {"slots": public(await _monitor(cluster_id).plan_open_slots())}


@app.post("/api/clusters/{cluster_id}/open-slots/fix")
async def open_slots_fix(cluster_id: int, body: OpenSlotsFixIn, request: Request,
                         user: User = Depends(sec.require_role("operator")), db: Session = Depends(get_db)):
    mon = _monitor(cluster_id)
    result = public(await mon.fix_open_slots(body.slots, {(k.slot, k.key_b64): k.addr for k in body.keep}))
    done = [str(r["slot"]) + "".join(f"; key {k['key'][:80]}: kept {k['kept']}, {k['message']}" for k in r["keys"])
            for r in result["results"] if r["ok"]]
    skipped = [f"{r['slot']} ({r['message']})" for r in result["results"] if not r["ok"]]
    audit(db, user.username, "open_slots_cleared",
          f"{mon.cfg.name}: cleared {', '.join(done) or 'none'}" + (f"; not cleared: {'; '.join(skipped)}" if skipped else ""),
          client_ip(request))
    return result


# ------------------------------------------------------------------ CLI console and data explorer
def _feature_role(setting: str, name: str):
    """Dependency: the user must hold the role named by a CONSOLE_ROLE / EXPLORER_ROLE setting."""
    def dep(user: User = Depends(sec.current_user)) -> User:
        role = getattr(settings, setting)
        if role == "off":
            raise HTTPException(403, f"The {name} is disabled on this server")
        if role not in sec.ROLES or sec.ROLES.index(user.role) < sec.ROLES.index(role):
            raise HTTPException(403, f"The {name} requires the {role} role")
        return user
    return dep


class ConsoleIn(BaseModel):
    command: str = Field(min_length=1, max_length=64 * 1024)
    target: str = Field(default="auto", max_length=64)
    confirm: bool = False


def _redis_error(e: Exception) -> HTTPException:
    if isinstance(e, data_tools.CommandRefused):
        return HTTPException(409 if e.needs_confirm else 400, str(e))
    return HTTPException(502, f"Redis error: {e}")


@app.post("/api/clusters/{cluster_id}/console")
async def console(cluster_id: int, body: ConsoleIn, request: Request,
                  user: User = Depends(_feature_role("CONSOLE_ROLE", "console")), db: Session = Depends(get_db)):
    mon = _monitor(cluster_id)
    try:
        args = data_tools.parse_command(body.command)
        result = await data_tools.run_cli(mon, body.command, body.target,
                                          allow_dangerous=user.role == "admin", confirmed=body.confirm)
    except (data_tools.CommandRefused, data_tools.RedisError, OSError) as e:
        if isinstance(e, data_tools.CommandRefused) and not e.needs_confirm and "args" in locals():
            audit(db, user.username, "console_refused", f"{mon.cfg.name}: {data_tools.audit_summary(args)}",
                  client_ip(request))
        raise _redis_error(e)
    audit(db, user.username, "console" if result["kind"] == "ok" else "console_dangerous",
          f"{mon.cfg.name} [{body.target}]: {data_tools.audit_summary(args)}", client_ip(request))
    return result


@app.get("/api/clusters/{cluster_id}/keys")
async def explore_keys(cluster_id: int, pattern: str = "*", cursor: str | None = None, count: int = 100,
                       type: str | None = None,  # noqa: A002 - query parameter name
                       _: User = Depends(_feature_role("EXPLORER_ROLE", "data explorer"))):
    mon = _monitor(cluster_id)
    try:
        return await data_tools.scan_keys(mon, pattern[:1024], cursor, count, type or None)
    except (data_tools.CommandRefused, data_tools.RedisError, OSError) as e:
        raise _redis_error(e)


@app.get("/api/clusters/{cluster_id}/keys/{key_ref}")
async def explore_key(cluster_id: int, key_ref: str, request: Request,
                      user: User = Depends(_feature_role("EXPLORER_ROLE", "data explorer")),
                      db: Session = Depends(get_db)):
    mon = _monitor(cluster_id)
    try:
        out = await data_tools.get_key(mon, key_ref)
    except (data_tools.CommandRefused, data_tools.RedisError, OSError) as e:
        raise _redis_error(e)
    audit(db, user.username, "key_viewed", f"{mon.cfg.name}: {out['key']['text'][:200]}", client_ip(request))
    return out


@app.delete("/api/clusters/{cluster_id}/keys/{key_ref}")
async def explore_delete_key(cluster_id: int, key_ref: str, request: Request,
                             user: User = Depends(sec.require_role("operator")), db: Session = Depends(get_db)):
    mon = _monitor(cluster_id)
    try:
        deleted = await data_tools.delete_key(mon, key_ref)
    except (data_tools.CommandRefused, data_tools.RedisError, OSError) as e:
        raise _redis_error(e)
    key = data_tools.decode_key(key_ref)
    audit(db, user.username, "key_deleted", f"{mon.cfg.name}: {data_tools._bytes_to_text(key)[:200]}",
          client_ip(request))
    return {"deleted": deleted}


# ------------------------------------------------------------------ admin: settings
POLL_MIN, POLL_MAX = 1, 300


class PollIntervalIn(BaseModel):
    seconds: int = Field(ge=POLL_MIN, le=POLL_MAX)


def _poll_default() -> int:
    return max(POLL_MIN, min(POLL_MAX, round(settings.POLL_INTERVAL)))


@app.get("/api/admin/settings")
def settings_get(_: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    return {"poll": {"default": _poll_default(), "min": POLL_MIN, "max": POLL_MAX,
                     "clusters": [{"id": c.id, "name": c.name, "environment": c.environment,
                                   "seconds": c.poll_interval or _poll_default(),
                                   "custom": c.poll_interval is not None}
                                  for c in db.scalars(select(Cluster).order_by(*CLUSTER_ORDER))]}}


@app.put("/api/admin/settings/poll/{cluster_id}")
def poll_interval_put(cluster_id: int, body: PollIntervalIn, request: Request,
                      user: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    c = db.get(Cluster, cluster_id)
    if not c:
        raise HTTPException(404, "Cluster not found")
    before = c.poll_interval or _poll_default()
    # The default is stored as "no value", so the cluster follows POLL_INTERVAL if that changes.
    c.poll_interval = None if body.seconds == _poll_default() else body.seconds
    db.commit()
    manager.set_poll_interval(c.id, c.poll_interval)
    if before != body.seconds:
        audit(db, user.username, "poll_interval_changed", f"{c.name}: every {before} s -> every {body.seconds} s",
              client_ip(request))
    return {"id": c.id, "seconds": body.seconds, "custom": c.poll_interval is not None}


# ------------------------------------------------------------------ email delivery (SMTP)
class EmailSettingsIn(BaseModel):
    enabled: bool = False
    host: str = Field(default="", max_length=255)
    port: int = Field(default=587, ge=1, le=65535)
    security: str = Field(default="starttls", pattern="^(starttls|tls|none)$")
    verify_tls: bool = True
    username: str = Field(default="", max_length=255)
    password: str | None = Field(default=None, max_length=1024)  # None keeps the stored one
    from_address: str = Field(default="", max_length=254)
    from_name: str = Field(default="Redis Cluster Manager", max_length=128)
    base_url: str = Field(default="", max_length=512)
    invite_hours: int = Field(default=72, ge=1, le=720)


class EmailTestIn(BaseModel):
    to: str = Field(min_length=3, max_length=254)


@app.get("/api/admin/email")
def email_settings_get(_: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    return mailer.public_view(mailer.load(db))


@app.put("/api/admin/email")
def email_settings_put(body: EmailSettingsIn, request: Request, user: User = Depends(sec.require_role("admin")),
                       db: Session = Depends(get_db)):
    data = body.model_dump()
    data["host"] = data["host"].strip()
    if data["from_address"]:
        data["from_address"] = _clean_email(data["from_address"])
    try:
        cfg = mailer.save(db, data, user.username)
    except mailer.MailError as e:
        raise HTTPException(400, str(e))
    audit(db, user.username, "email_settings_changed",
          f"{'enabled' if cfg['enabled'] else 'disabled'}, {cfg['host']}:{cfg['port']} ({cfg['security']})"
          + (", password changed" if body.password is not None else ""), client_ip(request))
    return mailer.public_view(cfg)


@app.post("/api/admin/email/test")
async def email_test(body: EmailTestIn, request: Request, user: User = Depends(sec.require_role("admin")),
                     db: Session = Depends(get_db)):
    to = _clean_email(body.to)
    subject, text, html_body = mailer.test_message(user.username)
    try:
        await mailer.send(mailer.load(db), to, subject, text, html_body)
    except mailer.MailError as e:
        audit(db, user.username, "email_test_failed", f"to {to}: {e}", client_ip(request))
        raise HTTPException(502, str(e))
    audit(db, user.username, "email_test", f"to {to}", client_ip(request))
    return {"ok": True}


# ------------------------------------------------------------------ web UI certificate (HTTPS)
class CertIn(BaseModel):
    cert_pem: str = Field(default="", max_length=webtls.MAX_PEM)
    key_pem: str = Field(default="", max_length=webtls.MAX_PEM)
    passphrase: str | None = Field(default=None, max_length=1024)
    pkcs12_b64: str | None = Field(default=None, max_length=webtls.MAX_PEM * 2)
    check_only: bool = False


class SelfSignedIn(BaseModel):
    names: list[str] = Field(min_length=1, max_length=20)
    days: int = Field(default=365, ge=1, le=825)


class RedirectIn(BaseModel):
    redirect_http: bool


def _cert_status(db) -> dict:
    stored = webtls.load(db)
    return {"installed": bool(stored), "info": stored["info"] if stored else None,
            "source": stored.get("source") if stored else None,
            "redirect_http": bool(stored and stored.get("redirect_http")),
            "cert_pem": stored["cert_pem"] if stored else None, "runtime": webtls.runtime.status()}


async def _install(db, request: Request, user: User, cert_pem: str, key_pem: str, info: dict, source: str) -> dict:
    previous = webtls.load(db)
    keep_redirect = bool(previous and previous.get("redirect_http"))  # replacing keeps the redirect choice
    webtls.save(db, cert_pem, key_pem, info, source, user.username, keep_redirect)
    try:
        await webtls.apply(webtls.load(db))
    except webtls.CertError as e:  # e.g. the HTTPS port is in use: put things back as they were
        if previous:
            webtls.save(db, previous["cert_pem"], previous["key_pem"], previous["info"], previous.get("source", ""),
                        user.username, previous.get("redirect_http", False))
        else:
            webtls.delete(db, user.username)
        raise HTTPException(400, str(e))
    audit(db, user.username, "certificate_installed",
          f"{source}: {info['subject']} (expires {info['not_after'][:10]}, sha256 {info['sha256'][:16]}…)",
          client_ip(request))
    return _cert_status(db)


@app.get("/api/admin/certificate")
def certificate_get(_: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    return _cert_status(db)


@app.put("/api/admin/certificate")
async def certificate_put(body: CertIn, request: Request, user: User = Depends(sec.require_role("admin")),
                          db: Session = Depends(get_db)):
    try:
        if body.pkcs12_b64:
            import base64
            try:
                data = base64.b64decode(body.pkcs12_b64, validate=True)
            except ValueError:
                raise webtls.CertError("Invalid file data") from None
            cert_pem, key_pem, info = webtls.from_pkcs12(data, body.passphrase)
            source = "PKCS#12 upload"
        else:
            cert_pem, key_pem, info = webtls.validate(body.cert_pem, body.key_pem, body.passphrase)
            source = "PEM"
    except webtls.CertError as e:
        raise HTTPException(400, str(e))
    if body.check_only:
        return {"valid": True, "info": info}
    return await _install(db, request, user, cert_pem, key_pem, info, source)


@app.post("/api/admin/certificate/self-signed")
async def certificate_self_signed(body: SelfSignedIn, request: Request,
                                  user: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    try:
        cert_pem, key_pem, info = webtls.generate_self_signed(body.names, body.days)
    except webtls.CertError as e:
        raise HTTPException(400, str(e))
    return await _install(db, request, user, cert_pem, key_pem, info, "Self-signed")


@app.patch("/api/admin/certificate")
async def certificate_redirect(body: RedirectIn, request: Request, user: User = Depends(sec.require_role("admin")),
                               db: Session = Depends(get_db)):
    if body.redirect_http and request.url.scheme != "https":
        raise HTTPException(400, "Open this page over HTTPS first: that proves the HTTPS address works "
                                 "before plain HTTP is redirected to it.")
    if body.redirect_http and not webtls.runtime.https_running:
        raise HTTPException(400, "HTTPS is not running")
    try:
        webtls.set_redirect(db, body.redirect_http, user.username)
    except webtls.CertError as e:
        raise HTTPException(400, str(e))
    webtls.runtime.redirect_http = body.redirect_http
    audit(db, user.username, "https_redirect_" + ("on" if body.redirect_http else "off"), "", client_ip(request))
    return _cert_status(db)


@app.delete("/api/admin/certificate")
async def certificate_delete(request: Request, user: User = Depends(sec.require_role("admin")),
                             db: Session = Depends(get_db)):
    old = webtls.load(db)
    webtls.delete(db, user.username)
    await webtls.apply(None)
    if old:
        audit(db, user.username, "certificate_removed", old["info"]["subject"], client_ip(request))
    return _cert_status(db)


# ------------------------------------------------------------------ node configuration
class ConfigSetIn(BaseModel):
    node: str = Field(min_length=1, max_length=64)  # node id, "masters" or "all"
    name: str = Field(min_length=1, max_length=128)
    value: str = Field(max_length=4096)


class ConfigRewriteIn(BaseModel):
    node: str = Field(min_length=1, max_length=64)


@app.get("/api/clusters/{cluster_id}/config")
async def node_config_get(cluster_id: int, node: str, _: User = Depends(sec.current_user)):
    try:
        return await node_config.get_config(_monitor(cluster_id), node)
    except node_config.ConfigError as e:
        raise HTTPException(400, str(e))


@app.post("/api/clusters/{cluster_id}/config")
async def node_config_set(cluster_id: int, body: ConfigSetIn, request: Request,
                          user: User = Depends(_feature_role("CONFIG_EDIT_ROLE", "configuration editor")),
                          db: Session = Depends(get_db)):
    mon = _monitor(cluster_id)
    try:
        result = await node_config.set_config(mon, body.node, body.name.strip().lower(), body.value)
    except node_config.ConfigError as e:
        raise HTTPException(400, str(e))
    for r in result["results"]:
        if r["ok"]:
            audit(db, user.username, "config_set",
                  f"{mon.cfg.name} {r['node']}: {result['name']} {r['old']!r} -> {r['new']!r}", client_ip(request))
        else:
            audit(db, user.username, "config_set_failed",
                  f"{mon.cfg.name} {r['node']}: {result['name']}: {r['error']}", client_ip(request))
    return result


@app.post("/api/clusters/{cluster_id}/config/rewrite")
async def node_config_rewrite(cluster_id: int, body: ConfigRewriteIn, request: Request,
                              user: User = Depends(_feature_role("CONFIG_EDIT_ROLE", "configuration editor")),
                              db: Session = Depends(get_db)):
    mon = _monitor(cluster_id)
    try:
        result = await node_config.rewrite_config(mon, body.node)
    except node_config.ConfigError as e:
        raise HTTPException(400, str(e))
    for r in result["results"]:
        audit(db, user.username, "config_rewrite" if r["ok"] else "config_rewrite_failed",
              f"{mon.cfg.name} {r['node']}" + ("" if r["ok"] else f": {r['error']}"), client_ip(request))
    return result


# ------------------------------------------------------------------ live stream (SSE)
@app.get("/api/stream")
async def stream(request: Request, cluster: int | None = None, db: Session = Depends(get_db)):
    user = sec.user_from_token(request.cookies.get(sec.COOKIE_NAME), db)
    if not user:
        raise HTTPException(401, "Not authenticated")
    if user.must_change_password:
        raise HTTPException(403, "You must change your password before continuing")
    user_id, version = user.id, user.token_version
    db.close()

    def ping(checks):
        # Clusters can be polled as rarely as every 300 s, so the page learns the stream is
        # alive from these, not from new data.
        return "event: ping\ndata: {}\n\n" if checks % 4 == 0 else ": keepalive\n\n"

    async def gen():
        last = None
        checks = 0
        while not await request.is_disconnected():
            checks += 1
            if checks % 15 == 0:  # re-validate the session periodically
                with db_session() as s:
                    u = s.get(User, user_id)
                    if not u or not u.is_active or u.token_version != version:
                        yield "event: logout\ndata: {}\n\n"
                        return
            if cluster is not None:
                mon = manager.get(cluster)
                if not mon:
                    yield "event: gone\ndata: {}\n\n"
                    return
                stamp = mon.state.get("updated")
                if stamp != last:
                    last = stamp
                    payload = {"summary": mon.summary(), "state": mon.state}
                    yield f"data: {json.dumps(payload, default=str)}\n\n"
                else:
                    yield ping(checks)
            else:
                stamp = tuple(m.state.get("updated") for m in manager.monitors.values())
                if stamp != last:
                    last = stamp
                    payload = {"clusters": [m.summary() for m in manager.monitors.values()]}
                    yield f"data: {json.dumps(payload, default=str)}\n\n"
                else:
                    yield ping(checks)
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": __version__, "time": datetime.now(timezone.utc).isoformat()}


# ------------------------------------------------------------------ static SPA
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/{path:path}")
def spa(path: str):
    if path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    return HTMLResponse(_index_html(), headers={"Cache-Control": "no-cache"})


@lru_cache(maxsize=1)
def _index_html() -> str:
    """index.html with ?v=<content hash> on every /static asset, so browsers never run stale code."""
    def stamp(m: re.Match) -> str:
        f = STATIC / m.group(2)
        digest = hashlib.sha256(f.read_bytes()).hexdigest()[:12] if f.is_file() else __version__
        return f'{m.group(1)}/static/{m.group(2)}?v={digest}"'
    return re.sub(r'((?:src|href)=")/static/([^"?]+)"', stamp, (STATIC / "index.html").read_text(encoding="utf-8"))
