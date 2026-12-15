"""FastAPI application: REST API, live event stream and static SPA."""
import asyncio
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import __version__
from . import security as sec
from .config import settings
from .db import AuditLog, Cluster, ClusterNode, User, audit, backend_name, db_session, get_db, init_db, utcnow
from .redis_monitor import ConnConfig, manager, parse_address_map, probe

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


def bootstrap_admin():
    with db_session() as db:
        if db.scalar(select(User).limit(1)):
            return
        pw = settings.ADMIN_PASSWORD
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
    log.info("Redis Cluster Manager %s started (database: %s)", __version__, backend_name())
    yield
    await manager.stop()


app = FastAPI(title="Redis Cluster Manager", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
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


def user_out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "role": u.role, "theme": u.theme,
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
    sec.set_session_cookie(response, sec.create_session_token(user))
    return user_out(user)


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(sec.COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/me")
def me(user: User = Depends(sec.current_user)):
    return {**user_out(user), "db_backend": backend_name(), "version": __version__}


class MeUpdate(BaseModel):
    theme: str | None = Field(default=None, pattern="^(light|dark|system)$")


@app.patch("/api/me")
def update_me(body: MeUpdate, user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    if body.theme:
        u.theme = body.theme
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
    sec.set_session_cookie(response, sec.create_session_token(u))
    return {"ok": True}


# ------------------------------------------------------------------ users (admin)
class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(max_length=256)
    role: str = Field(default="viewer", pattern="^(viewer|operator|admin)$")
    must_change_password: bool = True


class UserUpdate(BaseModel):
    role: str | None = Field(default=None, pattern="^(viewer|operator|admin)$")
    is_active: bool | None = None
    password: str | None = Field(default=None, max_length=256)
    must_change_password: bool | None = None


@app.get("/api/users")
def list_users(_: User = Depends(sec.require_role("admin")), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@app.post("/api/users", status_code=201)
def create_user(body: UserIn, request: Request, admin: User = Depends(sec.require_role("admin")),
                db: Session = Depends(get_db)):
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(409, "Username already exists")
    sec.check_password_policy(body.password, body.username)
    u = User(username=body.username, password_hash=sec.hash_password(body.password), role=body.role,
             must_change_password=body.must_change_password)
    db.add(u)
    db.commit()
    audit(db, admin.username, "user_created", f"{u.username} ({u.role})", client_ip(request))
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


@app.get("/api/clusters")
def list_clusters(_: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    out = []
    for c in db.scalars(select(Cluster).order_by(Cluster.name)):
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
                created_by=user.username)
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
                    yield ": keepalive\n\n"
            else:
                stamp = tuple(m.state.get("updated") for m in manager.monitors.values())
                if stamp != last:
                    last = stamp
                    payload = {"clusters": [m.summary() for m in manager.monitors.values()]}
                    yield f"data: {json.dumps(payload, default=str)}\n\n"
                else:
                    yield ": keepalive\n\n"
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
    return FileResponse(STATIC / "index.html")
