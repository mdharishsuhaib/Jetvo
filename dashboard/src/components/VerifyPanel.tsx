import { useEffect, useState } from "react";
import { api, type Incident, type Instance, type Receipt, type SweepSummary, type VStatus } from "../api";
import SpotlightCard from "./reactbits/SpotlightCard/SpotlightCard";
import StarBorder from "./reactbits/StarBorder/StarBorder";
import DecryptedText from "./reactbits/DecryptedText/DecryptedText";
import CountUp from "./reactbits/CountUp/CountUp";

const HEAD: Record<VStatus, string> = {
  VERIFIED: "All registered guards blocked",
  FAILED: "Kill switch not fully enforced",
  UNKNOWN: "Insufficient evidence",
};

const fmtAge = (ms: number | null) => (ms === null ? "—" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
const onOff = (v: boolean | null | undefined) => (v === true ? "ON" : v === false ? "OFF" : "—");

interface Props {
  flag: string;
  flagsmithOn: boolean | null | undefined;
  sweeps: SweepSummary[] | null;
  registry: Instance[] | null;
  incident: Incident | null;
}

export default function VerifyPanel({ flag, flagsmithOn, sweeps, registry, incident }: Props) {
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const latestId = sweeps?.find((s) => s.flag === flag)?.id;

  useEffect(() => {
    if (latestId && latestId !== receipt?.id) api.sweep(latestId).then(setReceipt).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [latestId]);

  const running = incident?.status === "running";

  async function act(label: string, fn: () => Promise<unknown>) {
    setErr(""); setBusy(label);
    try { await fn(); } catch (e) { setErr(String(e)); } finally { setBusy(""); }
  }

  const instanceFor = (id: string | null) => registry?.find((i) => i.instance_id === id);
  const v = receipt?.verdict;

  return (
    <section className="verify">
      <div className="verify-grid">
        <SpotlightCard className={`panel verdict-card ${v ? `vc-${v}` : ""}`} spotlightColor="rgba(255,255,255,0.08)">
          <div className="muted small">Kill-switch verification · <code>{flag}</code></div>
          <div className="big-verdict">
            {running ? <DecryptedText text="PROBING" speed={50} maxIterations={12} animateOn="view" /> : v ?? "NO EVIDENCE"}
          </div>
          <div className="verdict-sub">{v ? HEAD[v] : "Run a sweep. Jetvo never assumes silence means safe."}</div>
          {receipt && (
            <>
              <p className="muted small">{receipt.headline}</p>
              <div className="counts">
                <span className="c-ok"><CountUp to={receipt.summary.verified} duration={0.6} /> verified</span>
                <span className="c-bad"><CountUp to={receipt.summary.failed} duration={0.6} /> failed</span>
                <span className="c-unk"><CountUp to={receipt.summary.unknown} duration={0.6} /> unknown</span>
              </div>
              <div className="muted small">
                Flagsmith requested <strong className={receipt.requested.enabled ? "on" : "off"}>{onOff(receipt.requested.enabled)}</strong>
                {" · "}{new Date(receipt.created_at).toLocaleTimeString()}
                {" · "}sha256 <code>{receipt.integrity.sha256.slice(0, 12)}…</code>
              </div>
            </>
          )}
          <div className="actions">
            <StarBorder as="button" className="cta danger" color="#ef4444" duration={4}
              disabled={running || !!busy || flagsmithOn === false}
              onClick={() => act("kill", () => api.killAndVerify(flag))}>
              {running ? "Verifying…" : "Activate kill switch + verify"}
            </StarBorder>
            <button className="ghost" disabled={running || !!busy} onClick={() => act("sweep", () => api.sweepNow(flag))}>
              {busy === "sweep" ? "Probing…" : "Run verification sweep"}
            </button>
            {receipt && <a className="ghost" href={`/api/sweeps/${receipt.id}/receipt.json`}>Download receipt ⤓</a>}
          </div>
          {incident?.incident_id && (
            <div className="incident muted small">
              incident <code>{incident.incident_id}</code> · sweeps{" "}
              {incident.sweeps.map((s) => <span key={s.id} className={`pip pip-v-${s.verdict}`} title={s.verdict} />)}
              {incident.status === "done" && incident.verdict === "VERIFIED" && incident.time_to_verified_ms != null &&
                <> · verified {fmtAge(incident.time_to_verified_ms)} after kill</>}
              {incident.status === "done" && incident.verdict !== "VERIFIED" && <> · ended {incident.verdict}, act on the risks below</>}
              {incident.error && <span className="error"> {incident.error}</span>}
            </div>
          )}
          {err && <p className="error">{err}</p>}
        </SpotlightCard>

        <SpotlightCard className="panel" spotlightColor="rgba(56,189,248,0.15)">
          <h3>Guard registry</h3>
          <p className="muted small">Instances self-register their guards and heartbeat. Registration defines the verification scope.</p>
          {(registry ?? []).map((i) => (
            <div key={i.instance_id} className="reg-row">
              <div>
                <strong>{i.service}</strong> <span className={`dot ${i.heartbeat_stale ? "down" : "up"}`} />
                <div className="muted small mono">{i.instance_id}</div>
                <div className="small">{i.guards.map((g) => <code key={g.name}>{g.name} → {g.flag}</code>)}</div>
              </div>
              <div className="muted small right">heartbeat {fmtAge(i.heartbeat_age_ms)} ago</div>
            </div>
          ))}
          {registry && registry.length === 0 && <p className="muted">No guards registered yet.</p>}
        </SpotlightCard>
      </div>

      {receipt && (
        <SpotlightCard className="panel" spotlightColor="rgba(167,139,250,0.12)">
          <h3>Probe evidence <span className="muted small">· sweep {receipt.id}</span></h3>
          <table className="guards">
            <thead>
              <tr><th>Service</th><th>Guard</th><th>Observed flag</th><th>Probe response</th><th>Data age</th><th>RTT</th><th>Result</th><th /></tr>
            </thead>
            <tbody>
              {receipt.guards.map((g) => {
                const inst = instanceFor(g.instance_id);
                return (
                  <tr key={`${g.instance_id}-${g.guard}`} className={`row-${g.status}`}>
                    <td><strong>{g.service}</strong><div className="muted small mono">{g.source ? `${g.source} eval` : "no evaluation"}</div></td>
                    <td><code>{g.guard}</code></td>
                    <td><strong className={g.observed_flag ? "on" : "off"}>{onOff(g.observed_flag)}</strong></td>
                    <td><span className={`resp resp-${g.decision ?? "none"}`}>{g.decision ? (g.decision === "deny" ? "DENIED" : "ALLOWED") : "NO ANSWER"}</span></td>
                    <td>{fmtAge(g.config_age_ms)}</td>
                    <td>{g.probe_rtt_ms} ms</td>
                    <td><span className={`vbadge vb-${g.status}`}>{g.status}</span><div className="muted small reason">{g.reason}</div></td>
                    <td>
                      {inst && g.status !== "VERIFIED" && (
                        <button className="ghost" disabled={!!busy}
                          onClick={() => act(`resync-${inst.instance_id}`, async () => { await api.resync(inst.instance_id); await api.sweepNow(flag); })}>
                          {busy === `resync-${inst.instance_id}` ? "…" : "resync"}
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p className="muted small scope">Scope: {receipt.scope}</p>
        </SpotlightCard>
      )}

      <SpotlightCard className="panel" spotlightColor="rgba(34,197,94,0.1)">
        <h3>Evidence timeline</h3>
        <table className="history">
          <thead><tr><th>Time</th><th>Incident</th><th>Flagsmith</th><th>Result</th><th>Guards</th><th>sha256</th><th /></tr></thead>
          <tbody>
            {(sweeps ?? []).filter((s) => s.flag === flag).slice(0, 12).map((s) => (
              <tr key={s.id} className={receipt?.id === s.id ? "sel" : ""}>
                <td>{new Date(s.created_at).toLocaleTimeString()}</td>
                <td className="mono small">{s.incident_id ?? "—"}</td>
                <td>{onOff(s.requested?.enabled)}</td>
                <td><span className={`vbadge vb-${s.verdict}`}>{s.verdict}</span></td>
                <td className="small">{s.summary.verified}✓ {s.summary.failed}✗ {s.summary.unknown}?</td>
                <td className="mono small">{s.sha256.slice(0, 10)}…</td>
                <td>
                  <button className="ghost" onClick={() => api.sweep(s.id).then(setReceipt)}>view</button>
                  <a className="ghost" href={`/api/sweeps/${s.id}/receipt.json`}>⤓</a>
                </td>
              </tr>
            ))}
            {sweeps && sweeps.length === 0 && <tr><td colSpan={7} className="muted">No verification sweeps yet.</td></tr>}
          </tbody>
        </table>
      </SpotlightCard>
    </section>
  );
}
