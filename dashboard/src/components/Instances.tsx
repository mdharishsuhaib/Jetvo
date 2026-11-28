import { useState } from "react";
import { api, can, type Instance, type Role } from "../api";
import { fmtAge } from "./ui";

const when = (t: number | null | undefined) => (t ? new Date(t).toLocaleString() : "—");

/** Every runtime instance that registered itself: identity, SDK, guards, heartbeat freshness, credential. */
export default function Instances({ registry, role, onChanged }: { registry: Instance[] | null; role?: Role; onChanged: () => void }) {
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState("");
  async function act(id: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(id); setMsg("");
    try { await fn(); setMsg(ok); onChanged(); } catch (e) { setMsg(String(e).replace(/^Error: /, "")); } finally { setBusy(""); }
  }
  const rows = registry ?? [];
  const stale = rows.filter((i) => i.heartbeat_stale).length;
  return (
    <div className="apps">
      <section className="block-sec">
        <div className="sec-head">
          <div>
            <div className="eyebrow">Runtime instances · {rows.length} registered · {stale} stale</div>
            <h2 className="h-xl">What is running, and is it still talking to Jetvo?</h2>
          </div>
          <p className="muted small">Instances register and heartbeat on their own. A stale heartbeat is still probed every sweep and never counted as
            verified by silence. Restarted containers replace their predecessor at the same URL.</p>
        </div>
        <table className="history">
          <thead><tr><th>Instance</th><th>Service</th><th>Reached at</th><th>SDK</th><th>Guards</th><th>Heartbeat</th><th>Registered</th><th>Credential</th><th /></tr></thead>
          <tbody>
            {rows.map((i) => (
              <tr key={i.instance_id}>
                <td className="mono small" title={i.instance_id}><span className={`lamp ${i.heartbeat_stale ? "lamp--watch-late" : "lamp--off"}`} aria-hidden /> {i.instance_id}</td>
                <td>{i.service}</td>
                <td className="mono small muted">{i.url}</td>
                <td className="small">{i.sdk ? `${i.sdk.name}${i.sdk.version ? " " + i.sdk.version : ""}` : <span className="muted">unknown</span>}</td>
                <td className="small">{i.guards.map((g) => <code key={g.name} title={`flag ${g.flag}`}>{g.name}</code>)}</td>
                <td className={`mono small ${i.heartbeat_stale ? "s-UNKNOWN" : ""}`}>{fmtAge(i.heartbeat_age_ms)} ago{i.heartbeat_stale ? " · stale" : ""}</td>
                <td className="small muted">{when(i.registered_at)}</td>
                <td className="mono small">{i.credential_id ?? <span className="muted">shared demo token</span>}</td>
                <td className="nowrap">
                  {can(role, "operator") && <button className="btn btn--quiet" disabled={!!busy} title="Ask the instance to re-fetch its flags now"
                    onClick={() => act(i.instance_id, () => api.resync(i.instance_id), `${i.instance_id} resynced`)}>Resync</button>}
                  {can(role, "admin") && <button className="btn btn--quiet" disabled={!!busy}
                    onClick={() => { if (confirm(`Forget ${i.instance_id}? If it is still running it re-registers on its next heartbeat.`)) act(i.instance_id, () => api.forget(i.instance_id), `${i.instance_id} forgotten`); }}>Forget</button>}
                </td>
              </tr>
            ))}
            {rows.length === 0 && <tr><td colSpan={9} className="muted">No instance has registered in this workspace yet.</td></tr>}
          </tbody>
        </table>
        {msg && <p className="small muted" role="status">{msg}</p>}
      </section>
    </div>
  );
}
