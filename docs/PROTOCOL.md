# Jetvo agent protocol (v1)

Any application, in any language, can be verified by Jetvo by implementing this small HTTP protocol.
The Python SDK (`jetvo.agent.JetvoAgent`) and the Node.js / TypeScript agent (`examples/shop-node/jetvo-agent.ts`)
are two implementations of it. Neither is privileged.

The application keeps its own code, database and business data. Jetvo receives **only operational
evidence**: service identity, which guards exist, each guard's decision, the age of the flag data it decided
on, and counters of real requests that were executed or blocked. No payloads, no customer data.

```
 application                                    Jetvo
 ───────────                                    ─────
 POST /api/registry   (every 5 s, app credential) ──▶  registers / heartbeats, returns probe_key
                    ◀── POST /jetvo/guards/dry-run  (every watch tick, probe_key)
                    ◀── GET  /jetvo/probe           (chaos drills, probe_key)
                    ◀── POST /jetvo/refresh         (operator "resync", probe_key)
```

## 1. Credentials

| Direction | Header | Value |
|---|---|---|
| app → Jetvo | `X-Jetvo-Token` | the application credential `jva_<id>_<secret>`, created in the dashboard (**Settings → Applications → Connect an application**), through `POST /api/credentials`, or with `jetvo credentials create --service <name> [--workspace <id>]`. It is valid **only for that service name, and only inside the workspace it was created in**. The workspace is implied by the credential; the app never sends a workspace id. |
| Jetvo → app | `X-Jetvo-Token` | the `probe_key` (`jpk_...`) Jetvo returned in the registration response. The app must reject probe calls that don't carry it, and must **not** accept its own application credential as a probe credential. |

Jetvo stores only a SHA-256 of application credentials. Rotation (`jetvo credentials rotate <id> --grace 300`)
issues a new secret and keeps the old one valid for the grace period. Revocation is immediate. The bundled
demo services use a shared `JETVO_TOKEN`; that path exists for the demo only and registers into the `default`
workspace.

### Workspaces

Every registration, receipt, alert and audit entry belongs to exactly one workspace. Two companies on one Jetvo
can both have a `shop-node` service and never see each other's instances, receipts or alerts. Moving an app to
another workspace means issuing a credential there and restarting the app with it. Then revoke the old credential
and "forget" the old instance. `scripts/e2e_workspaces.py` does exactly this.

People (not applications) choose the workspace per request with the `X-Jetvo-Workspace: <id>` header (or
`?ws=<id>`). A workspace the caller isn't a member of answers `404`, not `403`, so its existence isn't revealed.

## 2. Register and heartbeat: `POST {JETVO_URL}/api/registry`

Send it on startup and then every `heartbeat_ms` (5 s). The same `instance_id` must be used for the
lifetime of the process; generate a new one on every start.

```json
{
  "instance_id": "shop-node-7f3a9c-1d2e",
  "service": "shop-node",
  "url": "http://shop-node:7100",
  "guards": [{ "name": "placeOrder", "flag": "payments_v2" }],
  "started_at": 1795787714224,
  "sdk": { "name": "jetvo-node", "version": "1.0.0" }
}
```

| Field | Rules |
|---|---|
| `service` | `[A-Za-z0-9._-]+`, must match the credential's service |
| `url` | `http(s)://` base URL **Jetvo** can reach. Instances that register the same URL replace each other (a restarted container replaces its predecessor). |
| `guards` | every protected execution point in this process and the flag that kills it |

Response `200`:

```json
{ "ok": true, "probe_key": "jpk_…", "heartbeat_ms": 5000, "workspace": "lumen-tickets-5bd4" }
```

`401` means the credential is wrong, revoked, expired, for another service, or its workspace was deleted. Keep
retrying, and do not
crash the application: Jetvo being unreachable must never take your service down.

The instance's heartbeat age is shown on every receipt. An instance that stops heartbeating is still probed,
and if it does not answer it is `UNKNOWN`, never silently dropped.

## 3. Dry-run probe: `POST {app}/jetvo/guards/dry-run`

Jetvo asks "would you run this right now?" The app must evaluate **the same decision function real
traffic uses**, and must **not** run the protected handler or change any counter.

Request:

```json
{ "flag": "payments_v2", "nonce": "8f9c…" }
```

Response `200`:

```json
{
  "instance_id": "shop-node-7f3a9c-1d2e",
  "service": "shop-node",
  "nonce": "8f9c…",
  "evaluated_at": 1795787761857,
  "started_at": 1795787714224,
  "guards": [{
    "guard": "placeOrder",
    "flag": "payments_v2",
    "decision": "deny",
    "enabled": false,
    "observed_flag": false,
    "source": "local",
    "detail": "",
    "config_age_ms": 1840,
    "eval_ms": 0.04,
    "traffic": { "executed": 128, "blocked": 7, "since": 1795787714224 }
  }]
}
```

| Field | Meaning |
|---|---|
| `nonce` | echo the request's nonce exactly. A mismatch is `UNKNOWN`. |
| `instance_id` | must be the registered id. A different id means a different process answered, which is `UNKNOWN`. |
| `decision` | `"allow"` or `"deny"`: what the guard would do for a real request now |
| `observed_flag` | the flag value the guard actually read; `null` if it could not read one (for example a fail-closed fallback) |
| `source` | `remote` (fetched now), `local` (cached document), `fallback` (could not read; default applied), `stale` (cached document too old to trust) |
| `config_age_ms` | age of the flag data used; `0` for a fresh remote fetch, `null` if unknown |
| `traffic` | optional but recommended: **cumulative** counters of real requests since `since` (process start). `executed` = protected operation ran; `blocked` = a real request reached the guard and was turned away. A probe must never change them. |

How Jetvo classifies each guard (identical for every language):

| Answer | Verdict |
|---|---|
| `decision: allow` | **FAILED**: the operation would still run |
| `deny` + `observed_flag: false` + `config_age_ms` within the flag's `max_staleness_ms` | **VERIFIED** |
| `deny` + `observed_flag: null` (fallback) | **UNKNOWN**: protected by fail-closed, but not proven to have received the OFF |
| `deny` + stale or unknown age | **UNKNOWN** |
| `deny` + `observed_flag: true` | **UNKNOWN**: the guard's state disagrees with Flagsmith |
| timeout, connection error, non-200, bad JSON, nonce or instance mismatch, guard missing | **UNKNOWN** |

Registration alone is never `VERIFIED`. Silence is never `VERIFIED`. If `traffic` is absent, Jetvo shows
"missing telemetry", not "zero traffic".

## 4. Traffic snapshot (chaos drills): `GET {app}/jetvo/probe?since=<ms>`

```json
{
  "service": "shop-node", "now": 1795787770000, "started_at": 1795787714224,
  "flags": { "payments_v2": { "enabled": false, "source": "local", "detail": "", "observed_at": 1795787769990, "changed_at": 1795787761000 } },
  "operations": {
    "placeOrder":         { "count": 128, "errors": 0, "last_at": 1795787760100, "events": [1795787760100] },
    "placeOrder.blocked": { "count": 7,   "errors": 0, "last_at": 1795787769000, "events": [1795787769000] }
  }
}
```

`events` are timestamps (ms, the app's clock) of real occurrences since `since`. Jetvo estimates clock skew
from `now`. Requests sent by automated tests must carry `X-Jetvo-Origin: ci-fixture` and be counted as
`origin.ci-fixture` so reports can never present them as customer traffic.

## 5. Resync: `POST {app}/jetvo/refresh`

Optional. Force an immediate refetch of the flag document. Response: `{ "instance_id": "…", "resynced": true, "at": 1795787771000 }`.

## 6. Implementation checklist

- [ ] One decision function, used by real requests **and** the dry-run. Never a separate "probe answer".
- [ ] Kill switches fail closed: unknown flag state means deny (`source: fallback`, `observed_flag: null`).
- [ ] Report the age of cached flag data honestly (`config_age_ms`).
- [ ] Count `executed` where the side effect happens and `blocked` where a real request is turned away.
- [ ] Probe endpoints require the `probe_key`; registration failures never crash the app.
- [ ] A new `instance_id` on every process start.

Reference implementations: [`jetvo/agent.py`](../jetvo/agent.py) (Python, FastAPI) and
[`examples/shop-node/jetvo-agent.mjs`](../examples/shop-node/jetvo-agent.mjs) (Node.js, no dependencies).
