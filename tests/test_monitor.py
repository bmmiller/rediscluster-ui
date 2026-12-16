"""Tests for cluster parsing, metrics, health rules, topology refresh and failover logic."""
import asyncio

import pytest

from app.redis_monitor import (
    ClusterMonitor, ConnConfig, node_health, parse_address_map, parse_cluster_nodes, summarize_info,
)

from .fake_cluster import FakeCluster


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def fake():
    return FakeCluster()


@pytest.fixture
def mon(fake):
    m = ClusterMonitor(ConnConfig(cluster_id=1, name="t", seed_host="10.0.0.11", seed_port=6379, password="p"))
    m.client = fake.client
    m.raw_client = fake.raw_client
    return m


# ---------------------------------------------------------------- parsing
NODES = """\
07c37dfeb235213a872192d90877d0cd55635b91 127.0.0.1:30004@31004,host-4 slave e7d1eecce10fd6bb5eb35b9f99a514335d9ba9ca 0 1426238317239 4 connected
67ed2db8d677e59ec4a4cefb06858cf2a1a89fa1 127.0.0.1:30002@31002 master - 0 1426238316232 2 connected 5461-10922
292f8b365bb7edb5e285caf0b7e6ddc7265d2f4f 127.0.0.1:30003@31003 master,fail - 1426238316232 0 3 disconnected 10923-16383
e7d1eecce10fd6bb5eb35b9f99a514335d9ba9ca 127.0.0.1:30001@31001 myself,master - 0 0 1 connected 0-5460 [5461->-67ed2db8d677e59ec4a4cefb06858cf2a1a89fa1]
6ec23923021cf3ffec47632106199cb7f496ce01 :0@0 master,noaddr - 1426238316232 1426238316232 5 disconnected
"""


def test_parse_cluster_nodes():
    nodes = {n["port"]: n for n in parse_cluster_nodes(NODES)}
    rep = nodes[30004]
    assert rep["role"] == "replica" and rep["hostname"] == "host-4"
    assert rep["master_id"].startswith("e7d1")
    assert nodes[30002]["slots"] == [[5461, 10922]] and nodes[30002]["slot_count"] == 5462
    assert nodes[30003]["failing"] and nodes[30003]["link_state"] == "disconnected"
    me = nodes[30001]
    assert me["myself"] and me["slot_count"] == 5461 and len(me["migrating"]) == 1
    assert nodes[0]["handshake"]  # noaddr node


def test_parse_single_slots_and_blank_lines():
    n = parse_cluster_nodes("abc 10.0.0.1:6379@16379 master - 0 0 1 connected 0 5 10-12\n\n")[0]
    assert n["slots"] == [[0, 0], [5, 5], [10, 12]] and n["slot_count"] == 5


def test_parse_address_map():
    m = parse_address_map("""
        # comment
        172.20.0.11:6379 = redis.example.com:7001
        172.20.0.12:6379=10.1.1.1:7002   # trailing comment
        garbage line
        a:1 = b:notaport
    """)
    assert m == {"172.20.0.11:6379": ("redis.example.com", 7001), "172.20.0.12:6379": ("10.1.1.1", 7002)}
    assert parse_address_map(None) == {}
    cfg = ConnConfig(1, "x", "h", 1, "p", address_map=m)
    assert cfg.map_addr("172.20.0.11", 6379) == ("redis.example.com", 7001)
    assert cfg.map_addr("1.2.3.4", 6379) == ("1.2.3.4", 6379)


# ---------------------------------------------------------------- metrics
def test_summarize_info_and_rates(fake):
    info = fake.info(fake.nodes[0])
    m1 = summarize_info(info, None, 100.0)
    assert m1["keys"] == 1000 and m1["expires"] == 100
    assert m1["hit_rate"] == 90.0 and m1["mem_pct"] == 10.0
    assert m1["errors_total"] == 2 and m1["cpu_pct"] is None
    assert m1["replicas"][0]["ip"] == "10.0.0.14"
    info2 = dict(info, used_cpu_sys=10.5, used_cpu_user=20.5, total_commands_processed=50200)
    m2 = summarize_info(info2, m1, 102.0)
    assert m2["cpu_pct"] == 50.0  # 1s of CPU over 2s
    assert m2["commands_per_sec"] == 100.0


def test_summarize_info_without_maxmemory_or_traffic():
    m = summarize_info({"maxmemory": 0, "keyspace_hits": 0, "keyspace_misses": 0}, None, 1.0)
    assert m["mem_pct"] is None and m["hit_rate"] is None and m["keys"] == 0


# ---------------------------------------------------------------- health rules
def _node(**kw):
    base = {"reachable": True, "role": "master", "link_state": "connected", "metrics": {
        "clients": 1, "maxclients": 100, "mem_pct": 10, "used_memory": 1, "frag_ratio": 1.0}}
    base.update(kw)
    return base


@pytest.mark.parametrize("node,health,needle", [
    (_node(), "ok", None),
    (_node(reachable=False, error="timeout", metrics=None), "error", "unreachable: timeout"),
    (_node(failing=True), "error", "FAIL"),
    (_node(pfail=True), "warn", "PFAIL"),
    (_node(role="replica", metrics={"master_link_status": "down"}), "error", "replication link down"),
    (_node(metrics={"mem_pct": 96}), "error", "memory 96%"),
    (_node(metrics={"mem_pct": 88}), "warn", "memory 88%"),
    (_node(metrics={"frag_ratio": 2.0, "used_memory": 200 * 1024 * 1024}), "warn", "fragmentation"),
    (_node(metrics={"rdb_last_bgsave_status": "err"}), "error", "RDB"),
    (_node(metrics={"aof_enabled": True, "aof_last_write_status": "err"}), "error", "AOF"),
    (_node(repl_lag_bytes=20 * 1024 * 1024), "warn", "behind"),
    (_node(metrics={"clients": 95, "maxclients": 100}), "warn", "maxclients"),
    (_node(link_state="disconnected"), "warn", "bus link"),
])
def test_node_health(node, health, needle):
    h, issues = node_health(node)
    assert h == health
    if needle:
        assert any(needle in i for i in issues), issues


# ---------------------------------------------------------------- refresh / topology
def test_refresh_healthy_cluster(mon):
    st = run(mon.refresh())
    assert st["status"] == "ok" and st["health"] == "ok" and st["issues"] == []
    assert st["node_count"] == 6 and st["reachable_count"] == 6
    assert st["master_count"] == 3 and st["replica_count"] == 3
    assert st["slots_covered"] == 16384
    assert [s["slot_count"] for s in st["shards"]] == [5461, 5462, 5461]
    assert all(len(s["replicas"]) == 1 for s in st["shards"])
    assert st["totals"]["keys"] == 3000  # masters only
    assert st["totals"]["ops"] == 600   # all nodes
    assert st["totals"]["hit_rate"] == 90.0
    assert st["versions"] == ["7.4.1"]
    assert st["events"] == []  # no spurious events on first poll


def test_refresh_falls_back_when_seed_down(mon, fake):
    run(mon.refresh())
    fake.by_addr("10.0.0.11:6379")["down"] = True
    st = run(mon.refresh())
    assert st["status"] == "ok" and st["via"] != "10.0.0.11:6379"
    down = next(n for n in st["nodes"] if n["addr"] == "10.0.0.11:6379")
    assert not down["reachable"] and down["health"] == "error"
    assert st["health"] == "error"  # a master is unreachable
    assert any(e["msg"] == "node unreachable" for e in st["events"])


def test_refresh_uses_known_nodes_when_seed_dead_from_start(fake):
    fake.by_addr("10.0.0.11:6379")["down"] = True
    m = ClusterMonitor(ConnConfig(1, "t", "10.0.0.11", 6379, "p", known_nodes=[("10.0.0.12", 6379)]))
    m.client = fake.client
    assert run(m.refresh())["via"] == "10.0.0.12:6379"


def test_refresh_unreachable_replica_is_degraded(mon, fake):
    fake.by_addr("10.0.0.15:6379")["down"] = True
    st = run(mon.refresh())
    assert st["health"] == "warn"
    assert st["slots_covered"] == 16384


def test_refresh_failed_master_uncovers_slots(mon, fake):
    fake.by_addr("10.0.0.12:6379")["fail"] = True
    st = run(mon.refresh())
    assert st["health"] == "error"
    assert st["slots_covered"] == 16384 - 5462
    assert any("cluster_state is fail" in i for i in st["issues"])
    assert any("hash slots not covered" in i for i in st["issues"])


def test_master_without_replica_flagged(mon, fake):
    fake.nodes = [n for n in fake.nodes if n["host"] != "10.0.0.16"]
    st = run(mon.refresh())
    assert any("10.0.0.13:6379 has no healthy replica" in i for i in st["issues"])


def test_replication_lag_computed(mon, fake):
    fake.by_addr("10.0.0.11:6379")["offset"] = 5_000_000
    fake.by_addr("10.0.0.14:6379")["offset"] = 1_000_000
    st = run(mon.refresh())
    rep = next(n for n in st["nodes"] if n["addr"] == "10.0.0.14:6379")
    assert rep["repl_lag_bytes"] == 4_000_000


def test_all_nodes_down_reports_error(mon, fake):
    run(mon.refresh())
    for n in fake.nodes:
        n["down"] = True
    st = run(mon.refresh())
    assert st["status"] == "error" and "No reachable node" in st["error"]
    assert all(not n["reachable"] for n in st["nodes"])
    assert mon.summary()["health"] == "error"


def test_non_cluster_node_gives_clear_error(mon, fake):
    from redis.exceptions import ResponseError

    class Standalone:
        async def execute_command(self, *a):
            raise ResponseError("ERR This instance has cluster support disabled")
    mon.client = lambda h, p: Standalone()
    st = run(mon.refresh())
    assert "not running in cluster mode" in st["error"]


def test_history_accumulates(mon):
    for _ in range(3):
        run(mon.refresh())
    h = mon.history_payload()
    assert h["fields"][:3] == ["ts", "ops", "used_memory"]
    assert len(h["rows"]) == 3 and len(h["nodes"]) == 6
    nid = next(iter(h["nodes"]))
    assert len(mon.history_payload(nid)["rows"]) == 3


# ---------------------------------------------------------------- failover
def test_failover_promotes_replica(mon, fake):
    run(mon.refresh())
    rep = fake.by_addr("10.0.0.15:6379")
    res = run(mon.failover(rep["id"], ""))
    assert res["ok"] and "promoted" in res["message"]
    assert fake.failover_calls == [("10.0.0.15:6379", "")]
    st = run(mon.refresh())
    new_master = next(n for n in st["nodes"] if n["addr"] == "10.0.0.15:6379")
    old_master = next(n for n in st["nodes"] if n["addr"] == "10.0.0.12:6379")
    assert new_master["role"] == "master" and new_master["slot_count"] == 5462
    assert old_master["role"] == "replica" and old_master["master_id"] == new_master["id"]
    assert st["health"] == "ok"
    msgs = [e["msg"] for e in st["events"]]
    assert "role changed replica → master" in msgs and "role changed master → replica" in msgs


@pytest.mark.parametrize("mode,sent", [("force", "FORCE"), ("takeover", "TAKEOVER")])
def test_failover_modes(mon, fake, mode, sent):
    run(mon.refresh())
    rep = fake.by_addr("10.0.0.14:6379")
    assert run(mon.failover(rep["id"], mode))["ok"]
    assert fake.failover_calls == [("10.0.0.14:6379", sent)]


def test_failover_refuses_master_unknown_node_and_bad_mode(mon, fake):
    run(mon.refresh())
    with pytest.raises(ValueError, match="not a replica"):
        run(mon.failover(fake.by_addr("10.0.0.11:6379")["id"], ""))
    with pytest.raises(ValueError, match="Unknown node"):
        run(mon.failover("nope", ""))
    with pytest.raises(ValueError, match="mode"):
        run(mon.failover(fake.by_addr("10.0.0.14:6379")["id"], "explode"))
    assert fake.failover_calls == []


def test_graceful_failover_needs_master_link(mon, fake):
    run(mon.refresh())
    rep = fake.by_addr("10.0.0.14:6379")
    rep["link"] = "down"
    with pytest.raises(ValueError, match="Use FORCE"):
        run(mon.failover(rep["id"], ""))
    assert run(mon.failover(rep["id"], "force"))["ok"]  # FORCE is allowed


def test_failover_not_promoted_reports_timeout(mon, fake, monkeypatch):
    import app.redis_monitor as rm
    run(mon.refresh())
    fake.promote_on_failover = False
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(rm.time, "time", lambda: next(clock))  # fast-forward the 15s wait

    async def no_sleep(_):
        return None
    monkeypatch.setattr(rm.asyncio, "sleep", no_sleep)
    res = run(mon.failover(fake.by_addr("10.0.0.14:6379")["id"], ""))
    assert res["ok"] is False and "cluster-node-timeout" in res["message"]


# ---------------------------------------------------------------- TLS options
def test_tls_client_kwargs(tmp_path):
    cfg = ConnConfig(1, "t", "h", 6379, "pw", username="u", tls_enabled=True, tls_verify=True,
                     tls_ca_cert="CA-PEM", tls_client_cert="CERT", tls_client_key="KEY")
    kw = cfg.client_kwargs()
    assert kw["ssl"] is True and kw["ssl_cert_reqs"] == "required" and kw["ssl_check_hostname"]
    assert kw["ssl_ca_data"] == "CA-PEM" and kw["username"] == "u" and kw["password"] == "pw"
    with open(kw["ssl_keyfile"]) as f:
        assert f.read() == "KEY"
    cfg.cleanup()
    import os
    assert not os.path.exists(kw["ssl_keyfile"])

    insecure = ConnConfig(1, "t", "h", 6379, "pw", tls_enabled=True, tls_verify=False).client_kwargs()
    assert insecure["ssl_cert_reqs"] == "none" and insecure["ssl_check_hostname"] is False
    plain = ConnConfig(1, "t", "h", 6379, "pw").client_kwargs()
    assert "ssl" not in plain


# ---------------------------------------------------------------- views of every node
def test_open_slots_are_reported(mon, fake):
    fake.nodes[0]["open_slots"] = [f"[6261-<-{fake.nodes[1]['id']}]"]
    fake.nodes[1]["open_slots"] = [f"[100->-{fake.nodes[2]['id']}]"]
    st = run(mon.refresh())
    text = " | ".join(st["issues"])
    assert "slot 6261 is stuck importing from 10.0.0.12:6379 on 10.0.0.11:6379" in text
    assert "slot 100 is stuck migrating to 10.0.0.13:6379 on 10.0.0.12:6379" in text
    assert "redis-cli --cluster fix" in text and st["health"] == "warn"


def test_disagreeing_views_reported_the_same_whichever_node_answers(mon, fake):
    fake.nodes[4]["sees_failed"] = {fake.nodes[1]["id"]}  # one replica thinks a master failed
    first = run(mon.refresh())
    assert any("10.0.0.15:6379 sees 10.0.0.12:6379 as failed" in i for i in first["issues"])
    healths = {run(mon.refresh())["health"] for _ in range(6)}
    assert len(healths) == 1  # no flipping between polls


def test_topology_keeps_asking_the_same_node(mon, fake):
    vias = {run(mon.refresh())["via"] for _ in range(5)}
    assert vias == {"10.0.0.11:6379"}
    fake.nodes[0]["down"] = True
    vias = [run(mon.refresh())["via"] for _ in range(4)]
    assert len(set(vias)) == 1 and vias[0] != "10.0.0.11:6379"


def keys_in_slot(slot, n):
    """n distinct key names that hash to the given slot (via a shared hash tag)."""
    from redis.crc import key_slot
    tag = next(f"t{i}" for i in range(10**6) if key_slot(f"t{i}".encode()) == slot)
    return [f"{{{tag}}}:k{i}" for i in range(n)]


def test_open_slots_without_stray_keys_are_just_cleared(mon, fake):
    m0, m1 = fake.nodes[:2]
    m0["open_slots"] = [f"[6261-<-{m1['id']}]"]
    m1["slot_keys"] = {6261: 4}  # its keys are on its owner (m1)
    plan = run(mon.plan_open_slots())
    assert plan[0]["owner"] == "10.0.0.12:6379" and plan[0]["safe"] and plan[0]["strays"] == []
    assert plan[0]["commands"] == ["10.0.0.11:6379: CLUSTER SETSLOT 6261 STABLE"]
    assert mon.state["open_slots"][0]["state"] == "importing"
    res = run(mon.fix_open_slots())
    assert res["results"][0]["ok"] and res["remaining"] == 0 and m0["setslot_calls"] == [6261]
    assert run(mon.refresh())["health"] == "ok"


def test_stray_keys_resolved_then_marks_cleared(mon, fake):
    """What a restart from an old snapshot leaves: keys of 12719 (owned by m2) on m0 and m1,
    which Redis then marks importing."""
    m0, m1, m2 = fake.nodes[:3]
    o0, o1, o2 = (f"{n['host']}:{n['port']}" for n in (m0, m1, m2))
    dup, missing, diff = keys_in_slot(12719, 3)
    fake.put(o2, dup, "same")
    fake.put(o0, dup, "same")              # identical to the owner's: delete
    fake.put(o0, missing, "only-here", 5000)  # the owner lacks it: move, with its TTL
    fake.put(o2, diff, "owner-value")
    fake.put(o1, diff, "newer-value")      # differs: the caller chooses
    for n in (m0, m1):
        n["open_slots"] = [f"[12719-<-{m2['id']}]"]

    [p] = run(mon.plan_open_slots())
    assert p["safe"], p["reason"]
    st = {s["key"]: s for s in p["strays"]}
    assert st[dup]["status"] == "duplicate" and st[missing]["status"] == "missing"
    assert st[diff]["status"] == "conflict" and st[diff]["default"] == o2
    assert {c["addr"]: c["preview"] for c in st[diff]["copies"]} == {o2: "owner-value", o1: "newer-value"}
    assert st[missing]["copies"][0]["ttl_ms"] == 5000 and st[missing]["default"] == o0

    res = run(mon.fix_open_slots(keep={(12719, st[diff]["key_b64"]): o1}))
    r = res["results"][0]
    assert r["ok"], r and res["remaining"] == 0
    assert {k["key"]: k["kept"] for k in r["keys"]} == {dup: o2, missing: o0, diff: o1}
    owner = m2["data"]
    assert owner[dup.encode()]["v"] == b"same" and owner[missing.encode()]["v"] == b"only-here"
    assert owner[missing.encode()]["pttl"] == 5000 and owner[diff.encode()]["v"] == b"newer-value"
    assert m0["data"] == {} and m1["data"] == {}  # no stray copies left
    assert m0["setslot_calls"] == [12719] and m1["setslot_calls"] == [12719]
    assert run(mon.refresh())["health"] == "ok"


def test_conflict_keeps_the_owners_copy_by_default(mon, fake):
    m0, m2 = fake.nodes[0], fake.nodes[2]
    [k] = keys_in_slot(12719, 1)
    fake.put("10.0.0.13:6379", k, "owner-value")
    fake.put("10.0.0.11:6379", k, "old-value")
    m0["open_slots"] = [f"[12719-<-{m2['id']}]"]
    r = run(mon.fix_open_slots())["results"][0]
    assert r["ok"] and r["keys"][0]["kept"] == "10.0.0.13:6379"
    assert m2["data"][k.encode()]["v"] == b"owner-value" and "restores" not in m2 and m0["data"] == {}


def test_stray_keys_on_an_unmarked_node_are_left_alone(mon, fake):
    """Without the importing mark a node won't serve the key (MOVED), so nothing is touched."""
    m0, m1, m2 = fake.nodes[:3]
    [k] = keys_in_slot(6261, 1)
    fake.put("10.0.0.13:6379", k, "stray")  # m2 holds a key of m1's slot, unmarked
    m0["open_slots"] = [f"[6261-<-{m1['id']}]"]
    [p] = run(mon.plan_open_slots())
    assert not p["safe"] and "Could not read" in p["reason"]
    r = run(mon.fix_open_slots())["results"][0]
    assert not r["ok"] and "setslot_calls" not in m0 and m2["data"]


def test_too_many_stray_keys_are_left_to_redis_cli(mon, fake, monkeypatch):
    import app.redis_monitor as rm
    monkeypatch.setattr(rm, "MAX_STRAY_KEYS", 2)
    m0, m2 = fake.nodes[0], fake.nodes[2]
    for k in keys_in_slot(12719, 3):
        fake.put("10.0.0.11:6379", k, "x")
    m0["open_slots"] = [f"[12719-<-{m2['id']}]"]
    [p] = run(mon.plan_open_slots())
    assert not p["safe"] and "too many" in p["reason"]


# ---------------------------------------------------------------- polling schedule
def test_each_cluster_is_polled_on_its_own_interval(monkeypatch):
    from app.config import settings
    from app.redis_monitor import MonitorManager
    monkeypatch.setattr(settings, "POLL_INTERVAL", 2.0)
    m = MonitorManager()
    cfg = lambda i, s=None: ConnConfig(cluster_id=i, name=f"c{i}", seed_host="h", seed_port=1,  # noqa: E731
                                       password="p", poll_interval=s)
    m.monitors = {1: ClusterMonitor(cfg(1)), 2: ClusterMonitor(cfg(2, 30)), 3: ClusterMonitor(cfg(3, 1))}
    m._last_poll = {1: 100.0, 2: 100.0, 3: 100.0}
    due = lambda now: sorted(x.cfg.cluster_id for x in m.due(now))  # noqa: E731
    assert due(100.5) == []
    assert due(101.0) == [3]            # every 1 s
    assert due(102.0) == [1, 3]         # default: every 2 s
    assert due(129.9) == [1, 3]
    assert due(130.0) == [1, 2, 3]      # every 30 s
    m._polling.add(3)                   # a poll still running is not started again
    assert due(130.0) == [1, 2]
    m.set_poll_interval(2, 5)           # a change applies at once
    assert due(105.0) == [1, 2]
    m.set_poll_interval(2, None)        # back to the default
    assert m.interval(m.monitors[2]) == 2.0

