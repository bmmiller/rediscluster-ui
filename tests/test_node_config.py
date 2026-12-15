"""Per-node configuration page: listing, cross-node comparison, CONFIG SET / REWRITE, permissions, audit."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import node_config as nc
from app.config import settings
from app.main import app
from app.redis_monitor import ClusterMonitor, ConnConfig, manager

from .conftest import CSRF, login, make_user
from .fake_cluster import FakeCluster


@pytest.fixture
def fc(monkeypatch):
    cluster = FakeCluster()
    monkeypatch.setattr(ClusterMonitor, "client", lambda self, h, p: cluster.client(h, p))
    monkeypatch.setattr(manager, "set", lambda cfg: None)
    return cluster


@pytest.fixture
def cid(admin, fc):
    r = admin.post("/api/clusters", json={"name": "prod", "seed": "10.0.0.11:6379", "password": "pw"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    mon = ClusterMonitor(ConnConfig(cluster_id=cid, name="prod", seed_host="10.0.0.11", seed_port=6379, password="pw"))
    asyncio.run(mon.refresh())
    manager.monitors[cid] = mon
    yield cid
    manager.monitors.pop(cid, None)


def node_id(fc, i):
    return fc.nodes[i]["id"]


def get(c, cid, nid):
    return c.get(f"/api/clusters/{cid}/config", params={"node": nid})


def items(c, cid, nid):
    return {i["name"]: i for i in get(c, cid, nid).json()["items"]}


def test_lists_settings_with_categories_help_and_flags(admin, cid, fc):
    r = get(admin, cid, node_id(fc, 0))
    assert r.status_code == 200
    d = r.json()
    assert d["node"]["addr"] == "10.0.0.11:6379" and d["node"]["role"] == "master"
    assert d["compared_with"] == 5 and d["unreachable"] == []
    it = {i["name"]: i for i in d["items"]}
    assert it["maxmemory"]["category"] == "Memory" and it["maxmemory"]["editable"] and it["maxmemory"]["risky"]
    assert it["maxmemory"]["help"]
    assert it["daemonize"]["editable"] is False
    assert it["cluster-node-timeout"]["category"] == "Cluster"
    assert it["some-new-setting"]["category"] == "Other" and it["some-new-setting"]["editable"]
    assert d["categories"] == [c for c in nc.CATEGORIES if c in {i["category"] for i in d["items"]}]


def test_secrets_are_never_returned(admin, cid, fc):
    r = get(admin, cid, node_id(fc, 0))
    assert "s3cret" not in r.text
    it = {i["name"]: i for i in r.json()["items"]}
    assert it["requirepass"] == {**it["requirepass"], "value": "(set)", "secret": True, "editable": False}


def test_differences_across_nodes_are_flagged(admin, cid, fc):
    fc.nodes[4]["config"]["timeout"] = "300"
    fc.nodes[1]["config"]["requirepass"] = "other"
    it = items(admin, cid, node_id(fc, 0))
    assert it["timeout"]["differs"] is True
    assert it["timeout"]["values"]["10.0.0.11:6379"] == "0" and it["timeout"]["values"]["10.0.0.15:6379"] == "300"
    assert it["maxmemory"]["differs"] is False and it["maxmemory"]["values"] is None
    assert it["requirepass"]["differs"] is True and it["requirepass"]["values"] is None  # no secret values leak


def test_unreachable_peer_is_reported_not_fatal(admin, cid, fc):
    asyncio.run(manager.monitors[cid].refresh())
    fc.nodes[5]["down"] = True
    d = get(admin, cid, node_id(fc, 0)).json()
    assert d["unreachable"] == ["10.0.0.16:6379"] and d["compared_with"] == 4


def test_viewer_can_view_but_not_change(admin, cid, fc):
    make_user(admin, "viewer1", role="viewer")
    v = TestClient(app)
    v.headers.update(CSRF)
    login(v, "viewer1", "Str0ng-Password!")
    assert get(v, cid, node_id(fc, 0)).status_code == 200
    assert v.get("/api/me").json()["features"]["config_edit"] is False
    r = v.post(f"/api/clusters/{cid}/config", json={"node": node_id(fc, 0), "name": "timeout", "value": "5"})
    assert r.status_code == 403
    assert v.post(f"/api/clusters/{cid}/config/rewrite", json={"node": "all"}).status_code == 403


def test_operator_needs_role_setting(admin, cid, fc, monkeypatch):
    make_user(admin, "op", role="operator")
    op = TestClient(app)
    op.headers.update(CSRF)
    login(op, "op", "Str0ng-Password!")
    body = {"node": node_id(fc, 0), "name": "timeout", "value": "5"}
    assert op.post(f"/api/clusters/{cid}/config", json=body).status_code == 403
    monkeypatch.setattr(settings, "CONFIG_EDIT_ROLE", "operator")
    assert op.post(f"/api/clusters/{cid}/config", json=body).status_code == 200
    monkeypatch.setattr(settings, "CONFIG_EDIT_ROLE", "off")
    assert admin.post(f"/api/clusters/{cid}/config", json=body).status_code == 403


def test_set_on_one_node(admin, cid, fc):
    r = admin.post(f"/api/clusters/{cid}/config", json={"node": node_id(fc, 1), "name": "Timeout ", "value": "120"})
    assert r.status_code == 200, r.text
    assert r.json() == {"name": "timeout", "ok": True,
                        "results": [{"node": "10.0.0.12:6379", "ok": True, "old": "0", "new": "120"}]}
    assert fc.nodes[1]["config"]["timeout"] == "120" and fc.nodes[0]["config"]["timeout"] == "0"
    entry = admin.get("/api/audit").json()[0]
    assert entry["action"] == "config_set" and entry["detail"] == "prod 10.0.0.12:6379: timeout '0' -> '120'"


@pytest.mark.parametrize("scope,count", [("masters", 3), ("all", 6)])
def test_set_on_many_nodes(admin, cid, fc, scope, count):
    r = admin.post(f"/api/clusters/{cid}/config", json={"node": scope, "name": "maxmemory-policy", "value": "allkeys-lru"})
    assert r.json()["ok"] and len(r.json()["results"]) == count
    assert sum(n["config"]["maxmemory-policy"] == "allkeys-lru" for n in fc.nodes) == count


def test_redis_rejection_is_reported_per_node(admin, cid, fc):
    r = admin.post(f"/api/clusters/{cid}/config", json={"node": "masters", "name": "maxmemory", "value": "lots"})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert all("memory value" in x["error"] for x in r.json()["results"])
    assert admin.get("/api/audit").json()[0]["action"] == "config_set_failed"
    r = admin.post(f"/api/clusters/{cid}/config", json={"node": node_id(fc, 0), "name": "no-such", "value": "1"})
    assert r.json()["results"][0]["error"] == "Unknown setting no-such"


@pytest.mark.parametrize("name,msg", [("requirepass", "lock"), ("masterauth", "lock"), ("daemonize", "restart"),
                                      ("dir", "restart"), ("bad name", "Invalid")])
def test_protected_settings_are_refused(admin, cid, fc, name, msg):
    r = admin.post(f"/api/clusters/{cid}/config", json={"node": "all", "name": name, "value": "x"})
    assert r.status_code == 400 and msg in r.json()["detail"]
    assert fc.nodes[0]["config"]["requirepass"] == "s3cret"


def test_rewrite(admin, cid, fc):
    r = admin.post(f"/api/clusters/{cid}/config/rewrite", json={"node": node_id(fc, 2)})
    assert r.json() == {"ok": True, "results": [{"node": "10.0.0.13:6379", "ok": True}]}
    r = admin.post(f"/api/clusters/{cid}/config/rewrite", json={"node": "all"})
    assert r.json()["ok"] and len(fc.rewrites) == 7
    assert admin.get("/api/audit").json()[0]["action"] == "config_rewrite"


def test_unknown_node_and_cluster(admin, cid):
    assert get(admin, cid, "nope").status_code == 400
    assert get(admin, 999, "nope").status_code == 404
    r = admin.post(f"/api/clusters/{cid}/config", json={"node": "nope", "name": "timeout", "value": "1"})
    assert r.status_code == 400


def test_categorize_fallbacks():
    assert nc.categorize("tls-something-new") == "TLS"
    assert nc.categorize("cluster-foo") == "Cluster"
    assert nc.categorize("widget-max-listpack-entries") == "Advanced"
    assert nc.categorize("totally-unknown") == "Other"
    assert set(c for c, _ in nc.PARAMS.values()) <= set(nc.CATEGORIES)
