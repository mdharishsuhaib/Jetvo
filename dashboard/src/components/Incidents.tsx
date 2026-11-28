import { useState } from "react";
import { api, type AuditRow, type Delivery, type Notifications, type WatchStatus } from "../api";
import { fmtAge } from "./ui";

const when = (t: number) => new Date(t).toLocaleString();
const dur = (ms: number) => (ms < 120_000 ? `${Math.round(ms / 1000)} s` : ms < 7_200_000 ? `${Math.round(ms / 60_000)} min` : `${(ms / 3_600_000).toFixed(1)} h`);

/** Incidents and accountability: alert deliveries, unmonitored gaps, and who changed what. */
export default function Incidents({ notifications, audit, watch, onChanged }: {
  notifications: Notifications | null; audit: AuditRow[] | null; watch: WatchStatus | null; onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Delivery[] | null>(null);
  const [err, setErr] = useState("");
  const gaps = watch?.gaps ?? [];

  return (
    <div className="incidents">
      <section className="block-sec">
        <div className="sec-head">
          <div>
            <div className="eyebrow">Alerts</div>
            <h2 className="h-xl">Who gets told when a kill switch is not enforced?</h2>
          </div>
          <p className="muted small">Alerts fire only on real observed changes: FAILED or UNKNOWN while the switch is OFF, a guard going silent or stale,
            Flagsmith unreadable, recovery to VERIFIED, and gaps when Jetvo itself was down. Every attempt is logged below.</p>
        </div>
        <div className="channels">
          {(notifications?.channels ?? []).map((c) => (
            <div key={c.type + c.target} className="panel channel">
              <span className="eyebrow">{c.type}</span>
              <strong>{c.target}</strong>
              {c.via && <span className="muted small mono">via {c.via}</span>}
            </div>
          ))}
          {notifications && notifications.channels.length === 0 && (
            <div className="panel channel s-UNKNOWN">No channel configured. Incidents are still recorded here, but nobody is notified. Set SMTP or a webhook in <code>.env</code>.</div>
          )}
          <div className="panel channel">
            <span className="eyebrow">delivery test</span>
            <button className="btn btn--quiet" disabled={busy || !notifications?.enabled}
              onClick={async () => { setBusy(true); setErr(""); try { setResult((await api.testAlert()).results); onChanged(); } catch (e) { setErr(String(e)); } finally { setBusy(false); } }}>
              {busy ? "Sending…" : "Send a test alert"}
            </button>
            <span className="muted small">Labelled as a test in its subject. Not an incident.</span>
            {result && <span className="small mono">{result.map((r) => `${r.channel}: ${r.ok ? "delivered" : r.error}`).join(" · ")}</span>}
            {err && <span className="error small">{err}</span>}
          </div>
        </div>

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
                <td className="mono small">{d.receipt ? <a href={`/api/sweeps/${d.receipt}/receipt.json`} className="linkish">{d.receipt.slice(4)}</a> : "—"}</td>
              </tr>
            ))}
            {notifications && notifications.deliveries.length === 0 && <tr><td colSpan={6} className="muted">No alert raised yet: no observed incident since alerts were enabled.</td></tr>}
          </tbody>
        </table>
      </section>

      <section className="block-sec">
        <div className="sec-head">
          <h3>Monitoring coverage</h3>
          <p className="muted small">Jetvo records every watch session. Time between sessions is time nobody was verifying, and it is shown, not hidden.</p>
        </div>
        <div className="panel coverage mono small">
          <span>{watch?.sessions ?? "…"} watch sessions</span>
          <span>current session since {watch?.started_at ? when(watch.started_at) : "…"}</span>
          <span>last check {watch?.last_check_at ? `${fmtAge(Date.now() - watch.last_check_at)} ago` : "—"}</span>
          <span className={gaps.length ? "s-UNKNOWN" : "s-VERIFIED"}>{gaps.length ? `${gaps.length} unmonitored gap(s)` : "no unmonitored gaps recorded"}</span>
        </div>
        {gaps.length > 0 && (
          <table className="history">
            <thead><tr><th>Unmonitored from</th><th>To</th><th>Duration</th></tr></thead>
            <tbody>{gaps.map((g) => <tr key={g.from}><td className="small">{when(g.from)}</td><td className="small">{when(g.to)}</td><td className="mono s-UNKNOWN">{dur(g.ms)}</td></tr>)}</tbody>
          </table>
        )}
      </section>

      <section className="block-sec">
        <div className="sec-head">
          <h3>Audit log</h3>
          <p className="muted small">Every administrative change: sign-ins, flag changes, drills, kill switches, credentials, instance removals.</p>
        </div>
        <table className="history">
          <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>Detail</th><th>From</th></tr></thead>
          <tbody>
            {(audit ?? []).map((a) => (
              <tr key={a.id}>
                <td className="small muted">{when(a.at)}</td>
                <td className="small">{a.actor}</td>
                <td className="mono small">{a.action}</td>
                <td className="mono small">{a.target ?? "—"}</td>
                <td className="small muted">{a.detail ?? ""}</td>
                <td className="mono small muted">{a.ip ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
