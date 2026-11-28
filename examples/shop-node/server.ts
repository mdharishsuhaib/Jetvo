// Lumen Tickets: a small, independent Node.js / TypeScript shop that Jetvo did not build its demo around.
// It runs as its own Compose project, reads its kill switch from Flagsmith's REST API, keeps its own data,
// and joins Jetvo only through the language-independent agent protocol (docs/PROTOCOL.md).
//
// Every order comes from a real HTTP request (the storefront form at / or any client calling POST /orders).
// This process generates no traffic of its own.

import { appendFileSync, existsSync, mkdirSync, readFileSync } from "node:fs";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { randomBytes } from "node:crypto";
import { join } from "node:path";
import { JetvoAgent, type Decision } from "./jetvo-agent.ts";

const env = (k: string, d = ""): string => process.env[k] ?? d;
const PORT = Number(env("PORT", "7100"));
const FLAG = env("KILL_SWITCH", "payments_v2");
const FLAGSMITH_URL = env("FLAGSMITH_URL", "http://host.docker.internal:8000/api/v1/").replace(/\/?$/, "/");
const ENV_KEY = env("FLAGSMITH_ENVIRONMENT_KEY");
const POLL_MS = Number(env("FLAGSMITH_POLL_SECONDS", "5")) * 1000;
const MAX_STALE_MS = Math.max(6000, POLL_MS * 3);
const DATA = env("DATA_DIR", "./data");
mkdirSync(DATA, { recursive: true });
const ORDERS = join(DATA, "orders.jsonl");

// ---- Flagsmith: cached environment flags, refreshed on a timer, freshness tracked honestly ----------
let flags: Map<string, boolean> | null = null;
let lastOk: number | null = null;
let lastError = "";

async function refreshFlags(): Promise<boolean> {
  try {
    const r = await fetch(`${FLAGSMITH_URL}flags/`, { headers: { "X-Environment-Key": ENV_KEY }, signal: AbortSignal.timeout(3000) });
    if (!r.ok) throw new Error(`Flagsmith HTTP ${r.status}`);
    const list = (await r.json()) as { feature: { name: string }; enabled: boolean }[];
    flags = new Map(list.map((f) => [f.feature.name, !!f.enabled]));
    lastOk = Date.now();
    lastError = "";
    return true;
  } catch (e) {
    lastError = String(e);
    return false;
  }
}

/** The ONE decision function. Real orders and Jetvo's dry-run probes both call this. Fails closed. */
function decide(flag: string): Decision {
  const age = lastOk == null ? null : Date.now() - lastOk;
  if (flags == null || age == null) {
    return { enabled: false, source: "fallback", observedFlag: null, configAgeMs: null, detail: lastError || "no flag document yet" };
  }
  if (age > MAX_STALE_MS) {
    return { enabled: false, source: "stale", observedFlag: null, configAgeMs: age, detail: `flag document ${(age / 1000).toFixed(1)}s old; ${lastError}` };
  }
  if (!flags.has(flag)) {
    return { enabled: false, source: "fallback", observedFlag: null, configAgeMs: age, detail: `flag ${flag} not in environment` };
  }
  const on = flags.get(flag)!;
  return { enabled: on, source: "local", observedFlag: on, configAgeMs: age };
}

// ---- Jetvo agent ------------------------------------------------------------------------------
const agent = new JetvoAgent({
  service: env("JETVO_SERVICE", "shop-node"),
  jetvoUrl: env("JETVO_URL"),
  selfUrl: env("JETVO_SELF_URL"),
  appToken: env("JETVO_APP_TOKEN"),
  decide,
  resync: refreshFlags,
});
const placeOrder = agent.guard("placeOrder", FLAG);

// ---- orders (the shop's own data; never sent to Jetvo) -------------------------------------------
interface Order { id: string; item: string; qty: number; amount_cents: number; status: "confirmed" | "refused"; origin: string; at: number }
const PRICES: Record<string, number> = { "Concert - standing": 4900, "Concert - seated": 7900, "Museum day pass": 1800 };

function loadOrders(): Order[] {
  if (!existsSync(ORDERS)) return [];
  return readFileSync(ORDERS, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l) as Order);
}
let orders = loadOrders();

function json(res: ServerResponse, code: number, body: unknown) {
  res.writeHead(code, { "content-type": "application/json" });
  res.end(JSON.stringify(body));
}

function readBody(req: IncomingMessage): Promise<string> {
  return new Promise((ok, fail) => {
    let raw = "";
    req.on("data", (c: Buffer) => { raw += c; if (raw.length > 10_000) req.destroy(); });
    req.on("end", () => ok(raw));
    req.on("error", fail);
  });
}

async function createOrder(req: IncomingMessage, res: ServerResponse) {
  const raw = await readBody(req);
  const isForm = (req.headers["content-type"] ?? "").includes("application/x-www-form-urlencoded");
  const body = isForm ? Object.fromEntries(new URLSearchParams(raw)) : JSON.parse(raw || "{}");
  const item = String(body.item ?? "");
  const qty = Math.max(1, Math.min(10, Number(body.qty ?? 1) | 0));
  if (!(item in PRICES)) return json(res, 422, { detail: "unknown item" });
  // "api": an HTTP request reached the shop. Who sent it is not authenticated here, so it is NOT labelled
  // "customer". Automated test jobs must label theirs (X-Jetvo-Origin: ci-fixture) and are counted separately.
  const origin = req.headers["x-jetvo-origin"] === "ci-fixture" ? "ci-fixture" : "api";
  if (origin === "ci-fixture") agent.record("origin.ci-fixture");

  const order: Order = { id: "lt_" + randomBytes(5).toString("hex"), item, qty, amount_cents: PRICES[item] * qty,
                         status: "confirmed", origin, at: Date.now() };
  // The protected execution point: accepting the order goes through the kill switch. (Demonstration app:
  // no payment provider is called and no card is charged.)
  if (placeOrder.allows()) {
    placeOrder.executed();
  } else {
    placeOrder.blocked();
    order.status = "refused";
  }
  appendFileSync(ORDERS, JSON.stringify(order) + "\n");
  orders.push(order);
  if (isForm) { res.writeHead(303, { location: `/?last=${order.id}` }); return res.end(); }
  json(res, order.status === "confirmed" ? 201 : 503, order);
}

// ---- storefront ------------------------------------------------------------------------------------
const esc = (s: string) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);

function page(last: string | null): string {
  const d = decide(FLAG);
  const recent = orders.slice(-8).reverse();
  const lastOrder = last ? orders.find((o) => o.id === last) : undefined;
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lumen Tickets</title><style>
body{font:16px/1.5 system-ui,sans-serif;background:#faf7f2;color:#1d1c19;max-width:720px;margin:40px auto;padding:0 20px}
h1{font-size:28px;margin:0 0 4px}.muted{color:#6f6a5f}form{display:flex;gap:8px;flex-wrap:wrap;margin:20px 0}
select,input,button{font:inherit;padding:10px 12px;border:1px solid #cfc8b8;border-radius:6px;background:#fff}
button{background:#1d1c19;color:#faf7f2;border-color:#1d1c19;cursor:pointer}table{width:100%;border-collapse:collapse;font-size:14px}
td,th{text-align:left;padding:6px 4px;border-bottom:1px solid #e6e0d3}.ok{color:#11734b}.no{color:#b3361b}
.note{padding:10px 14px;border-radius:6px;background:#fff;border:1px solid #e6e0d3;margin:12px 0}</style></head><body>
<h1>Lumen Tickets</h1><p class="muted">Independent Node.js / TypeScript shop · guarded by Jetvo through the agent protocol.</p>
${lastOrder ? `<p class="note ${lastOrder.status === "confirmed" ? "ok" : "no"}">Order ${esc(lastOrder.id)}: ${lastOrder.status === "confirmed" ? "order accepted by this demonstration app (no payment provider; no card was charged)" : "refused: orders are switched off (kill switch engaged)"}</p>` : ""}
<form method="post" action="/orders"><select name="item">${Object.entries(PRICES).map(([k, v]) => `<option value="${esc(k)}">${esc(k)} · $${(v / 100).toFixed(2)}</option>`).join("")}</select>
<input name="qty" type="number" min="1" max="10" value="1" aria-label="Quantity"><button>Buy</button></form>
<p class="muted">Payments right now: <strong class="${d.enabled ? "ok" : "no"}">${d.enabled ? "ON" : "OFF"}</strong> (${esc(d.source)}${d.configAgeMs != null ? `, flag data ${(d.configAgeMs / 1000).toFixed(1)}s old` : ""}) · Jetvo: ${agent.registered ? "connected" : "not connected"}</p>
<h2 style="font-size:18px">Recent orders</h2><table><tr><th>Order</th><th>Item</th><th>Qty</th><th>Status</th><th>When</th></tr>
${recent.map((o) => `<tr><td>${esc(o.id)}</td><td>${esc(o.item)}</td><td>${o.qty}</td><td class="${o.status === "confirmed" ? "ok" : "no"}">${o.status}</td><td>${new Date(o.at).toLocaleTimeString()}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No orders yet. Place one above.</td></tr>`}
</table></body></html>`;
}

const server = createServer(async (req, res) => {
  try {
    if (agent.handle(req, res)) return;
    const url = new URL(req.url ?? "/", "http://x");
    if (req.method === "GET" && url.pathname === "/") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      return res.end(page(url.searchParams.get("last")));
    }
    if (req.method === "POST" && url.pathname === "/orders") return await createOrder(req, res);
    if (req.method === "GET" && url.pathname === "/orders") {
      const counts = orders.reduce<Record<string, number>>((a, o) => ((a[o.status] = (a[o.status] ?? 0) + 1), a), {});
      return json(res, 200, { items: orders.slice(-50).reverse(), counts });
    }
    if (req.method === "GET" && url.pathname === "/health") {
      return json(res, 200, { ok: true, instance: agent.instanceId, registered: agent.registered, flag: decide(FLAG), orders: orders.length });
    }
    json(res, 404, { detail: "not found" });
  } catch (e) {
    json(res, 500, { detail: String(e) });
  }
});

if (!ENV_KEY) console.warn("[shop] FLAGSMITH_ENVIRONMENT_KEY is not set: every payment fails closed");
await refreshFlags();
setInterval(() => { void refreshFlags(); }, POLL_MS).unref();
server.listen(PORT, () => {
  console.info(`[shop] Lumen Tickets on :${PORT} · kill switch ${FLAG} · Flagsmith ${FLAGSMITH_URL}`);
  agent.start();
});
