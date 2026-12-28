# Redis Cluster Manager

A self-hosted web UI to monitor and operate **multiple Redis Clusters** from one place: live health and metrics, automatic topology discovery from a single node, one-click replica promotion (failover), a data explorer, a CLI console, live configuration editing, multi-user access with roles and email invitations, built-in HTTPS, and per-user light/dark themes.

![Cluster overview (dark)](docs/screenshots/cluster-dark.png)

## Features

- **Many clusters, one UI.** Each cluster is polled continuously (every 2s by default) and streamed to the browser in real time over Server-Sent Events.
- **Enter one node, get the whole cluster.** Give any single `host:port`. Every master and replica is discovered from `CLUSTER NODES`, and discovered nodes are saved as fallback seeds in case the original seed node goes down.
- **Colour-coded environments.** Mark each cluster as Production (red), Test (green) or Development (blue) when adding or editing it. The colour shows in the menu, on the cluster's card, and as the background of the cluster's own page, so it's always clear which environment you're working in.
- **Password-protected clusters, with or without TLS.**
  - Password auth (`requirepass`), with an optional Redis 6+ ACL username.
  - TLS with your own CA certificate (or the system CAs), optional mutual TLS with a client cert and key, and an option to turn verification off for self-signed lab setups.
  - Cluster passwords and client private keys are **encrypted at rest** (Fernet / AES-128-CBC + HMAC-SHA256).
  - Address mapping for NAT and Docker setups where nodes announce IPs the UI can't reach.
- **Health and real-time statistics**
  - Cluster: `cluster_state`, slot coverage (ok / pfail / fail), hash-slot distribution map, masters without healthy replicas, unreachable nodes, mixed versions, and a topology event log (role changes, nodes going up or down).
  - Per node: ops/sec, CPU %, memory (used / RSS / peak / % of `maxmemory`), fragmentation, clients and blocked clients, keys and TTL keys, hit rate, evictions and expirations, network in/out, rejected connections, error replies, replication link and **replication lag in bytes**, RDB and AOF status, uptime and version.
  - Live charts for the cluster and each node (ops, memory, clients, network, CPU, hit rate).
  - One overview of every cluster: totals, each node's figures, all current issues, and charts comparing the clusters.
  - Node drill-down: slow log, connected clients (`CLIENT LIST`), `LATENCY LATEST`, full `CONFIG GET *` (secrets masked) and raw `INFO everything`.
- **Data explorer.** Browse keys across all masters with `SCAN` (pattern and type filters, paged, never blocks Redis with `KEYS`), or look up an exact key. View strings (JSON pretty-printed), hashes, lists, sets, sorted sets, streams and RedisJSON values with TTL, encoding, memory, slot and owning node. Operators can delete keys (`UNLINK`).
- **CLI console.** Run Redis commands against the cluster like `redis-cli -c`: keyed commands go to the master that owns the slot and `MOVED`/`ASK` redirects are followed. Or run a command on all masters, all nodes or one node. Blocking and connection-state commands (`MONITOR`, `SUBSCRIBE`, `BLPOP`, `MULTI`, `AUTH`…) are refused; destructive ones (`FLUSHALL`, `KEYS`, `CONFIG SET`, `CLUSTER RESET`…) ask for confirmation. Every command is audited (command name and first argument only). Command history with ↑/↓.
- **Configuration.** View all of a node's settings by category (network, general, snapshotting, replication, security, memory, …) with help text. Settings that differ across nodes are marked and the per-node values shown side by side. Admins can change settings live (`CONFIG SET`) on one node, all masters or all nodes, and save them to `redis.conf` (`CONFIG REWRITE`). Secrets are never shown; settings that can't be changed at runtime are read-only.
- **Stuck slots, found and cleared.** A slot left *importing* or *migrating* by an interrupted slot migration shows only in the marked node's own `CLUSTER NODES` line, and it makes nodes disagree. Every node is asked for its own view, so these show on the cluster page. **Review and clear…** shows each slot's owner, where its keys are and the exact commands. It then runs `CLUSTER SETSLOT <slot> STABLE` on the marked nodes. *Stray keys* (a slot's keys on a node that doesn't own it, typically from an old snapshot loaded at restart, which is also what makes Redis mark the slot importing again on every restart) are resolved first, key by key: a copy identical to the owner's is deleted, a key the owner lacks is moved to it with its TTL, and where copies differ you pick which to keep (the owner's by default). Operators and admins only; every key is listed in the audit log.
- **Failover from the UI.** On a replica, **Promote to master** runs `CLUSTER FAILOVER` in graceful (default), `FORCE` or `TAKEOVER` mode. The UI warns when the master is down or the replica is lagging, waits for the promotion to complete, and records it in the audit log.
- **User management.** Roles are `viewer` (read-only), `operator` (add or edit clusters, failover, CLI console) and `admin` (also manages users, settings and sees the audit log). Admins can create, rename, disable and delete users, change their email address, and reset passwords either by emailing a single-use reset link or by setting a temporary password (optionally forcing a change at the next login).
- **Email invitations.** Add a user by email: they get a single-use link (72 hours by default) to choose their own password, and no password ever passes through the admin. Configure the SMTP server (STARTTLS, TLS or plain, with optional sign-in) on **Administration › Configuration › Email delivery**, with a test-email button. The SMTP password is stored encrypted.
- **Polling per cluster.** On **Administration › Configuration › Settings**, set how often each cluster is polled, from every second to every 5 minutes (default 2 s), with − / + buttons. Changes apply at once and are audited.
- **HTTPS built in.** Give the web UI its own certificate on **Administration › Configuration › Certificates**: paste or upload PEM (with chain and optionally encrypted key), upload a PKCS#12 file, or generate a self-signed one. Certificates are checked (key match, expiry, chain order, server-auth usage) and applied **live without a restart**. Optionally redirect HTTP to HTTPS.
- **Works on any screen.** The layout adapts to the space available: portrait monitors, split screens, tablets and phones. On small screens the menu slides in, and wide tables turn into one card per row.
- **My settings.** The ⚙ next to your name opens your own settings: email address, theme and password.
- **Strong password security.**
  - Passwords are hashed with **Argon2id** (64 MiB memory, 3 iterations, 4 lanes) and automatically re-hashed if the parameters change.
  - Password policy: at least 12 characters, using 3 of the 4 character classes.
  - Repeated failed logins trigger a lockout, and login timing is the same whether or not the username exists.
  - Sessions are HttpOnly, SameSite=Strict cookies holding signed tokens. Changing a password signs out the user's other sessions.
  - CSRF header check, strict Content-Security-Policy and other security headers.
- **Audit log** of sign-ins (including failures), user changes, cluster changes and failovers.
- **PostgreSQL or SQLite**, chosen by configuration.
- **Light / dark / auto theme**, saved to each user's account so it follows them to any browser.
- **Docker-ready**, with Compose files for PostgreSQL or SQLite plus optional demo clusters (plain and TLS) that have live traffic.

## Screenshots

| | |
|---|---|
| ![Dashboard dark](docs/screenshots/dashboard-dark.png) Multi-cluster overview (dark) | ![Dashboard light](docs/screenshots/dashboard-light.png) Multi-cluster overview (light) |
| ![Topology](docs/screenshots/topology-dark.png) Shards, replicas and slot map | ![Failover](docs/screenshots/failover-dark.png) Promoting a replica to master |
| ![Node metrics](docs/screenshots/node-metrics-dark.png) Per-node metrics table | ![Node details](docs/screenshots/node-details-dark.png) Node drill-down |
| ![Node charts](docs/screenshots/node-charts-dark.png) Per-node live charts | ![Cluster light](docs/screenshots/cluster-light.png) Cluster dashboard (light) |
| ![Add cluster](docs/screenshots/add-cluster-light.png) Add a cluster from one node (TLS) | ![Users](docs/screenshots/users-light.png) User management |
| ![Explorer](docs/screenshots/explorer-dark.png) Data explorer | ![Console](docs/screenshots/console-dark.png) CLI console |
| ![Configuration](docs/screenshots/configuration-dark.png) Node configuration | ![Certificates](docs/screenshots/certificates-light.png) HTTPS certificate for the UI |
| ![Email delivery](docs/screenshots/email-light.png) Email delivery (SMTP) | ![Invite](docs/screenshots/invite-light.png) Invite a user by email |
| ![Audit](docs/screenshots/audit-light.png) Audit log | ![Login](docs/screenshots/login-light.png) Sign-in |
| ![Settings](docs/screenshots/admin-settings-dark.png) Polling interval per cluster | ![My settings](docs/screenshots/settings-dark.png) My settings |

## Quick start (Docker, PostgreSQL)

The Compose files run the released image, `ghcr.io/bmmiller/rediscluster-ui:<version>`, pinned to the release of the checkout you're on.

```bash
git clone --branch v2026.12.1 https://github.com/bmmiller/rediscluster-ui.git
cd rediscluster-ui
cp .env.example .env
# Edit .env: set SECRET_KEY and POSTGRES_PASSWORD (and optionally ADMIN_PASSWORD)
#   python -c "import secrets; print(secrets.token_urlsafe(48))"
docker compose up -d
```

The Compose files run the latest release. To pin one, set `RCM_VERSION` in `.env` (for example `RCM_VERSION=2026.12.1`).

Open <http://localhost:8080> and sign in as `admin`.

- If you set `ADMIN_PASSWORD`, use it.
- If you didn't, a random password is printed once in the logs (`docker compose logs webui`), and you must change it at first login.

### Try it with the demo clusters

```bash
docker compose --profile demo up -d
```

This starts two 3-master / 3-replica clusters on the `172.28.0.0/24` Docker network, plus a small load generator so the charts have data:

| Cluster | Seed node | Password | TLS |
|---|---|---|---|
| Plain | `172.28.0.11:6379` | `DemoClusterPass1!` | no |
| Encrypted | `172.28.0.21:6379` | `DemoClusterPass1!` | yes |

For the TLS cluster, either:

- paste the demo CA into the form, from `docker compose exec redis-tls-1 cat /certs/ca.crt`, or
- untick *Verify server certificate*.

Any node works as the seed; try a replica.

### SQLite instead of PostgreSQL

```bash
docker compose -f docker-compose.sqlite.yml up -d
```

The database is stored in the `rcmdata` volume at `/data/rcm.db`.

#### Running as your own user (bind mounts)

The app never runs as root. It runs as `PUID`:`PGID`, which default to `10001:10001`. At startup the container makes the data folder (`/data`) belong to that user, then drops all privileges. To keep the database in a host folder, mount it and set `PUID`/`PGID` to the folder's owner:

```yaml
services:
  webui:
    environment:
      PUID: 1000   # id -u on the Docker host
      PGID: 1000   # id -g
    volumes: ["/srv/rcm/data:/data"]
```

You don't need `chmod 777`. If the folder belongs to someone else, it is `chown`ed to `PUID:PGID` on startup. `PUID=0` is refused.

The container starts as root only for that ownership step. If your platform doesn't allow that, run it with `user: "1000:1000"` (or `docker run --user`) instead. The folder must then already belong to that user; if it doesn't, the container stops with a message naming the folder and the `chown` to run.

### Building the image from source

`docker-compose.build.yml` is an override that builds the image from your checkout instead of pulling it:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml --profile demo up -d --build
docker compose -f docker-compose.sqlite.yml -f docker-compose.build.yml up -d --build
```

## Configuration

All settings are environment variables. See [.env.example](.env.example).

| Variable | Default | Description |
|---|---|---|
| `DB_BACKEND` | `sqlite` | `sqlite` or `postgres`. |
| `DATABASE_URL` | – | Full SQLAlchemy URL. Overrides everything below, e.g. `postgresql+psycopg://user:pass@host:5432/db`. |
| `SQLITE_PATH` | `./data/rcm.db` | SQLite file (`/data/rcm.db` in the image). |
| `POSTGRES_HOST` / `POSTGRES_PORT` / `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | `db` / `5432` / `rcm` / `rcm` / – | PostgreSQL connection settings. |
| `SECRET_KEY` | random (warns) | Signs session tokens. **Set it and keep it stable.** |
| `ENCRYPTION_KEY` | derived from `SECRET_KEY` | Encrypts stored Redis passwords and client keys. If you change it, stored cluster passwords must be re-entered. |
| `RCM_VERSION` | `latest` | Image tag pulled by the Compose files; set it to pin a release, e.g. `2026.12.1`. |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / random | First-run admin, created only while the users table is empty. Later changes are ignored (the log says so). A generated password is printed in the log. |
| `ADMIN_PASSWORD_RESET` | `false` | Recovery: when `true`, every start sets `ADMIN_USERNAME`'s password to `ADMIN_PASSWORD`, creating or re-enabling that admin and signing out its sessions. Turn it off again afterwards. |
| `PUID` / `PGID` | `10001` / `10001` | User and group the app runs as; the data folder is given to them at startup. Set them to the owner of a bind-mounted folder. |
| `COOKIE_SECURE` | `false` | Force the `Secure` cookie flag. Not needed for the built-in HTTPS listener or a proxy that sends `X-Forwarded-Proto: https`: requests that arrive over HTTPS always get a `Secure` cookie. |
| `HTTP_PORT` / `HTTPS_PORT` | `8080` / `8443` | Ports inside the container. HTTPS listens only once a certificate is installed. |
| `HTTPS_PUBLIC_PORT` | `HTTPS_PORT` | The HTTPS port browsers use (when it is mapped differently), for links and the HTTP→HTTPS redirect. The Compose files set it from `WEBUI_HTTPS_PORT`. |
| `FORWARDED_ALLOW_IPS` | `*` | Proxies trusted for `X-Forwarded-*` headers. Restrict it if the UI is reachable without your proxy. |
| `CONSOLE_ROLE` | `operator` | Minimum role for the CLI console, or `off`. |
| `EXPLORER_ROLE` | `viewer` | Minimum role to browse keys, or `off`. Deleting keys always needs `operator`. |
| `CONFIG_EDIT_ROLE` | `admin` | Minimum role to change Redis configuration, or `off` (viewing is always allowed). |
| `SESSION_HOURS` | `12` | Session lifetime. |
| `POLL_INTERVAL` | `2` | Default seconds between polls of each cluster. Admins can set each cluster to anything from 1 to 300 s on **Administration › Configuration › Settings**. |
| `HISTORY_POINTS` | `300` | In-memory chart history per node, in polls (300 × 2 s = 10 min). |
| `REDIS_TIMEOUT` | `3` | Connect and read timeout, in seconds, for each Redis call. |
| `MIN_PASSWORD_LENGTH` | `12` | Password policy minimum length. |

### Production notes

- Serve the UI over HTTPS: install a certificate on **Administration › Configuration › Certificates** (port 8443, mapped by `WEBUI_HTTPS_PORT`), or put it behind a TLS-terminating reverse proxy (nginx, Traefik, Caddy). Behind a proxy, allow long-lived responses on `/api/stream` (SSE): disable proxy buffering, or keep it off as the app requests via `X-Accel-Buffering: no`.
- Run a **single instance with one worker**. Live monitoring state and chart history are kept in memory; all persistent data is in the database.
- The Redis user the UI connects with needs at least `INFO`, `CLUSTER` (`NODES`, `INFO`, `FAILOVER`), `SLOWLOG`, `CLIENT LIST`, `LATENCY` and `CONFIG GET`. The explorer also needs `SCAN`, `TYPE` and read commands; configuration editing needs `CONFIG SET`/`REWRITE`; the console needs whatever commands you run. Restrict with ACLs or the `*_ROLE` settings as needed.
- Set **Administration › Configuration › Email delivery › Web UI address used in links** to the address people use, so invitation links point to the right place behind a proxy.
- `TAKEOVER` failover skips cluster consensus. Use it only when a majority of masters is unreachable.

## Failover behaviour

Failover must run on a **replica**; the UI only offers it there.

| Mode | When to use |
|---|---|
| Graceful (default) | Planned maintenance. The master stops accepting writes, the replica catches up, then they swap roles. No data loss. Needs the master to be reachable and the replica's replication link to be `up`. |
| `FORCE` | The master is down. The replica starts the election without the master; a majority of masters must still agree. |
| `TAKEOVER` | Last resort. Bumps the epoch without consensus. |

Redis masters won't vote for another failover of the same shard within `2 × cluster-node-timeout`, so swapping back immediately after a failover is refused for a few seconds. The UI reports this clearly.

## Running without Docker

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
SECRET_KEY=... ADMIN_PASSWORD='Your-Str0ng-Pass!' python -m app.serve   # HTTP on 8080, HTTPS on 8443 once a certificate is installed
```

## Running the tests

The test suite runs against a temporary **SQLite** database and an in-memory fake Redis Cluster, so it needs neither Docker nor a real Redis:

```bash
pip install -r requirements-dev.txt
pytest
```

It covers:

- **Security:** Argon2id hashing and rehashing, the password policy, encryption of stored secrets, session tokens (tampering, revocation, other keys), and login lockout.
- **Accounts:** login, logout, CSRF, per-user themes, password changes (including server-side enforcement of admin-forced changes), user management, the last-admin safeguard, role-based access for each role, the audit log, and security headers.
- **Clusters:** add, test, edit and delete clusters; one-node discovery; encryption of stored passwords; seed parsing; and the state, history and failover endpoints.
- **Monitoring:** `CLUSTER NODES` parsing, metric calculations, every health rule, seed fallback, uncovered slots, replication lag, failover in all modes, and TLS client options.
- **Database:** SQLite pragmas, constraints, cascading deletes, and database URL selection.

## Versioning and releases

Releases use calendar versions, `vYYYY.MM.N`: `v2026.12.1` is the first release of December 2026. No file holds the version. The release workflow takes it from the release tag and builds it into the image, which reports it through `/healthz` and `/api/me` and shows it in the sidebar. A source checkout reports `dev`.

**To release, do one of these. There's nothing to prepare, bump or run locally:**

- **Actions › Release › Run workflow.** The next version is picked for you (for example `v2026.12.2`), or you can type one in.
- **Releases › Draft a new release** on GitHub, with a new tag such as `v2026.12.2`, then **Publish**.
- Push a tag: `git tag v2026.12.2 && git push origin v2026.12.2`.

The [Release workflow](.github/workflows/release.yml) then:

1. runs the dependency audit and the tests;
2. builds `ghcr.io/bmmiller/rediscluster-ui:<version>` and `:latest` for amd64 and arm64, with the version from the tag, and pushes them;
3. creates the GitHub Release, or fills in the one you published, with notes generated from the commits since the previous release;
4. regenerates [CHANGELOG.md](CHANGELOG.md) and commits it to `main`. GitHub signs this commit, so it shows as verified. Pull before your next local commit.

The Compose files run the `latest` image. Set `RCM_VERSION` (for example `2026.12.1`) to pin a release.

CHANGELOG.md is **generated from the git history** by `scripts/changelog.py`, so don't edit it by hand:

- Commits are grouped by release into sections: Added, Changed, Fixed, Removed, Security, Documentation, Tests and Maintenance.
- Either a [Conventional Commits](https://www.conventionalcommits.org/) prefix (`feat:`, `fix:`, `docs:`, …) or the first word of the subject (`Add`, `Fix`, `Remove`, …) decides the section.
- Bullet points in a commit body become sub-items, so a descriptive commit body produces a good changelog.

You never need to run the script yourself. To preview the next release's notes, look at the **Preview changelog** summary of any CI run.

The [CI workflow](.github/workflows/ci.yml) runs the tests and a Docker build on every push to `main` and on every pull request.

## Architecture

```
app/
  main.py           FastAPI: auth, users, invites, clusters, failover, console, explorer, config, certificates, audit, SSE, SPA
  serve.py          entry point: HTTP listener plus a hot-swappable HTTPS listener
  redis_monitor.py  discovery (CLUSTER NODES), polling (INFO everything), health rules, history, failover
  data_tools.py     CLI console (parsing, slot routing, redirects, safety rules) and key explorer (cluster-wide SCAN)
  node_config.py    Redis configuration catalogue (categories, help, editability), CONFIG GET/SET/REWRITE across nodes
  webtls.py         web UI certificate validation, PKCS#12, self-signed generation, live TLS context swap
  mailer.py         SMTP settings and sending, invitation and reset emails
  security.py       Argon2id, Fernet secret encryption, JWT session cookies, RBAC, login throttling
  db.py             SQLAlchemy models (users, clusters, discovered nodes, audit log, settings), SQLite or PostgreSQL
  config.py         environment configuration
  static/           dependency-free SPA (vanilla JS, canvas charts, CSS themes)
demo/               demo cluster bootstrap, TLS cert generation, load generator
tests/              pytest suite (SQLite + fake Redis Cluster)
```

Stack: Python 3.15 (3.12+ works), FastAPI, redis-py (asyncio), SQLAlchemy 2, argon2-cffi, cryptography, PyJWT. The frontend has no build step and loads nothing from external CDNs.
