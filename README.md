<p><img src="docs/img/logo.webp" alt="Jetvo" height="56"></p>

# Jetvo

**Don't just switch it off. Prove it's off.**

[![CI: kill switch verified](https://github.com/mdharishsuhaib/Jetvo/actions/workflows/jetvo.yml/badge.svg)](https://github.com/mdharishsuhaib/Jetvo/actions/workflows/jetvo.yml)
![Self-hosted Flagsmith](https://img.shields.io/badge/Flagsmith-self--hosted-3b82f6)
![Toggle Wars Track 03](https://img.shields.io/badge/Toggle%20Wars-Track%2003-f5b83d)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

You flip a kill switch OFF in Flagsmith and the dashboard says **OFF**. But a worker on a 60-second-old flag cache
can still take payments. Jetvo **asks every running service, "would you run this right now?"**, without running
it, and returns **VERIFIED**, **FAILED** or **UNKNOWN** with a tamper-evident receipt.

[![Watch the 2-minute demo on YouTube](docs/img/demo-poster.jpg)](https://youtu.be/nzV7OGJg_F0)

**[▶ Watch the 2-minute demo (YouTube)](https://youtu.be/nzV7OGJg_F0)** · [Quick start](#quick-start-5-minutes) ·
[How Flagsmith is used](#how-flagsmith-is-used) · [Use it in your app](#use-jetvo-in-your-own-app) ·
[Download the MP4](https://github.com/mdharishsuhaib/Jetvo/raw/main/docs/demo/Jetvo-demo.mp4)

```bash
git clone https://github.com/mdharishsuhaib/Jetvo.git jetvo && cd jetvo
./scripts/init-env.sh && docker compose up -d --build     # Windows: .\scripts\init-env.ps1
# Flagsmith on :8000, Jetvo dashboard on :7070
```

Built on **self-hosted, open-source Flagsmith** for [Toggle Wars](https://www.wemakedevs.org/hackathons/flagsmith) Track 03.
*Jetvo = **jet**tison + **v**erify.*

![Jetvo dashboard](docs/img/dashboard-verify.png)

---

## Toggle Wars: Track 03, Build on Open Source Flagsmith

> *Run Flagsmith yourself and build around it: an integration, a dashboard, a plugin or a starter template.*
> *Build the thing you wished existed while you were setting it up, and package it so others can use it without asking you how.*
> [Track 03 brief](https://www.wemakedevs.org/hackathons/flagsmith#tracks)

Flipping a kill switch in Flagsmith is easy. What we wished existed was a way to **check that every service actually
obeyed it**. So we built it, and packaged it with self-hosted Flagsmith in one `docker compose up`.

| Judges look for ([judging](https://www.wemakedevs.org/hackathons/flagsmith#judging)) | Jetvo |
|---|---|
| **Self-hosted Flagsmith** | The official `flagsmith/flagsmith` image + Postgres in [`docker-compose.yml`](docker-compose.yml); a `bootstrap` container creates the project, environment, server key and `payments_v2` flag through the Admin API. No Flagsmith Cloud. |
| **Integrations and plugins** | A guard SDK on the official Flagsmith Python SDK ([`jetvo/guard.py`](jetvo/guard.py)), a Node.js / TypeScript agent ([`examples/shop-node`](examples/shop-node)), a GitHub Action ([`action.yml`](action.yml)). |
| **Developer tools** | `jetvo verify --kill` with CI exit codes (0 VERIFIED / 1 FAILED / 2 UNKNOWN), a dashboard, receipts, chaos drills. |
| **Easy for others to reuse** | One command to run; `pip install git+https://github.com/mdharishsuhaib/Jetvo` to use in your own app; [CI](.github/workflows/jetvo.yml) builds it from scratch on a fresh runner and fails unless every guard is VERIFIED. |
| **Use of Flagsmith** | Every verdict starts from Flagsmith state: the kill switch, the requested state on each receipt and every guard's evaluation. |
| **Impact** | Turns "we think it's off" into proof of which services obeyed, during the incident, when it matters. |
| **Creativity** | Flag tools show what a flag is *set to*; Jetvo checks whether each running service *enforces* it, and never counts silence as proof. |

**Scope note.** Flagsmith [Experimentation](https://docs.flagsmith.com/experimentation) (A/B tests) is Track 01's
focus and is deliberately **not** used here. Jetvo builds on Flagsmith's core open-source feature flags and Admin API.

---

## The problem

During an incident you switch a kill switch OFF in Flagsmith. The dashboard says **OFF**.
That is the *configured* state. It is not evidence that the dangerous code has stopped:

- a worker using **local evaluation** still has an old environment document (SDK default refresh: 60 s),
- a service **falls back to ON** when it can't reach Flagsmith ("don't break checkout"),
- an instance is **offline** and can't report anything, which looks exactly like "no more payments",
- an execution point was shipped **without the guard** at all.

> **When an emergency kill switch is activated, how do you verify the protected functionality is actually
> blocked across every registered execution point?**

## The solution

Jetvo adds a **runtime enforcement verification layer** on top of Flagsmith:

![Jetvo verification flow](docs/img/verification-flow.png)

1. Services protect risky operations with a **Jetvo guard** (built on the official Flagsmith Python SDK) and
   **register** each guard with Jetvo (instance identity, URL, guard → flag, heartbeat).
2. An operator activates the kill switch in Flagsmith, from the Flagsmith UI, the Jetvo dashboard or `jetvo verify --kill`.
3. Jetvo sends every registered guard a **dry-run probe** with a fresh nonce. The guard runs its **real decision
   function**, the same one real traffic uses, but the protected handler is **never invoked**.
4. Each answer is classified, and the sweep gets one of three verdicts:

| Verdict | Meaning |
|---|---|
| **VERIFIED** | Every registered guard is reachable, answered *this* probe (nonce + instance match), has **fresh** flag data showing OFF, and **denies** the operation. |
| **FAILED** | At least one registered guard would still **allow** the protected operation (or the flag is still ON in Flagsmith). |
| **UNKNOWN** | A guard is unreachable, timed out, missing, stale, denies only via fail-closed fallback, or an expected service never registered. |

### Protected is not the same as proven

Jetvo answers two different questions and never merges them:

1. **Protection:** is the operation blocked right now? `SafeFlagsmith` fails closed, so an unreachable
   Flagsmith or an over-age cache blocks the operation.
2. **Proof:** did this guard demonstrably receive the kill-switch state? Only fresh flag data reading OFF counts.

| Runtime situation | Verdict | `protection` on the receipt |
|---|---|---|
| Fresh Flagsmith state confirms OFF, guard denies | **VERIFIED** | `proven-off` |
| Guard still allows execution | **FAILED** | `still-runs` |
| Guard blocks because Flagsmith is unreachable (fail-closed fallback) | **UNKNOWN** | `blocked-unproven` |
| Cached state exceeds the permitted age | **UNKNOWN** | `blocked-unproven` |
| Registered service is unreachable | **UNKNOWN** | `no-answer` |

A fail-closed guard keeps you safe, but it is not evidence that the kill switch propagated. The receipt says so per
guard, and the sweep headline counts how many guards are "protected right now, but not proven".
This table is a unit test (`test_protection_is_never_confused_with_proof`).

5. Every sweep produces a **JSON evidence receipt**: requested state (from the Flagsmith Admin API), observed state,
   probe response, data age, RTT, nonce, instance identity and reason per guard. Receipts are SHA-256 sealed and
   hash-chained to the previous receipt (optional HMAC with `JETVO_RECEIPT_KEY`), and `jetvo receipt` detects tampering.

**What "tamper-evident" means here.** The chain detects an edited, removed or reordered receipt. It is not
immutable storage and not independent attestation: someone with write access to the Jetvo database who rewrites
the whole chain and recomputes every hash would not be detected by the hash alone. Setting `JETVO_RECEIPT_KEY`
adds an HMAC, so a rewrite also needs that key. For stronger guarantees, ship receipts to append-only storage you
don't control from the Jetvo host.

**The rule Jetvo never breaks:** *no events is not evidence.* An offline service produces zero executions. Jetvo
reports it as **UNKNOWN**, never VERIFIED.

**Scope, stated honestly:** Jetvo verifies **registered, instrumented guards**. It does not claim that no
uninstrumented code path anywhere in your system can run. Every receipt carries this scope statement.

## Real output from the included demo

Three registered services protect the same Flagsmith flag, `payments_v2`:

| Service | Evaluation | Guard |
|---|---|---|
| Payment API | remote | `authorizePayment` |
| Refund Worker | local, 5 s refresh | `issueRefund` |
| Background Processor | local, **60 s SDK default** | `capturePayment` |

```
$ jetvo verify --kill --wait 6
  sweep +   375 ms  FAILED
  ...
  sweep +  6378 ms  FAILED
 Service               Guard             Observed  Probe  Data age  Status
 background-processor  capturePayment    ON        ALLOW  37.1s     FAILED
 payment-api           authorizePayment  OFF       DENY   0.0s      VERIFIED
 refund-worker         issueRefund       OFF       DENY   1.2s      VERIFIED
FAILED  Kill switch not fully enforced: 1 guard(s) would still allow execution.      (exit 1)

# operator clicks "resync" on background-processor (forces an environment-document refresh)
$ jetvo verify
VERIFIED  All 3 registered guard(s) deny execution with fresh state.                 (exit 0)

# background-processor goes offline
$ jetvo verify
 background-processor  capturePayment  -  NO ANSWER  -  UNKNOWN  unreachable: ConnectError
UNKNOWN  Insufficient evidence: 1 guard(s) could not be verified.                     (exit 2)

$ jetvo receipt receipt.json           -> VALID
$ jetvo receipt tampered.json          -> TAMPERED   (verdict edited from VERIFIED to FAILED)
```

---

## Quick start (5 minutes)

Requires Docker and Python 3 (only used to generate random secrets).

```bash
git clone https://github.com/mdharishsuhaib/Jetvo.git jetvo && cd jetvo
./scripts/init-env.sh            # Windows: .\scripts\init-env.ps1
docker compose up -d --build
```

`init-env` writes a git-ignored `.env` with random credentials for *this* install: Postgres password, Django secret,
Flagsmith admin login, the demo guard token, and the Jetvo **operator password** and **automation token**. Nothing
usable is committed. See [`.env.example`](.env.example). Re-running it only adds keys that are missing.
The Flagsmith server-side key is not in `.env` either: `bootstrap` creates it in your Flagsmith instance and stores
it in a Docker volume.

- Jetvo dashboard: http://localhost:7070 (sign in as `admin` with `JETVO_ADMIN_PASSWORD` from your `.env`)
- Flagsmith dashboard: http://localhost:8000 (login: `FLAGSMITH_ADMIN_EMAIL` / `FLAGSMITH_ADMIN_PASSWORD` from your `.env`)
- Alert inbox (local SMTP, Mailpit): http://localhost:8025. Point `JETVO_SMTP_*` at Gmail or Brevo to get real email.

The stack is fully self-hosted: Postgres, **Flagsmith**, Toxiproxy, three demo services, Mailpit and Jetvo. A one-shot
`bootstrap` container creates the org, project, environment, server-side key and the `payments_v2` flag (ON)
through the Flagsmith Admin API.

### Connect an independent application (Node.js / TypeScript)

[`examples/shop-node`](examples/shop-node) is a ticket shop in a **different language, its own Compose project and its
own data volume**. It joins Jetvo only through the [agent protocol](docs/PROTOCOL.md), using its own credential:

```powershell
cd examples/shop-node
.\connect.ps1                   # creates an application credential for "shop-node", writes .env
docker compose up -d --build    # http://localhost:7100: buy a ticket
```

It appears under **Applications** with its SDK, credential and real executed/blocked counters, and is probed by every
watch tick alongside the Python services.

### The demo, step by step

1. Wait about a minute so the background processor has picked up `payments_v2 = ON`. The guard registry shows 3 instances.
2. Dashboard → press and hold **Hold to activate kill switch** (or `jetvo verify --kill --wait 6`).
   Jetvo flips the flag OFF via the Flagsmith Admin API and sweeps every second.
   Payment API and Refund Worker turn VERIFIED; Background Processor is still **ALLOWED** → **FAILED**.
3. Click **resync** on the Background Processor row. Jetvo re-probes → **VERIFIED**.
4. `docker compose stop background-processor` → **Run verification sweep** → **UNKNOWN**.
5. **Download receipt**. Check it with `jetvo receipt jetvo-receipt-<id>.json`.

To run with the fixed guard everywhere (fail-closed on unknown state, staleness limit, 2 s refresh):

```bash
USE_JETVO_GUARD=true docker compose up -d payment-api refund-worker background-processor    # Linux/macOS
$env:USE_JETVO_GUARD="true"; docker compose up -d payment-api refund-worker background-processor   # PowerShell
```

---

## Use Jetvo in your own app

```bash
pip install git+https://github.com/mdharishsuhaib/Jetvo    # guard SDK + jetvo CLI, no clone needed
```

Adding a guard takes three lines in your service: create the agent, declare the guard, and call `allows()` before the risky operation.
Not on Python? Implement the small HTTP [protocol](docs/PROTOCOL.md) (the Node.js agent in
[`examples/shop-node`](examples/shop-node) is a dependency-free reference).

### 1. Guard the execution point and register it (Python / FastAPI)

```python
from jetvo.agent import JetvoAgent
from jetvo.guard import SafeFlagsmith, TrackedFlagsmith

client = TrackedFlagsmith(environment_key="ser.xxx", api_url="https://flags.internal/api/v1/",
                          enable_local_evaluation=True, environment_refresh_interval_seconds=5)
agent = JetvoAgent(
    service="refund-worker",
    evaluator=SafeFlagsmith(client, unknown_state="block", max_staleness_seconds=15),
    jetvo_url="http://jetvo:7070", self_url="http://refund-worker:7002",   # or JETVO_URL / JETVO_SELF_URL
    token=os.environ["JETVO_TOKEN"], resync=client.resync,
)
refund = agent.guard("issueRefund", flag="payments_v2")

app.include_router(agent.fastapi_router())   # POST /jetvo/guards/dry-run, POST /jetvo/refresh, GET /jetvo/probe
agent.start()                                # register + heartbeat

if refund.allows():                          # the exact decision dry-run probes exercise
    issue_refund(order)
```

- `TrackedFlagsmith` subclasses the official Flagsmith SDK and records when the environment document was last
  refreshed, so every guard answer carries `config_age_ms`.
- `SafeFlagsmith` makes kill switches fail closed: unreachable or stale state means **OFF**. That is protection,
  not proof; see [Protected is not the same as proven](#protected-is-not-the-same-as-proven).
- Dry-run and probe endpoints only accept the **probe key** Jetvo issues to each instance at registration. The app
  authenticates to Jetvo with its own **application credential** (`jetvo credentials create --service refund-worker`,
  then `token=os.environ["JETVO_APP_TOKEN"]`). The bundled demo uses a shared `JETVO_TOKEN`.
- Not Python? Implement [docs/PROTOCOL.md](docs/PROTOCOL.md) (four small HTTP endpoints). The Node.js / TypeScript
  agent in [`examples/shop-node/jetvo-agent.ts`](examples/shop-node/jetvo-agent.ts) is a dependency-free reference.

### 2. Declare what must be verified (`jetvo.yaml`)

```yaml
flagsmith:
  url: http://localhost:8000
  token: ${FLAGSMITH_ADMIN_TOKEN}
  environment_key: ${FLAGSMITH_ENVIRONMENT_KEY}
  project: 1
services:                    # expected services: one that never registers is UNKNOWN, not ignored
  payment-api:   { url: http://payment-api:7001 }
  refund-worker: { url: http://refund-worker:7002 }
flags:
  payments_v2:
    max_staleness_ms: 15000          # older guard evidence is UNKNOWN
    max_propagation_ms: 8000         # kill-and-verify wait budget / drill budget
    protected_operations: [authorizePayment, issueRefund]
verify:
  probe_timeout_ms: 3000
```

### 3. Verify from the terminal or CI

```bash
pip install git+https://github.com/mdharishsuhaib/Jetvo   # or, from a clone: pip install .
jetvo serve -c jetvo.yaml                     # API + dashboard + guard registry on :7070
export JETVO_ADMIN_TOKEN=...                  # automation token from .env (CLI and CI)
jetvo guards                                  # list registered instances
jetvo credentials create --service my-app     # per-application credential (shown once); also: list / rotate / revoke
jetvo verify --kill --wait 20 --out r.json    # exit 0 VERIFIED / 1 FAILED / 2 UNKNOWN
jetvo receipt r.json                          # integrity check
```

`.github/workflows/jetvo.yml` boots the whole stack in GitHub Actions, kills the switch, and fails the build
unless every registered guard is VERIFIED.

---

## Second capability: chaos drills

<details>
<summary><b>Does the kill switch still work when the network to Flagsmith is failing?</b> Fault-injection drills (click to expand)</summary>

The **Chaos drills** tab answers a related question: *does the kill switch still work when the network to
Flagsmith is failing?* Jetvo injects a fault between each service and Flagsmith (Toxiproxy), flips the flag OFF,
and measures the **real side effects of real requests** each service performs afterwards.

**Jetvo never generates requests.** A drill measures whatever real traffic is already flowing. Each service counts
both protected operations that ran and real requests the guard turned away, so a drill can tell "blocked" apart from
"nobody asked":

| After the propagation budget | Drill verdict |
|---|---|
| A protected operation still ran | **FAIL** |
| Real requests arrived and the guard blocked them | **PASS** |
| No real request arrived at all | **UNKNOWN** (silence is not evidence) |

If no real protected request arrives within 90 s of arming, the drill stops and reports UNKNOWN instead of
holding the flag ON. Exit codes: 0 pass, 1 fail, 2 unknown.

| Scenario | Fault |
|---|---|
| `normal_toggle` | none |
| `network_delay` | +2.5 s latency to Flagsmith |
| `control_plane_disconnect` | Flagsmith refuses connections |
| `stale_configuration` | connections to Flagsmith hang forever |

With the buggy fail-open code, drills catch protected operations executing long after the kill. With
`SafeFlagsmith` they stop within the budget. Each drill writes JSON + HTML reports with a diagnosis and fix.

```bash
# in one terminal: real requests to the services (your own client, a load test, or production traffic)
# in another:
docker compose exec jetvo jetvo drill -c /app/jetvo.docker.yaml --report-dir /reports
```

</details>

## How Flagsmith is used

Flagsmith is not a side integration here: every verdict starts from Flagsmith state.

- **Self-hosted Flagsmith** (official `flagsmith/flagsmith` image + Postgres, from Flagsmith's own
  [docker-compose quick start](https://github.com/Flagsmith/flagsmith#get-up-and-running-with-flagsmith-in-less-than-a-minute))
  is the source of truth for every decision.
- **Admin API**: bootstrap org/project/environment/server key/flag; read the *requested* state for receipts;
  activate the kill switch (`PATCH /api/v1/environments/{key}/featurestates/{id}/`).
- **Flagsmith Python SDK** inside every guard: **remote evaluation** (Payment API) and **local evaluation with a
  server-side key** (both workers). `TrackedFlagsmith` subclasses the official `Flagsmith` client to record when the
  environment document was last refreshed. Jetvo uses that to measure each guard's data age, and can force
  `update_environment()` (resync).
- **The flag UI is unchanged.** Operators can flip the kill switch in the normal Flagsmith dashboard, and Jetvo
  verifies the result. Jetvo's dashboard, CLI and CI can also flip it through the Admin API.
- **Bring your own Flagsmith.** A workspace can connect to any existing Flagsmith instance
  with a URL and an admin API token. Jetvo lists the real projects, environments and features, and refuses kill-switch
  policies for flags Flagsmith doesn't have.
- The server-side key never leaves the backend; the dashboard only talks to the Jetvo API.

## Beyond the demo: running Jetvo for real

The hackathon demo needs only the sections above. Jetvo also runs for real teams, and these parts are documented and tested, but you don't need them to try it.

<details>
<summary><b>Workspaces for several teams, alerts, production deployment, full API</b> (click to expand)</summary>

#### Onboard a company into its own workspace

One Jetvo serves many companies. Each **workspace** has its own Flagsmith connection, kill-switch flags, applications,
credentials, receipts (with its own hash chain), alert channels, members and audit log, and nothing crosses between
them. The steps, all in the dashboard:

1. **Create a workspace**: sign up (when `JETVO_ALLOW_SIGNUP=true`; the demo stack enables it) or ask the
   Jetvo administrator, who creates it and sends an invite link.
2. **Connect Flagsmith** (Settings): URL + admin API token → *Test* lists your real projects, environments
   and features → pick one. The token is encrypted at rest; the browser only ever sees `set (…4986)`.
3. **Declare the kill switches** (Flags): which flag protects which guarded operations. A flag that Flagsmith
   doesn't have is refused.
4. **Connect each application** (Applications → *Connect an application*): issue a credential for the service,
   put it in the app's environment, and add the guard ([Python](#use-jetvo-in-your-own-app) or
   [any language](docs/PROTOCOL.md)). The instance appears when it registers, and it's **not** VERIFIED until
   Jetvo has probed its guard.
5. **Add alert channels** (Alerts tab): email recipients and webhooks (Slack / Discord / generic), then
   *Send a test*.
6. **Invite the team** (Settings → Members): `viewer` reads; `operator` flips flags, runs checks and resyncs;
   `admin` also manages credentials, Flagsmith, flags, channels and members; `owner` also grants the owner role
   and can delete the workspace.

`scripts/e2e_workspaces.py` performs all of this against the running stack through the public API. It moves the
Node shop into a second workspace and then checks isolation, roles, live kill → VERIFIED, app down → UNKNOWN →
recovery, email and webhook delivery, and a Jetvo restart, all **without generating a single order**
(47/47 checks on 27 Nov 2026). See [docs/PRODUCTION.md](docs/PRODUCTION.md).

#### Alerts

Jetvo emails or calls a webhook (Slack, Discord or generic JSON) when it **observes** something, and never otherwise:
FAILED or UNKNOWN while the switch is OFF, recovery to VERIFIED, a guard going silent or stale, Flagsmith unreadable,
and a gap where Jetvo itself was not monitoring. The same event is not repeated within the cooldown. Every attempt,
including "no channel configured", is listed under **Incidents**. Free SMTP options are listed in `.env.example`.

#### Production deployment

[`deploy/compose.prod.yml`](deploy/compose.prod.yml) runs Jetvo on an always-on server. It includes Caddy with automatic
HTTPS, PostgreSQL for Jetvo's own store with versioned migrations, nightly `pg_dump` backups with a restore script,
health checks with automatic restart, and a dead man's switch (`JETVO_HEARTBEAT_URL`). It was tested on this machine
with `JETVO_DOMAIN=localhost`, including a database outage, a hard kill and a backup → delete → restore (27/27
checks, `scripts/e2e_prod.py`). Add [`deploy/compose.ha.yml`](deploy/compose.ha.yml) for a hot-standby replica:
killing the leader moved watching and the public URL to the standby in about 15–19 s, and the gap was recorded
(11/11, `scripts/e2e_ha.py`). Users can turn on two-factor sign-in (TOTP) in Settings. None of this has yet run on a
public VPS. The procedure and an honest list of what isn't built are in [docs/PRODUCTION.md](docs/PRODUCTION.md).

No server? [`deploy/compose.laptop.yml`](deploy/compose.laptop.yml) runs the same stack on a laptop with
Docker Desktop. Everything listens on `127.0.0.1` only, an HAProxy entry point is prepared for an HTTPS tunnel (PROXY
protocol v2, trusted client addresses), and two-factor is required for sign-in through it. See
[docs/SECURITY.md](docs/SECURITY.md).

#### API

Every `/api/*` route except `/api/health`, `/api/live`, `/api/ready`, sign-in / sign-up / invite acceptance and `POST /api/registry`
requires a signed-in user (dashboard session + `X-Jetvo-CSRF: 1` on changes) or
`Authorization: Bearer $JETVO_ADMIN_TOKEN` (CLI / CI, install-wide). Workspace-scoped routes take
`X-Jetvo-Workspace: <id>` (default: `default`) and check the caller's role there. Every change is written to that
workspace's audit log.

| Endpoint | Purpose |
|---|---|
| `POST /api/registry` | registration / heartbeat (application credential; the credential decides the workspace); returns the instance's probe key |
| `GET /api/registry` | registered instances, SDK, credential, heartbeat age |
| `POST /api/verify` `{flag}` | one sweep → receipt (with real-traffic counters) |
| `POST /api/verify` `{flag, kill: true, wait_ms}` | kill via Flagsmith, sweep until VERIFIED or timeout |
| `POST /api/instances/{id}/resync` | ask an instance to refresh its Flagsmith environment now |
| `GET /api/sweeps`, `/api/sweeps/{id}/receipt.json`, `/api/sweeps/{id}/check` | audit trail, receipt, integrity |
| `GET /api/chain/check` | verify the workspace's whole hash chain (tampering, deletions, forks) |
| `GET/POST /api/credentials`, `POST /api/credentials/{id}/rotate`, `DELETE /api/credentials/{id}` | application credentials (admin) |
| `GET /api/overview` | the on-call view: verdicts, instances, traffic, incidents, each with its data source and collection time |
| `GET/PATCH/DELETE /api/workspace`, `GET /api/workspaces`, `POST /api/workspaces` | workspace settings (watch cadence, cooldown), list, create |
| `POST /api/workspace/flagsmith/test`, `PUT /api/workspace/flagsmith` | test / connect an existing Flagsmith (admin; token stored encrypted) |
| `GET /api/workspace/flags`, `PUT/DELETE /api/workspace/flags/{name}` | kill-switch policies |
| `PUT /api/workspace/channels`, `GET /api/notifications`, `POST /api/notifications/test` | alert channels, delivery log, test |
| `GET /api/workspace/members`, `POST /api/workspace/invites`, `PATCH/DELETE /api/workspace/members/{uid}` | members and roles |
| `GET /api/audit` | administrative audit log |
| `GET /api/watch` | watch status, unmonitored gaps |
| `GET /api/live` | liveness (process serving); for the reverse proxy and Docker |
| `GET /api/ready` | `200` only on the replica holding the watch lease (always `200` without HA); for HA routing |
| `GET /api/health` | for an external uptime monitor: `200 {"status":"ok"}` or `503 {"status":"not_ok"}` (database down or a watch stopped checking); nothing else is revealed |
| `GET /api/health/details` | the reasons behind `/api/health` (automation token or Jetvo administrator only) |
| `POST /api/auth/2fa/setup`, `/enable`, `/disable` | two-factor sign-in (TOTP); sign-in then takes `otp` |
| `GET /api/metrics`, `GET /api/system` | Prometheus metrics and install status (automation token or Jetvo administrator only) |

</details>

## Architecture

```
          ┌──────────────── Jetvo server (FastAPI + SQLite + React dashboard) ────────────────┐
          │ guard registry · verification engine · evidence receipts · chaos drills · CLI     │
          └────▲──────────────┬──────────────────────┬──────────────────────────┬─────────────┘
   register/   │              │ dry-run probe        │ resync                   │ Admin API (kill,
   heartbeat   │              ▼ (nonce)              ▼                          ▼ requested state)
       ┌───────┴────────┐ ┌────────────────┐ ┌──────────────────────┐   ┌─────────────────┐
       │ Payment API    │ │ Refund Worker  │ │ Background Processor │   │ self-hosted     │
       │ guard (remote) │ │ guard (local)  │ │ guard (local, 60 s)  │   │ Flagsmith + PG  │
       └───────┬────────┘ └───────┬────────┘ └──────────┬───────────┘   └────────▲────────┘
               └──── Flagsmith SDK ─ Toxiproxy (faults for drills) ─────────────┘
```

| Path | What |
|---|---|
| `jetvo/agent.py` | **Guard SDK**: `JetvoAgent`, `Guard`, dry-run / refresh endpoints, registration heartbeat |
| `jetvo/guard.py` | fail-safe Flagsmith evaluation with freshness (`TrackedFlagsmith`, `SafeFlagsmith`) |
| `jetvo/verify.py` | **verification engine**: probes, classification, verdicts, sealed receipts, traffic counters |
| `jetvo/watch.py` | 24/7 watch: change-only receipts, watch sessions and gap detection, alert triggers |
| `jetvo/notify.py` | email (SMTP) and webhook alerts, delivery log |
| `jetvo/auth.py` | operator sessions, automation token, application credentials, probe keys |
| `jetvo/store.py` | SQLite registry, audit trail, credentials, sessions, audit log, deliveries, watch sessions |
| `jetvo/engine.py` | chaos-drill engine |
| `jetvo/flagsmith_admin.py` | Flagsmith Admin API client + bootstrap |
| `jetvo/server.py`, `jetvo/cli.py` | API/dashboard server and CLI |
| `demo/service.py` | one demo service, three roles |
| `examples/shop-node/` | independent Node.js / TypeScript app + protocol implementation |
| `docs/PROTOCOL.md`, `docs/PRODUCTION.md` | agent protocol; production deployment, built vs planned |
| `dashboard/` | React + Vite dashboard built with [React Bits](https://reactbits.dev) components |
| `action.yml` | reusable GitHub Action (drills) |

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]" && pytest -q
cd dashboard && npm install && npm run dev        # proxies /api to localhost:7070
```

Tests cover every classification rule (allow → FAILED, stale / unreachable / missing / fail-closed → UNKNOWN,
"no guards" is never VERIFIED), receipt tamper detection, dry-run never invoking the handler, an end-to-end
FAILED → resync → VERIFIED → offline → UNKNOWN sequence, authentication on every admin route, the credential
lifecycle, probe keys, alert triggers and delivery (webhook and SMTP), monitoring-gap detection across restarts,
real-traffic counters, migration of older databases, workspace isolation (instances, receipts, hash chains),
roles and invitations, encrypted secrets never reaching the browser, chain verification in sealing order,
health under a database outage, and the PostgreSQL store (set `JETVO_TEST_DATABASE_URL` to run it against a real server).

**What the tests use.** Unit tests replace Flagsmith, the guards and the mail server with in-process test doubles
(`FakeAdmin`, `FakeFlags`, `FakeClient`, `FixedEval`, `FakeSMTP` in `tests/`), so classification rules can be checked deterministically. They live only in
`tests/`, run only inside `pytest`, and never touch a running Jetvo, a database other than a temporary one, or any
application. No synthetic business traffic is generated by the runtime, the demo stack or CI. The live acceptance
scripts (`scripts/e2e_*.py`) send no orders, payments, refunds or captures either: they prove guard decisions with
Jetvo's dry-run probes only.

Live acceptance (stack running): `python scripts/e2e_workspaces.py` (two workspaces, the independent Node app) and,
with the production profile up, `python scripts/e2e_prod.py`. Neither generates business traffic.

## Limits, stated plainly

- **Scope.** Jetvo verifies **registered, instrumented guards**. A code path nobody wrapped in a guard is invisible
  to it. That is the cost of real proof: Jetvo asks the actual decision code instead of guessing from logs. Adding a
  guard is three lines (see [above](#use-jetvo-in-your-own-app)), and an expected service that never registers is
  reported as UNKNOWN, never silently skipped.
- **Continuous watch.** `jetvo serve` probes every registered guard every 5 s and seals a receipt on every change,
  plus a proof heartbeat every 5 minutes. Every container restarts automatically (`restart: unless-stopped`). It
  monitors only while the Jetvo host is running. When Jetvo comes back after a crash, reboot or sleep, it measures
  the unmonitored window, writes it into the first receipt of the new session and sends a `watch.gap` alert. A laptop
  is a development host, not 24/7 infrastructure; see [docs/PRODUCTION.md](docs/PRODUCTION.md) for running on a server
  with external uptime monitoring, and for what is not built.
- **One leader watches every workspace.** A single Jetvo process does all the watching; an optional hot standby is
  described under [Beyond the demo](#beyond-the-demo-running-jetvo-for-real).
- **No synthetic business traffic is generated.** Nothing is seeded and no business request is generated: not by
  Jetvo, not by the demo, not by CI. Every order, refund and capture comes from an actual HTTP request, the watch
  sends only dry-run probes (they execute nothing, create no records and change no counter), and drills measure only
  real traffic. CI has no customers, so its drill reports UNKNOWN ("nothing to measure"), and the workflow checks
  that it does; the kill switch is proven in CI by `jetvo verify` with dry-run probes. If anyone else sends
  automated test requests, the protocol requires the `X-Jetvo-Origin: ci-fixture` label, and reports count them
  separately, never as customer traffic. Requested flag state
  comes live from the Flagsmith Admin API; observed state comes from each guard's live answer. A guard that reports no
  counters shows "missing telemetry", never "zero traffic".
- **Jetvo never receives business data.** It gets service identity, guard decisions, flag freshness, timings and
  executed/blocked counters. Orders, customers and amounts stay in the application's own database.
- **Demo payments are real requests, not real money.** The payment API and workers store every order, refund and
  capture in SQLite from actual HTTP calls, and held jobs really stay held. No payment provider is called; nothing
  is charged.
- **Receipts are tamper-evident, not immutable.** See [above](#protected-is-not-the-same-as-proven) for what the
  hash chain does and doesn't prove.

## Credits

- [Flagsmith](https://github.com/Flagsmith/flagsmith) (BSD-3-Clause), the open-source feature flag platform this is
  built on. Docs: [docs.flagsmith.com](https://docs.flagsmith.com). Help: the Flagsmith Discord.
- Built for [Toggle Wars: The Flagsmith Experimentation Hackathon](https://www.wemakedevs.org/hackathons/flagsmith)
  by WeMakeDevs, 26–29 Nov 2026, Track 03.
- [React Bits](https://github.com/DavidHDev/react-bits) (MIT + Commons Clause) for the dashboard's visual components;
  see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- [Toxiproxy](https://github.com/Shopify/toxiproxy) for fault injection.

## License

MIT for Jetvo's own code ([LICENSE](LICENSE)). Third-party components keep their own licences; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
