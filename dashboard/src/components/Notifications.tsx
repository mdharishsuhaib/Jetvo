import { useEffect, useState } from "react";
import { api, can, type Delivery, type Notifications as N, type Role, type WorkspaceInfo } from "../api";

const when = (t: number) => new Date(t).toLocaleString();

/** Who gets told: this workspace's recipients and webhooks (secrets stay server-side), a delivery test, and the log. */
export default function Notifications({ notifications, ws, role, onChanged }: {
  notifications: N | null; ws: WorkspaceInfo | null; role?: Role; onChanged: () => void;
}) {
  const [emails, setEmails] = useState("");
  const [hook, setHook] = useState("");
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [result, setResult] = useState<Delivery[] | null>(null);
  useEffect(() => { setEmails((ws?.emails ?? []).join(", ")); }, [ws?.id, ws?.emails?.join(",")]);
  const admin = can(role, "admin");
  const hooks = (notifications?.channels ?? []).filter((c) => c.type === "webhook");

  async function act(name: string, fn: () => Promise<unknown>) {
    setBusy(name); setErr("");
    try { await fn(); onChanged(); } catch (e) { setErr(String(e).replace(/^Error: /, "")); } finally { setBusy(""); }
  }
  const saveChannels = (add: string[] = [], remove: number[] = []) => act("save", () => api.putChannels({
    emails: emails.split(",").map((e) => e.trim()).filter(Boolean), webhooks_add: add, webhooks_remove: remove,
  }));

  return (
    <div className="incidents">
      <section className="block-sec">
        <div className="sec-head">
          <div>
            <div className="eyebrow">Notifications · channels from {ws?.channels_source ?? "…"}</div>
            <h2 className="h-xl">Who gets told when a kill switch is not enforced?</h2>
          </div>
          <p className="muted small">Raised only by observed changes: FAILED or UNKNOWN while the switch is OFF, a guard silent or stale, Flagsmith unreadable,
            recovery to VERIFIED, and gaps when Jetvo itself was down. Same event for the same flag is not repeated within {Math.round((notifications?.cooldown_ms ?? 0) / 60000)} min.</p>
        </div>

        <div className="channels">
          <div className="panel channel">
            <span className="eyebrow">email recipients</span>
            {admin ? <>
              <input className="inline-input" value={emails} onChange={(e) => setEmails(e.target.value)} placeholder="oncall@company.com, lead@company.com" aria-label="Alert email recipients" />
              <button className="btn btn--quiet" disabled={!!busy} onClick={() => saveChannels()}>Save recipients</button>
            </> : <strong>{ws?.emails.join(", ") || "none"}</strong>}
            <span className="muted small">{ws?.smtp_relay ? "Sent through this install's SMTP relay." : "This install has no SMTP relay configured (JETVO_SMTP_HOST); email cannot be delivered."}</span>
          </div>
          <div className="panel channel">
            <span className="eyebrow">webhooks · stored encrypted</span>
            {hooks.map((c, i) => (
              <div key={c.target + i} className="hook-row"><strong>{c.target}</strong>
                {admin && ws?.channels_source === "workspace" && <button className="linkish" disabled={!!busy} onClick={() => saveChannels([], [i])}>remove</button>}</div>
            ))}
            {hooks.length === 0 && <span className="muted small">none</span>}
            {admin && <form className="row-form" onSubmit={(e) => { e.preventDefault(); saveChannels([hook.trim()]); setHook(""); }}>
              <input value={hook} onChange={(e) => setHook(e.target.value)} placeholder="https://hooks.slack.com/… or Discord / any URL" type="url" required aria-label="Webhook URL" />
              <button className="btn btn--quiet" disabled={!!busy || !hook.trim()}>Add</button>
            </form>}
            <span className="muted small">Only the host is ever shown back. Slack and Discord get their native format; anything else gets JSON.</span>
          </div>
          <div className="panel channel">
            <span className="eyebrow">delivery test</span>
            <button className="btn btn--quiet" disabled={!!busy || !notifications?.enabled || !can(role, "operator")}
              onClick={() => act("test", async () => setResult((await api.testAlert()).results))}>{busy === "test" ? "Sending…" : "Send a test alert"}</button>
            <span className="muted small">Labelled as a test in its subject. Not an incident.</span>
            {result && <span className="small mono">{result.map((r) => `${r.channel}: ${r.ok ? "delivered" : r.error}`).join(" · ")}</span>}
            {admin && ws?.default && ws.channels_source === "workspace" && (
              <button className="linkish small" onClick={() => act("reset", () => api.putChannels({ emails: [], webhooks_add: [], webhooks_remove: [], use_install_defaults: true }))}>use the install's .env channels again</button>
            )}
          </div>
        </div>
        {err && <p className="error" role="alert">{err}</p>}

        <h3>Delivery log</h3>
        <table className="history">
          <thead><tr><th>When</th><th>Event</th><th>Flag</th><th>Channel</th><th>Result</th><th>Receipt</th></tr></thead>
          <tbody>
            {(notifications?.deliveries ?? []).map((d) => (
              <tr key={d.id}>
                <td className="small muted">{when(d.at)}</td>
                <td className="mono small">{d.event}</td>
                <td className="mono small">{d.flag ?? "—"}</td>
                <td className="small">{d.channel}<span className="muted"> · {d.target}</span></td>
                <td>{d.ok ? <span className="badge badge-pass">delivered</span> : <span className="badge badge-unknown" title={d.error ?? ""}>{d.channel === "none" ? "not sent" : "failed"}</span>}</td>
                <td className="mono small">{d.receipt ? d.receipt.slice(4) : "—"}</td>
              </tr>
            ))}
            {notifications && notifications.deliveries.length === 0 && <tr><td colSpan={6} className="muted">Nothing sent yet: no observed incident since alerts were enabled.</td></tr>}
          </tbody>
        </table>
      </section>
    </div>
  );
}
