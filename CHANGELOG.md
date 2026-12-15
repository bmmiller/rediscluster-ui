# Changelog

This project uses calendar versioning: `vYYYY.MM.N`.

## v2026.12.1 — 2026-12-15

First release.

### Features
- Monitor multiple Redis Clusters from one web UI. Give any one node and the whole cluster is discovered; discovered nodes are kept as fallback seeds.
- Password authentication with an optional ACL username, plus optional TLS (custom CA, mutual TLS, or verification off). Stored passwords and keys are encrypted at rest.
- Address mapping for NAT and Docker setups.
- Live health checks and metrics for each cluster and node, streamed over SSE, with charts, a hash-slot map, replication lag and topology events.
- Node drill-down: slow log, clients, latency, config (secrets masked) and raw `INFO`.
- Promote a replica to master with `CLUSTER FAILOVER` in graceful, `FORCE` or `TAKEOVER` mode.
- Users with viewer, operator and admin roles; Argon2id password hashing, password policy, login lockout, session revocation, and forced password change enforced by the server.
- Audit log of sign-ins, user and cluster changes, and failovers.
- PostgreSQL or SQLite backend.
- Light, dark or auto theme, saved per user.
- Docker image, Compose files for PostgreSQL and SQLite, and demo clusters (plain and TLS) with synthetic load.
- Test suite: 108 tests on SQLite, using an in-memory fake Redis Cluster.
