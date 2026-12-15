"""In-memory stand-in for a 3-master / 3-replica Redis Cluster.

Implements just the commands the monitor uses: CLUSTER NODES, CLUSTER INFO,
INFO and CLUSTER FAILOVER, with per-node up/down switches.
"""
from redis.exceptions import ConnectionError as RedisConnectionError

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
            if n["fail"]:
                flags.append("fail")
            slots = f" {n['slots'][0]}-{n['slots'][1]}" if n["slots"] else ""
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
        if cmd[:2] == ("CLUSTER", "FAILOVER"):
            self.cluster.failover(self.addr, cmd[2] if len(cmd) > 2 else "")
            return "OK"
        if cmd == ("INFO", "EVERYTHING"):
            return self.cluster.info(n)
        raise NotImplementedError(cmd)

    async def info(self, section=None):
        return self.cluster.info(self._node())

    async def aclose(self):
        pass
