# Lumen Tickets: an independent application, connected to Jetvo

A small Node.js / TypeScript ticket shop. It exists to show what Jetvo looks like when it verifies an
application it wasn't built around:

- **Separate deployment.** It is its own Compose project with its own network and data volume. It reaches
  Jetvo and Flagsmith over the network (`host.docker.internal`), as an app on another server would.
- **Different language.** It does not use Jetvo's Python SDK. [`jetvo-agent.ts`](jetvo-agent.ts) is an
  independent, dependency-free implementation of the [agent protocol](../../docs/PROTOCOL.md).
- **Its own credential.** It registers with a per-application credential (`jva_…`) that is valid only for
  service `shop-node`, and can be rotated or revoked. Jetvo probes it back using the probe key it issued.
- **Its own data.** Orders stay in the shop's own volume. Jetvo only receives the guard decision, the
  freshness of the flag data, and counters of executed and blocked orders.
- **Real requests only.** Every order is a real HTTP request, from the storefront form or any client
  calling `POST /orders`. The shop generates nothing on a timer.

## Run it

The Jetvo stack must be running first (`docker compose up -d` in the repository root).

```powershell
cd examples/shop-node
.\connect.ps1                  # or ./connect.sh: creates the credential and writes .env
docker compose up -d --build
start http://localhost:7100    # buy a ticket
```

Within about 5 seconds, `shop-node` appears in Jetvo under **Applications**, and every watch tick (and
every sweep) probes its `placeOrder` guard.

## What it proves

| Action | What Jetvo shows |
|---|---|
| Buy tickets while `payments_v2` is ON | `executed` counter rises; orders are `confirmed` |
| Kill `payments_v2` in Jetvo or Flagsmith | within one poll (5 s) the guard denies → **VERIFIED**; new orders are `refused`, `blocked` rises |
| `docker compose stop shop` | probe gets no answer → **UNKNOWN**, a `guard.disconnected` alert is sent |
| `docker compose start shop` | new instance registers, answers again → `guard.reconnected` alert |
| Revoke its credential in Jetvo | the next heartbeat is refused (`401`); the stale instance is then probed and reported, never dropped |

The guard fails closed. If Flagsmith can't be reached, the cached document goes stale after
`max(6 s, 3 × poll)` and the guard denies with `source: "stale"`. Jetvo reports that as **UNKNOWN**
("protected, but not proven"), never VERIFIED.
