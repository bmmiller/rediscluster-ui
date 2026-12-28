"""Redis Cluster discovery, live monitoring and failover."""
import asyncio
import base64
import hashlib
import logging
import os
import re
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from .config import settings

log = logging.getLogger("rcm.monitor")

TOTAL_SLOTS = 16384


# ------------------------------------------------------------------ config
@dataclass
class ConnConfig:
    """How to connect to every node in one cluster."""
    cluster_id: int
    name: str
    seed_host: str
    seed_port: int
    password: str
    username: str | None = None
    tls_enabled: bool = False
    tls_verify: bool = True
    tls_ca_cert: str | None = None
    tls_client_cert: str | None = None
    tls_client_key: str | None = None
    address_map: dict = field(default_factory=dict)  # "host:port" -> (host, port)
    known_nodes: list = field(default_factory=list)  # [(host, port)] fallback seeds
    poll_interval: float | None = None  # seconds between polls; None means POLL_INTERVAL
    _tmpfiles: list = field(default_factory=list, repr=False)

    def map_addr(self, host: str, port: int) -> tuple[str, int]:
        return self.address_map.get(f"{host}:{port}", (host, port))

    def client_kwargs(self) -> dict:
        kw = dict(
            password=self.password or None,
            username=self.username or None,
            socket_timeout=settings.REDIS_TIMEOUT,
            socket_connect_timeout=settings.REDIS_TIMEOUT,
            decode_responses=True,
            health_check_interval=0,
            retry_on_timeout=False,
            max_connections=8,
        )
        if self.tls_enabled:
            kw["ssl"] = True
            kw["ssl_cert_reqs"] = "required" if self.tls_verify else "none"
            kw["ssl_check_hostname"] = bool(self.tls_verify)
            if self.tls_ca_cert:
                kw["ssl_ca_data"] = self.tls_ca_cert
            if self.tls_client_cert and self.tls_client_key:
                if not self._tmpfiles:
                    self._tmpfiles = [_write_secret_file(self.tls_client_cert),
                                      _write_secret_file(self.tls_client_key)]
                kw["ssl_certfile"], kw["ssl_keyfile"] = self._tmpfiles
        return kw

    def cleanup(self):
        for p in self._tmpfiles:
            try:
                os.remove(p)
            except OSError:
                pass
        self._tmpfiles = []


def _write_secret_file(content: str) -> str:
    fd, path = tempfile.mkstemp(prefix="rcm-", suffix=".pem")
    with os.fdopen(fd, "w") as f:
        f.write(content)
    os.chmod(path, 0o600)
    return path


def parse_address_map(text: str | None) -> dict:
    """Lines of 'announced_host:port = reachable_host:port' (for NAT / Docker)."""
    out = {}
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" not in line:
            continue
        src, dst = (s.strip() for s in line.split("=", 1))
        dh, _, dp = dst.rpartition(":")
        if src and dh and dp.isdigit():
            out[src] = (dh, int(dp))
    return out


# ------------------------------------------------------------------ parsing
def parse_cluster_nodes(text: str) -> list[dict]:
    nodes = []
    for line in text.strip().splitlines():
        parts = line.split()
        if len(parts) < 8:
            continue
        node_id, addr, flags, master, ping_sent, pong_recv, epoch, link = parts[:8]
        hostname = ""
        if "," in addr:
            addr, hostname = addr.split(",", 1)
            hostname = hostname.split(",")[0]
        hostport = addr.split("@")[0]
        host, _, port = hostport.rpartition(":")
        flag_list = flags.split(",")
        slots, migrating = [], []
        for s in parts[8:]:
            if s.startswith("["):
                migrating.append(s)
            elif "-" in s:
                a, b = s.split("-")
                slots.append([int(a), int(b)])
            else:
                slots.append([int(s), int(s)])
        nodes.append({
            "id": node_id,
            "host": host or hostname,
            "hostname": hostname,
            "port": int(port) if port.isdigit() else 0,
            "flags": flag_list,
            "role": "master" if "master" in flag_list else ("replica" if "slave" in flag_list else "unknown"),
            "master_id": None if master == "-" else master,
            "myself": "myself" in flag_list,
            "failing": "fail" in flag_list,
            "pfail": "fail?" in flag_list,
            "handshake": "handshake" in flag_list or "noaddr" in flag_list,
            "config_epoch": int(epoch),
            "link_state": link,
            "slots": slots,
            "slot_count": sum(b - a + 1 for a, b in slots),
            "migrating": migrating,
        })
    return nodes


def _num(d: dict, k: str, default=0):
    v = d.get(k, default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def summarize_info(info: dict, prev: dict | None, now: float) -> dict:
    """Pick useful fields from INFO and compute rates against the previous sample."""
    hits, misses = _num(info, "keyspace_hits"), _num(info, "keyspace_misses")
    cpu_total = _num(info, "used_cpu_sys") + _num(info, "used_cpu_user")
    keys = expires = 0
    keyspace = {}
    for k, v in info.items():
        if k.startswith("db") and k[2:].isdigit() and isinstance(v, dict):
            keyspace[k] = v
            keys += int(v.get("keys", 0))
            expires += int(v.get("expires", 0))
    errors = sum(
        int(v.get("count", 0)) if isinstance(v, dict) else 0
        for k, v in info.items() if k.startswith("errorstat_")
    )
    maxmem = _num(info, "maxmemory")
    used = _num(info, "used_memory")
    m = {
        "version": info.get("redis_version") or info.get("valkey_version"),
        "mode": info.get("redis_mode"),
        "os": info.get("os"),
        "uptime": int(_num(info, "uptime_in_seconds")),
        "role": info.get("role"),
        "clients": int(_num(info, "connected_clients")),
        "blocked_clients": int(_num(info, "blocked_clients")),
        "maxclients": int(_num(info, "maxclients")),
        "used_memory": int(used),
        "used_memory_rss": int(_num(info, "used_memory_rss")),
        "used_memory_peak": int(_num(info, "used_memory_peak")),
        "maxmemory": int(maxmem),
        "maxmemory_policy": info.get("maxmemory_policy"),
        "mem_pct": round(used / maxmem * 100, 1) if maxmem else None,
        "frag_ratio": _num(info, "mem_fragmentation_ratio", None),
        "ops": int(_num(info, "instantaneous_ops_per_sec")),
        "in_kbps": _num(info, "instantaneous_input_kbps"),
        "out_kbps": _num(info, "instantaneous_output_kbps"),
        "total_commands": int(_num(info, "total_commands_processed")),
        "total_connections": int(_num(info, "total_connections_received")),
        "rejected_connections": int(_num(info, "rejected_connections")),
        "keyspace_hits": int(hits),
        "keyspace_misses": int(misses),
        "hit_rate": round(hits / (hits + misses) * 100, 2) if hits + misses else None,
        "expired_keys": int(_num(info, "expired_keys")),
        "evicted_keys": int(_num(info, "evicted_keys")),
        "keys": keys,
        "expires": expires,
        "keyspace": keyspace,
        "errors_total": errors,
        "rdb_last_bgsave_status": info.get("rdb_last_bgsave_status"),
        "rdb_changes_since_last_save": int(_num(info, "rdb_changes_since_last_save")),
        "rdb_last_save_time": int(_num(info, "rdb_last_save_time")),
        "rdb_bgsave_in_progress": bool(_num(info, "rdb_bgsave_in_progress")),
        "aof_enabled": bool(_num(info, "aof_enabled")),
        "aof_last_write_status": info.get("aof_last_write_status"),
        "aof_rewrite_in_progress": bool(_num(info, "aof_rewrite_in_progress")),
        "loading": bool(_num(info, "loading")),
        "connected_slaves": int(_num(info, "connected_slaves")),
        "master_repl_offset": int(_num(info, "master_repl_offset")),
        "master_link_status": info.get("master_link_status"),
        "master_last_io_seconds_ago": info.get("master_last_io_seconds_ago"),
        "master_sync_in_progress": bool(_num(info, "master_sync_in_progress")),
        "slave_repl_offset": int(_num(info, "slave_repl_offset")),
        "replicas": [
            {"ip": v.get("ip"), "port": v.get("port"), "state": v.get("state"),
             "offset": int(v.get("offset", 0)), "lag": v.get("lag")}
            for k, v in sorted(info.items()) if k.startswith("slave") and k[5:].isdigit() and isinstance(v, dict)
        ],
        "cpu_sys": _num(info, "used_cpu_sys"),
        "cpu_user": _num(info, "used_cpu_user"),
        "cpu_pct": None,
        "commands_per_sec": None,
        "net_in_total": int(_num(info, "total_net_input_bytes")),
        "net_out_total": int(_num(info, "total_net_output_bytes")),
        "lazyfree_pending": int(_num(info, "lazyfree_pending_objects")),
        "_cpu_total": cpu_total,
        "_ts": now,
    }
    if prev and now > prev["_ts"]:
        dt = now - prev["_ts"]
        m["cpu_pct"] = round(max(0.0, (cpu_total - prev["_cpu_total"]) / dt * 100), 1)
        m["commands_per_sec"] = round(max(0, m["total_commands"] - prev["total_commands"]) / dt, 1)
    return m


OPEN_SLOT_RE = re.compile(r"^\[(\d+)-([<>])-([0-9A-Za-z]+)\]$")


MAX_STRAY_KEYS = 100  # stray keys per slot that the stuck-slot fix resolves itself


def _show(b: bytes) -> str:
    return bytes(b).decode("utf-8", "backslashreplace")


def public(obj):
    """Drop internal ("_"-prefixed) fields, such as DUMP payloads, before returning to a client."""
    if isinstance(obj, dict):
        return {k: public(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [public(v) for v in obj]
    return obj


def find_open_slots(nodes: list[dict]) -> list[dict]:
    """Slots a node marks as importing or migrating, from each node's own CLUSTER NODES line
    (the only place Redis shows them). Left behind by an interrupted slot migration."""
    by_id = {n["id"]: n for n in nodes}
    out = []
    for n in nodes:
        me = next((v for v in n.get("_view") or [] if v["myself"]), None)
        for tok in (me or {}).get("migrating", []):
            m = OPEN_SLOT_RE.match(tok)
            if not m:
                continue
            slot, way, peer = m.groups()
            out.append({"slot": int(slot), "node_id": n["id"], "addr": n["addr"],
                        "state": "importing" if way == "<" else "migrating",
                        "peer_id": peer, "peer_addr": by_id[peer]["addr"] if peer in by_id else peer[:8]})
    return sorted(out, key=lambda o: (o["slot"], o["addr"]))


def view_issues(nodes: list[dict], open_slots: list[dict] | None = None) -> list[str]:
    """Problems only visible by asking every node: open slots and disagreeing views.

    Nodes that disagree about who owns slots, or who has failed, make the cluster look
    healthy or not depending on which node is asked."""
    by_id = {n["id"]: n for n in nodes}
    addr = lambda nid: by_id[nid]["addr"] if nid in by_id else nid[:8]  # noqa: E731
    out = []
    views = {n["id"]: n["_view"] for n in nodes if n.get("_view")}
    for o in find_open_slots(nodes) if open_slots is None else open_slots:
        out.append(f"slot {o['slot']} is stuck {'importing from' if o['state'] == 'importing' else 'migrating to'} "
                   f"{o['peer_addr']} on {o['addr']} (an interrupted slot migration: use Clear stuck slots, "
                   "or redis-cli --cluster fix)")

    def owners(view):
        return {(a, b): v["id"] for v in view if v["role"] == "master" for a, b in v["slots"]}

    def failed(view):
        return {v["id"] for v in view if v["failing"]}

    if len(views) > 1:
        ref_id = min(views, key=lambda i: by_id[i]["addr"])
        ref = views[ref_id]
        for nid, view in views.items():
            if nid == ref_id:
                continue
            if owners(view) != owners(ref):
                out.append(f"{addr(nid)} and {addr(ref_id)} disagree about which master owns which slots")
            for f in failed(view) - failed(ref):
                out.append(f"{addr(nid)} sees {addr(f)} as failed, {addr(ref_id)} does not")
            for f in failed(ref) - failed(view):
                out.append(f"{addr(ref_id)} sees {addr(f)} as failed, {addr(nid)} does not")
    return list(dict.fromkeys(out))


def node_health(node: dict) -> tuple[str, list[str]]:
    """Return ('ok'|'warn'|'error', reasons)."""
    issues_err, issues_warn = [], []
    if not node.get("reachable"):
        issues_err.append("unreachable: " + (node.get("error") or "no response"))
    if node.get("failing"):
        issues_err.append("flagged FAIL by cluster")
    elif node.get("pfail"):
        issues_warn.append("flagged PFAIL (possibly failing)")
    if node.get("link_state") == "disconnected" and not node.get("myself"):
        issues_warn.append("cluster bus link disconnected")
    m = node.get("metrics") or {}
    if m:
        if node.get("role") == "replica" and m.get("master_link_status") not in (None, "up"):
            issues_err.append(f"replication link {m.get('master_link_status')}")
        if m.get("master_sync_in_progress"):
            issues_warn.append("full sync in progress")
        if m.get("loading"):
            issues_warn.append("loading dataset")
        if m.get("mem_pct") is not None:
            if m["mem_pct"] >= 95:
                issues_err.append(f"memory {m['mem_pct']}% of maxmemory")
            elif m["mem_pct"] >= 85:
                issues_warn.append(f"memory {m['mem_pct']}% of maxmemory")
        if m.get("frag_ratio") and m["frag_ratio"] > 1.5 and m.get("used_memory", 0) > 64 * 1024 * 1024:
            issues_warn.append(f"fragmentation ratio {m['frag_ratio']}")
        if m.get("rdb_last_bgsave_status") == "err":
            issues_err.append("last RDB save failed")
        if m.get("aof_enabled") and m.get("aof_last_write_status") == "err":
            issues_err.append("last AOF write failed")
        if node.get("repl_lag_bytes", 0) > 10 * 1024 * 1024:
            issues_warn.append(f"replica {node['repl_lag_bytes'] // 1024} KiB behind")
        if m.get("maxclients") and m["clients"] >= 0.9 * m["maxclients"]:
            issues_warn.append("client connections near maxclients")
    if issues_err:
        return "error", issues_err + issues_warn
    if issues_warn:
        return "warn", issues_warn
    return "ok", []


# ------------------------------------------------------------------ monitor
HISTORY_FIELDS = ("ops", "used_memory", "clients", "in_kbps", "out_kbps", "cpu_pct", "hit_rate", "keys")


class ClusterMonitor:
    def __init__(self, cfg: ConnConfig):
        self.cfg = cfg
        self.clients: dict[str, aioredis.Redis] = {}
        self.raw_clients: dict[str, aioredis.Redis] = {}
        self.state: dict = {"status": "pending", "nodes": [], "error": None}
        self.prev_metrics: dict[str, dict] = {}
        self.history: dict[str, deque] = {}
        self.cluster_history: deque = deque(maxlen=settings.HISTORY_POINTS)
        self.lock = asyncio.Lock()
        self.events: deque = deque(maxlen=100)  # role changes, node up/down
        self._last_roles: dict[str, str] = {}
        self._last_reach: dict[str, bool] = {}
        self._via_hp: tuple[str, int] = (cfg.seed_host, cfg.seed_port)

    # -- connections
    def client(self, host: str, port: int) -> aioredis.Redis:
        key = f"{host}:{port}"
        c = self.clients.get(key)
        if c is None:
            c = aioredis.Redis(host=host, port=port, **self.cfg.client_kwargs())
            self.clients[key] = c
        return c

    def raw_client(self, host: str, port: int) -> aioredis.Redis:
        """Client for the console and explorer: bytes in, bytes out, no reply post-processing."""
        key = f"{host}:{port}"
        c = self.raw_clients.get(key)
        if c is None:
            kw = self.cfg.client_kwargs()
            kw["decode_responses"] = False
            c = aioredis.Redis(host=host, port=port, **kw)
            c.response_callbacks.clear()
            self.raw_clients[key] = c
        return c

    async def close(self):
        for c in [*self.clients.values(), *self.raw_clients.values()]:
            try:
                await c.aclose()
            except Exception:
                pass
        self.clients.clear()
        self.raw_clients.clear()
        self.cfg.cleanup()

    def _candidates(self) -> list[tuple[str, int]]:
        seen, out = set(), []
        # Keep asking the node that answered last time, so the cluster layout doesn't switch
        # between nodes' views on every poll; then the others, in a fixed order.
        via = self.state.get("via")
        last = [tuple(self.state["via_hp"])] if via and self.state.get("via_hp") else []
        prefer = last + sorted((n["addr_host"], n["addr_port"]) for n in self.state.get("nodes", [])
                               if n.get("reachable"))
        for hp in prefer + [self.cfg.map_addr(self.cfg.seed_host, self.cfg.seed_port)] + [
            self.cfg.map_addr(h, p) for h, p in self.cfg.known_nodes
        ]:
            if hp not in seen:
                seen.add(hp)
                out.append(hp)
        return out

    async def _topology(self) -> tuple[list[dict], dict, str]:
        errors = []
        for host, port in self._candidates():
            try:
                c = self.client(host, port)
                raw = await c.execute_command("CLUSTER", "NODES")
                cinfo = await c.execute_command("CLUSTER", "INFO")
                if isinstance(cinfo, str):
                    cinfo = dict(l.split(":", 1) for l in cinfo.strip().splitlines() if ":" in l)
                self._via_hp = (host, port)
                return parse_cluster_nodes(raw), cinfo, f"{host}:{port}"
            except RedisError as e:
                msg = str(e)
                if "cluster support disabled" in msg.lower():
                    raise RuntimeError(f"{host}:{port} is not running in cluster mode") from e
                errors.append(f"{host}:{port}: {msg}")
            except (OSError, asyncio.TimeoutError) as e:
                errors.append(f"{host}:{port}: {e or type(e).__name__}")
        raise RuntimeError("No reachable node. " + "; ".join(errors[:4]))

    async def _node_info(self, n: dict, now: float) -> None:
        try:
            c = self.client(n["addr_host"], n["addr_port"])
            info = await asyncio.wait_for(c.info("everything"), settings.REDIS_TIMEOUT + 1)
            try:  # this node's own view of the cluster, compared with the others' below
                n["_view"] = parse_cluster_nodes(await asyncio.wait_for(
                    c.execute_command("CLUSTER", "NODES"), settings.REDIS_TIMEOUT + 1))
            except Exception:  # noqa: BLE001
                n["_view"] = None
            prev = self.prev_metrics.get(n["id"])
            m = summarize_info(info, prev, now)
            self.prev_metrics[n["id"]] = m
            n["metrics"] = {k: v for k, v in m.items() if not k.startswith("_")}
            n["reachable"] = True
        except Exception as e:  # noqa: BLE001
            n["reachable"] = False
            n["error"] = str(e) or type(e).__name__
            n["metrics"] = None

    async def refresh(self) -> dict:
        async with self.lock:
            now = time.time()
            try:
                nodes, cinfo, via = await self._topology()
            except Exception as e:  # noqa: BLE001
                self.state = {**self.state, "status": "error", "error": str(e), "updated": now,
                              "health": "error", "issues": [str(e)]}
                for n in self.state.get("nodes", []):
                    n["reachable"] = False
                return self.state

            for n in nodes:
                n["addr_host"], n["addr_port"] = self.cfg.map_addr(n["host"], n["port"])
                n["addr"] = f"{n['host']}:{n['port']}"
            live = [n for n in nodes if not n["handshake"] and n["port"]]
            await asyncio.gather(*(self._node_info(n, now) for n in live))
            for n in nodes:
                n.setdefault("reachable", False)

            by_id = {n["id"]: n for n in nodes}
            first_poll = not self._last_roles
            for n in nodes:
                n["replica_ids"] = [r["id"] for r in nodes if r["master_id"] == n["id"]]
                n["repl_lag_bytes"] = 0
                if n["role"] == "replica" and n.get("metrics"):
                    master = by_id.get(n["master_id"])
                    if master and master.get("metrics"):
                        n["repl_lag_bytes"] = max(
                            0, master["metrics"]["master_repl_offset"] - n["metrics"]["slave_repl_offset"])
                n["health"], n["issues"] = node_health(n)
                self._track_events(n, now, first_poll)

            # Drop clients for nodes that left the cluster
            keep = {f"{n['addr_host']}:{n['addr_port']}" for n in nodes}
            for pool in (self.clients, self.raw_clients):
                for k in list(pool):
                    if k not in keep and k != f"{self.cfg.seed_host}:{self.cfg.seed_port}":
                        asyncio.create_task(pool.pop(k).aclose())

            open_slots = find_open_slots(nodes)
            consistency = view_issues(nodes, open_slots)
            for n in nodes:
                n.pop("_view", None)
            self.state = self._build_state(nodes, cinfo, via, now, consistency)
            self.state["via_hp"] = list(self._via_hp)
            self.state["open_slots"] = open_slots
            self._append_history(nodes, now)
            return self.state

    def _track_events(self, n: dict, now: float, first_poll: bool):
        nid, role, reach = n["id"], n["role"], n.get("reachable", False)
        if nid in self._last_roles and self._last_roles[nid] != role:
            self.events.appendleft({"ts": now, "node": n["addr"], "msg": f"role changed {self._last_roles[nid]} → {role}"})
        if nid in self._last_reach and self._last_reach[nid] != reach:
            self.events.appendleft({"ts": now, "node": n["addr"], "msg": "node reachable again" if reach else "node unreachable"})
        if nid not in self._last_roles and not first_poll:
            self.events.appendleft({"ts": now, "node": n["addr"], "msg": f"node joined as {role}"})
        self._last_roles[nid], self._last_reach[nid] = role, reach

    def _build_state(self, nodes, cinfo, via, now, consistency: list[str] | None = None) -> dict:
        masters = [n for n in nodes if n["role"] == "master" and n["slot_count"] > 0]
        covered = sum(n["slot_count"] for n in masters if not n["failing"])
        m_ok = [n["metrics"] for n in nodes if n.get("metrics")]
        agg = {
            "ops": sum(m["ops"] for m in m_ok),
            "used_memory": sum(m["used_memory"] for m in m_ok),
            "clients": sum(m["clients"] for m in m_ok),
            "in_kbps": round(sum(m["in_kbps"] for m in m_ok), 2),
            "out_kbps": round(sum(m["out_kbps"] for m in m_ok), 2),
            "keys": sum(n["metrics"]["keys"] for n in masters if n.get("metrics")),
            "expires": sum(n["metrics"]["expires"] for n in masters if n.get("metrics")),
            "evicted_keys": sum(m["evicted_keys"] for m in m_ok),
            "expired_keys": sum(m["expired_keys"] for m in m_ok),
            "rejected_connections": sum(m["rejected_connections"] for m in m_ok),
            "errors_total": sum(m["errors_total"] for m in m_ok),
        }
        hits = sum(m["keyspace_hits"] for m in m_ok)
        misses = sum(m["keyspace_misses"] for m in m_ok)
        agg["keyspace_hits"], agg["keyspace_misses"] = hits, misses
        agg["hit_rate"] = round(hits / (hits + misses) * 100, 2) if hits + misses else None
        versions = sorted({m["version"] for m in m_ok if m.get("version")})

        issues, health = [], "ok"
        if cinfo.get("cluster_state") != "ok":
            issues.append(f"cluster_state is {cinfo.get('cluster_state')}")
            health = "error"
        if covered < TOTAL_SLOTS:
            issues.append(f"{TOTAL_SLOTS - covered} hash slots not covered by a healthy master")
            health = "error"
        for n in masters:
            if not any(not by["failing"] for by in nodes if by["master_id"] == n["id"]):
                issues.append(f"master {n['addr']} has no healthy replica")
                health = "error" if health == "error" else "warn"
        bad = [n for n in nodes if n["health"] != "ok"]
        for n in bad:
            issues.append(f"{n['addr']}: {', '.join(n['issues'])}")
            if n["health"] == "error" and health != "error":
                health = "warn" if n.get("role") == "replica" else "error"
            elif health == "ok":
                health = "warn"
        if len(versions) > 1:
            issues.append("mixed Redis versions: " + ", ".join(versions))
            health = "warn" if health == "ok" else health
        if consistency:
            issues.extend(consistency)
            health = "warn" if health == "ok" else health

        # Shard view: each master with its replicas
        shards = []
        for mnode in sorted([n for n in nodes if n["role"] == "master"],
                            key=lambda n: (n["slots"][0][0] if n["slots"] else TOTAL_SLOTS, n["addr"])):
            shards.append({"master": mnode["id"], "replicas": mnode["replica_ids"], "slots": mnode["slots"],
                           "slot_count": mnode["slot_count"]})
        orphans = [n["id"] for n in nodes if n["role"] == "replica" and n["master_id"] not in {s["master"] for s in shards}]

        return {
            "status": "ok", "error": None, "updated": now, "via": via,
            "health": health, "issues": issues,
            "cluster_info": cinfo,
            "slots_covered": covered,
            "node_count": len(nodes),
            "master_count": len([n for n in nodes if n["role"] == "master"]),
            "replica_count": len([n for n in nodes if n["role"] == "replica"]),
            "reachable_count": len([n for n in nodes if n.get("reachable")]),
            "versions": versions,
            "totals": agg,
            "nodes": nodes,
            "shards": shards,
            "orphan_replicas": orphans,
            "events": list(self.events)[:30],
        }

    def _append_history(self, nodes, now):
        for n in nodes:
            m = n.get("metrics")
            if not m:
                continue
            h = self.history.setdefault(n["id"], deque(maxlen=settings.HISTORY_POINTS))
            h.append([round(now, 1)] + [m.get(f) for f in HISTORY_FIELDS])
        t = self.state["totals"]
        self.cluster_history.append([round(now, 1)] + [t.get(f) if f != "cpu_pct" else None for f in HISTORY_FIELDS])
        live_ids = {n["id"] for n in nodes}
        for nid in list(self.history):
            if nid not in live_ids:
                del self.history[nid]

    def summary(self) -> dict:
        s = self.state
        return {
            "id": self.cfg.cluster_id, "name": self.cfg.name,
            "status": s.get("status"), "health": s.get("health", "pending"),
            "error": s.get("error"), "issues": s.get("issues", [])[:5],
            "updated": s.get("updated"),
            "node_count": s.get("node_count", 0), "master_count": s.get("master_count", 0),
            "replica_count": s.get("replica_count", 0), "reachable_count": s.get("reachable_count", 0),
            "slots_covered": s.get("slots_covered", 0), "versions": s.get("versions", []),
            "totals": s.get("totals", {}),
            "cluster_state": (s.get("cluster_info") or {}).get("cluster_state"),
            "tls": self.cfg.tls_enabled,
            "nodes": self._summary_nodes(),
        }

    def _summary_nodes(self) -> list[dict]:
        """The figures the overview shows per node: each master followed by its replicas."""
        by_id = {n["id"]: n for n in self.state.get("nodes", [])}
        order = [i for s in self.state.get("shards", []) for i in (s["master"], *s["replicas"])]
        order += [i for i in by_id if i not in order]  # orphan replicas, nodes still joining
        out = []
        for n in (by_id[i] for i in order if i in by_id):
            m = n.get("metrics") or {}
            out.append({"id": n["id"], "addr": n["addr"], "role": n["role"], "health": n["health"],
                        "reachable": n["reachable"], "slot_count": n["slot_count"],
                        "repl_lag_bytes": n["repl_lag_bytes"],
                        **{k: m.get(k) for k in ("ops", "used_memory", "mem_pct", "clients", "cpu_pct", "uptime")}})
        return out

    def find_node(self, node_id: str) -> dict | None:
        return next((n for n in self.state.get("nodes", []) if n["id"] == node_id), None)

    # -- actions
    async def failover(self, node_id: str, mode: str = "") -> dict:
        n = self.find_node(node_id)
        if not n:
            raise ValueError("Unknown node")
        c = self.client(n["addr_host"], n["addr_port"])
        info = await c.info("replication")
        if info.get("role") != "slave":
            raise ValueError(f"{n['addr']} is not a replica; failover must be run on a replica")
        if not mode and info.get("master_link_status") != "up":
            raise ValueError(f"{n['addr']} has no working link to its master "
                             f"(master_link_status={info.get('master_link_status')}); "
                             "a graceful failover needs the master. Use FORCE.")
        args = ["CLUSTER", "FAILOVER"]
        if mode:
            if mode.upper() not in ("FORCE", "TAKEOVER"):
                raise ValueError("mode must be '', 'force' or 'takeover'")
            args.append(mode.upper())
        await c.execute_command(*args)
        # Wait for the promotion to happen (manual failover normally takes < 2s)
        deadline = time.time() + 15
        while time.time() < deadline:
            await asyncio.sleep(0.5)
            try:
                role = (await c.info("replication")).get("role")
            except Exception:  # noqa: BLE001
                continue
            if role == "master":
                asyncio.create_task(self.refresh())
                return {"ok": True, "message": f"{n['addr']} promoted to master"}
        asyncio.create_task(self.refresh())
        return {"ok": False, "message": "Failover was requested but the node was not promoted within 15s. "
                                        "Redis masters refuse to vote for a second failover of the same shard "
                                        "within 2 × cluster-node-timeout, so if this shard just failed over, "
                                        "wait and retry. If the master is down, use FORCE."}

    # -- stuck slots (interrupted slot migrations)
    def _slot_owner(self, slot: int) -> dict | None:
        for n in self.state.get("nodes", []):
            if n["role"] == "master" and any(a <= slot <= b for a, b in n["slots"]):
                return n
        return None

    async def plan_open_slots(self) -> list[dict]:
        """For each stuck slot: its owner, where its keys are, and what clearing it takes.

        Clearing runs CLUSTER SETSLOT <slot> STABLE on each marked node. Keys of the slot on a
        node that doesn't own it ("stray" keys, typically from an old snapshot loaded at restart,
        which is also what makes Redis mark the slot importing) are resolved first, key by key:
        a copy identical to the owner's is deleted, a key the owner lacks is moved to it, and
        for copies that differ the caller picks which one to keep (the owner's by default)."""
        await self.refresh()
        entries = self.state.get("open_slots", [])
        nodes = {n["id"]: n for n in self.state.get("nodes", [])}
        by_addr = {n["addr"]: n for n in nodes.values()}
        plan = []
        for slot in sorted({e["slot"] for e in entries}):
            marks = [e for e in entries if e["slot"] == slot]
            owner = self._slot_owner(slot)
            ask = {n["id"] for n in nodes.values() if n["role"] == "master"} | {e["node_id"] for e in marks}
            keys = {}
            for nid in sorted(ask, key=lambda i: nodes[i]["addr"] if i in nodes else i):
                n = nodes.get(nid)
                if not n:
                    continue
                try:
                    keys[n["addr"]] = int(await self.client(n["addr_host"], n["addr_port"]).execute_command(
                        "CLUSTER", "COUNTKEYSINSLOT", slot))
                except Exception:  # noqa: BLE001
                    keys[n["addr"]] = None
            unknown = [a for a, k in keys.items() if k is None]
            stray = {a: k for a, k in keys.items() if k and (owner is None or a != owner["addr"])}
            strays, reason = [], ""
            if owner is None:
                reason = "No master owns this slot. Use redis-cli --cluster fix."
            elif unknown:
                reason = "Could not count the slot's keys on " + ", ".join(unknown) + "."
            elif sum(stray.values()) > MAX_STRAY_KEYS:
                reason = (f"{sum(stray.values())} keys are on nodes that don't own the slot, too many to "
                          "resolve here. Use redis-cli --cluster fix.")
            elif stray:
                try:
                    strays = await self._stray_keys(slot, owner, [by_addr[a] for a in stray])
                    found = sum(1 for s in strays for c in s["copies"] if not c["owner"])
                    if found != sum(stray.values()):
                        reason = "The slot's keys changed while they were being checked. Check again."
                except RedisError as e:
                    reason = (f"Could not read the keys on the nodes that don't own the slot ({e}). "
                              "Use redis-cli --cluster fix.")
            plan.append({"slot": slot, "owner": owner["addr"] if owner else None, "keys": keys,
                         "marks": marks, "strays": strays, "safe": not reason, "reason": reason,
                         "commands": [f"{e['addr']}: CLUSTER SETSLOT {slot} STABLE" for e in marks]})
        return plan

    async def _read_copy(self, n: dict, key: bytes) -> dict | None:
        """One node's copy of a key. ASKING (one-shot, so before each command, all on one
        connection) lets a node that marks the slot importing serve a key it doesn't own."""
        async with self.raw_client(n["addr_host"], n["addr_port"]).pipeline(transaction=False) as p:
            for cmd in (("DUMP", key), ("PTTL", key), ("TYPE", key), ("GETRANGE", key, 0, 119)):
                p.execute_command("ASKING")
                p.execute_command(*cmd)
            r = await p.execute(raise_on_error=False)
        dump, pttl, typ, head = r[1], r[3], r[5], r[7]
        for x in (r[0], dump, pttl, typ):
            if isinstance(x, Exception):
                raise x
        if dump is None:
            return None
        typ = typ.decode() if isinstance(typ, bytes) else str(typ)
        return {"addr": n["addr"], "type": typ, "ttl_ms": int(pttl) if int(pttl) > 0 else None,
                "digest": hashlib.sha256(bytes(dump)).hexdigest()[:10],
                "preview": _show(head) if typ == "string" and isinstance(head, bytes) else None,
                "_dump": bytes(dump), "_pttl": int(pttl)}

    async def _stray_keys(self, slot: int, owner: dict, holders: list[dict]) -> list[dict]:
        names: dict[bytes, list[dict]] = {}
        for n in holders:
            ks = await self.raw_client(n["addr_host"], n["addr_port"]).execute_command(
                "CLUSTER", "GETKEYSINSLOT", slot, MAX_STRAY_KEYS)
            for k in ks:
                names.setdefault(bytes(k), []).append(n)
        out = []
        for key in sorted(names):
            own = await self._read_copy(owner, key)
            copies = [c for c in [own] + [await self._read_copy(n, key) for n in names[key]] if c]
            for c in copies:
                c["owner"] = c["addr"] == owner["addr"]
            others = [c for c in copies if not c["owner"]]
            if not others:
                continue
            same = len({c["digest"] for c in copies}) == 1
            out.append({"key": _show(key), "key_b64": base64.b64encode(key).decode(), "_key": key,
                        "status": ("duplicate" if own else "missing") if same else "conflict",
                        "copies": copies, "default": owner["addr"] if own else others[0]["addr"]})
        return out

    async def _resolve_stray(self, owner: dict, s: dict, keep: str | None) -> dict:
        copies = {c["addr"]: c for c in s["copies"]}
        win = copies.get(keep) or copies[s["default"]]
        own = copies.get(owner["addr"])
        done = []
        if not win["owner"] and (own is None or own["digest"] != win["digest"]):
            args = ["RESTORE", s["_key"], max(win["_pttl"], 0), win["_dump"]] + (["REPLACE"] if own else [])
            await self.raw_client(owner["addr_host"], owner["addr_port"]).execute_command(*args)
            done.append(f"{'replaced' if own else 'copied'} on the owner with the copy from {win['addr']}")
        nodes = {n["addr"]: n for n in self.state.get("nodes", [])}
        for c in s["copies"]:
            if c["owner"]:
                continue
            n = nodes[c["addr"]]
            async with self.raw_client(n["addr_host"], n["addr_port"]).pipeline(transaction=False) as p:
                p.execute_command("ASKING")
                p.execute_command("DEL", s["_key"])
                await p.execute()
        done.append("deleted on " + ", ".join(c["addr"] for c in s["copies"] if not c["owner"]))
        return {"key": s["key"], "status": s["status"], "kept": win["addr"], "message": "; ".join(done)}

    async def fix_open_slots(self, slots: list[int] | None = None,
                             keep: dict[tuple[int, str], str] | None = None) -> dict:
        """Resolve stray keys, then clear the marks, for the slots plan_open_slots finds safe.
        keep maps (slot, key_b64) to the address whose copy wins when copies differ."""
        keep = keep or {}
        plan = await self.plan_open_slots()
        nodes = {n["id"]: n for n in self.state.get("nodes", [])}
        results = []
        for p in plan:
            if slots is not None and p["slot"] not in slots:
                continue
            if not p["safe"]:
                results.append({"slot": p["slot"], "ok": False, "message": p["reason"], "keys": []})
                continue
            owner = next(n for n in nodes.values() if n["addr"] == p["owner"])
            errors, done = [], []
            for s in p["strays"]:
                try:
                    done.append(await self._resolve_stray(owner, s, keep.get((p["slot"], s["key_b64"]))))
                except RedisError as ex:
                    errors.append(f"key {s['key']}: {ex}")
            if not errors:  # marks only go once no stray key is left
                for e in p["marks"]:
                    n = nodes.get(e["node_id"])
                    try:
                        await self.client(n["addr_host"], n["addr_port"]).execute_command(
                            "CLUSTER", "SETSLOT", p["slot"], "STABLE")
                    except Exception as ex:  # noqa: BLE001
                        errors.append(f"{e['addr']}: {ex}")
            results.append({"slot": p["slot"], "ok": not errors, "keys": done,
                            "message": "; ".join(errors) or f"cleared on {', '.join(e['addr'] for e in p['marks'])}"})
        await self.refresh()
        return {"results": results, "remaining": len(self.state.get("open_slots", []))}

    async def node_details(self, node_id: str) -> dict:
        n = self.find_node(node_id)
        if not n:
            raise ValueError("Unknown node")
        c = self.client(n["addr_host"], n["addr_port"])
        out = {"node": n}

        async def safe(name, coro):
            try:
                out[name] = await asyncio.wait_for(coro, settings.REDIS_TIMEOUT + 1)
            except Exception as e:  # noqa: BLE001
                out[name] = {"error": str(e)}

        await safe("info_raw", c.execute_command("INFO", "everything"))
        await safe("slowlog", c.slowlog_get(50))
        await safe("clients", c.client_list())
        await safe("latency", c.execute_command("LATENCY", "LATEST"))
        await safe("config", c.config_get("*"))
        if isinstance(out.get("clients"), list):
            out["client_count"] = len(out["clients"])
            out["clients"] = out["clients"][:200]
        if isinstance(out.get("info_raw"), dict):  # redis-py may parse INFO
            out["info_raw"] = "\n".join(f"{k}:{v}" for k, v in out["info_raw"].items())
        if isinstance(out.get("config"), dict):
            secret = ("requirepass", "masterauth", "tls-key-file-pass", "tls-client-key-file-pass")
            out["config"] = {k: ("********" if k in secret and v else v) for k, v in sorted(out["config"].items())}
        return out

    def history_payload(self, node_id: str | None = None) -> dict:
        if node_id:
            return {"fields": ["ts", *HISTORY_FIELDS], "rows": list(self.history.get(node_id, []))}
        return {"fields": ["ts", *HISTORY_FIELDS], "rows": list(self.cluster_history),
                "nodes": {nid: list(h) for nid, h in self.history.items()}}


# ------------------------------------------------------------------ manager
class MonitorManager:
    def __init__(self):
        self.monitors: dict[int, ClusterMonitor] = {}
        self._task: asyncio.Task | None = None
        self.on_topology = None  # callback(cluster_id, nodes) to persist discovered nodes
        self._known: dict[int, set] = {}
        self._last_poll: dict[int, float] = {}  # cluster id -> when its last poll started
        self._polling: set[int] = set()

    def set(self, cfg: ConnConfig):
        old = self.monitors.get(cfg.cluster_id)
        mon = ClusterMonitor(cfg)
        if old:  # keep history across config edits
            mon.history, mon.cluster_history, mon.events = old.history, old.cluster_history, old.events
            asyncio.get_event_loop().create_task(old.close())
        self.monitors[cfg.cluster_id] = mon
        self._last_poll[cfg.cluster_id] = time.time()
        asyncio.get_event_loop().create_task(self._refresh_one(mon))

    @staticmethod
    def interval(mon: ClusterMonitor) -> float:
        return mon.cfg.poll_interval or settings.POLL_INTERVAL

    def set_poll_interval(self, cluster_id: int, seconds: float | None):
        """Applies from the next poll: a shorter interval that is already due polls now."""
        mon = self.monitors.get(cluster_id)
        if mon:
            mon.cfg.poll_interval = seconds

    async def remove(self, cluster_id: int):
        mon = self.monitors.pop(cluster_id, None)
        self._last_poll.pop(cluster_id, None)
        if mon:
            await mon.close()

    def get(self, cluster_id: int) -> ClusterMonitor | None:
        return self.monitors.get(cluster_id)

    async def _refresh_one(self, mon: ClusterMonitor):
        try:
            state = await asyncio.wait_for(mon.refresh(), settings.REDIS_TIMEOUT * 4 + 5)
        except Exception as e:  # noqa: BLE001
            log.warning("refresh of %s failed: %s", mon.cfg.name, e)
            return
        if state.get("status") == "ok" and self.on_topology:
            addrs = {(n["host"], n["port"], n["id"]) for n in state["nodes"] if n["port"]}
            if addrs != self._known.get(mon.cfg.cluster_id):
                self._known[mon.cfg.cluster_id] = addrs
                mon.cfg.known_nodes = [(h, p) for h, p, _ in addrs]
                try:
                    await asyncio.to_thread(self.on_topology, mon.cfg.cluster_id, list(addrs))
                except Exception as e:  # noqa: BLE001
                    log.warning("persisting topology failed: %s", e)

    def due(self, now: float) -> list[ClusterMonitor]:
        """Clusters whose own poll interval has passed since their last poll started."""
        return [m for cid, m in self.monitors.items()
                if cid not in self._polling and now - self._last_poll.get(cid, 0) >= self.interval(m)]

    async def _poll(self, mon: ClusterMonitor):
        cid = mon.cfg.cluster_id
        self._polling.add(cid)
        try:
            await self._refresh_one(mon)
        finally:
            self._polling.discard(cid)

    async def run(self):
        # Each cluster is polled on its own interval; a slow cluster doesn't hold up the others.
        tasks = set()
        while True:
            now = time.time()
            for mon in self.due(now):
                self._last_poll[mon.cfg.cluster_id] = now
                t = asyncio.get_event_loop().create_task(self._poll(mon))
                tasks.add(t)
                t.add_done_callback(tasks.discard)
            await asyncio.sleep(0.2)

    def start(self):
        self._task = asyncio.get_event_loop().create_task(self.run())

    async def stop(self):
        if self._task:
            self._task.cancel()
        for m in list(self.monitors.values()):
            await m.close()


async def probe(cfg: ConnConfig) -> dict:
    """One-shot discovery used by 'Test connection' before saving a cluster."""
    mon = ClusterMonitor(cfg)
    try:
        state = await mon.refresh()
        if state["status"] != "ok":
            raise RuntimeError(state["error"])
        return {
            "nodes": [{"addr": n["addr"], "role": n["role"], "reachable": n["reachable"],
                       "slots": n["slot_count"], "version": (n.get("metrics") or {}).get("version"),
                       "error": n.get("error")} for n in state["nodes"]],
            "cluster_state": state["cluster_info"].get("cluster_state"),
        }
    finally:
        await mon.close()


manager = MonitorManager()
