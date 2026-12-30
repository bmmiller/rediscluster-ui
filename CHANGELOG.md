# Changelog

All notable changes to this project are listed here. This file is generated
from the git history by `scripts/changelog.py`; do not edit it by hand.
Versions follow calendar versioning: `vYYYY.MM.N`.

## v2026.12.12 — 2026-12-30

### Other

- Overview: fit five clusters in one row ([`e0042b1`](https://github.com/bmmiller/rediscluster-ui/commit/e0042b16dcbdc2571e70cf3fcad7088e1c4aead051d25410a31c20dac600a9a1))

**Full diff:** [v2026.12.11...v2026.12.12](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.11...v2026.12.12)

## v2026.12.11 — 2026-12-28

### Documentation

- README: retake every screenshot for v2026.12.10 ([`3330dec`](https://github.com/bmmiller/rediscluster-ui/commit/3330dec505a5a8e915ec907e1ad0240ce5e4ed6f59032204b57a0b0f15b1b4a7))

### Other

- Demo TLS cluster: certificates that pass strict verification ([`345cd68`](https://github.com/bmmiller/rediscluster-ui/commit/345cd6823268d079e6694b16e9e1158be1c677a1fc988bdf9de683cd3f17f522))
- Settings: centre the - and + in the polling buttons ([`aa0c715`](https://github.com/bmmiller/rediscluster-ui/commit/aa0c71523346caf4fc2258a7029f7aff92277c10bb7f15e646e122a1a299e8be))
- Overview: show far more per cluster and use the whole screen ([`1946482`](https://github.com/bmmiller/rediscluster-ui/commit/194648234c4d181fe9dcf5fbc792ca9df06d4b8aa326a9a5580fe38fc2455252))

**Full diff:** [v2026.12.10...v2026.12.11](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.10...v2026.12.11)

## v2026.12.10 — 2026-12-16

### Other

- Cluster page: Dashboard tab; shards fill the width ([`fddf881`](https://github.com/bmmiller/rediscluster-ui/commit/fddf881f8454bb8c4337ccd9c983a2cba7db1311b5771e6c8a767670155c994a))

**Full diff:** [v2026.12.9...v2026.12.10](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.9...v2026.12.10)

## v2026.12.9 — 2026-12-16

### Other

- Cluster page: tabs first, stats and charts below ([`626d02f`](https://github.com/bmmiller/rediscluster-ui/commit/626d02fd0ed9646726a8cefb839951b3a3ae9a1285f6ac75f576bca8be79eb36))

**Full diff:** [v2026.12.8...v2026.12.9](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.8...v2026.12.9)

## v2026.12.8 — 2026-12-16

### Other

- Settings page with a poll interval per cluster; regroup Administration ([`d01a7ba`](https://github.com/bmmiller/rediscluster-ui/commit/d01a7bad6f8033cf1fab4e09ca03dffc55b5de67983dc765873d7b091bf39cdb))

**Full diff:** [v2026.12.7...v2026.12.8](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.7...v2026.12.8)

## v2026.12.7 — 2026-12-16

### Maintenance

- Bump docker/setup-qemu-action from 3 to 4 ([`a55e7dc`](https://github.com/bmmiller/rediscluster-ui/commit/a55e7dc1bfe6a6a80822d4b4d8cb0e7aef42a58b55494347376b5063f97490ee))
  - [Release notes](https://github.com/docker/setup-qemu-action/releases)
  - [Commits](https://github.com/docker/setup-qemu-action/compare/v3...v4)

### Other

- Show why a cluster is degraded at the top of its page ([`6debd0e`](https://github.com/bmmiller/rediscluster-ui/commit/6debd0ef3bd1936d6d6b9c2bdaeb6f55c836dca844c8cf4355901b68c2525441))
- Release: pull the build's images from Google's Docker Hub mirror ([`c44e2eb`](https://github.com/bmmiller/rediscluster-ui/commit/c44e2ebc48bc87737b986514f37f93921a3b254995a5b811463890cf2b4ca1f8))

**Full diff:** [v2026.12.6...v2026.12.7](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.6...v2026.12.7)

## v2026.12.6 — 2026-12-16

### Other

- Clear stuck slots: resolve stray keys first ([`064339f`](https://github.com/bmmiller/rediscluster-ui/commit/064339f94db114fdea4047443400ed28f60591bb685f2c39088860720e12703d))
  - identical: the stray copy is deleted
  - not on the owner: moved there (DUMP/RESTORE, TTL kept), then deleted
  - different: the operator picks which copy to keep (owner's by default)

**Full diff:** [v2026.12.5...v2026.12.6](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.5...v2026.12.6)

## v2026.12.5 — 2026-12-16

### Other

- List clusters Production, Test, Development, then unset; by name within each ([`8025b6f`](https://github.com/bmmiller/rediscluster-ui/commit/8025b6fdb08bb4af23d0acb6fa7a42d5a71c9b28ca5848eec2e4da7f36c4558f))

**Full diff:** [v2026.12.4...v2026.12.5](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.4...v2026.12.5)

## v2026.12.4 — 2026-12-16

### Other

- Clear stuck slots from the cluster page; highlight Promote to master ([`3da1b5a`](https://github.com/bmmiller/rediscluster-ui/commit/3da1b5a98c30e6680fc05056af857ca335e7fabb143e298f8475acbb7482f173))
  - Cluster page lists slots left importing/migrating by an interrupted slot migration. Review and clear (operators) shows each slot's owner, its key count on every master and the exact commands, then runs CLUSTER SETSLOT <slot> STABLE on the marked nodes. Only slots whose keys are all on the owner are cleared; others are explained and left for redis-cli --cluster fix. Audited.
  - API: GET /api/clusters/{id}/open-slots, POST .../open-slots/fix.
  - Promote to master button is highlighted.
  - Test that only admins can change roles, by any route.

**Full diff:** [v2026.12.3...v2026.12.4](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.3...v2026.12.4)

## v2026.12.3 — 2026-12-15

### Fixed

- Fix health flapping: stable topology node, report stuck slots and disagreeing nodes ([`cb1e1d6`](https://github.com/bmmiller/rediscluster-ui/commit/cb1e1d63c1ed449613f28d8253acc32f882d192b26cb4207c08f0e169bf55d74))
  - Read the cluster layout from the same node on every poll while it answers (then a fixed order), instead of whichever node was listed first last time. Nodes can disagree, so health used to flip between their views.
  - Ask every node for its own CLUSTER NODES and report: - slots stuck importing/migrating (only visible in the owner's own line), with how to fix them; - nodes that disagree about slot owners or about which node failed.

### Other

- Colour-code cluster environments; responsive layout; clearer startup errors ([`0d277dc`](https://github.com/bmmiller/rediscluster-ui/commit/0d277dc05d174c4181103c7bcc28195e94b40eeab671c6263d6407c07649ca66))
  - Clusters can be marked Production (red), Test (green) or Development (blue) when added or edited. The colour shows in the menu (darker on hover and when selected), on the cluster card, as a badge, and as a darker background on the cluster page.
  - Layout adapts to the width of the content: portrait monitors, split screens, tablets and phones. Slide-in menu on small screens; Users, Audit, Events, Slow log and Latency tables become cards when narrow.
  - Promote to master: full-width button, replaced master on a 2nd line.
  - Users table: role picker no longer collapses; dates fit; buttons wrap.
  - Sign-in: when the browser drops the session cookie (COOKIE_SECURE=true over plain HTTP), say so instead of a silent 401, and log a warning.
  - Sidebar shows the version right after signing in.
  - Startup: log the version and uid; fix owners of files inside the data folder; check the folder is writable and explain why not (read-only mount, network share, --user). A database that cannot be opened gives a one-line explanation.

**Full diff:** [v2026.12.2...v2026.12.3](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.2...v2026.12.3)

## v2026.12.2 — 2026-12-15

### Other

- Release workflow: fill in an existing release instead of failing ([`a518bac`](https://github.com/bmmiller/rediscluster-ui/commit/a518bac7c363236fefb9703b58263b65628cd50d75d9ea8f65c604b25fd36be9))
- Run as PUID/PGID and take ownership of the data folder ([`3dc4b22`](https://github.com/bmmiller/rediscluster-ui/commit/3dc4b22813372c39d1f0f3479a48faf08dce0dca9444da0681882dd7ea77797d))
  - PUID/PGID in both Compose files, .env.example and README
  - CI smoke-tests the image with a root-owned bind mount
  - .gitattributes keeps shell scripts and the Dockerfile LF
- Automate releases; add ADMIN_PASSWORD_RESET ([`13cd1b9`](https://github.com/bmmiller/rediscluster-ui/commit/13cd1b963b6798cd68eb2928fcf6e780271a8526a99f0cc0fac4362564fe3723))
  - Releasing needs no script or version bump: the version comes from the release tag and is built into the image (APP_VERSION build argument). Source checkouts report "dev".
  - Release workflow: also runs from Actions > Run workflow, picking the next vYYYY.MM.N itself; builds and checks the versioned image; creates or fills in the GitHub Release; commits the regenerated CHANGELOG.md to main through the API (signed by GitHub).
  - Compose files run the latest image unless RCM_VERSION pins a release.
  - changelog.py: --next-tag; --release no longer edits files.
  - ADMIN_PASSWORD_RESET=true resets ADMIN_USERNAME's password from ADMIN_PASSWORD at startup (creating or re-enabling that admin).
  - Startup log explains when ADMIN_USERNAME/ADMIN_PASSWORD are ignored because users exist, and warns about quotes or spaces in the password.

**Full diff:** [v2026.12.1...v2026.12.2](https://github.com/bmmiller/rediscluster-ui/compare/v2026.12.1...v2026.12.2)

## v2026.12.1 — 2026-12-15

### Added

- Initial version of Redis Cluster Manager web UI ([`9123069`](https://github.com/bmmiller/rediscluster-ui/commit/91230693d5de68bf32de78ec678cee727396a5d6cfc611bcf052b382b3fdefef))
  - Monitor multiple Redis Clusters; discover all nodes from one seed
  - Password auth (optional ACL user), optional TLS / mutual TLS
  - Live health checks, per-node metrics and charts over SSE
  - Replica promotion via CLUSTER FAILOVER (graceful, FORCE, TAKEOVER)
  - Users with viewer/operator/admin roles, Argon2id hashing, audit log
  - PostgreSQL or SQLite backend; per-user light/dark theme
  - Dockerfile, docker-compose (Postgres or SQLite) and demo clusters
- Add SQLite test suite and prepare v2026.12.1 release ([`7d91564`](https://github.com/bmmiller/rediscluster-ui/commit/7d9156465b1cc232fc80476bb050acb5922a113b5d7dea552f3c188b9a5e6933))
  - 108 pytest tests on a temporary SQLite database with an in-memory fake Redis Cluster: security, auth, users/RBAC, clusters API, monitoring, health rules, failover, TLS options and database behaviour
  - Enforce admin-forced password changes on the server, not only in the UI
  - Clearer password policy error messages
  - Version 2026.12.1 in app, /healthz, /api/me, sidebar and image label
  - CHANGELOG, test and versioning docs in README
- Add generated changelogs, release workflow and GHCR images ([`04feb9e`](https://github.com/bmmiller/rediscluster-ui/commit/04feb9e76f63d190f4026702107450315c0455d40990b94944f4f31677601102))
  - scripts/changelog.py builds CHANGELOG.md and per-tag release notes from git history (Conventional Commit prefixes or leading verb decide the section)
  - --release vX sets the version in the app, Dockerfile and Compose files
  - Release workflow on v* tags: version check, tests, multi-arch image push to ghcr.io/bmmiller/rediscluster-ui, GitHub Release with generated notes
  - CI workflow: tests and Docker build on pushes to main and pull requests
  - Compose files pull the released GHCR image; docker-compose.build.yml builds from source instead
  - Tests for the changelog generator
- Add console, data explorer, configuration, HTTPS, email invites ([`6b1f806`](https://github.com/bmmiller/rediscluster-ui/commit/6b1f80685eb4e606b4ffd774aae7c6aba38ef3a3dcb924f729665fe6a69c7003))
  - CLI console: redis-cli style commands with slot routing, MOVED/ASK handling, fan-out to masters/all/one node, blocked and confirm-first commands, audit of command name and first argument.
  - Data explorer: cluster-wide SCAN with paging and type filter, key details for every type, delete with UNLINK.
  - Configuration tab: all settings by category with help text, values that differ across nodes, live CONFIG SET on a node/masters/all and CONFIG REWRITE. Demo nodes now start from a config file.
  - Certificates: HTTPS for the web UI from PEM, PKCS#12 or self-signed, validated and applied live; optional HTTP to HTTPS redirect. New entry point app.serve runs the HTTP and HTTPS listeners.
  - Email delivery (SMTP) settings with test email; invite users by email, single-use expiring links, resend, password reset links.
  - Users: rename, change email, reset password (email link or temporary password). My settings page behind a gear next to the signed-in user; version shown under the brand; equal theme buttons; sign-out icon.
  - Session cookie is Secure automatically over HTTPS; static assets are cache-busted by content hash.
  - Python 3.15 base image and Actions updates (setup-python 7, setup-buildx 4, login 4, build-push 7); CI checks JS syntax.
  - Tests for all of the above; README and screenshots updated.

### Fixed

- Fix known CVEs in dependencies and Docker image; fix CI checkout ([`19e774d`](https://github.com/bmmiller/rediscluster-ui/commit/19e774da71417ed25392253c468ad9cb33a6932f2020be627e9cc95fb1beb36e))
  - Upgrade dependencies to patched releases (pip-audit clean): PyJWT 2.15.1 (17 CVEs), cryptography 51.0.1 (7), Starlette 1.10.0 via FastAPI 0.168.1 (7), pytest 9.2.0 (1); also redis 8.2.1, SQLAlchemy 2.1.10, uvicorn 0.57.0
  - Sign session tokens with a 32-byte SHA-256-derived key, require exp/iat/sub claims, warn when SECRET_KEY is shorter than 32 characters
  - Docker image: apply Debian security updates at build time and remove pip, setuptools and wheel from the final image (no fixable high/medium CVEs left)
  - CI: check out with git directly, since actions/checkout cannot fetch from a SHA-256 repository; audit dependencies with pip-audit in CI and releases
  - Dependabot for pip, Docker and GitHub Actions updates

**Full history:** [v2026.12.1](https://github.com/bmmiller/rediscluster-ui/commits/v2026.12.1)
