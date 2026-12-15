"""CLI console and data explorer: parsing, safety rules, routing, SCAN paging, key viewer, API and audit."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import data_tools as dt
from app.config import settings
from app.redis_monitor import ClusterMonitor, manager
from redis.crc import key_slot

from app.main import app
from app.redis_monitor import ConnConfig

from .conftest import CSRF, login, make_user
from .fake_cluster import FakeCluster, FakeKeyspace


def as_user(admin, username, role):
    """A second, independent session for another user."""
    make_user(admin, username, role=role)
    c = TestClient(app)
    c.headers.update(CSRF)
    login(c, username, "Str0ng-Password!")
    return c


# ---------------------------------------------------------------- pure functions
@pytest.mark.parametrize("line,expected", [
    ("GET foo", [b"GET", b"foo"]),
    ('SET greeting "hello world"', [b"SET", b"greeting", b"hello world"]),
    ("SET k 'single quoted'", [b"SET", b"k", b"single quoted"]),
    (r'SET k "\xff\x00ok\n"', [b"SET", b"k", b"\xff\x00ok\n"]),
    ("SET k café", [b"SET", b"k", "café".encode()]),
    ("  PING  ", [b"PING"]),
])
def test_parse_command(line, expected):
    assert dt.parse_command(line) == expected


@pytest.mark.parametrize("line", ["", "   ", 'GET "unterminated'])
def test_parse_command_rejects(line):
    with pytest.raises(dt.CommandRefused):
        dt.parse_command(line)


def test_parse_command_limits_argument_count():
    with pytest.raises(dt.CommandRefused, match="Too many"):
        dt.parse_command("DEL " + " ".join(f"k{i}" for i in range(dt.MAX_ARGS + 1)))


@pytest.mark.parametrize("line,kind", [
    ("GET x", "ok"), ("set x 1", "ok"), ("CONFIG GET maxmemory", "ok"), ("CLUSTER INFO", "ok"),
    ("CLIENT LIST", "ok"), ("XREAD COUNT 1 STREAMS s 0", "ok"),
    ("MONITOR", "blocked"), ("subscribe ch", "blocked"), ("BLPOP q 0", "blocked"), ("MULTI", "blocked"),
    ("SELECT 1", "blocked"), ("AUTH x", "blocked"), ("CLIENT REPLY OFF", "blocked"),
    ("XREAD BLOCK 0 STREAMS s $", "blocked"),
    ("FLUSHALL", "dangerous"), ("flushdb async", "dangerous"), ("KEYS *", "dangerous"),
    ("CONFIG SET maxmemory 1", "dangerous"), ("CLUSTER RESET", "dangerous"), ("CLUSTER FAILOVER", "dangerous"),
    ("SHUTDOWN", "dangerous"), ("EVAL 'return 1' 0", "dangerous"), ("ACL SETUSER bob on", "dangerous"),
    ("CLIENT KILL ID 1", "dangerous"), ("DEBUG SLEEP 10", "dangerous"),
])
def test_classify_command(line, kind):
    assert dt.classify_command(dt.parse_command(line)) == kind


def test_audit_summary_never_includes_values():
    s = dt.audit_summary(dt.parse_command("SET session:42 supersecret-token EX 60"))
    assert s.startswith("SET session:42") and "supersecret" not in s
    assert dt.audit_summary(dt.parse_command("PING")) == "PING"


@pytest.mark.parametrize("value,text", [
    (None, "(nil)"), (5, "(integer) 5"), (1.5, "(double) 1.5"), ("OK", "OK"),
    (b"hello", '"hello"'), (b'say "hi"\n', r'"say \"hi\"\n"'), (b"\xff\x00ok", r'"\xff\x00ok"'),
    ("café".encode(), '"café"'), ([], "(empty array)"),
    ([b"a", [b"b", 2]], '1) "a"\n2) 1) "b"\n   2) (integer) 2'),
    ({b"f": b"v"}, '1) "f"\n2) "v"'),
])
def test_format_reply(value, text):
    assert dt.format_reply(value) == text


def test_format_reply_raw_report_and_truncation():
    assert dt.format_reply(b"# Server\r\nredis_version:7\r\n", raw_text=True) == "# Server\nredis_version:7"
    out = dt.format_reply([b"x"] * (dt.MAX_OUTPUT_ITEMS + 50))
    assert "output truncated" in out and out.count("\n") == dt.MAX_OUTPUT_ITEMS


def test_key_reference_roundtrip_and_validation():
    for key in [b"user:1", b"\xff\x00bin", "ключ".encode()]:
        assert dt.decode_key(dt.encode_key(key)) == key
    for bad in ["", "!!!", "a b"]:
        with pytest.raises(dt.CommandRefused):
            dt.decode_key(bad)


# ---------------------------------------------------------------- against a fake cluster
@pytest.fixture
def ks(monkeypatch):
    cluster = FakeCluster()
    keyspace = FakeKeyspace(cluster)
    monkeypatch.setattr(ClusterMonitor, "client", lambda self, h, p: cluster.client(h, p))
    monkeypatch.setattr(ClusterMonitor, "raw_client", lambda self, h, p: keyspace.client(h, p))
    monkeypatch.setattr(manager, "set", lambda cfg: None)
    return keyspace


@pytest.fixture
def cid(admin, ks):
    r = admin.post("/api/clusters", json={"name": "prod", "seed": "10.0.0.11:6379", "password": "pw"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    mon = ClusterMonitor(ConnConfig(cluster_id=cid, name="prod", seed_host="10.0.0.11", seed_port=6379, password="pw"))
    asyncio.run(mon.refresh())
    manager.monitors[cid] = mon
    yield cid
    manager.monitors.pop(cid, None)


def run(c, cid, command, target="auto", confirm=False):
    return c.post(f"/api/clusters/{cid}/console", json={"command": command, "target": target, "confirm": confirm})


def owner_addr(ks, key):
    n = ks.owner(key)
    return f"{n['host']}:{n['port']}"


def test_console_routes_keyed_commands_to_the_owning_master(admin, cid, ks):
    for key in ["a", "b", "user:1", "{tag}x", "zzz"]:
        r = run(admin, cid, f"SET {key} v-{key}")
        assert r.status_code == 200, r.text
        assert r.json()["results"][0]["node"] == owner_addr(ks, key.encode())
        assert r.json()["results"][0]["output"] == "OK"
        r = run(admin, cid, f"GET {key}")
        assert r.json()["results"][0]["output"] == f'"v-{key}"'
    assert run(admin, cid, "GET missing").json()["results"][0]["output"] == "(nil)"


def test_console_keyless_command_and_fan_out(admin, cid, ks):
    assert run(admin, cid, "PING").json()["results"][0]["output"] == "PONG"
    for k in ["a", "b", "c", "d", "e", "f"]:
        run(admin, cid, f"SET {k} 1")
    masters = run(admin, cid, "DBSIZE", "masters").json()["results"]
    assert len(masters) == 3 and {x["role"] for x in masters} == {"master"}
    assert sum(int(x["output"].split()[1]) for x in masters) == 6
    everyone = run(admin, cid, "PING", "all").json()["results"]
    assert len(everyone) == 6


def test_console_report_commands_print_raw(admin, cid):
    out = run(admin, cid, "INFO").json()["results"][0]["output"]
    assert out.startswith("# Server\nredis_version")


def test_console_single_node_target_shows_moved_like_redis_cli(admin, cid, ks):
    run(admin, cid, "SET user:1 x")
    rep = next(n for n in ks.cluster.nodes if n["role"] == "replica")
    r = run(admin, cid, "GET user:1", rep["id"]).json()["results"][0]
    assert r["error"] and r["output"].startswith(f"(error) MOVED {key_slot(b'user:1')} ")


def test_console_follows_moved_when_routing_by_key(admin, cid, ks, monkeypatch):
    # Stale routing: pretend the first master owns everything; the real owner answers after MOVED.
    monkeypatch.setattr(dt, "node_for_key", lambda mon, key: mon.state["nodes"][0])
    key = next(k for k in (b"a", b"b", b"c", b"d") if owner_addr(ks, k) != "10.0.0.11:6379")
    r = run(admin, cid, f"SET {key.decode()} v").json()["results"][0]
    assert r["output"] == "OK" and r["node"] == owner_addr(ks, key)


def test_console_cross_slot_error_comes_from_redis(admin, cid):
    out = run(admin, cid, "MSET a 1 b 2").json()["results"][0]
    assert out["error"] and "CROSSSLOT" in out["output"]


def test_console_binary_values_are_byte_exact(admin, cid, ks):
    run(admin, cid, r'SET bin "\xff\x00ok"')
    assert ks.data[b"bin"] == ("string", b"\xff\x00ok")
    assert run(admin, cid, "GET bin").json()["results"][0]["output"] == r'"\xff\x00ok"'


@pytest.mark.parametrize("cmd", ["MONITOR", "SUBSCRIBE news", "BLPOP q 0", "MULTI", "SELECT 2"])
def test_console_blocked_commands(admin, cid, cmd):
    r = run(admin, cid, cmd)
    assert r.status_code == 400 and "not supported" in r.json()["detail"]


def test_dangerous_commands_need_admin_and_confirmation(admin, cid, ks):
    run(admin, cid, "SET a 1")
    op = as_user(admin, "op", "operator")
    r = run(op, cid, "FLUSHALL", "masters", confirm=True)
    assert r.status_code == 400 and "administrators" in r.json()["detail"]
    assert b"a" in ks.data

    r = run(admin, cid, "FLUSHALL", "masters")
    assert r.status_code == 409 and "Confirm" in r.json()["detail"]
    assert b"a" in ks.data
    r = run(admin, cid, "FLUSHALL", "masters", confirm=True)
    assert r.status_code == 200 and r.json()["kind"] == "dangerous"
    assert not ks.data


def test_console_permissions_and_switches(admin, cid, monkeypatch):
    viewer = as_user(admin, "viewer1", "viewer")
    assert run(viewer, cid, "PING").status_code == 403
    assert viewer.get("/api/me").json()["features"] == {"console": False, "explorer": True, "config_edit": False}
    op = as_user(admin, "op", "operator")
    assert run(op, cid, "PING").status_code == 200

    monkeypatch.setattr(settings, "CONSOLE_ROLE", "admin")
    assert run(op, cid, "PING").status_code == 403
    monkeypatch.setattr(settings, "CONSOLE_ROLE", "off")
    r = run(admin, cid, "PING")
    assert r.status_code == 403 and "disabled" in r.json()["detail"]
    assert admin.get("/api/me").json()["features"]["console"] is False


def test_console_requires_csrf_header(admin, cid):
    r = admin.post(f"/api/clusters/{cid}/console", json={"command": "PING"}, headers={"X-Requested-With": ""})
    assert r.status_code == 403


def test_console_unknown_cluster_and_node(admin, cid):
    assert run(admin, 999, "PING").status_code == 404
    r = run(admin, cid, "PING", "nope")
    assert r.status_code == 400 and "Unknown node" in r.json()["detail"]


def test_console_commands_are_audited_without_values(admin, cid):
    run(admin, cid, "SET token:1 hunter2-secret")
    run(admin, cid, "MONITOR")
    entries = admin.get("/api/audit").json()
    details = [(e["action"], e["detail"]) for e in entries]
    assert any(a == "console" and "SET token:1" in d for a, d in details)
    assert any(a == "console_refused" and "MONITOR" in d for a, d in details)
    assert not any("hunter2" in d for _, d in details)


# ---------------------------------------------------------------- explorer
def seed(ks, n=0):
    d = ks.data
    d[b"str"] = ("string", b'{"a": 1}')
    d[b"bin\xff"] = ("string", b"\xff\x00")
    d[b"h"] = ("hash", {b"f1": b"v1", b"f2": b"v2"})
    d[b"l"] = ("list", [b"x", b"y", b"z"])
    d[b"s"] = ("set", {b"m2", b"m1"})
    d[b"z"] = ("zset", {b"one": 1.0, b"two": 2.5})
    d[b"x"] = ("stream", [(b"1-0", {b"f": b"v"})])
    for i in range(n):
        d[f"user:{i}".encode()] = ("string", b"u")
    ks.ttl[b"str"] = 60000


def test_scan_pages_cover_every_key_exactly_once(admin, cid, ks):
    seed(ks, n=1500)
    seen, cursor, pages = [], None, 0
    while True:
        params = {"pattern": "user:*", "count": 100}
        if cursor:
            params["cursor"] = cursor
        r = admin.get(f"/api/clusters/{cid}/keys", params=params).json()
        seen += [k["key"]["text"] for k in r["keys"]]
        cursor, pages = r["cursor"], pages + 1
        if not cursor:
            break
    assert pages > 1
    assert sorted(seen) == sorted(f"user:{i}" for i in range(1500))


def test_scan_type_filter_exact_lookup_and_metadata(admin, cid, ks):
    seed(ks, n=20)
    r = admin.get(f"/api/clusters/{cid}/keys", params={"type": "hash"}).json()
    assert [k["key"]["text"] for k in r["keys"]] == ["h"]
    r = admin.get(f"/api/clusters/{cid}/keys", params={"pattern": "str"}).json()
    assert r["exact"] and r["keys"][0]["type"] == "string" and r["keys"][0]["ttl_ms"] == 60000
    assert r["keys"][0]["node"] == owner_addr(ks, b"str")
    assert admin.get(f"/api/clusters/{cid}/keys", params={"pattern": "nope"}).json()["keys"] == []
    assert admin.get(f"/api/clusters/{cid}/keys", params={"type": "bogus"}).status_code == 400
    assert admin.get(f"/api/clusters/{cid}/keys", params={"cursor": "%%%"}).status_code == 400


def test_get_key_renders_every_type(admin, cid, ks):
    seed(ks)
    get = lambda k: admin.get(f"/api/clusters/{cid}/keys/{dt.encode_key(k)}").json()  # noqa: E731
    d = get(b"str")
    assert d["type"] == "string" and d["value"]["text"] == '{"a": 1}' and d["length"] == 8 and d["ttl_ms"] == 60000
    assert d["slot"] == key_slot(b"str") and d["encoding"] == "embstr" and d["memory"] == 72
    d = get(b"bin\xff")
    assert d["key"]["binary"] and d["value"] == {"text": "\\xff\\x00", "binary": True}
    assert get(b"h")["value"] == [{"field": {"text": "f1", "binary": False}, "value": {"text": "v1", "binary": False}},
                                  {"field": {"text": "f2", "binary": False}, "value": {"text": "v2", "binary": False}}]
    assert [v["text"] for v in get(b"l")["value"]] == ["x", "y", "z"]
    assert [v["text"] for v in get(b"s")["value"]] == ["m1", "m2"]
    assert get(b"z")["value"] == [{"member": {"text": "one", "binary": False}, "score": "1"},
                                  {"member": {"text": "two", "binary": False}, "score": "2.5"}]
    assert get(b"x")["value"] == [{"id": "1-0", "fields": [{"field": {"text": "f", "binary": False},
                                                           "value": {"text": "v", "binary": False}}]}]
    assert get(b"gone")["exists"] is False


def test_get_key_truncates_large_values(admin, cid, ks, monkeypatch):
    monkeypatch.setattr(dt, "PREVIEW_ITEMS", 5)
    ks.data[b"big"] = ("list", [str(i).encode() for i in range(50)])
    d = admin.get(f"/api/clusters/{cid}/keys/{dt.encode_key(b'big')}").json()
    assert d["length"] == 50 and len(d["value"]) == 5 and d["truncated"]


def test_explorer_permissions_delete_and_audit(admin, cid, ks, monkeypatch):
    seed(ks)
    ref = dt.encode_key(b"h")
    viewer = as_user(admin, "viewer1", "viewer")
    assert viewer.get(f"/api/clusters/{cid}/keys").status_code == 200
    assert viewer.get(f"/api/clusters/{cid}/keys/{ref}").status_code == 200
    assert viewer.delete(f"/api/clusters/{cid}/keys/{ref}").status_code == 403

    monkeypatch.setattr(settings, "EXPLORER_ROLE", "operator")
    assert viewer.get(f"/api/clusters/{cid}/keys").status_code == 403
    monkeypatch.setattr(settings, "EXPLORER_ROLE", "viewer")

    assert admin.get(f"/api/clusters/{cid}/keys/!!!").status_code == 400
    assert admin.delete(f"/api/clusters/{cid}/keys/{ref}").json() == {"deleted": 1}
    assert b"h" not in ks.data
    actions = [(e["action"], e["detail"]) for e in admin.get("/api/audit").json()]
    assert ("key_deleted", "prod: h") in actions and ("key_viewed", "prod: h") in actions
