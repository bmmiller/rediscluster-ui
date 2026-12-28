"""API tests for cluster CRUD, discovery, state, history and failover (Redis is faked)."""
import pytest

from app import main
from app.db import Cluster, ClusterNode, SessionLocal
from app.redis_monitor import ClusterMonitor, ConnConfig, manager

from .conftest import login, make_user
from .fake_cluster import FakeCluster

PW = "Cluster-Pass-1!"


@pytest.fixture
def fake(monkeypatch):
    """Route every Redis connection made by the app to an in-memory cluster."""
    cluster = FakeCluster()
    monkeypatch.setattr(ClusterMonitor, "client", lambda self, h, p: cluster.client(h, p))
    monkeypatch.setattr(ClusterMonitor, "raw_client", lambda self, h, p: cluster.raw_client(h, p))
    return cluster


@pytest.fixture
def no_background(monkeypatch):
    """Don't start background refresh tasks from manager.set(); tests refresh explicitly."""
    def set_(cfg):
        manager.monitors[cfg.cluster_id] = ClusterMonitor(cfg)
    monkeypatch.setattr(manager, "set", set_)


def add_cluster(c, name="prod", seed="10.0.0.11:6379", **extra):
    return c.post("/api/clusters", json={"name": name, "seed": seed, "password": PW, **extra})


def test_test_connection_discovers_all_nodes_from_one_seed(admin, fake):
    r = admin.post("/api/clusters/test", json={"name": "x", "seed": "10.0.0.15:6379", "password": PW})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cluster_state"] == "ok"
    assert len(body["nodes"]) == 6
    assert sorted(n["role"] for n in body["nodes"]) == ["master"] * 3 + ["replica"] * 3
    assert all(n["reachable"] and n["version"] == "7.4.1" for n in body["nodes"])


def test_test_connection_reports_unreachable_seed(admin, fake):
    fake.by_addr("10.0.0.11:6379")["down"] = True
    r = admin.post("/api/clusters/test", json={"name": "x", "seed": "10.0.0.11:6379", "password": PW})
    assert r.status_code == 400
    assert "No reachable node" in r.json()["detail"]


def test_create_cluster_persists_encrypted_password_and_nodes(admin, fake, no_background):
    r = add_cluster(admin, tls_enabled=True, tls_verify=False, tls_client_cert="CERT",
                    tls_client_key="-----BEGIN PRIVATE KEY-----secret")
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["seed"] == "10.0.0.11:6379" and out["tls_enabled"] and not out["tls_verify"]
    assert len(out["discovered"]["nodes"]) == 6
    assert "password" not in out and "password_enc" not in out
    s = SessionLocal()
    try:
        c = s.get(Cluster, out["id"])
        assert PW not in c.password_enc
        assert "secret" not in c.tls_client_key_enc
        assert main.sec.decrypt(c.password_enc) == PW
        nodes = s.query(ClusterNode).filter_by(cluster_id=c.id).all()
        assert len(nodes) == 6
        assert c.created_by == "admin"
    finally:
        s.close()
    assert out["id"] in manager.monitors
    assert manager.monitors[out["id"]].cfg.password == PW


@pytest.mark.parametrize("seed,expected", [
    ("10.0.0.11:6379", ("10.0.0.11", 6379)),
    ("10.0.0.11", ("10.0.0.11", 6379)),
    ("redis://:pw@10.0.0.11:6379/", ("10.0.0.11", 6379)),
    ("rediss://10.0.0.11:7000", ("10.0.0.11", 7000)),
    ("[::1]:7001", ("::1", 7001)),
])
def test_seed_parsing(seed, expected):
    assert main._split_seed(seed) == expected


@pytest.mark.parametrize("seed", ["host:notaport", "host:0", "host:70000"])
def test_bad_seed_rejected(admin, seed):
    r = admin.post("/api/clusters/test", json={"name": "x", "seed": seed, "password": PW})
    assert r.status_code == 400


def test_create_requires_password_and_unique_name(admin, fake, no_background):
    r = admin.post("/api/clusters", json={"name": "a", "seed": "10.0.0.11:6379"})
    assert r.status_code == 400 and "Password is required" in r.json()["detail"]
    assert add_cluster(admin, name="dup").status_code == 201
    assert add_cluster(admin, name="dup").status_code == 409


def test_create_fails_cleanly_when_discovery_fails(admin, fake, no_background):
    for n in fake.nodes:
        n["down"] = True
    r = add_cluster(admin)
    assert r.status_code == 400
    assert admin.get("/api/clusters").json() == []


def test_update_keeps_stored_password_when_blank(admin, fake, no_background):
    cid = add_cluster(admin).json()["id"]
    r = admin.put(f"/api/clusters/{cid}", json={"name": "renamed", "seed": "10.0.0.12:6379", "password": None})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "renamed" and r.json()["seed"] == "10.0.0.12:6379"
    assert manager.monitors[cid].cfg.password == PW
    r = admin.put(f"/api/clusters/{cid}", json={"name": "renamed", "seed": "10.0.0.12:6379", "password": "New-Pass-2!"})
    assert manager.monitors[cid].cfg.password == "New-Pass-2!"
    assert admin.put("/api/clusters/999", json={"name": "x", "seed": "a:1", "password": "p"}).status_code == 404


def test_delete_cluster_cascades_nodes(admin, fake, no_background):
    cid = add_cluster(admin).json()["id"]
    assert admin.delete(f"/api/clusters/{cid}").status_code == 200
    assert cid not in manager.monitors
    s = SessionLocal()
    try:
        assert s.query(ClusterNode).count() == 0
    finally:
        s.close()
    assert admin.delete(f"/api/clusters/{cid}").status_code == 404


def test_list_state_history_and_node_endpoints(admin, fake, no_background):
    import asyncio
    cid = add_cluster(admin).json()["id"]
    mon = manager.monitors[cid]
    asyncio.run(mon.refresh())
    asyncio.run(mon.refresh())

    lst = admin.get("/api/clusters").json()
    assert lst[0]["summary"]["health"] == "ok"
    assert lst[0]["summary"]["node_count"] == 6
    nodes = lst[0]["summary"]["nodes"]  # each master, then its replicas
    assert [n["role"] for n in nodes] == ["master", "replica"] * 3
    assert all(n["reachable"] and n["used_memory"] and n["addr"] for n in nodes)

    st = admin.get(f"/api/clusters/{cid}/state").json()
    assert st["state"]["slots_covered"] == 16384
    assert len(st["state"]["shards"]) == 3

    hist = admin.get(f"/api/clusters/{cid}/history").json()
    # >= 2: the app's background poller may add a row between the manual refreshes
    assert hist["fields"][0] == "ts" and len(hist["rows"]) >= 2
    assert len(hist["nodes"]) == 6
    every = admin.get("/api/history").json()
    assert every["fields"] == hist["fields"] and len(every["clusters"][str(cid)]) >= 2
    node_id = st["state"]["nodes"][0]["id"]
    assert len(admin.get(f"/api/clusters/{cid}/history?node={node_id}").json()["rows"]) >= 2
    assert admin.get(f"/api/clusters/{cid}/nodes/unknown").status_code == 404
    assert admin.get("/api/clusters/999/state").status_code == 404


def test_failover_endpoint_promotes_replica_and_audits(admin, fake, no_background):
    import asyncio
    make_user(admin, "op", role="operator")
    cid = add_cluster(admin).json()["id"]
    mon = manager.monitors[cid]
    asyncio.run(mon.refresh())
    replica = fake.by_addr("10.0.0.14:6379")
    login(admin, "op", "Str0ng-Password!")

    r = admin.post(f"/api/clusters/{cid}/nodes/{replica['id']}/failover", json={"mode": ""})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "message": "10.0.0.14:6379 promoted to master"}
    assert fake.failover_calls == [("10.0.0.14:6379", "")]
    assert replica["role"] == "master"

    login(admin)
    entry = admin.get("/api/audit").json()[1]
    assert entry["action"] == "failover" and entry["username"] == "op"
    assert "10.0.0.14:6379 (graceful)" in entry["detail"]


def test_failover_endpoint_rejects_master_and_bad_mode(admin, fake, no_background):
    import asyncio
    cid = add_cluster(admin).json()["id"]
    asyncio.run(manager.monitors[cid].refresh())
    master = fake.by_addr("10.0.0.11:6379")
    r = admin.post(f"/api/clusters/{cid}/nodes/{master['id']}/failover", json={"mode": ""})
    assert r.status_code == 400 and "not a replica" in r.json()["detail"]
    r = admin.post(f"/api/clusters/{cid}/nodes/{master['id']}/failover", json={"mode": "nuke"})
    assert r.status_code == 422
    r = admin.post(f"/api/clusters/{cid}/nodes/nope/failover", json={"mode": ""})
    assert r.status_code == 400
    assert fake.failover_calls == []


def test_persist_topology_updates_known_nodes(admin, fake, no_background):
    cid = add_cluster(admin).json()["id"]
    main.persist_topology(cid, [("10.0.0.11", 6379, "a"), ("10.0.0.99", 6379, "z")])
    s = SessionLocal()
    try:
        rows = {(n.host, n.port): n.node_id for n in s.query(ClusterNode).filter_by(cluster_id=cid)}
    finally:
        s.close()
    assert rows == {("10.0.0.11", 6379): "a", ("10.0.0.99", 6379): "z"}


def test_clusters_reload_on_startup(fake, monkeypatch):
    """Clusters saved in SQLite are loaded into the monitor when the app starts."""
    from fastapi.testclient import TestClient
    s = SessionLocal()
    s.add(Cluster(name="saved", seed_host="10.0.0.11", seed_port=6379, password_enc=main.sec.encrypt(PW)))
    s.commit()
    s.close()
    loaded = []
    monkeypatch.setattr(manager, "set", lambda cfg: loaded.append(cfg))
    with TestClient(main.app):
        pass
    assert [c.name for c in loaded] == ["saved"]
    assert loaded[0].password == PW and isinstance(loaded[0], ConnConfig)


def test_cluster_environment_set_changed_and_validated(admin, fake, no_background):
    cid = add_cluster(admin, environment="production").json()["id"]
    assert admin.get("/api/clusters").json()[0]["environment"] == "production"
    body = {"name": "prod", "seed": "10.0.0.11:6379", "password": None}
    assert admin.put(f"/api/clusters/{cid}", json={**body, "environment": "test"}).json()["environment"] == "test"
    assert admin.put(f"/api/clusters/{cid}", json={**body, "environment": None}).json()["environment"] is None
    assert admin.put(f"/api/clusters/{cid}", json={**body, "environment": "staging"}).status_code == 422


def test_open_slots_api_needs_operator_and_is_audited(admin, fake, no_background):
    from fastapi.testclient import TestClient
    from .conftest import CSRF
    cid = add_cluster(admin).json()["id"]
    m0, m1 = fake.nodes[0], fake.nodes[1]
    m0["open_slots"] = [f"[6261-<-{m1['id']}]"]
    plan = admin.get(f"/api/clusters/{cid}/open-slots").json()["slots"]
    assert plan[0]["slot"] == 6261 and plan[0]["safe"]
    r = admin.post(f"/api/clusters/{cid}/open-slots/fix", json={})
    assert r.status_code == 200 and r.json()["results"][0]["ok"] and r.json()["remaining"] == 0
    assert any(a["action"] == "open_slots_cleared" and "cleared 6261" in a["detail"]
               for a in admin.get("/api/audit").json())
    # a stray copy that differs: keep it, via the API's keep list
    from .test_monitor import keys_in_slot
    [k] = keys_in_slot(12719, 1)
    fake.put("10.0.0.13:6379", k, "owner")
    fake.put("10.0.0.11:6379", k, "mine")
    fake.nodes[0]["open_slots"] = [f"[12719-<-{fake.nodes[2]['id']}]"]
    [p] = admin.get(f"/api/clusters/{cid}/open-slots").json()["slots"]
    s = p["strays"][0]
    assert s["status"] == "conflict" and "_dump" not in s["copies"][0]
    r = admin.post(f"/api/clusters/{cid}/open-slots/fix",
                   json={"keep": [{"slot": 12719, "key_b64": s["key_b64"], "addr": "10.0.0.11:6379"}]})
    assert r.json()["results"][0]["ok"] and fake.nodes[2]["data"][k.encode()]["v"] == b"mine"
    assert any(a["action"] == "open_slots_cleared" and f"key {k}: kept 10.0.0.11:6379" in a["detail"]
               for a in admin.get("/api/audit").json())

    make_user(admin, "viewer1", role="viewer")
    v = TestClient(main.app)
    v.headers.update(CSRF)
    login(v, "viewer1", "Str0ng-Password!")
    assert v.get(f"/api/clusters/{cid}/open-slots").status_code == 403
    assert v.post(f"/api/clusters/{cid}/open-slots/fix", json={}).status_code == 403


def test_clusters_listed_production_test_development_then_by_name(admin, fake, no_background):
    for name, env in [("b-dev", "development"), ("a-none", None), ("z-prod", "production"),
                      ("c-test", "test"), ("A-prod", "production"), ("b-test", "test")]:
        assert add_cluster(admin, name=name, environment=env).status_code == 201
    assert [c["name"] for c in admin.get("/api/clusters").json()] == \
        ["A-prod", "z-prod", "b-test", "c-test", "b-dev", "a-none"]


def test_poll_interval_per_cluster_is_admin_only_bounded_and_audited(client, admin, fake, no_background):
    a = add_cluster(admin, name="b-dev", environment="development").json()["id"]
    b = add_cluster(admin, name="a-prod", environment="production").json()["id"]
    poll = admin.get("/api/admin/settings").json()["poll"]
    assert (poll["default"], poll["min"], poll["max"]) == (1, 1, 300)  # tests run with POLL_INTERVAL=0.2
    assert [c["name"] for c in poll["clusters"]] == ["a-prod", "b-dev"]
    assert all(c["seconds"] == poll["default"] and not c["custom"] for c in poll["clusters"])

    for bad in (0, 301, -5):
        assert admin.put(f"/api/admin/settings/poll/{a}", json={"seconds": bad}).status_code == 422
    assert admin.put("/api/admin/settings/poll/9999", json={"seconds": 5}).status_code == 404

    r = admin.put(f"/api/admin/settings/poll/{a}", json={"seconds": 300})
    assert r.status_code == 200 and r.json() == {"id": a, "seconds": 300, "custom": True}
    assert manager.get(a).cfg.poll_interval == 300
    assert manager.get(b).cfg.poll_interval is None
    s = SessionLocal()
    try:
        assert s.get(Cluster, a).poll_interval == 300
    finally:
        s.close()
    clusters = {c["id"]: c for c in admin.get("/api/clusters").json()}
    assert clusters[a]["poll_interval"] == 300
    audit = admin.get("/api/audit").json()
    rows = audit["items"] if isinstance(audit, dict) else audit
    assert any(e["action"] == "poll_interval_changed" and "b-dev: every 1 s -> every 300 s" in e["detail"] for e in rows)

    # setting the default again stores "no value", so the cluster follows POLL_INTERVAL
    r = admin.put(f"/api/admin/settings/poll/{a}", json={"seconds": poll["default"]})
    assert r.json()["custom"] is False and manager.get(a).cfg.poll_interval is None

    make_user(admin, "op", role="operator")
    login(client, "op", "Str0ng-Password!")
    assert client.get("/api/admin/settings").status_code == 403
    assert client.put(f"/api/admin/settings/poll/{a}", json={"seconds": 5}).status_code == 403

