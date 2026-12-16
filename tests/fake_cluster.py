"""In-memory stand-in for a 3-master / 3-replica Redis Cluster.

Implements just the commands the monitor uses: CLUSTER NODES, CLUSTER INFO,
INFO and CLUSTER FAILOVER, with per-node up/down switches.
"""
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

SLOT_RANGES = [(0, 5460), (5461, 10922), (10923, 16383)]


class FakeCluster:
    def __init__(self, base="10.0.0.", port=6379):
        self.nodes = []
        for i in range(3):
            self.nodes.append({"id": f"m{i}".ljust(40, "0"), "host": f"{base}{11 + i}", "port": port,
                               "role": "master", "master_id": None, "slots": SLOT_RANGES[i],
                               "fail": False, "down": False, "link": "up", "offset": 1000 + i})
        for i in range(3):
            self.nodes.append({"id": f"r{i}".ljust(40, "0"), "host": f"{base}{14 + i}", "port": port,
                               "role": "replica", "master_id": self.nodes[i]["id"], "slots": None,
                               "fail": False, "down": False, "link": "up", "offset": 1000 + i})
        self.failover_calls = []
        self.promote_on_failover = True
        for n in self.nodes:
            n["config"] = {"maxmemory": "0", "maxmemory-policy": "noeviction", "timeout": "0", "port": str(port),
                           "requirepass": "s3cret", "masterauth": "s3cret", "daemonize": "no",
                           "cluster-node-timeout": "15000", "some-new-setting": "x",
                           "slowlog-log-slower-than": "10000"}
        self.rewrites = []

    def by_addr(self, addr):
        return next(n for n in self.nodes if f"{n['host']}:{n['port']}" == addr)

    def by_id(self, nid):
        return next(n for n in self.nodes if n["id"] == nid)

    def nodes_text(self, myself):
        lines = []
        for n in self.nodes:
            flags = []
            if n is myself:
                flags.append("myself")
            flags.append("master" if n["role"] == "master" else "slave")
            if n["fail"] or n["id"] in myself.get("sees_failed", ()):
                flags.append("fail")
            slots = f" {n['slots'][0]}-{n['slots'][1]}" if n["slots"] else ""
            if n is myself and n.get("open_slots"):
                slots += " " + " ".join(n["open_slots"])
            lines.append(f"{n['id']} {n['host']}:{n['port']}@16379 {','.join(flags)} "
                         f"{n['master_id'] or '-'} 0 0 1 connected{slots}")
        return "\n".join(lines) + "\n"

    def cluster_info(self):
        ok = sum(n["slots"][1] - n["slots"][0] + 1 for n in self.nodes
                 if n["role"] == "master" and n["slots"] and not n["fail"])
        state = "ok" if ok == 16384 else "fail"
        return (f"cluster_state:{state}\r\ncluster_slots_assigned:16384\r\ncluster_slots_ok:{ok}\r\n"
                f"cluster_slots_pfail:0\r\ncluster_slots_fail:{16384 - ok}\r\ncluster_known_nodes:6\r\n"
                f"cluster_size:3\r\ncluster_current_epoch:6\r\n")

    def info(self, n):
        d = {
            "redis_version": "7.4.1", "redis_mode": "cluster", "os": "Linux", "uptime_in_seconds": 3600,
            "connected_clients": 5, "blocked_clients": 0, "maxclients": 10000,
            "used_memory": 10 * 1024 * 1024, "used_memory_rss": 12 * 1024 * 1024,
            "used_memory_peak": 11 * 1024 * 1024, "maxmemory": 100 * 1024 * 1024,
            "maxmemory_policy": "allkeys-lru", "mem_fragmentation_ratio": 1.2,
            "instantaneous_ops_per_sec": 100, "instantaneous_input_kbps": 5.5,
            "instantaneous_output_kbps": 7.25, "total_commands_processed": 50000,
            "total_connections_received": 40, "rejected_connections": 0,
            "keyspace_hits": 900, "keyspace_misses": 100, "expired_keys": 3, "evicted_keys": 0,
            "rdb_last_bgsave_status": "ok", "aof_enabled": 0, "loading": 0,
            "used_cpu_sys": 10.0, "used_cpu_user": 20.0,
            "errorstat_ERR": {"count": 2},
            "db0": {"keys": 1000, "expires": 100, "avg_ttl": 0},
        }
        if n["role"] == "master":
            d.update(role="master", master_repl_offset=n["offset"])
            reps = [r for r in self.nodes if r["master_id"] == n["id"]]
            d["connected_slaves"] = len(reps)
            for i, r in enumerate(reps):
                d[f"slave{i}"] = {"ip": r["host"], "port": r["port"], "state": "online",
                                  "offset": r["offset"], "lag": 0}
        else:
            master = self.by_id(n["master_id"])
            d.update(role="slave", master_host=master["host"], master_port=master["port"],
                     master_link_status=n["link"], master_last_io_seconds_ago=1,
                     master_sync_in_progress=0, slave_repl_offset=n["offset"],
                     master_repl_offset=n["offset"])
        return d

    def failover(self, addr, mode):
        rep = self.by_addr(addr)
        self.failover_calls.append((addr, mode))
        if not self.promote_on_failover:
            return
        master = self.by_id(rep["master_id"])
        rep["role"], rep["master_id"], rep["slots"] = "master", None, master["slots"]
        master["role"], master["master_id"], master["slots"] = "replica", rep["id"], None
        for n in self.nodes:  # other replicas of the old master follow the new one
            if n["master_id"] == master["id"]:
                n["master_id"] = rep["id"]

    def client(self, host, port):
        return FakeClient(self, f"{host}:{port}")

    def raw_client(self, host, port):
        return FakeNodeRaw(self, f"{host}:{port}")

    def put(self, addr, key, value, pttl=-1):
        """Store a string key on one node, whether or not that node owns its slot."""
        self.by_addr(addr).setdefault("data", {})[_b(key)] = {"type": "string", "v": _b(value), "pttl": pttl}


class FakeClient:
    def __init__(self, cluster, addr):
        self.cluster, self.addr = cluster, addr

    def _node(self):
        try:
            n = self.cluster.by_addr(self.addr)
        except StopIteration:
            raise RedisConnectionError(f"Error connecting to {self.addr}")
        if n["down"]:
            raise RedisConnectionError(f"Error connecting to {self.addr}")
        return n

    async def execute_command(self, *args):
        n = self._node()
        cmd = tuple(a.upper() if isinstance(a, str) else a for a in args)
        if cmd == ("CLUSTER", "NODES"):
            return self.cluster.nodes_text(n)
        if cmd == ("CLUSTER", "INFO"):
            return self.cluster.cluster_info()
        if cmd[:2] == ("CLUSTER", "COUNTKEYSINSLOT"):
            slot = int(cmd[2])
            return n.get("slot_keys", {}).get(slot, 0) + sum(1 for k in n.get("data", {}) if key_slot(k) == slot)
        if cmd[:2] == ("CLUSTER", "SETSLOT") and str(cmd[3]).upper() == "STABLE":
            n["open_slots"] = [t for t in n.get("open_slots", []) if not t.startswith(f"[{int(cmd[2])}-")]
            n.setdefault("setslot_calls", []).append(int(cmd[2]))
            return "OK"
        if cmd[:2] == ("CLUSTER", "FAILOVER"):
            self.cluster.failover(self.addr, cmd[2] if len(cmd) > 2 else "")
            return "OK"
        if cmd == ("INFO", "EVERYTHING"):
            return self.cluster.info(n)
        if cmd[:2] == ("CONFIG", "GET"):
            pat = args[2]
            items = n["config"].items() if pat == "*" else [(k, v) for k, v in n["config"].items() if k == pat]
            return dict(items)
        if cmd[:2] == ("CONFIG", "SET"):
            name, value = args[2], args[3]
            if name not in n["config"]:
                raise ResponseError(f"ERR Unknown option or number of arguments for CONFIG SET - '{name}'")
            if name == "maxmemory" and not str(value).isdigit():
                raise ResponseError("ERR CONFIG SET failed (possibly related to argument 'maxmemory') - argument must be a memory value")
            n["config"][name] = str(value)
            return "OK"
        if cmd == ("CONFIG", "REWRITE"):
            self.cluster.rewrites.append(self.addr)
            return "OK"
        raise NotImplementedError(cmd)

    async def info(self, section=None):
        return self.cluster.info(self._node())

    async def aclose(self):
        pass


# ---------------------------------------------------------------- keyspace for the console / explorer
import fnmatch  # noqa: E402

from redis.crc import key_slot  # noqa: E402
from redis.exceptions import MovedError, ResponseError  # noqa: E402

KEYLESS = {"PING", "DBSIZE", "INFO", "CLUSTER", "FLUSHALL", "CONFIG", "SCAN", "ECHO", "ROLE", "TIME"}


def _b(x):
    return x if isinstance(x, bytes) else str(x).encode()


class FakeKeyspace:
    """Keys live on the master that owns their slot; other nodes answer MOVED."""

    def __init__(self, cluster):
        self.cluster = cluster
        self.data: dict[bytes, tuple[str, object]] = {}
        self.ttl: dict[bytes, int] = {}
        self.calls: list[tuple[str, tuple]] = []

    def owner(self, key):
        slot = key_slot(key)
        return next(n for n in self.cluster.nodes
                    if n["role"] == "master" and n["slots"][0] <= slot <= n["slots"][1])

    def client(self, host, port):
        return FakeRawClient(self, f"{host}:{port}")


class FakePipeline:
    def __init__(self, client):
        self.client, self.queue = client, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def execute_command(self, *args):
        self.queue.append(args)

    async def execute(self, raise_on_error=True):
        out = []
        for args in self.queue:
            try:
                out.append(await self.client.execute_command(*args))
            except ResponseError as e:
                if raise_on_error:
                    raise
                out.append(e)
        return out


class FakeRawClient:
    def __init__(self, ks, addr):
        self.ks, self.addr = ks, addr

    def pipeline(self, transaction=False):
        return FakePipeline(self)

    def _here(self, key):
        owner = self.ks.owner(key)
        if f"{owner['host']}:{owner['port']}" != self.addr:
            raise MovedError(f"{key_slot(key)} {owner['host']}:{owner['port']}")

    def _mine(self):
        return sorted(k for k in self.ks.data if f"{self.ks.owner(k)['host']}:{self.ks.owner(k)['port']}" == self.addr)

    async def execute_command(self, *args):
        n = self.ks.cluster.by_addr(self.addr)
        if n["down"]:
            raise RedisConnectionError(f"Error connecting to {self.addr}")
        cmd = _b(args[0]).decode().upper()
        a = [_b(x) for x in args[1:]]
        self.ks.calls.append((self.addr, (cmd, *a)))
        d = self.ks.data
        if cmd == "COMMAND" and a[0].upper() == b"GETKEYS":
            sub = a[1].decode().upper()
            if sub in KEYLESS:
                raise ResponseError("The command has no key arguments")
            if sub == "MSET":
                return a[2::2]
            return [a[2]]
        if cmd == "PING":
            return b"PONG"
        if cmd == "DBSIZE":
            return len(self._mine())
        if cmd == "INFO":
            return b"# Server\r\nredis_version:7.4.1\r\n"
        if cmd == "FLUSHALL":
            for k in self._mine():
                del d[k]
            return b"OK"
        if cmd == "SCAN":
            cur = int(a[0])
            opts = {a[i].upper(): a[i + 1] for i in range(1, len(a) - 1, 2)}
            count = int(opts.get(b"COUNT", 10))
            keys = self._mine()
            batch = keys[cur:cur + count]
            nxt = cur + count if cur + count < len(keys) else 0
            pat = opts.get(b"MATCH", b"*")
            batch = [k for k in batch if fnmatch.fnmatchcase(k.decode("latin-1"), pat.decode("latin-1"))]
            if b"TYPE" in opts:
                batch = [k for k in batch if d[k][0] == opts[b"TYPE"].decode()]
            return [str(nxt).encode(), batch]
        if cmd in KEYLESS:
            raise ResponseError(f"unsupported in fake: {cmd}")
        key = a[1] if cmd in ("OBJECT", "MEMORY") else a[0]  # OBJECT ENCODING key, MEMORY USAGE key
        self._here(key)
        t, v = d.get(key, ("none", None))
        if cmd == "SET":
            d[key] = ("string", a[1])
            return b"OK"
        if cmd == "GET":
            return v if t == "string" else None
        if cmd == "MSET":
            if len({key_slot(k) for k in a[0::2]}) > 1:
                raise ResponseError("CROSSSLOT Keys in request don't hash to the same slot")
            for i in range(0, len(a), 2):
                d[a[i]] = ("string", a[i + 1])
            return b"OK"
        if cmd in ("DEL", "UNLINK"):
            return int(d.pop(key, None) is not None)
        if cmd == "EXISTS":
            return int(key in d)
        if cmd == "TYPE":
            return t.encode()
        if cmd == "PTTL":
            return -2 if key not in d else self.ks.ttl.get(key, -1)
        if cmd == "OBJECT":
            return {"string": b"embstr", "hash": b"listpack", "list": b"quicklist", "set": b"listpack",
                    "zset": b"listpack", "stream": b"stream"}.get(t)
        if cmd == "MEMORY":
            return 72 if key in d else None
        if cmd == "STRLEN":
            return len(v)
        if cmd == "GETRANGE":
            return v[int(a[1]):int(a[2]) + 1]
        if cmd in ("HLEN", "LLEN", "SCARD", "ZCARD", "XLEN"):
            return len(v)
        if cmd == "HSET":
            if t == "none":
                d[key] = ("hash", {})
            h = d[key][1]
            added = sum(1 for i in range(1, len(a), 2) if a[i] not in h)
            h.update({a[i]: a[i + 1] for i in range(1, len(a), 2)})
            return added
        if cmd in ("HSCAN", "SSCAN"):
            items = [x for kv in v.items() for x in kv] if cmd == "HSCAN" else sorted(v)
            return [b"0", items]
        if cmd == "LRANGE":
            start, stop = int(a[1]), int(a[2])
            return v[start:None if stop == -1 else stop + 1]
        if cmd == "ZRANGE":  # RESP3 shape, as redis-py 8 returns it
            start, stop = int(a[1]), int(a[2])
            ordered = sorted(v.items(), key=lambda kv: (kv[1], kv[0]))
            return [[m, s] for m, s in ordered[start:None if stop == -1 else stop + 1]]
        if cmd == "XRANGE":
            return [[eid, [x for kv in f.items() for x in kv]] for eid, f in v][: int(a[4])]
        raise ResponseError(f"unknown command '{cmd}'")


class FakeNodeRaw:
    """One node's own keyspace (node["data"]), with Redis Cluster's redirect rules: a key in a
    slot the node doesn't own is served only after ASKING, and only while the node marks that
    slot importing. Enough for resolving stray keys: GETKEYSINSLOT, DUMP, PTTL, TYPE, GETRANGE,
    DEL and RESTORE."""

    def __init__(self, cluster, addr):
        self.cluster, self.addr, self.asking = cluster, addr, False

    def pipeline(self, transaction=False):
        return FakePipeline(self)

    async def execute_command(self, *args):
        n = self.cluster.by_addr(self.addr)
        if n["down"]:
            raise RedisConnectionError(f"Error connecting to {self.addr}")
        cmd = _b(args[0]).decode().upper()
        a = [_b(x) for x in args[1:]]
        asking, self.asking = self.asking, False
        if cmd == "ASKING":
            self.asking = True
            return b"OK"
        d = n.setdefault("data", {})
        if cmd == "CLUSTER" and a[0].upper() == b"GETKEYSINSLOT":
            return [k for k in sorted(d) if key_slot(k) == int(a[1])][: int(a[2])]
        key = a[0]
        slot = key_slot(key)
        owns = n["role"] == "master" and n["slots"] and n["slots"][0] <= slot <= n["slots"][1]
        importing = any(t.startswith(f"[{slot}-<-") for t in n.get("open_slots", []))
        if not owns and not (asking and importing):
            o = next(m for m in self.cluster.nodes if m["role"] == "master" and m["slots"][0] <= slot <= m["slots"][1])
            raise MovedError(f"{slot} {o['host']}:{o['port']}")
        e = d.get(key)
        if cmd == "DUMP":
            return None if e is None else b"DUMP:" + e["type"].encode() + b":" + e["v"]
        if cmd == "PTTL":
            return -2 if e is None else e["pttl"]
        if cmd == "TYPE":
            return (e["type"] if e else "none").encode()
        if cmd == "GETRANGE":
            if e and e["type"] != "string":
                raise ResponseError("WRONGTYPE Operation against a key holding the wrong kind of value")
            return e["v"][int(a[1]):int(a[2]) + 1] if e else b""
        if cmd == "DEL":
            return int(d.pop(key, None) is not None)
        if cmd == "RESTORE":
            if key in d and b"REPLACE" not in [x.upper() for x in a[3:]]:
                raise ResponseError("BUSYKEY Target key name already exists.")
            _, typ, v = a[2].split(b":", 2)
            d[key] = {"type": typ.decode(), "v": v, "pttl": int(a[1]) or -1}
            n.setdefault("restores", []).append(key)
            return b"OK"
        raise NotImplementedError(cmd)
