import { useState, type FormEvent } from "react";
import { api, can, type FlagRow, type Role, type Status } from "../api";
import { onOff } from "./ui";

const csv = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

/** Kill-switch flags: which Flagsmith features Jetvo verifies, and the policy each one is held to. */
export default function Flags({ flags, status, role, isDefault, onChanged }: {
  flags: Record<string, FlagRow> | null; status: Status | null; role?: Role; isDefault: boolean; onChanged: () => void;
}) {
  const blank = { name: "", protect: "", allow: "", services: "", staleness: "15000", budget: "5000", crit: "critical" };
  const [f, setF] = useState(blank);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const admin = can(role, "admin");

  function edit(name: string, p: FlagRow) {
    setF({ name, protect: p.protected_operations.join(", "), allow: p.allowed_operations.join(", "), services: (p.services ?? []).join(", "),
      staleness: String(p.max_staleness_ms), budget: String(p.max_propagation_ms), crit: p.criticality });
  }
  async function save(e: FormEvent) {
    e.preventDefault(); setErr(""); setBusy(true);
    try {
      await api.putFlag(f.name.trim(), {
        protected_operations: csv(f.protect), allowed_operations: csv(f.allow), services: csv(f.services).length ? csv(f.services) : null,
        max_staleness_ms: Number(f.staleness), max_propagation_ms: Number(f.budget), criticality: f.crit,
      });
      setF(blank); onChanged();
    } catch (x) { setErr(String(x).replace(/^Error: /, "")); } finally { setBusy(false); }
  }

  return (
    <div className="apps">
      <section className="block-sec">
        <div className="sec-head">
          <div>
            <div className="eyebrow">Feature flags</div>
            <h2 className="h-xl">Which switches must stop what?</h2>
          </div>
          <p className="muted small">State is read live from Flagsmith. The policy is what Jetvo holds every registered guard to: data older than the staleness
            limit is not evidence, and services listed as expected are UNKNOWN until they register.</p>
        </div>
        <table className="history">
          <thead><tr><th>Flag</th><th>Flagsmith now</th><th>Must stop</th><th>Keeps working</th><th>Expected services</th><th>Staleness limit</th><th>Source</th><th /></tr></thead>
          <tbody>
            {Object.entries(flags ?? {}).map(([name, p]) => (
              <tr key={name}>
                <td className="mono">{name}</td>
                <td className="mono">{onOff(status?.flags[name])}</td>
                <td className="small">{p.protected_operations.map((o) => <code key={o}>{o}</code>)}</td>
                <td className="small">{p.allowed_operations.map((o) => <code key={o}>{o}</code>) }</td>
                <td className="small">{p.services?.join(", ") || <span className="muted">any that register</span>}</td>
                <td className="mono small">{(p.max_staleness_ms / 1000).toFixed(0)} s</td>
                <td className="small muted">{p.source}</td>
                <td className="nowrap">{admin && p.editable && <>
                  <button className="btn btn--quiet" onClick={() => edit(name, p)}>Edit</button>
                  <button className="btn btn--quiet" onClick={() => { if (confirm(`Stop verifying ${name}? Its receipts stay on the chain.`)) api.deleteFlag(name).then(onChanged).catch((x) => setErr(String(x))); }}>Remove</button>
                </>}</td>
              </tr>
            ))}
            {flags && Object.keys(flags).length === 0 && <tr><td colSpan={8} className="muted">No kill-switch flag yet.</td></tr>}
          </tbody>
        </table>
      </section>

      {admin && (
        <section className="block-sec">
          <div className="sec-head">
            <h3>{f.name && flags?.[f.name] ? `Edit ${f.name}` : "Add a kill-switch flag"}</h3>
            <p className="muted small">{isDefault ? "Flags from jetvo.yaml are read-only here; flags you add are stored in the workspace." : "The feature must already exist in the connected Flagsmith project. Jetvo checks before saving and never creates or changes features."}</p>
          </div>
          <form className="panel form-grid" onSubmit={save}>
            <label className="field"><span className="eyebrow">Flagsmith feature name</span><input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required pattern="[A-Za-z0-9._\-]+" /></label>
            <label className="field"><span className="eyebrow">Must stop (operations, comma separated)</span><input value={f.protect} onChange={(e) => setF({ ...f, protect: e.target.value })} required placeholder="placeOrder, capturePayment" /></label>
            <label className="field"><span className="eyebrow">Should keep working</span><input value={f.allow} onChange={(e) => setF({ ...f, allow: e.target.value })} placeholder="listOrders" /></label>
            <label className="field"><span className="eyebrow">Expected services (optional)</span><input value={f.services} onChange={(e) => setF({ ...f, services: e.target.value })} placeholder="shop-node, billing" /></label>
            <label className="field"><span className="eyebrow">Staleness limit (ms)</span><input type="number" min={1000} value={f.staleness} onChange={(e) => setF({ ...f, staleness: e.target.value })} /></label>
            <label className="field"><span className="eyebrow">Propagation budget (ms)</span><input type="number" min={500} value={f.budget} onChange={(e) => setF({ ...f, budget: e.target.value })} /></label>
            <div className="form-actions">
              <button className="btn btn--primary" disabled={busy || !f.name.trim() || !f.protect.trim()}>{busy ? "Checking Flagsmith…" : "Save policy"}</button>
              {f.name && <button type="button" className="btn btn--quiet" onClick={() => setF(blank)}>Clear</button>}
            </div>
            {err && <p className="error" role="alert">{err}</p>}
          </form>
        </section>
      )}
    </div>
  );
}
