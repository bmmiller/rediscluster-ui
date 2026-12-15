"""Per-node Redis configuration: CONFIG GET with categories and help text,
cross-node comparison, CONFIG SET and CONFIG REWRITE."""
import asyncio

from redis.exceptions import RedisError

# Sections follow the layout of redis.conf.
CATEGORIES = [
    "Network", "TLS", "General", "Snapshotting", "Replication", "Security", "Clients", "Memory",
    "Lazy freeing", "Threads", "Append only file", "Scripting", "Cluster", "Slow log", "Latency monitor",
    "Event notification", "Advanced", "Active defragmentation", "Other",
]

# name: (category, help)
PARAMS: dict[str, tuple[str, str]] = {
    # Network
    "bind": ("Network", "Interfaces (addresses) the server listens on."),
    "bind-source-addr": ("Network", "Local address used for outgoing connections (replication, cluster bus)."),
    "protected-mode": ("Network", "Refuse connections from other hosts when no password and no bind address are set."),
    "enable-protected-configs": ("Network", "Allow CONFIG SET of protected settings such as dir: no, yes or local."),
    "enable-debug-command": ("Network", "Allow the DEBUG command: no, yes or local."),
    "enable-module-command": ("Network", "Allow the MODULE command: no, yes or local."),
    "port": ("Network", "TCP port for client connections (0 disables plain TCP)."),
    "tcp-backlog": ("Network", "Length of the queue of pending TCP connections."),
    "unixsocket": ("Network", "Path of the Unix socket to listen on, if any."),
    "unixsocketperm": ("Network", "Permissions of the Unix socket file."),
    "socket-mark-id": ("Network", "Mark set on listening sockets (Linux SO_MARK) for routing and firewalling."),
    "timeout": ("Network", "Close a client connection after this many idle seconds (0 = never)."),
    "tcp-keepalive": ("Network", "Seconds between TCP keepalive probes to clients (0 = off)."),
    # TLS
    "tls-port": ("TLS", "TCP port for TLS client connections (0 = disabled)."),
    "tls-cert-file": ("TLS", "Server certificate file."),
    "tls-key-file": ("TLS", "Server private key file."),
    "tls-key-file-pass": ("TLS", "Passphrase of the server private key."),
    "tls-client-cert-file": ("TLS", "Certificate used when this server connects out as a client."),
    "tls-client-key-file": ("TLS", "Private key used when this server connects out as a client."),
    "tls-client-key-file-pass": ("TLS", "Passphrase of the client private key."),
    "tls-dh-params-file": ("TLS", "Diffie-Hellman parameters file."),
    "tls-ca-cert-file": ("TLS", "CA certificate bundle used to verify peers."),
    "tls-ca-cert-dir": ("TLS", "Directory of CA certificates used to verify peers."),
    "tls-auth-clients": ("TLS", "Require client certificates: yes, no or optional."),
    "tls-replication": ("TLS", "Use TLS for replication links."),
    "tls-cluster": ("TLS", "Use TLS on the cluster bus."),
    "tls-protocols": ("TLS", "Allowed TLS protocol versions."),
    "tls-ciphers": ("TLS", "Allowed ciphers for TLS 1.2 and earlier."),
    "tls-ciphersuites": ("TLS", "Allowed cipher suites for TLS 1.3."),
    "tls-prefer-server-ciphers": ("TLS", "Prefer the server's cipher order over the client's."),
    "tls-session-caching": ("TLS", "Cache TLS sessions so clients can resume them."),
    "tls-session-cache-size": ("TLS", "Number of cached TLS sessions."),
    "tls-session-cache-timeout": ("TLS", "Seconds a cached TLS session stays valid."),
    # General
    "daemonize": ("General", "Run in the background as a daemon."),
    "supervised": ("General", "Interact with a supervisor (systemd, upstart)."),
    "pidfile": ("General", "File the process id is written to."),
    "loglevel": ("General", "Log verbosity: debug, verbose, notice, warning or nothing."),
    "logfile": ("General", "Log file path (empty = standard output)."),
    "syslog-enabled": ("General", "Also send logs to syslog."),
    "syslog-ident": ("General", "Syslog identity."),
    "syslog-facility": ("General", "Syslog facility."),
    "crash-log-enabled": ("General", "Write a crash report to the log on a crash."),
    "crash-memcheck-enabled": ("General", "Run a fast memory check as part of the crash report."),
    "databases": ("General", "Number of logical databases (only database 0 exists in a cluster)."),
    "always-show-logo": ("General", "Show the ASCII logo at startup even when not on a terminal."),
    "set-proc-title": ("General", "Change the process title shown by ps/top."),
    "proc-title-template": ("General", "Template for the process title."),
    "locale-collate": ("General", "Locale used for string comparisons (SORT ALPHA, etc.)."),
    "hide-user-data-from-log": ("General", "Keep keys and values out of the log."),
    # Snapshotting
    "save": ("Snapshotting", "RDB snapshot rules: pairs of <seconds> <changes> (empty = no snapshots)."),
    "stop-writes-on-bgsave-error": ("Snapshotting", "Refuse writes when the last background save failed."),
    "rdbcompression": ("Snapshotting", "Compress strings with LZF in RDB files."),
    "rdbchecksum": ("Snapshotting", "Add a CRC64 checksum to RDB files."),
    "sanitize-dump-payload": ("Snapshotting", "Deep-check RDB/RESTORE payloads: no, yes or clients."),
    "dbfilename": ("Snapshotting", "Name of the RDB file."),
    "rdb-del-sync-files": ("Snapshotting", "Delete RDB files used only for replication when persistence is off."),
    "dir": ("Snapshotting", "Working directory for RDB, AOF and cluster files."),
    # Replication
    "replicaof": ("Replication", "Master this server replicates from (managed by the cluster)."),
    "slaveof": ("Replication", "Old name of replicaof."),
    "masterauth": ("Replication", "Password used to authenticate with the master."),
    "masteruser": ("Replication", "ACL user used to authenticate with the master."),
    "replica-serve-stale-data": ("Replication", "Answer reads while the link to the master is down or syncing."),
    "slave-serve-stale-data": ("Replication", "Old name of replica-serve-stale-data."),
    "replica-read-only": ("Replication", "Refuse writes on replicas."),
    "slave-read-only": ("Replication", "Old name of replica-read-only."),
    "repl-diskless-sync": ("Replication", "Stream full syncs straight to replicas instead of via an RDB file."),
    "repl-diskless-sync-delay": ("Replication", "Seconds to wait for more replicas before a diskless sync."),
    "repl-diskless-sync-max-replicas": ("Replication", "Start a diskless sync early once this many replicas wait."),
    "repl-diskless-load": ("Replication", "How replicas load a full sync: disabled, on-empty-db or swapdb."),
    "repl-ping-replica-period": ("Replication", "Seconds between pings from replicas to the master."),
    "repl-ping-slave-period": ("Replication", "Old name of repl-ping-replica-period."),
    "repl-timeout": ("Replication", "Replication timeout in seconds."),
    "repl-disable-tcp-nodelay": ("Replication", "Use fewer, larger packets on the replication link (more lag)."),
    "repl-backlog-size": ("Replication", "Size of the backlog that lets replicas resync partially."),
    "repl-backlog-ttl": ("Replication", "Seconds before a master with no replicas frees its backlog."),
    "replica-priority": ("Replication", "Promotion priority of this replica (lower wins, 0 = never)."),
    "slave-priority": ("Replication", "Old name of replica-priority."),
    "propagation-error-behavior": ("Replication", "What a replica does when a replicated command fails."),
    "replica-ignore-disk-write-errors": ("Replication", "Keep replicating when the replica can't write to disk."),
    "replica-announced": ("Replication", "Include this replica in Sentinel's replica lists."),
    "min-replicas-to-write": ("Replication", "Refuse writes unless this many replicas are connected (0 = off)."),
    "min-slaves-to-write": ("Replication", "Old name of min-replicas-to-write."),
    "min-replicas-max-lag": ("Replication", "Maximum lag in seconds for a replica to count toward min-replicas-to-write."),
    "min-slaves-max-lag": ("Replication", "Old name of min-replicas-max-lag."),
    "replica-announce-ip": ("Replication", "Address this replica reports to its master."),
    "slave-announce-ip": ("Replication", "Old name of replica-announce-ip."),
    "replica-announce-port": ("Replication", "Port this replica reports to its master."),
    "slave-announce-port": ("Replication", "Old name of replica-announce-port."),
    "replica-lazy-flush": ("Replication", "Free the old dataset in the background during a full sync."),
    "slave-lazy-flush": ("Replication", "Old name of replica-lazy-flush."),
    # Security
    "requirepass": ("Security", "Password for the default user."),
    "acllog-max-len": ("Security", "Maximum entries in the ACL log."),
    "aclfile": ("Security", "External ACL file."),
    "acl-pubsub-default": ("Security", "Default Pub/Sub channel permission for new users."),
    "rename-command": ("Security", "Renamed or disabled commands."),
    # Clients
    "maxclients": ("Clients", "Maximum number of connected clients."),
    "client-query-buffer-limit": ("Clients", "Maximum size of a single client query buffer."),
    "client-output-buffer-limit": ("Clients", "Output buffer limits per client class (normal, replica, pubsub)."),
    "proto-max-bulk-len": ("Clients", "Maximum size of a single bulk string in a request."),
    "maxmemory-clients": ("Clients", "Memory cap for all client buffers together (0 = none)."),
    "lua-time-limit": ("Scripting", "Old name of busy-reply-threshold."),
    # Memory
    "maxmemory": ("Memory", "Memory limit in bytes (0 = no limit)."),
    "maxmemory-policy": ("Memory", "What to evict when maxmemory is reached."),
    "maxmemory-samples": ("Memory", "Keys sampled per eviction (more = more accurate, slower)."),
    "maxmemory-eviction-tenacity": ("Memory", "How hard eviction works per command (0-100)."),
    "replica-ignore-maxmemory": ("Memory", "Replicas ignore maxmemory and leave eviction to the master."),
    "slave-ignore-maxmemory": ("Memory", "Old name of replica-ignore-maxmemory."),
    "active-expire-effort": ("Memory", "Effort spent removing expired keys in the background (1-10)."),
    "oom-score-adj": ("Memory", "Adjust the Linux OOM score of Redis processes."),
    "oom-score-adj-values": ("Memory", "OOM score adjustments for master, replica and background child."),
    "disable-thp": ("Memory", "Turn off transparent huge pages for the process."),
    # Lazy freeing
    "lazyfree-lazy-eviction": ("Lazy freeing", "Free evicted keys in the background."),
    "lazyfree-lazy-expire": ("Lazy freeing", "Free expired keys in the background."),
    "lazyfree-lazy-server-del": ("Lazy freeing", "Free implicitly deleted values in the background."),
    "lazyfree-lazy-user-del": ("Lazy freeing", "Make DEL behave like UNLINK."),
    "lazyfree-lazy-user-flush": ("Lazy freeing", "Make FLUSHDB/FLUSHALL asynchronous by default."),
    # Threads
    "io-threads": ("Threads", "Number of I/O threads."),
    "io-threads-do-reads": ("Threads", "Also use I/O threads for reading and parsing."),
    # AOF
    "appendonly": ("Append only file", "Enable the append-only file."),
    "appendfilename": ("Append only file", "Base name of AOF files."),
    "appenddirname": ("Append only file", "Directory holding AOF files."),
    "appendfsync": ("Append only file", "When to fsync the AOF: always, everysec or no."),
    "no-appendfsync-on-rewrite": ("Append only file", "Skip fsync while a rewrite or save is running."),
    "auto-aof-rewrite-percentage": ("Append only file", "Rewrite the AOF when it has grown by this percentage."),
    "auto-aof-rewrite-min-size": ("Append only file", "Minimum AOF size before automatic rewrites."),
    "aof-load-truncated": ("Append only file", "Load a truncated AOF at startup instead of failing."),
    "aof-use-rdb-preamble": ("Append only file", "Start rewritten AOFs with an RDB snapshot."),
    "aof-timestamp-enabled": ("Append only file", "Write timestamps into the AOF."),
    "aof-rewrite-incremental-fsync": ("Append only file", "fsync every 4 MB while rewriting the AOF."),
    "rdb-save-incremental-fsync": ("Append only file", "fsync every 4 MB while saving an RDB."),
    # Scripting
    "busy-reply-threshold": ("Scripting", "Milliseconds before a running script or function is reported busy."),
    "lua-replicate-commands": ("Scripting", "Replicate script effects instead of whole scripts."),
    # Cluster
    "cluster-enabled": ("Cluster", "Run in cluster mode."),
    "cluster-config-file": ("Cluster", "File where the node stores cluster state (managed by Redis)."),
    "cluster-node-timeout": ("Cluster", "Milliseconds before an unreachable node is considered failing."),
    "cluster-port": ("Cluster", "Cluster bus port (0 = client port + 10000)."),
    "cluster-replica-validity-factor": ("Cluster", "How stale a replica may be and still fail over (0 = always)."),
    "cluster-slave-validity-factor": ("Cluster", "Old name of cluster-replica-validity-factor."),
    "cluster-migration-barrier": ("Cluster", "Replicas a master must keep before one may migrate to an orphaned master."),
    "cluster-allow-replica-migration": ("Cluster", "Let replicas move to masters that have none."),
    "cluster-require-full-coverage": ("Cluster", "Stop serving queries when any hash slot is uncovered."),
    "cluster-replica-no-failover": ("Cluster", "Never fail this replica over automatically."),
    "cluster-slave-no-failover": ("Cluster", "Old name of cluster-replica-no-failover."),
    "cluster-allow-reads-when-down": ("Cluster", "Serve reads while the cluster is marked down."),
    "cluster-allow-pubsubshard-when-down": ("Cluster", "Allow sharded Pub/Sub while the cluster is down."),
    "cluster-link-sendbuf-limit": ("Cluster", "Memory limit per cluster bus link send buffer (0 = none)."),
    "cluster-announce-ip": ("Cluster", "Address announced to other nodes (for NAT / containers)."),
    "cluster-announce-port": ("Cluster", "Client port announced to other nodes."),
    "cluster-announce-tls-port": ("Cluster", "TLS port announced to other nodes."),
    "cluster-announce-bus-port": ("Cluster", "Cluster bus port announced to other nodes."),
    "cluster-announce-hostname": ("Cluster", "Hostname announced to other nodes and clients."),
    "cluster-announce-human-nodename": ("Cluster", "Readable node name used in logs."),
    "cluster-preferred-endpoint-type": ("Cluster", "Endpoint returned in redirects: ip, hostname or unknown-endpoint."),
    # Slow log / latency / notifications
    "slowlog-log-slower-than": ("Slow log", "Log commands slower than this many microseconds (-1 = off)."),
    "slowlog-max-len": ("Slow log", "Maximum entries kept in the slow log."),
    "latency-monitor-threshold": ("Latency monitor", "Record events slower than this many milliseconds (0 = off)."),
    "latency-tracking": ("Latency monitor", "Track per-command latency percentiles."),
    "latency-tracking-info-percentiles": ("Latency monitor", "Percentiles reported in INFO latencystats."),
    "notify-keyspace-events": ("Event notification", "Keyspace events published over Pub/Sub (empty = none)."),
    # Advanced
    "hash-max-listpack-entries": ("Advanced", "Hashes up to this many fields use the compact listpack encoding."),
    "hash-max-listpack-value": ("Advanced", "Hashes with values up to this size use listpack."),
    "hash-max-ziplist-entries": ("Advanced", "Old name of hash-max-listpack-entries."),
    "hash-max-ziplist-value": ("Advanced", "Old name of hash-max-listpack-value."),
    "list-max-listpack-size": ("Advanced", "Size of each list node (negative = bytes class, positive = entries)."),
    "list-max-ziplist-size": ("Advanced", "Old name of list-max-listpack-size."),
    "list-compress-depth": ("Advanced", "List nodes kept uncompressed at each end (0 = no compression)."),
    "set-max-intset-entries": ("Advanced", "Integer-only sets up to this size use the intset encoding."),
    "set-max-listpack-entries": ("Advanced", "Small sets up to this many members use listpack."),
    "set-max-listpack-value": ("Advanced", "Small sets with members up to this size use listpack."),
    "zset-max-listpack-entries": ("Advanced", "Sorted sets up to this many members use listpack."),
    "zset-max-listpack-value": ("Advanced", "Sorted sets with members up to this size use listpack."),
    "zset-max-ziplist-entries": ("Advanced", "Old name of zset-max-listpack-entries."),
    "zset-max-ziplist-value": ("Advanced", "Old name of zset-max-listpack-value."),
    "hll-sparse-max-bytes": ("Advanced", "HyperLogLogs up to this size use the sparse encoding."),
    "stream-node-max-bytes": ("Advanced", "Maximum bytes per stream radix-tree node."),
    "stream-node-max-entries": ("Advanced", "Maximum entries per stream radix-tree node."),
    "activerehashing": ("Advanced", "Spend CPU time rehashing the main dictionaries incrementally."),
    "hz": ("Advanced", "Frequency of background tasks per second."),
    "dynamic-hz": ("Advanced", "Raise hz automatically with many clients."),
    "jemalloc-bg-thread": ("Advanced", "Let jemalloc purge memory in a background thread."),
    "server-cpulist": ("Advanced", "CPUs the main thread is pinned to."),
    "bio-cpulist": ("Advanced", "CPUs background I/O threads are pinned to."),
    "aof-rewrite-cpulist": ("Advanced", "CPUs AOF rewrite children are pinned to."),
    "bgsave-cpulist": ("Advanced", "CPUs RDB save children are pinned to."),
    "tracking-table-max-keys": ("Clients", "Keys tracked for client-side caching invalidation (0 = no limit)."),
    "lfu-log-factor": ("Memory", "How slowly the LFU access counter grows (higher = finer resolution)."),
    "lfu-decay-time": ("Memory", "Minutes before an idle key's LFU counter is halved."),
    "ignore-warnings": ("Advanced", "Startup warnings to suppress."),
    "shutdown-timeout": ("Advanced", "Seconds to wait for replicas to catch up on shutdown."),
    "shutdown-on-sigint": ("Advanced", "Shutdown flags when receiving SIGINT."),
    "shutdown-on-sigterm": ("Advanced", "Shutdown flags when receiving SIGTERM."),
    "max-new-connections-per-cycle": ("Advanced", "New TCP connections accepted per event loop cycle."),
    "max-new-tls-connections-per-cycle": ("Advanced", "New TLS connections accepted per event loop cycle."),
    # Active defrag
    "activedefrag": ("Active defragmentation", "Defragment memory in the background."),
    "active-defrag-ignore-bytes": ("Active defragmentation", "Minimum fragmentation waste before defrag starts."),
    "active-defrag-threshold-lower": ("Active defragmentation", "Fragmentation percentage that starts defrag."),
    "active-defrag-threshold-upper": ("Active defragmentation", "Fragmentation percentage that gets maximum effort."),
    "active-defrag-cycle-min": ("Active defragmentation", "Minimum CPU effort for defrag (percent)."),
    "active-defrag-cycle-max": ("Active defragmentation", "Maximum CPU effort for defrag (percent)."),
    "active-defrag-max-scan-fields": ("Active defragmentation", "Fields of large collections handled per scan step."),
}

# Redis reports the CPU affinity settings with either underscores or hyphens.
for _n in ("server-cpulist", "bio-cpulist", "aof-rewrite-cpulist", "bgsave-cpulist"):
    PARAMS[_n.replace("-", "_")] = PARAMS[_n]

# Settings Redis refuses to change at runtime (immutable since 7.0, or unsafe to change here).
IMMUTABLE = {
    "daemonize", "supervised", "pidfile", "databases", "syslog-enabled", "syslog-ident", "syslog-facility",
    "unixsocket", "unixsocketperm", "logfile", "aclfile", "always-show-logo", "set-proc-title",
    "cluster-enabled", "cluster-config-file", "cluster-port", "rdbchecksum", "io-threads",
    "io-threads-do-reads", "appendfilename", "appenddirname", "disable-thp", "enable-protected-configs",
    "enable-debug-command", "enable-module-command", "server-cpulist", "bio-cpulist", "aof-rewrite-cpulist",
    "bgsave-cpulist", "server_cpulist", "bio_cpulist", "aof_rewrite_cpulist", "bgsave_cpulist", "ignore-warnings", "locale-collate", "tcp-backlog", "replicaof", "slaveof",
    "rename-command", "dir",  # dir is "protected": only settable when enable-protected-configs allows it
}
# Never displayed. Changing them here would lock this app (and other clients) out of the cluster.
SECRET = {"requirepass", "masterauth", "tls-key-file-pass", "tls-client-key-file-pass"}
# Changing these is allowed but deserves a warning in the UI.
RISKY = {"port", "tls-port", "bind", "maxmemory", "maxmemory-policy", "cluster-node-timeout", "appendonly",
         "save", "protected-mode", "maxclients", "cluster-announce-ip", "cluster-announce-port",
         "cluster-announce-tls-port", "cluster-announce-bus-port", "replica-read-only", "masteruser",
         "client-output-buffer-limit", "cluster-require-full-coverage", "tls-replication", "tls-cluster",
         "tls-auth-clients", "tls-cert-file", "tls-key-file", "tls-ca-cert-file", "tls-ca-cert-dir"}


class ConfigError(Exception):
    pass


def _flat(reply) -> dict[str, str]:
    """CONFIG GET reply (dict from redis-py, or flat list) -> {name: value}."""
    if isinstance(reply, dict):
        items = reply.items()
    else:
        items = zip(reply[0::2], reply[1::2])
    out = {}
    for k, v in items:
        k = k.decode() if isinstance(k, bytes) else str(k)
        v = v.decode("utf-8", "replace") if isinstance(v, bytes) else ("" if v is None else str(v))
        out[k] = v
    return out


def categorize(name: str) -> str:
    if name in PARAMS:
        return PARAMS[name][0]
    for prefix, cat in (("tls-", "TLS"), ("cluster-", "Cluster"), ("repl", "Replication"), ("lazyfree", "Lazy freeing"),
                        ("active-defrag", "Active defragmentation"), ("aof", "Append only file"),
                        ("append", "Append only file"), ("maxmemory", "Memory"), ("latency", "Latency monitor"),
                        ("slowlog", "Slow log"), ("client-", "Clients"), ("acl", "Security")):
        if name.startswith(prefix):
            return cat
    if name.endswith(("-listpack-entries", "-listpack-value", "-ziplist-entries", "-ziplist-value")):
        return "Advanced"
    return "Other"


def describe(name: str) -> str:
    return PARAMS.get(name, ("", ""))[1]


async def _config_get(mon, node: dict) -> dict[str, str]:
    c = mon.client(node["addr_host"], node["addr_port"])
    return _flat(await c.execute_command("CONFIG", "GET", "*"))


def _targets(mon, node_id: str) -> list[dict]:
    nodes = [n for n in mon.state.get("nodes", []) if n.get("reachable")]
    if node_id == "all":
        return nodes
    if node_id == "masters":
        return [n for n in nodes if n["role"] == "master"]
    n = mon.find_node(node_id)
    if not n:
        raise ConfigError("Unknown node")
    return [n]


async def get_config(mon, node_id: str) -> dict:
    """Configuration of one node, annotated, plus where other nodes differ."""
    node = mon.find_node(node_id)
    if not node:
        raise ConfigError("Unknown node")
    peers = [n for n in mon.state.get("nodes", []) if n.get("reachable") and n["id"] != node_id]
    results = await asyncio.gather(_config_get(mon, node), *(_config_get(mon, n) for n in peers),
                                   return_exceptions=True)
    mine = results[0]
    if isinstance(mine, Exception):
        raise ConfigError(f"CONFIG GET failed on {node['addr']}: {mine}")
    others = {n["addr"]: r for n, r in zip(peers, results[1:]) if not isinstance(r, Exception)}
    unreachable = [n["addr"] for n, r in zip(peers, results[1:]) if isinstance(r, Exception)]

    items = []
    for name in sorted(mine):
        secret = name in SECRET
        value = mine[name]
        per_node = {node["addr"]: value, **{a: cfg.get(name) for a, cfg in others.items() if name in cfg}}
        differs = len(set(per_node.values())) > 1
        items.append({
            "name": name,
            "value": ("(set)" if value else "(not set)") if secret else value,
            "category": categorize(name),
            "help": describe(name),
            "editable": not secret and name not in IMMUTABLE,
            "secret": secret,
            "risky": name in RISKY,
            "differs": differs,
            "values": None if secret or not differs else per_node,
        })
    used = {i["category"] for i in items}
    return {"node": {"id": node["id"], "addr": node["addr"], "role": node["role"]},
            "categories": [c for c in CATEGORIES if c in used],
            "compared_with": len(others), "unreachable": unreachable, "items": items}


def validate_set(name: str, value: str) -> None:
    if name in SECRET:
        raise ConfigError(f"{name} can't be changed here: it would lock this app and other clients out. "
                          "Change it on every node together, then update the cluster's saved password.")
    if name in IMMUTABLE:
        raise ConfigError(f"{name} can't be changed while Redis is running; edit redis.conf and restart the node.")
    if not name or len(name) > 128 or any(ch.isspace() for ch in name):
        raise ConfigError("Invalid setting name")
    if len(value) > 4096:
        raise ConfigError("Value too long")


async def set_config(mon, node_id: str, name: str, value: str) -> dict:
    validate_set(name, value)
    nodes = _targets(mon, node_id)
    if not nodes:
        raise ConfigError("No reachable nodes")

    async def one(n):
        c = mon.client(n["addr_host"], n["addr_port"])
        try:
            old = _flat(await c.execute_command("CONFIG", "GET", name)).get(name)
            if old is None:
                return {"node": n["addr"], "ok": False, "error": f"Unknown setting {name}"}
            await c.execute_command("CONFIG", "SET", name, value)
            new = _flat(await c.execute_command("CONFIG", "GET", name)).get(name)
            return {"node": n["addr"], "ok": True, "old": old, "new": new}
        except (RedisError, OSError) as e:
            return {"node": n["addr"], "ok": False, "error": str(e)}

    results = await asyncio.gather(*(one(n) for n in nodes))
    return {"name": name, "results": list(results), "ok": all(r["ok"] for r in results)}


async def rewrite_config(mon, node_id: str) -> dict:
    nodes = _targets(mon, node_id)

    async def one(n):
        try:
            await mon.client(n["addr_host"], n["addr_port"]).execute_command("CONFIG", "REWRITE")
            return {"node": n["addr"], "ok": True}
        except (RedisError, OSError) as e:
            return {"node": n["addr"], "ok": False, "error": str(e)}

    results = await asyncio.gather(*(one(n) for n in nodes))
    return {"results": list(results), "ok": all(r["ok"] for r in results)}
