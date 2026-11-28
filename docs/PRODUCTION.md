# Running Jetvo in production

This page separates what is **built and tested** in this repository from what is **not built or not yet
exercised**. Nothing in the second list should be read as working.

A laptop running Docker Desktop is a development host, not a 24/7 service. It sleeps, reboots for updates
and loses network. The two acceptance runs below were done on such a laptop. They prove the software
behaves correctly. They do not prove availability. For real coverage, run the production profile on an
always-on server or VPS and watch it from somewhere else.

## Built and tested here

| Capability | Where | Tested by |
|---|---|---|
| Continuous verification of every registered guard (default every 5 s, configurable per workspace), three verdicts; silence, stale data and "no guards" are never VERIFIED | `jetvo/verify.py`, `jetvo/watch.py` | `tests/test_verify.py`, `tests/test_watch.py`, both e2e runs |
| Tamper-evident receipts: a SHA-256 chain per workspace in sealing order (`seq`), optional HMAC, and whole-chain verification that reports tampering, deletions and forks | `jetvo/verify.py` | `test_receipt_hash_detects_tampering`, `test_chain_follows_sealing_order_and_reports_tampering`, both e2e runs |
| Real-traffic telemetry on receipts (executed / blocked counters reported by the guard; missing telemetry ≠ zero traffic) | `jetvo/agent.py`, `jetvo/verify.py`, `jetvo/routes_ops.py` | `test_receipts_carry_real_traffic_counters_and_never_invent_them`, `test_overview_distinguishes_missing_telemetry_and_names_sources` |
| Language-independent agent protocol, a Node.js / TypeScript implementation and an independent example app | `docs/PROTOCOL.md`, `examples/shop-node/` | e2e run 1 |
| **Workspaces** with full isolation of instances, credentials, receipts, chains, alerts, audit, flags and settings. Non-members get `404`, so a workspace's existence isn't revealed | `jetvo/workspaces.py`, `jetvo/store.py` (migration v3) | `tests/test_workspaces.py` (`test_workspaces_are_isolated`, `test_receipts_and_hash_chains_are_per_workspace`), e2e run 1 |
| **Users, roles, invitations**: scrypt password hashes; roles `viewer < operator < admin < owner`; single-use invite links (7 days); self-service sign-up (off by default in production) | `jetvo/auth.py`, `jetvo/server.py`, `jetvo/routes_admin.py` | `test_roles_and_invitations`, `test_signup_can_be_disabled`, e2e run 1 (viewer can read, can't flip or create credentials) |
| Session security: HttpOnly, `SameSite=Strict`, `Secure` behind HTTPS, CSRF header on every unsafe request; sign-in protection with a progressive delay per client and per account (no lockout); client addresses taken from forwarding headers only via `JETVO_TRUSTED_PROXIES` | `jetvo/auth.py`, `jetvo/server.py`, [SECURITY.md](SECURITY.md) | `test_login_session_csrf_and_logout`, `test_login_is_throttled`, `tests/test_public_entry.py`, `scripts/e2e_edge.py` |
| Per-application credentials: hashed, bound to one service **and** one workspace, rotation with a grace period, revocation | `jetvo/auth.py` | `test_application_credential_lifecycle`, `test_rotation_grace_period`; e2e run 1 (a revoked credential gets `401`; a credential can't register another service) |
| **Connect an existing Flagsmith from the UI**: connection test lists the real projects, environments and features; the admin token is **encrypted at rest** (Fernet, key from `JETVO_SECRET_KEY`) and only a hint (`set (…4986)`) ever reaches the browser | `jetvo/secretbox.py`, `jetvo/routes_admin.py` | `test_secretbox_round_trip_and_tamper`, `test_flagsmith_token_and_webhooks_never_reach_the_browser`; e2e run 1 and 2 (the token appears in no API response and not in plaintext in PostgreSQL) |
| Per-workspace kill-switch policies; a flag that Flagsmith doesn't have is refused | `jetvo/routes_admin.py` | e2e run 1 |
| Alerts by email (SMTP) and webhook (Slack / Discord / generic) on real transitions: FAILED, UNKNOWN, VERIFIED (recovery), disconnect / reconnect, stale guard, Flagsmith unreadable / readable, monitoring gap. Each workspace has its own recipients and webhooks (webhook URLs encrypted). Cooldown, retries and a delivery log are included | `jetvo/notify.py` | `test_alert_events_follow_real_transitions_only`, `test_webhook_delivery_is_logged_and_deduplicated`, `test_email_delivery_via_smtp`; e2e run 1 (every event reached Mailpit **and** a webhook receiver) |
| Monitoring gaps: each watch session is recorded; a restart measures the unmonitored window, seals it on the chain and alerts every workspace | `jetvo/watch.py`, `jetvo/workspaces.py` | `test_restart_gap_is_measured_sealed_and_alerted`, e2e run 2 (`docker kill`: 41 s gap, `clean_shutdown: false`, `watch.gap` alert) |
| **PostgreSQL** for Jetvo's own store, versioned migrations (`schema_migrations`, currently v6), fast-failing reconnect, `jetvo db-copy` from SQLite | `jetvo/db.py`, `jetvo/store.py`, `jetvo/cli.py` | `test_migrations_are_versioned_and_idempotent`, `test_postgres_store_end_to_end` and `test_postgres_two_processes_never_fork_the_chain` (with `JETVO_TEST_DATABASE_URL` against a disposable PostgreSQL 16), e2e run 2 |
| Health: `GET /api/live` (liveness, for the proxy and Docker), `GET /api/ready` (`200` only on the watch leader; HA routing) and `GET /api/health` (for alarms; public body is only `{"status":"ok"}` / `503 {"status":"not_ok"}`; the reasons are at `GET /api/health/details`, administrator only) | `jetvo/routes_ops.py` | `test_health_reports_database_down_but_liveness_stays_up`, `test_public_health_is_status_only`, `test_health_fails_closed_without_leaking_an_exception`, e2e runs 2 and 3 |
| Dead man's switch: `JETVO_HEARTBEAT_URL` is pinged only while every watch is checking and the database answers, so silence raises the alarm, including when the whole host is down. In HA mode only the leader pings | `jetvo/workspaces.py` (`pulse_once`) | `tests/test_heartbeat.py`, against a real local HTTP receiver: pings while healthy; silent when a watch stalls or the database is down; an unreachable monitor is recorded, not raised |
| **Two-factor sign-in (TOTP, RFC 6238)**: enrol in Settings (setup key + `otpauth://` link for any authenticator app), confirm with a code, disable with password + code. The secret is encrypted with `JETVO_SECRET_KEY`; each code works once; wrong codes count toward sign-in throttling | `jetvo/totp.py`, `jetvo/auth.py`, `jetvo/server.py` (migration v5) | `test_totp_matches_rfc6238_vectors`, `test_two_factor_enrol_sign_in_replay_and_disable`; live check on the running stack (password alone → `401 otp_required`, wrong code `401`, right code `200`, replayed code `401`) |
| **High availability** (`deploy/compose.ha.yml`): two Jetvo replicas on one PostgreSQL contend for a `watch` lease. The leader watches, alerts and pings the heartbeat, and is the only replica answering `/api/ready` with `200`, so Caddy routes to it. A standby converges on workspace changes and takes over when the lease expires; a cleanly stopped leader hands over at once. Sealing takes a PostgreSQL advisory lock per workspace, so two processes can never fork a chain | `jetvo/workspaces.py`, `jetvo/store.py` (migration v6), `deploy/compose.ha.yml` | `tests/test_ha.py` (one leader, crash failover, clean hand-over, workspace sync, exclusive lease); `test_postgres_two_processes_never_fork_the_chain` (12 receipts from two connections in parallel → linear; with the lock disabled the same test reports forks); e2e run 3 |
| Resource monitoring: `GET /api/metrics` (Prometheus: per-workspace verdicts, check latency, stale instances, guard counters, RSS, DB up, schema version) and `GET /api/system`. Install operators only | `jetvo/routes_ops.py` | `test_superuser_sees_every_workspace_and_metrics`, e2e run 2 |
| **Production profile**: Caddy with automatic HTTPS (HSTS, CSP, frame-deny), HTTP→HTTPS redirect, only ports 80/443 published, Jetvo on PostgreSQL, `restart: unless-stopped` + health checks, log rotation | `deploy/compose.prod.yml`, `deploy/Caddyfile` | e2e run 2 |
| **Backups and restore**: a `pg_dump` service (default nightly, keeps 14); `deploy/restore.sh` / `deploy/restore.ps1` | `deploy/` | e2e run 2 (`restore.ps1`: backup → delete workspace → restore → workspace, receipts, chain and encrypted Flagsmith token all back); `scripts/e2e_restore_sh.py` runs the real **`restore.sh` under Linux** (`docker:27-cli` container): marker workspace + credential deleted, restored, back |
| Audit log of administrative changes, per workspace (sign-ins, credentials, Flagsmith connection, policies, channels, members, flag flips) | `test_application_credential_lifecycle` |
| No generated traffic anywhere: the CI workflow sends no business requests; its drill must report UNKNOWN (nothing to measure). Automated test requests from anyone else must be labelled `X-Jetvo-Origin: ci-fixture` and are reported separately, never as customer activity | `.github/workflows/jetvo.yml`, `jetvo/engine.py` | CI; the same no-traffic drill run in the demo stack reported `unknown` |

### Acceptance run 1: two isolated workspaces, live stack (27 Nov 2026)

`scripts/e2e_workspaces.py`, **47 / 47 checks passed** ([`results/e2e-results.json`](results/e2e-results.json)). No business traffic was
generated: no orders, payments or refunds. Guard decisions were proven with Jetvo's dry-run probes, which are
control-plane checks and are never counted as traffic.

1. A company signs up ("Lumen Tickets") and gets its own workspace. It connects Flagsmith (the connection test
   lists the real project and features), declares `payments_v2 → placeOrder`, and adds an email recipient and a
   webhook. The test alert reached both.
2. It issues an application credential, and the independent Node app (`examples/shop-node`) is restarted with it.
   The app registers **into that workspace only**, reporting `jetvo-node 1.0.0`. Its old default-workspace
   credential is revoked, and replaying it gets `401`.
3. Isolation: the app's instance doesn't appear in the default workspace. The Lumen owner gets `404` for the
   default workspace. Anonymous requests get `401`; a cookie request without CSRF gets `403`; the app's
   credential can't register as `payment-api`. An invited viewer can read but can't flip the flag or create
   credentials.
4. The flag is flipped OFF through the Lumen workspace (a real Flagsmith write). The continuous watch proved
   the Node guard blocks: **VERIFIED within 4–9 s** (a check takes about 170–310 ms). The app's own health
   endpoint agreed.
5. `docker compose stop` on the app → **UNKNOWN within 1–2 s**, never VERIFIED. Start → **VERIFIED again
   within 4–8 s**, automatically.
6. Every transition was delivered by email (Mailpit) **and** webhook: `flag.changed`, `verification.unknown`,
   `verification.verified`, `guard.disconnected`, `guard.reconnected`. Repeat alerts for the same guard inside
   the cooldown are suppressed on purpose, so a flapping app doesn't flood on-call. None of Lumen's alerts
   appear in the default workspace's log.
7. `docker compose restart jetvo`: sessions, receipts and settings persist; the restart is recorded as a gap;
   both workspaces resume verifying.
8. Both receipt chains verify, and the two ledgers share no receipt.

The default workspace's chain contains one fork from before migration v4 (two sweeps sealed concurrently). It's
reported, not hidden: `valid: true, linear: false`. Migration v4 prevents new forks.

### Acceptance run 2: the production profile (27 Nov 2026)

`deploy/compose.prod.yml` with `JETVO_DOMAIN=localhost` (Caddy's local CA instead of Let's Encrypt; everything
else is the real profile). Script: `scripts/e2e_prod.py`, **27 / 27 checks passed** ([`results/e2e-prod-results.json`](results/e2e-prod-results.json)).

- HTTPS through Caddy, `308` from HTTP, HSTS / CSP / X-Frame-Options / nosniff set. `/api/metrics` returns
  `401` without the token.
- Jetvo on PostgreSQL 16 at schema v4; the database URL is redacted in `/api/system`.
- `Secure; HttpOnly; SameSite=strict` session cookie. Sign-up is off by default.
- A workspace connected to a Flagsmith **on another Docker network** (through the host) and read the live flag.
  With no guards registered the verdict wasn't VERIFIED.
- **PostgreSQL stopped** → `/api/health` returned `503 {"database":"down", …}` within seconds, through Caddy too,
  while `/api/live` stayed up. **PostgreSQL started** → Jetvo reconnected by itself within 5 s, with no restart.
- **`docker kill` Jetvo for 35 s** → on start, a 41 s gap was recorded (`clean_shutdown: false`), `watch.gap` was
  alerted, and sessions survived.
- **Backup → delete the workspace → `deploy/restore.ps1`** → the workspace, its receipts and its
  encrypted Flagsmith token came back (still decrypts with the same `JETVO_SECRET_KEY`), and the chain verifies.

Bugs found and fixed by these runs:
- A database outage made every request queue behind minutes of reconnect attempts. Runtime reconnect is now one quick attempt plus a 5 s circuit breaker.
- A database error could end the watch thread. Each check is now isolated.
- `/api/health` returned `500` instead of `503` when the database was down.
- Caddy's upstream check used `/api/health`. One unhealthy workspace would have taken the API offline for everyone, so Caddy and Docker now use `/api/live`.
- An empty `ACME_EMAIL` stopped Caddy from starting.
- A workspace with no flags reported a false Flagsmith error.
- A failed alert delivery slept after its last attempt.

### Acceptance run 3: high availability (28 Nov 2026)

`deploy/compose.prod.yml` + `deploy/compose.ha.yml` (replicas `jetvo-a` and `jetvo-b`, one PostgreSQL, Caddy
health-checking `/api/ready` every 2 s). Script: `scripts/e2e_ha.py`, **11 / 11 checks passed**.

- Exactly one leader; the other replica answers `/api/ready` with `503` and `/api/live` with `200`.
- **`docker kill` the leader** (no clean shutdown, so the lease isn't released) → the standby took the lease and
  served the public HTTPS URL **after 14.9–18.5 s** (lease TTL 15 s), not before: no split brain. It watched
  every workspace again; the **18.4 s unwatched window** was recorded as a gap, and the takeover is in the
  audit log (`ha.leader`, `replica:jetvo-b`).
- The killed replica restarted **as standby**; the leader didn't change.
- **`docker compose stop` the leader** → lease released, hand-over in **4.6–5.5 s**.
- Afterwards run 1 (47 / 47) and run 2 (27 / 27, schema v6) were repeated on the new code and still pass.

Bug found and fixed: `/api/system` listed only gaps over 30 s, so a failover window was invisible there. Every
unmonitored window over 1 s is now listed.

## Deploying on a server

The production profile is tested as described above, but **not yet on a public VPS with a real domain and
Let's Encrypt**. That is the remaining step.

1. Provision a small Linux VM (1 vCPU / 2 GB) with Docker, enable Docker at boot (`systemctl enable docker`),
   and point a DNS A record at it. Open only 80 and 443.
2. `git clone`, then `./scripts/init-env.sh` (generates `JETVO_SECRET_KEY`, `JETVO_DB_PASSWORD`, the admin password
   and the tokens). Set `JETVO_DOMAIN`, an SMTP provider and `JETVO_HEARTBEAT_URL` in `.env`.
   **Back up `JETVO_SECRET_KEY` separately.** Without it, encrypted Flagsmith tokens and webhook URLs in a backup
   cannot be opened, and each workspace has to reconnect.
3. `docker compose -f deploy/compose.prod.yml --env-file .env up -d --build`.
   For a hot standby add `-f deploy/compose.ha.yml`. That protects against a Jetvo process or container failure;
   both replicas still share one server and one database. To survive the loss of the host, run the second
   replica on another server against a managed or replicated PostgreSQL (same `.env`, `JETVO_HA=on`, a
   different `JETVO_REPLICA`) behind a proxy that health-checks `/api/ready`.
4. Sign in as `admin`, create workspaces (or set `JETVO_ALLOW_SIGNUP=true`), and invite members. Each workspace
   connects its own Flagsmith in **Settings**, declares its flags, adds alert channels and issues an
   application credential per service.
5. **Watch Jetvo from outside.** Point an uptime monitor at `https://<domain>/api/health` (alarms on `503` or no
   answer), and create a push / heartbeat monitor (Healthchecks.io, Better Stack, Uptime Kuma) for
   `JETVO_HEARTBEAT_URL` (alarms when Jetvo stops pinging, including when the server is gone). Scrape
   `/api/metrics` with the automation token if you run Prometheus.
6. Backups land in `deploy/backups/` (nightly by default). **Copy them off the server** (for example with rclone
   to object storage). Restore with `./deploy/restore.sh deploy/backups/<file>.sql.gz`.
   To move an existing SQLite install over: `jetvo db-copy --source reports/jetvo.db --target "$JETVO_DATABASE_URL"`.
7. Flagsmith is the customer's own. If you also host one on this server, run the demo compose file's `flagsmith` +
   `postgres` services and back up its database too.

## Laptop hosting (Windows + Docker Desktop, no VPS)

`deploy/compose.laptop.yml` runs the same Jetvo on a Windows laptop. It does not change `compose.prod.yml`. The
differences:

- **No Caddy.** A tunnel (Tailscale Funnel) will provide public HTTPS later. It is not set up yet.
- **Published ports, all on loopback:** Jetvo at `127.0.0.1:7070` (local administration) and HAProxy at
  `127.0.0.1:7081` (the public entry for Funnel: PROXY protocol v2 required, Jetvo only). Flagsmith's admin UI is
  published only with `-f deploy/compose.laptop.flagsmith-admin.yml` (`127.0.0.1:8000`). Other devices on the
  Wi-Fi/LAN can't connect to any of them, and neither PostgreSQL publishes a port.
  Jetvo, Flagsmith and both databases talk over the private network `jetvo-laptop_default`. Workspaces reach
  Flagsmith at `http://flagsmith:8000`. HAProxy shares only the internal `edge` network with Jetvo. See
  [SECURITY.md](SECURITY.md).
- **It reuses the existing volumes by name** (`jetvo-prod_jetvo_pg`, `jetvo-prod_jetvo_reports`, `jetvo_pgdata`).
  Users, workspaces, credentials, receipts and Flagsmith projects carry over. **Never run it next to the old
  stacks:** two PostgreSQL servers on one data volume corrupt it.
- Memory limits keep it inside a 2.5 GB WSL cap. Measured use is about 395 MiB for six containers.

```powershell
# first switch only: stop the old stacks (container names), then take a backup
docker stop jetvo-prod-caddy-1 jetvo-prod-jetvo-1 jetvo-prod-backup-1 jetvo-prod-jetvo-db-1 jetvo-flagsmith-1 jetvo-postgres-1

# start / stop / status (run from the repo root)
docker compose -f deploy/compose.laptop.yml --env-file .env up -d          # start (add --build after code changes)
docker compose -f deploy/compose.laptop.yml --env-file .env stop           # stop; all data kept
docker compose -f deploy/compose.laptop.yml --env-file .env ps             # health + port mappings
docker compose -f deploy/compose.laptop.yml --env-file .env logs -f jetvo  # Jetvo log
docker compose -f deploy/compose.laptop.yml -f deploy/compose.laptop.flagsmith-admin.yml --env-file .env up -d  # + Flagsmith UI
.\deploy\restore.ps1 -Laptop deploy\backups\<file>.sql.gz                  # restore a backup
```

Never run `down -v`. Compose skips `external` volumes, so they would survive, but don't rely on that.

Public access is described in [SECURITY.md](SECURITY.md): HAProxy, trusted-proxy client addresses, required
two-factor, and the exact Funnel commands. Funnel's target is always `tcp://127.0.0.1:7081`, never 7070, 8000 or
5432.

## Not built, or not yet exercised

| Item | Status |
|---|---|
| A public VPS with a real domain and Let's Encrypt | the profile is tested locally with Caddy's own CA only. Needs a server and a DNS name |
| `JETVO_HEARTBEAT_URL` against a real push monitor | tested against a local HTTP receiver; not yet pointed at a real Healthchecks.io / Better Stack account |
| High availability across hosts / PostgreSQL replication | process-level HA is built and tested (run 3) on one host and one database. Multi-host failover and database replication are not built or tested |
| SSO (OIDC / SAML) | not built: email + password (scrypt) with optional TOTP two-factor |
| 2FA recovery codes | not built: a user who loses the authenticator device has it reset by an install operator (clear `totp_enc`) |
| Signed agent registrations (mTLS or request signing) | not built: credentials are bearer secrets over HTTPS |
| Per-workspace data retention and export | not built: receipts are kept indefinitely |
| Chaos drills outside the default workspace | not built: drills need the bundled fault-injection proxy |
| Real customer traffic through a customer's own production app | not demonstrated: the connected app is the example shop, and both runs deliberately generated no orders. Counters stay at zero until real users use an app |
