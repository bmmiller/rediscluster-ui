"""CLI console and data explorer for a monitored cluster.

Both use "raw" connections: no response post-processing and no decoding, so
replies look like redis-cli output and binary keys/values survive intact.
"""
import asyncio
import base64
import json
import re
import shlex
import time

from redis.crc import key_slot
from redis.exceptions import AskError, MovedError, RedisError, ResponseError

from .config import settings

# ------------------------------------------------------------------ command policy
# Never allowed: they block, change the state of pooled connections, or stream forever.
BLOCKED = {
    "MONITOR", "SUBSCRIBE", "PSUBSCRIBE", "SSUBSCRIBE", "UNSUBSCRIBE", "PUNSUBSCRIBE", "SUNSUBSCRIBE",
    "SYNC", "PSYNC", "REPLCONF", "QUIT", "RESET", "HELLO", "AUTH", "SELECT", "READONLY", "READWRITE",
    "MULTI", "EXEC", "DISCARD", "WATCH", "UNWATCH", "ASKING",
    "BLPOP", "BRPOP", "BRPOPLPUSH", "BLMOVE", "BLMPOP", "BZPOPMIN", "BZPOPMAX", "BZMPOP", "WAIT", "WAITAOF",
}
BLOCKED_SUB = {("CLIENT", s) for s in ("REPLY", "TRACKING", "SETNAME", "SETINFO", "CACHING")}
# Allowed only for privileged users, and only after an explicit confirmation.
DANGEROUS = {
    "FLUSHALL", "FLUSHDB", "SHUTDOWN", "DEBUG", "KEYS", "SWAPDB", "MIGRATE", "REPLICAOF", "SLAVEOF",
    "FAILOVER", "SAVE", "EVAL", "EVALSHA", "EVAL_RO", "EVALSHA_RO", "FCALL", "FCALL_RO", "RESTORE",
}
DANGEROUS_SUB = {
    "CONFIG": {"SET", "REWRITE", "RESETSTAT"},
    "CLUSTER": {"RESET", "FORGET", "FAILOVER", "ADDSLOTS", "ADDSLOTSRANGE", "DELSLOTS", "DELSLOTSRANGE",
                "SETSLOT", "MEET", "REPLICATE", "FLUSHSLOTS", "BUMPEPOCH", "SET-CONFIG-EPOCH", "SAVECONFIG"},
    "ACL": {"SETUSER", "DELUSER", "LOAD", "SAVE", "DRYRUN"},
    "SCRIPT": {"FLUSH", "KILL", "LOAD"},
    "FUNCTION": {"DELETE", "FLUSH", "RESTORE", "LOAD", "KILL"},
    "CLIENT": {"KILL", "PAUSE", "UNPAUSE", "NO-EVICT", "NO-TOUCH"},
    "MODULE": {"LOAD", "LOADEX", "UNLOAD"},
    "LATENCY": {"RESET"},
    "SLOWLOG": {"RESET"},
    "MEMORY": {"PURGE"},
}
MAX_ARGS = 1000
MAX_OUTPUT_ITEMS = 2000


class CommandRefused(Exception):
    def __init__(self, message: str, needs_confirm: bool = False):
        super().__init__(message)
        self.needs_confirm = needs_confirm


def parse_command(line: str) -> list[bytes]:
    """Split like redis-cli: whitespace-separated, quotes group; \\n \\r \\t \\xNN escapes.

    Arguments are returned as bytes so that \\xNN produces that exact byte."""
    line = line.strip()
    if not line:
        raise CommandRefused("Empty command")
    try:
        lex = shlex.shlex(line, posix=True)
        lex.whitespace_split = True
        lex.commenters = ""
        args = list(lex)
    except ValueError as e:
        raise CommandRefused(f"Invalid quoting: {e}") from e
    if len(args) > MAX_ARGS:
        raise CommandRefused(f"Too many arguments (max {MAX_ARGS})")
    return [_unescape(a) for a in args]


_ESC = re.compile(r"\\x([0-9a-fA-F]{2})|\\([nrtab\\])")
_ESC_CHARS = {"n": b"\n", "r": b"\r", "t": b"\t", "a": b"\a", "b": b"\b", "\\": b"\\"}


def _unescape(a: str) -> bytes:
    out, pos = bytearray(), 0
    for m in _ESC.finditer(a):
        out += a[pos:m.start()].encode("utf-8")
        out += bytes([int(m.group(1), 16)]) if m.group(1) else _ESC_CHARS[m.group(2)]
        pos = m.end()
    return bytes(out + a[pos:].encode("utf-8"))


def _word(b: bytes) -> str:
    return b.decode("utf-8", "replace")


def classify_command(args: list[bytes]) -> str:
    """'blocked', 'dangerous' or 'ok'."""
    cmd = _word(args[0]).upper()
    sub = _word(args[1]).upper() if len(args) > 1 else ""
    if cmd in BLOCKED or (cmd, sub) in BLOCKED_SUB:
        return "blocked"
    if cmd in ("XREAD", "XREADGROUP") and any(_word(a).upper() == "BLOCK" for a in args[1:]):
        return "blocked"
    if cmd in DANGEROUS or sub in DANGEROUS_SUB.get(cmd, ()):
        return "dangerous"
    return "ok"


def audit_summary(args: list[bytes]) -> str:
    """Command name, subcommand/key only: values may be secrets."""
    head = _word(args[0]).upper()
    if len(args) > 1:
        head += " " + _bytes_to_text(args[1][:100])
    if len(args) > 2:
        head += f" … (+{len(args) - 2} args)"
    return head


# ------------------------------------------------------------------ reply formatting
def _bytes_to_text(b) -> str:
    if isinstance(b, (bytes, bytearray)):
        try:
            return bytes(b).decode("utf-8")
        except UnicodeDecodeError:
            return "".join(chr(c) if 32 <= c < 127 else f"\\x{c:02x}" for c in bytes(b))
    return str(b)


_NAMED = {"\n": "\\n", "\r": "\\r", "\t": "\\t", "\a": "\\a", "\b": "\\b", '"': '\\"', "\\": "\\\\"}


def cli_quote(value) -> str:
    """Quote a bulk string the way redis-cli does; valid UTF-8 text is kept readable."""
    b = bytes(value) if isinstance(value, (bytes, bytearray)) else str(value).encode("utf-8")
    try:
        chars = [(ch, ord(ch)) for ch in b.decode("utf-8")]
    except UnicodeDecodeError:
        chars = [(chr(c), c) for c in b]
        chars = [(ch if c < 128 else None, c) for ch, c in chars]
    out = []
    for ch, code in chars:
        if ch is None or (code < 32 and ch not in _NAMED) or code == 127:
            out.append(f"\\x{code:02x}")
        else:
            out.append(_NAMED.get(ch, ch))
    return '"' + "".join(out) + '"'


# Replies that are human-readable reports: printed as raw text, not as a quoted string.
REPORT_COMMANDS = {"INFO", "CLUSTER INFO", "CLUSTER NODES", "CLUSTER REPLICAS", "CLUSTER SLAVES", "CLIENT LIST",
                   "CLIENT INFO", "MEMORY DOCTOR", "MEMORY MALLOC-STATS", "LATENCY DOCTOR", "LATENCY GRAPH",
                   "LOLWUT", "DEBUG HTSTATS", "DEBUG HTSTATS-KEY"}


def is_report(args: list[bytes]) -> bool:
    cmd = _word(args[0]).upper()
    return cmd in REPORT_COMMANDS or (len(args) > 1 and f"{cmd} {_word(args[1]).upper()}" in REPORT_COMMANDS)


def format_reply(value, indent: int = 0, _count=None, raw_text: bool = False) -> str:
    """Render a reply the way redis-cli does."""
    _count = _count if _count is not None else [0]
    pad = " " * indent
    if isinstance(value, Exception):
        return f"(error) {error_text(value)}"
    if value is None:
        return "(nil)"
    if isinstance(value, bool):
        return "(integer) 1" if value else "(integer) 0"
    if isinstance(value, int):
        return f"(integer) {value}"
    if isinstance(value, float):
        return f"(double) {value}"
    if isinstance(value, (bytes, bytearray, str)):
        text = _bytes_to_text(value)
        if isinstance(value, str) and value in ("OK", "PONG", "QUEUED"):
            return text
        if raw_text:  # INFO / CLUSTER NODES style
            return text.replace("\r\n", "\n").rstrip("\n")
        return cli_quote(value)
    if isinstance(value, dict):
        value = [x for kv in value.items() for x in kv]
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        if not items:
            return "(empty array)"
        width = len(str(len(items)))
        lines = []
        for i, item in enumerate(items, 1):
            _count[0] += 1
            if _count[0] > MAX_OUTPUT_ITEMS:
                lines.append(f"{pad}… (output truncated after {MAX_OUTPUT_ITEMS} items)")
                break
            prefix = f"{str(i).rjust(width)}) "
            body = format_reply(item, indent + len(prefix), _count)
            lines.append((pad if i > 1 else "") + prefix + body)
        return "\n".join(lines)
    return str(value)


def error_text(e: Exception) -> str:
    if isinstance(e, AskError):  # redis-py strips the MOVED/ASK prefix
        return f"{'MOVED' if isinstance(e, MovedError) else 'ASK'} {e.slot_id} {e.host}:{e.port}"
    return str(e)


def _status_as_str(value):
    """redis-py returns simple-string replies (OK, PONG) as bytes on raw connections."""
    if isinstance(value, bytes) and value in (b"OK", b"PONG", b"QUEUED"):
        return value.decode()
    return value


# ------------------------------------------------------------------ routing helpers
def _masters(mon) -> list[dict]:
    return [n for n in mon.state.get("nodes", []) if n["role"] == "master" and n.get("reachable")
            and not n.get("failing")]


def node_for_slot(mon, slot: int) -> dict | None:
    for n in mon.state.get("nodes", []):
        if n["role"] == "master" and not n.get("failing"):
            if any(a <= slot <= b for a, b in n["slots"]):
                return n
    return None


def node_for_key(mon, key: bytes) -> dict:
    n = node_for_slot(mon, key_slot(key))
    if not n:
        raise CommandRefused(f"No healthy master owns hash slot {key_slot(key)}")
    return n


def _node_by_addr(mon, addr: str) -> dict | None:
    return next((n for n in mon.state.get("nodes", []) if n["addr"] == addr), None)


async def _keys_of(mon, args: list[bytes]) -> list[bytes]:
    """Ask the server which arguments are keys (COMMAND GETKEYS); [] for keyless commands."""
    for n in _masters(mon):
        c = mon.raw_client(n["addr_host"], n["addr_port"])
        try:
            keys = await c.execute_command("COMMAND", "GETKEYS", *args)
            return [k if isinstance(k, bytes) else str(k).encode() for k in keys or []]
        except ResponseError:
            return []  # keyless command, or unknown command (the real call reports the error)
        except (RedisError, OSError):
            continue
    return []


async def _run_on(mon, node: dict, args: list[bytes], follow_redirects: bool = True):
    c = mon.raw_client(node["addr_host"], node["addr_port"])
    try:
        return node, _status_as_str(await c.execute_command(*args))
    except AskError as e:
        if not follow_redirects:
            return node, e
        addr = f"{e.host}:{e.port}"
        target = _node_by_addr(mon, addr)
        if target is None:
            h, p = mon.cfg.map_addr(e.host, e.port)
            target = {"addr": addr, "addr_host": h, "addr_port": p, "id": None}
        if isinstance(e, MovedError):
            return await _run_on(mon, target, args, follow_redirects=False)
        tc = mon.raw_client(target["addr_host"], target["addr_port"])
        async with tc.pipeline(transaction=False) as p:
            p.execute_command("ASKING")
            p.execute_command(*args)
            res = await p.execute(raise_on_error=False)
        return target, _status_as_str(res[-1])
    except ResponseError as e:
        return node, e


async def run_cli(mon, line: str, target: str = "auto", allow_dangerous: bool = False,
                  confirmed: bool = False) -> dict:
    """Run one command. target: 'auto' (route by key), 'masters', 'all' or a node id."""
    args = parse_command(line)
    kind = classify_command(args)
    if kind == "blocked":
        raise CommandRefused(f"{_word(args[0]).upper()} is not supported in the web console "
                             "(blocking, streaming or connection-state command).")
    if kind == "dangerous":
        if not allow_dangerous:
            raise CommandRefused(f"{audit_summary(args[:2])} is restricted to administrators.")
        if not confirmed:
            raise CommandRefused(f"{audit_summary(args[:2])} can destroy data or disrupt the cluster. "
                                 "Confirm to run it.", needs_confirm=True)
    if not mon.state.get("nodes"):
        raise CommandRefused("Cluster topology not known yet; try again in a moment.")

    if target == "auto":
        keys = await _keys_of(mon, args)
        if keys:
            slots = {key_slot(k) for k in keys}
            nodes = [node_for_key(mon, keys[0])]
            if len(slots) > 1:
                # Let Redis report CROSSSLOT, exactly like redis-cli -c would.
                pass
        else:
            masters = _masters(mon)
            if not masters:
                raise CommandRefused("No reachable master")
            nodes = [masters[0]]
    elif target in ("masters", "all"):
        nodes = [n for n in mon.state["nodes"] if n.get("reachable") and
                 (target == "all" or n["role"] == "master")]
        if not nodes:
            raise CommandRefused("No reachable nodes")
    else:
        node = mon.find_node(target)
        if not node:
            raise CommandRefused("Unknown node")
        nodes = [node]

    async def one(n):
        t0 = time.perf_counter()
        try:
            # Like redis-cli -c: follow MOVED/ASK when routing by key, not when a node was chosen.
            ran_on, reply = await asyncio.wait_for(_run_on(mon, n, args, follow_redirects=target == "auto"),
                                                   settings.REDIS_TIMEOUT + 2)
        except asyncio.TimeoutError:
            ran_on, reply = n, RedisError("timed out")
        except (RedisError, OSError) as e:
            ran_on, reply = n, e
        is_err = isinstance(reply, Exception)
        return {"node": ran_on["addr"], "role": ran_on.get("role"), "error": is_err,
                "output": f"(error) {error_text(reply)}" if is_err else format_reply(reply, raw_text=is_report(args)),
                "ms": round((time.perf_counter() - t0) * 1000, 1)}

    results = await asyncio.gather(*(one(n) for n in nodes))
    return {"command": _word(args[0]).upper(), "kind": kind, "results": results}


# ------------------------------------------------------------------ explorer
TYPES = ("string", "hash", "list", "set", "zset", "stream")
PREVIEW_ITEMS = 500
PREVIEW_BYTES = 64 * 1024


def encode_key(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode()


def decode_key(token: str) -> bytes:
    try:
        key = base64.b64decode(token.encode() + b"=" * (-len(token) % 4), altchars=b"-_", validate=True)
    except (ValueError, TypeError) as e:
        raise CommandRefused("Invalid key reference") from e
    if not key:
        raise CommandRefused("Invalid key reference")
    return key


def _txt(b) -> dict:
    """JSON-safe value: text, plus a flag when the bytes were not valid UTF-8."""
    if isinstance(b, (bytes, bytearray)):
        try:
            return {"text": bytes(b).decode("utf-8"), "binary": False}
        except UnicodeDecodeError:
            return {"text": _bytes_to_text(b), "binary": True}
    return {"text": "" if b is None else str(b), "binary": False}


def _cursor_decode(token: str | None) -> dict:
    if not token:
        return {}
    try:
        return json.loads(base64.urlsafe_b64decode(token.encode() + b"=" * (-len(token) % 4)))
    except (ValueError, TypeError) as e:
        raise CommandRefused("Invalid cursor") from e


def _cursor_encode(state: dict) -> str | None:
    if all(v == "done" for v in state.values()):
        return None
    return base64.urlsafe_b64encode(json.dumps(state).encode()).decode()


def _as_int(v) -> int:
    return int(v.decode() if isinstance(v, bytes) else v)


def _as_str(v) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


async def scan_keys(mon, pattern: str = "*", cursor: str | None = None, count: int = 100,
                    type_filter: str | None = None) -> dict:
    """SCAN every master, `count` keys per page. The cursor carries one SCAN cursor per master."""
    count = max(1, min(count, 1000))
    if type_filter and type_filter not in TYPES:
        raise CommandRefused(f"type must be one of {', '.join(TYPES)}")
    masters = _masters(mon)
    if not masters:
        raise CommandRefused("No reachable master")
    pattern = pattern or "*"

    # Exact key (no glob characters): look it up directly on its owning master.
    if not any(ch in pattern for ch in "*?[") and not cursor:
        key = pattern.encode()
        node = node_for_key(mon, key)
        c = mon.raw_client(node["addr_host"], node["addr_port"])
        found = await c.execute_command("EXISTS", key)
        keys = [(node, key)] if _as_int(found) else []
        rows = await _describe(mon, keys)
        if type_filter:
            rows = [r for r in rows if r["type"] == type_filter]
        return {"keys": rows, "cursor": None, "scanned_nodes": 1, "exact": True}

    state = _cursor_decode(cursor) or {n["id"]: "0" for n in masters}
    found: list[tuple[dict, bytes]] = []
    deadline = time.monotonic() + 2.0
    for n in masters:
        cur = state.get(n["id"], "0")
        if cur == "done":
            continue
        c = mon.raw_client(n["addr_host"], n["addr_port"])
        while len(found) < count and time.monotonic() < deadline:
            args = ["SCAN", cur, "MATCH", pattern, "COUNT", max(count, 200)]
            if type_filter:
                args += ["TYPE", type_filter]
            nxt, batch = await c.execute_command(*args)
            cur = _as_str(nxt)
            found.extend((n, k if isinstance(k, bytes) else str(k).encode()) for k in batch)
            if cur == "0":
                cur = "done"
                break
        state[n["id"]] = cur
        if len(found) >= count:
            break
    for nid in list(state):  # masters that went away since the cursor was issued
        if nid not in {n["id"] for n in masters}:
            state[nid] = "done"
    rows = await _describe(mon, found)  # never drop keys: the cursors have already moved past them
    rows.sort(key=lambda r: r["key"]["text"])
    return {"keys": rows, "cursor": _cursor_encode(state), "scanned_nodes": len(masters), "exact": False}


async def _describe(mon, keys: list[tuple[dict, bytes]]) -> list[dict]:
    """TYPE and PTTL for each key, pipelined per node."""
    by_node: dict[str, tuple[dict, list[bytes]]] = {}
    for n, k in keys:
        by_node.setdefault(n["id"], (n, []))[1].append(k)
    rows = []
    for n, ks in by_node.values():
        c = mon.raw_client(n["addr_host"], n["addr_port"])
        async with c.pipeline(transaction=False) as p:
            for k in ks:
                p.execute_command("TYPE", k)
                p.execute_command("PTTL", k)
            res = await p.execute(raise_on_error=False)
        for i, k in enumerate(ks):
            t, ttl = res[2 * i], res[2 * i + 1]
            rows.append({"key": _txt(k), "k": encode_key(k), "node": n["addr"],
                         "type": _as_str(t) if not isinstance(t, Exception) else "?",
                         "ttl_ms": _as_int(ttl) if not isinstance(ttl, Exception) else None})
    return rows


async def get_key(mon, token: str) -> dict:
    key = decode_key(token)
    node = node_for_key(mon, key)
    c = mon.raw_client(node["addr_host"], node["addr_port"])
    async with c.pipeline(transaction=False) as p:
        p.execute_command("TYPE", key)
        p.execute_command("PTTL", key)
        p.execute_command("OBJECT", "ENCODING", key)
        p.execute_command("MEMORY", "USAGE", key, "SAMPLES", "0")
        ktype, pttl, enc, mem = await p.execute(raise_on_error=False)
    ktype = _as_str(ktype) if not isinstance(ktype, Exception) else "none"
    out = {"key": _txt(key), "k": token, "node": node["addr"], "slot": key_slot(key), "type": ktype,
           "ttl_ms": _as_int(pttl) if not isinstance(pttl, Exception) else None,
           "encoding": _as_str(enc) if enc is not None and not isinstance(enc, Exception) else None,
           "memory": _as_int(mem) if mem is not None and not isinstance(mem, Exception) else None,
           "length": None, "truncated": False, "value": None}
    if ktype == "none":
        out["exists"] = False
        return out
    out["exists"] = True
    ex = c.execute_command

    if ktype == "string":
        out["length"] = _as_int(await ex("STRLEN", key))
        out["value"] = _txt(await ex("GETRANGE", key, 0, PREVIEW_BYTES - 1))
        out["truncated"] = out["length"] > PREVIEW_BYTES
    elif ktype == "hash":
        out["length"] = _as_int(await ex("HLEN", key))
        items = await _scan_collection(ex, "HSCAN", key)
        out["value"] = [{"field": _txt(items[i]), "value": _txt(items[i + 1])} for i in range(0, len(items), 2)]
        out["truncated"] = out["length"] > len(out["value"])
    elif ktype == "list":
        out["length"] = _as_int(await ex("LLEN", key))
        out["value"] = [_txt(v) for v in await ex("LRANGE", key, 0, PREVIEW_ITEMS - 1)]
        out["truncated"] = out["length"] > len(out["value"])
    elif ktype == "set":
        out["length"] = _as_int(await ex("SCARD", key))
        out["value"] = sorted((_txt(v) for v in await _scan_collection(ex, "SSCAN", key)), key=lambda x: x["text"])
        out["truncated"] = out["length"] > len(out["value"])
    elif ktype == "zset":
        out["length"] = _as_int(await ex("ZCARD", key))
        reply = await ex("ZRANGE", key, 0, PREVIEW_ITEMS - 1, "WITHSCORES")
        if reply and isinstance(reply[0], (list, tuple)):  # RESP3: [[member, score], ...]
            pairs = [(m, s) for m, s in reply]
        else:  # RESP2: [member, score, member, score, ...]
            pairs = [(reply[i], reply[i + 1]) for i in range(0, len(reply), 2)]
        out["value"] = [{"member": _txt(m), "score": _as_str(s) if not isinstance(s, float) else repr(s).removesuffix(".0")}
                        for m, s in pairs]
        out["truncated"] = out["length"] > len(out["value"])
    elif ktype == "stream":
        out["length"] = _as_int(await ex("XLEN", key))
        entries = await ex("XRANGE", key, "-", "+", "COUNT", 100)
        out["value"] = [{"id": _as_str(eid), "fields": [{"field": _txt(f[i]), "value": _txt(f[i + 1])}
                                                       for i in range(0, len(f), 2)]} for eid, f in entries]
        out["truncated"] = out["length"] > len(out["value"])
    elif ktype.startswith("ReJSON"):
        try:
            out["value"] = _txt(await ex("JSON.GET", key))
        except ResponseError:
            out["value"] = None
    return out


async def _scan_collection(ex, cmd: str, key: bytes) -> list:
    cur, items = "0", []
    limit = PREVIEW_ITEMS * (2 if cmd == "HSCAN" else 1)
    while True:
        nxt, batch = await ex(cmd, key, cur, "COUNT", 200)
        items.extend(batch)
        cur = _as_str(nxt)
        if cur == "0" or len(items) >= limit:
            return items[:limit]


async def delete_key(mon, token: str) -> int:
    key = decode_key(token)
    node = node_for_key(mon, key)
    c = mon.raw_client(node["addr_host"], node["addr_port"])
    return _as_int(await c.execute_command("UNLINK", key))
