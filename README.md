# Jetvo

**Don't just switch it off. Prove it's off.**

Runtime kill-switch verification for **self-hosted, open-source Flagsmith**.
*Jetvo = **jet**tison + **v**erify.* Track 03 entry for [Toggle Wars](https://www.wemakedevs.org/hackathons/flagsmith).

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

5. Every sweep produces a **JSON evidence receipt**: requested state (from the Flagsmith Admin API), observed state,
   probe response, data age, RTT, nonce, instance identity and reason per guard. Receipts are SHA-256 sealed and
   hash-chained to the previous receipt (optional HMAC with `JETVO_RECEIPT_KEY`), and `jetvo receipt` detects tampering.

**The rule Jetvo never breaks:** *no events is not evidence.* An offline service produces zero executions. Jetvo
reports it as **UNKNOWN**, never VERIFIED.

**Scope, stated honestly:** Jetvo verifies **registered, instrumented guards**. It does not claim that no
uninstrumented code path anywhere in your system can run. Every receipt carries this scope statement.

![Jetvo dashboard](docs/img/dashboard-verify.png)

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

Requires Docker.

```bash
git clone https://github.com/<you>/jetvo && cd jetvo
docker compose up -d --build
```

- Jetvo dashboard: http://localhost:7070
- Flagsmith dashboard: http://localhost:8000 (login `admin@jetvo.dev` / `jetvo-admin-123`)

The stack is fully self-hosted: Postgres, **Flagsmith**, Toxiproxy, three demo services and Jetvo. A one-shot
`bootstrap` container creates the org, project, environment, server-side key and the `payments_v2` flag (ON)
through the Flagsmith Admin API.

### The demo, step by step

1. Wait about a minute so the background processor has picked up `payments_v2 = ON`. The guard registry shows 3 instances.
2. Dashboard → **Activate kill switch + verify** (or `jetvo verify --kill --wait 6`).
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
- `SafeFlagsmith` makes kill switches fail closed: unreachable or stale state means **OFF**.
- Dry-run endpoints are protected by a shared `X-Jetvo-Token`.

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
pip install .
jetvo serve -c jetvo.yaml                     # API + dashboard + guard registry on :7070
jetvo guards                                  # list registered instances
jetvo verify --kill --wait 20 --out r.json    # exit 0 VERIFIED / 1 FAILED / 2 UNKNOWN
jetvo receipt r.json                          # integrity check
```

`.github/workflows/jetvo.yml` boots the whole stack in GitHub Actions, kills the switch, and fails the build
unless every registered guard is VERIFIED.

### API

| Endpoint | Purpose |
|---|---|
| `POST /api/registry` | guard registration / heartbeat (token) |
| `GET /api/registry` | registered instances + heartbeat age |
| `POST /api/verify` `{flag}` | one sweep → receipt |
| `POST /api/verify` `{flag, kill: true, wait_ms}` | kill via Flagsmith, sweep until VERIFIED or timeout |
| `POST /api/instances/{id}/resync` | ask an instance to refresh its Flagsmith environment now |
| `GET /api/sweeps`, `/api/sweeps/{id}/receipt.json`, `/api/sweeps/{id}/check` | audit trail, receipt, integrity |

---

## Second capability: chaos drills

The **Chaos drills** tab answers a related question: *does the kill switch still work when the network to
Flagsmith is failing?* Jetvo generates traffic, injects a fault between each service and Flagsmith (Toxiproxy),
flips the flag OFF, and measures the **real side effects** each service performs afterwards.

| Scenario | Fault |
|---|---|
| `normal_toggle` | none |
| `network_delay` | +2.5 s latency to Flagsmith |
| `control_plane_disconnect` | Flagsmith refuses connections |
| `stale_configuration` | connections to Flagsmith hang forever |

With the buggy fail-open code, drills catch protected operations executing long after the kill. With
`SafeFlagsmith` they stop within the budget. Each drill writes JSON + HTML reports with a diagnosis and fix.

```bash
docker compose exec jetvo jetvo drill -c /app/jetvo.docker.yaml --report-dir /reports
```

## How Flagsmith is used

- **Self-hosted Flagsmith** (official `flagsmith/flagsmith` image + Postgres) is the source of truth for every decision.
- **Admin API**: bootstrap org/project/environment/server key/flag; read the *requested* state for receipts;
  activate the kill switch (`PATCH /api/v1/environments/{key}/featurestates/{id}/`).
- **Flagsmith Python SDK** inside every guard: **remote evaluation** (Payment API) and **local evaluation with a
  server-side key** (both workers). Jetvo measures environment-document age and can force `update_environment()`.
- The server-side key never leaves the backend; the dashboard only talks to the Jetvo API.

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
| `jetvo/verify.py` | **verification engine**: probes, classification, verdicts, sealed receipts |
| `jetvo/store.py` | SQLite registry + audit trail |
| `jetvo/engine.py` | chaos-drill engine |
| `jetvo/flagsmith_admin.py` | Flagsmith Admin API client + bootstrap |
| `jetvo/server.py`, `jetvo/cli.py` | API/dashboard server and CLI |
| `demo/service.py` | one demo service, three roles |
| `dashboard/` | React + Vite dashboard built with [React Bits](https://reactbits.dev) components |
| `action.yml` | reusable GitHub Action (drills) |

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]" && pytest -q
cd dashboard && npm install && npm run dev        # proxies /api to localhost:7070
```

Tests cover every classification rule (allow → FAILED, stale / unreachable / missing / fail-closed → UNKNOWN,
"no guards" is never VERIFIED), receipt tamper detection, dry-run never invoking the handler, and an end-to-end
FAILED → resync → VERIFIED → offline → UNKNOWN sequence.

## Credits

- [Flagsmith](https://github.com/Flagsmith/flagsmith), the open-source feature flag platform this is built on.
- [React Bits](https://github.com/DavidHDev/react-bits) (MIT + Commons Clause) for the dashboard: Aurora, SplitText,
  ShinyText, GradientText, SpotlightCard, StarBorder, CountUp and DecryptedText.
- [Toxiproxy](https://github.com/Shopify/toxiproxy) for fault injection.

## License

MIT
