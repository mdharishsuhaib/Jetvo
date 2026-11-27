# Jetvo

**Prove your Flagsmith kill switches actually kill.**

*Jetvo = **jet**tison + **v**erify: throw the dangerous feature overboard, then verify it's gone.*

Track 03 entry for [Toggle Wars](https://www.wemakedevs.org/hackathons/flagsmith): built on **self-hosted, open-source Flagsmith**.

---

## The problem

During an incident you flip a kill switch in Flagsmith. The dashboard says **OFF**. Did the payments actually stop?

Not necessarily. In real systems:

- a service falls back to **ON** when it can't reach Flagsmith ("don't break checkout"),
- a worker using **local evaluation** keeps an old environment document for 60 s (the SDK default),
- the network to the flag server is slow, refused or hanging **exactly when things are on fire**.

Nobody tests this. Teams test that the flag *toggles*. They don't test that the **side effect stops**.

## What Jetvo does

Jetvo runs an **emergency drill** against your real services and self-hosted Flagsmith:

1. Confirms the flag is ON and the protected operations are really running (traffic is generated).
2. Injects a fault between each service and Flagsmith (via Toxiproxy).
3. Switches the flag **OFF through the Flagsmith Admin API**.
4. Watches what each service **actually does**: every execution of a protected operation is
   timestamped by a tiny probe inside the service.
5. Returns a verdict per service, with evidence, a diagnosis and the fix.

| Scenario | Fault injected |
|---|---|
| `normal_toggle` | none: baseline propagation |
| `network_delay` | +2.5 s latency to Flagsmith |
| `control_plane_disconnect` | Flagsmith refuses connections |
| `stale_configuration` | connections to Flagsmith hang forever |

A service **passes** only if:
- no protected operation runs after `kill + max_propagation_ms`, **and**
- the allowed operations (e.g. search, list invoices) keep working (no over-blocking).

### Real results from the included demo

Same drill, same stack. Only the flag-handling code changed:

| Scenario | checkout (remote eval) before | billing (local eval) before | after `SafeFlagsmith` |
|---|---|---|---|
| Normal toggle | PASS | **FAIL**: 60 s polling > 8 s budget | PASS (0.7 s / 2.1 s) |
| Network delay | **FAIL**: fail-open fallback | **FAIL** | PASS (3.2 s / 4.6 s) |
| Control-plane disconnect | **FAIL**: 23 payments after kill | **FAIL**: stale document | PASS (0.5 s / 4.5 s) |
| Stale configuration | **FAIL** | **FAIL** | PASS (3.5 s / 4.5 s) |

The numbers come from actual runs. Yours will vary slightly.

---

## Quick start (5 minutes)

Requires Docker.

```bash
git clone https://github.com/<you>/jetvo && cd jetvo
docker compose up -d --build
```

- Jetvo dashboard: http://localhost:7070
- Flagsmith dashboard: http://localhost:8000 (login `admin@jetvo.dev` / `jetvo-admin-123`)

The stack is fully self-hosted: Postgres, **Flagsmith**, Toxiproxy, two demo services, and Jetvo.
A one-shot `bootstrap` container creates the org, project, environment, server-side key and the
`payments_v2` flag through the Flagsmith Admin API.

### 1. Watch it fail

Click **Run emergency drill** in the dashboard, or:

```bash
docker compose exec jetvo jetvo drill -c /app/jetvo.docker.yaml --report-dir /reports
```

The demo services start with the **buggy** code that many apps ship:

```python
try:
    on = flagsmith.get_environment_flags().is_feature_enabled("payments_v2")
except Exception:
    on = True   # "don't break checkout if Flagsmith is down"  <- kill switch silently ignored
```

### 2. Fix it

```bash
# Linux/macOS
USE_JETVO_GUARD=true docker compose up -d checkout billing
# Windows PowerShell
$env:USE_JETVO_GUARD="true"; docker compose up -d checkout billing
```

This switches both services to `jetvo.guard.SafeFlagsmith` (fail-closed when the state is unknown,
staleness limit for local evaluation) and lowers billing's polling interval to 2 s.

### 3. Prove it

Run the drill again. Every scenario is **PROVEN**. The JSON + HTML proof reports are in `./reports`.

---

## Use Jetvo on your own app

### 1. Add the probe to each service (3 lines)

```python
from jetvo.probe import Probe
probe = Probe("checkout")
app.include_router(probe.fastapi_router())          # exposes GET /jetvo/probe

def authorize_payment(order):
    probe.record("authorizePayment")                 # at the real side effect
    ...

enabled = flags.is_feature_enabled("payments_v2")
probe.report_flag("payments_v2", enabled, source="remote")
```

The probe is framework-agnostic: `probe.snapshot()` returns JSON you can serve from Flask, Django or anything else.
It only observes. Your code still decides.

### 2. Describe the kill-switch policy in `jetvo.yaml`

```yaml
flagsmith:
  url: http://localhost:8000
  token: ${FLAGSMITH_ADMIN_TOKEN}
  environment_key: ${FLAGSMITH_ENVIRONMENT_KEY}
  project: 1
toxiproxy:
  url: http://localhost:8474
services:
  checkout:
    url: http://localhost:7001
    proxy: flagsmith_checkout        # toxiproxy proxy between this service and Flagsmith
    traffic:
      - { method: POST, path: /checkout, every_ms: 150 }
flags:
  payments_v2:
    unknown_state: block             # unknown flag state must mean OFF
    max_propagation_ms: 8000         # every protected op must stop within this
    protected_operations: [authorizePayment, capturePayment]
    allowed_operations: [searchProducts]   # must keep working
```

Point each service's Flagsmith `api_url` at its Toxiproxy proxy (see `infra/toxiproxy.json`).

### 3. Run it locally or in CI

```bash
pip install .
jetvo drill -c jetvo.yaml          # exit code 1 if any kill switch is not proven
jetvo serve -c jetvo.yaml          # dashboard on http://localhost:7070
```

GitHub Action:

```yaml
- uses: <you>/jetvo@main
  with:
    config: jetvo.yaml
```

It writes a verdict table to the job summary, uploads the JSON/HTML reports, and **fails the build** when a kill
switch is not proven. See `.github/workflows/jetvo.yml` for a full CI run of the demo stack.

### The fix library: `jetvo.guard`

```python
from jetvo.guard import SafeFlagsmith, TrackedFlagsmith

client = TrackedFlagsmith(environment_key="ser.xxx", api_url=..., enable_local_evaluation=True,
                          environment_refresh_interval_seconds=2)
flags = SafeFlagsmith(client, unknown_state="block", max_staleness_seconds=6)
if flags.is_enabled("payments_v2"):
    ...
```

`TrackedFlagsmith` subclasses the official Flagsmith Python SDK and records when the environment document was last
refreshed successfully. `SafeFlagsmith` turns "unreachable" and "stale" into OFF for kill switches.

---

## How Flagsmith is used

- **Self-hosted Flagsmith** (official `flagsmith/flagsmith` image + Postgres) is the control plane of the whole demo.
- **Admin API**: Jetvo bootstraps the org/project/environment/server key/flag, reads the flag, and flips the kill
  switch exactly as an operator would (`PATCH /api/v1/environments/{key}/featurestates/{id}/`).
- **Flagsmith Python SDK** in both demo services: **remote evaluation** (checkout) and **local evaluation with a
  server-side key** (billing). These are the two modes whose failure behaviour Jetvo verifies.
- `jetvo.guard.TrackedFlagsmith` extends the SDK's `update_environment()` to measure document freshness.

## Architecture

```
            ┌──────────── Jetvo (CLI / API / React dashboard) ────────────┐
            │  1 traffic  2 fault (Toxiproxy API)  3 kill (Flagsmith API) │
            │  4 observe probes  5 verdict + report                       │
            └──────┬───────────────────┬──────────────────────┬───────────┘
                   │ /jetvo/probe      │                      │ Admin API
          ┌────────▼───────┐  ┌────────▼───────┐     ┌────────▼────────┐
          │ checkout (SDK, │  │ billing (SDK,  │     │ self-hosted     │
          │ remote eval)   │  │ local eval)    │     │ Flagsmith + PG  │
          └────────┬───────┘  └────────┬───────┘     └────────▲────────┘
                   └──── Toxiproxy (latency / refuse / hang) ─┘
```

| Path | What |
|---|---|
| `jetvo/engine.py` | drill engine: arming, faults, kill, sampling, verdicts, diagnosis |
| `jetvo/probe.py` | side-effect probe embedded in services |
| `jetvo/guard.py` | fail-safe flag evaluation (the fix) |
| `jetvo/flagsmith_admin.py` | Flagsmith Admin API client + bootstrap |
| `jetvo/toxiproxy.py` | fault injection |
| `jetvo/server.py`, `jetvo/cli.py` | API/dashboard server and CLI |
| `demo/` | checkout + billing services |
| `dashboard/` | React + Vite dashboard built with [React Bits](https://reactbits.dev) components |
| `action.yml` | reusable GitHub Action |

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]" && pytest -q
cd dashboard && npm install && npm run dev        # proxies /api to localhost:7070
node scripts/add-reactbits.mjs <Component>        # pull more React Bits components as source
```

## Credits

- [Flagsmith](https://github.com/Flagsmith/flagsmith), the open-source feature flag platform this is built on.
- [React Bits](https://github.com/DavidHDev/react-bits) (MIT + Commons Clause) for the dashboard: Aurora, SplitText,
  ShinyText, GradientText, SpotlightCard, StarBorder, CountUp and DecryptedText.
- [Toxiproxy](https://github.com/Shopify/toxiproxy) for fault injection.

## License

MIT
