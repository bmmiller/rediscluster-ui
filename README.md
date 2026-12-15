# Redis Cluster Manager

A self-hosted web UI to monitor and operate **multiple Redis Clusters** from one place: live health and metrics, automatic topology discovery from a single node, one-click replica promotion (failover), multi-user access with roles, and per-user light/dark themes.

![Cluster overview (dark)](docs/screenshots/cluster-dark.png)

## Features

- **Many clusters, one UI.** Each cluster is polled continuously (every 2s by default) and streamed to the browser in real time over Server-Sent Events.
- **Enter one node, get the whole cluster.** Give any single `host:port`. Every master and replica is discovered from `CLUSTER NODES`, and discovered nodes are saved as fallback seeds in case the original seed node goes down.
- **Password-protected clusters, with or without TLS.**
  - Password auth (`requirepass`), with an optional Redis 6+ ACL username.
  - TLS with your own CA certificate (or the system CAs), optional mutual TLS with a client cert and key, and an option to turn verification off for self-signed lab setups.
  - Cluster passwords and client private keys are **encrypted at rest** (Fernet / AES-128-CBC + HMAC-SHA256).
  - Address mapping for NAT and Docker setups where nodes announce IPs the UI can't reach.
- **Health and real-time statistics**
  - Cluster: `cluster_state`, slot coverage (ok / pfail / fail), hash-slot distribution map, masters without healthy replicas, unreachable nodes, mixed versions, and a topology event log (role changes, nodes going up or down).
  - Per node: ops/sec, CPU %, memory (used / RSS / peak / % of `maxmemory`), fragmentation, clients and blocked clients, keys and TTL keys, hit rate, evictions and expirations, network in/out, rejected connections, error replies, replication link and **replication lag in bytes**, RDB and AOF status, uptime and version.
  - Live charts for the cluster and each node (ops, memory, clients, network, CPU, hit rate).
  - Node drill-down: slow log, connected clients (`CLIENT LIST`), `LATENCY LATEST`, full `CONFIG GET *` (secrets masked) and raw `INFO everything`.
- **Failover from the UI.** On a replica, **Promote to master** runs `CLUSTER FAILOVER` in graceful (default), `FORCE` or `TAKEOVER` mode. The UI warns when the master is down or the replica is lagging, waits for the promotion to complete, and records it in the audit log.
- **User management.** Roles are `viewer` (read-only), `operator` (add or edit clusters, failover) and `admin` (also manages users and sees the audit log). Admins can create, disable, delete and reset passwords, and can force a password change at the next login.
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
| ![Node charts](docs/screenshots/node-charts-dark.png) Per-node live charts | ![Cluster light](docs/screenshots/cluster-light.png) Cluster view (light) |
| ![Add cluster](docs/screenshots/add-cluster-light.png) Add a cluster from one node (TLS) | ![Users](docs/screenshots/users-light.png) User management |
| ![Audit](docs/screenshots/audit-light.png) Audit log | ![Login](docs/screenshots/login-light.png) Sign-in |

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

To run a different release, set `RCM_VERSION` in `.env` (for example `RCM_VERSION=2026.12.1`).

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
| `RCM_VERSION` | this checkout's release | Image tag pulled by the Compose files. |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / random | First-run admin, created only while the users table is empty. |
| `COOKIE_SECURE` | `false` | Set to `true` when served over HTTPS. |
| `SESSION_HOURS` | `12` | Session lifetime. |
| `POLL_INTERVAL` | `2` | Seconds between polls of each cluster. |
| `HISTORY_POINTS` | `300` | In-memory chart history per node (300 × 2s = 10 min). |
| `REDIS_TIMEOUT` | `3` | Connect and read timeout, in seconds, for each Redis call. |
| `MIN_PASSWORD_LENGTH` | `12` | Password policy minimum length. |

### Production notes

- Put the UI behind a TLS-terminating reverse proxy (nginx, Traefik, Caddy) and set `COOKIE_SECURE=true`. Allow long-lived responses on `/api/stream` (SSE): disable proxy buffering, or keep it off as the app requests via `X-Accel-Buffering: no`.
- Run a **single instance with one worker**. Live monitoring state and chart history are kept in memory; all persistent data is in the database.
- The Redis user the UI connects with needs at least `INFO`, `CLUSTER` (`NODES`, `INFO`, `FAILOVER`), `SLOWLOG`, `CLIENT LIST`, `LATENCY` and `CONFIG GET`.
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
SECRET_KEY=... ADMIN_PASSWORD='Your-Str0ng-Pass!' uvicorn app.main:app --port 8080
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

Releases use calendar versions, `vYYYY.MM.N`: `v2026.12.1` is the first release of December 2026. The version is kept in `app/__init__.py`, the `Dockerfile` label and the image tag in the Compose files. It is reported by `/healthz` and `/api/me` and shown in the sidebar.

[CHANGELOG.md](CHANGELOG.md) is **generated from the git history** by `scripts/changelog.py`, so don't edit it by hand.

- Commits are grouped by release tag into sections: Added, Changed, Fixed, Removed, Security, Documentation, Tests and Maintenance.
- Either a [Conventional Commits](https://www.conventionalcommits.org/) prefix (`feat:`, `fix:`, `docs:`, …) or the first word of the subject (`Add`, `Fix`, `Remove`, …) decides the section.
- Bullet points in a commit body become sub-items, so a descriptive commit body produces a good changelog.

To cut a release:

```bash
# 1. Set the version everywhere and generate CHANGELOG.md
python scripts/changelog.py --release v2026.12.2
# 2. Review, then commit and push
git commit -am "Release v2026.12.2"
git push
# 3. Tag and push the tag
git tag -a v2026.12.2 -m "v2026.12.2"
git push origin v2026.12.2
```

Pushing the tag runs the [Release workflow](.github/workflows/release.yml). It:

1. checks that the tag matches the version in the code, and runs the tests;
2. builds `ghcr.io/bmmiller/rediscluster-ui:<version>` and `:latest` for amd64 and arm64, and pushes them;
3. creates the GitHub Release, with notes generated from the commits since the previous tag.

Other commands:

- `python scripts/changelog.py` regenerates CHANGELOG.md, with untagged commits under **Unreleased**.
- `--notes vX` prints the release notes for one tag.
- `--check` exits with an error if CHANGELOG.md is out of date.

The [CI workflow](.github/workflows/ci.yml) runs the tests and a Docker build on every push to `main` and on every pull request.

## Architecture

```
app/
  main.py           FastAPI: auth, users, clusters, failover, audit, SSE stream, static SPA
  redis_monitor.py  discovery (CLUSTER NODES), polling (INFO everything), health rules, history, failover
  security.py       Argon2id, Fernet secret encryption, JWT session cookies, RBAC, login throttling
  db.py             SQLAlchemy models (users, clusters, discovered nodes, audit log), SQLite or PostgreSQL
  config.py         environment configuration
  static/           dependency-free SPA (vanilla JS, canvas charts, CSS themes)
demo/               demo cluster bootstrap, TLS cert generation, load generator
tests/              pytest suite (SQLite + fake Redis Cluster)
```

Stack: Python 3.12, FastAPI, redis-py (asyncio), SQLAlchemy 2, argon2-cffi, cryptography, PyJWT. The frontend has no build step and loads nothing from external CDNs.
