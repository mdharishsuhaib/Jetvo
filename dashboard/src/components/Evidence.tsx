import { useEffect, useState } from "react";
import { api, getWorkspace, type ChainReport, type Receipt, type SweepSummary } from "../api";
import ReceiptPaper from "./ReceiptPaper";
import { Glyph } from "./ui";

/** Evidence receipts: every sealed verification, filterable, downloadable, and the whole chain checkable. */
export default function Evidence({ flags }: { flags: string[] }) {
  const [flag, setFlag] = useState("");
  const [verdict, setVerdict] = useState("");
  const [rows, setRows] = useState<SweepSummary[] | null>(null);
  const [sel, setSel] = useState<Receipt | null>(null);
  const [chain, setChain] = useState<ChainReport | "checking" | null>(null);
  const [err, setErr] = useState("");

  const load = (before?: number) =>
    api.sweepsFiltered({ flag, verdict, before, limit: 50 })
      .then((r) => setRows((prev) => (before ? [...(prev ?? []), ...r] : r))).catch((e) => setErr(String(e)));
  useEffect(() => { setRows(null); load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [flag, verdict]);

  return (
    <div className="apps">
      <section className="block-sec">
        <div className="sec-head">
          <div>
            <div className="eyebrow">Evidence receipts</div>
            <h2 className="h-xl">What exactly did Jetvo observe, and when?</h2>
          </div>
          <p className="muted small">Each receipt is sealed with SHA-256 (and HMAC when <code>JETVO_RECEIPT_KEY</code> is set) and links to the previous one in
            this workspace. Download any receipt and check it offline with <code>jetvo receipt file.json</code>.</p>
        </div>
        <div className="toolbar">
          <select value={flag} onChange={(e) => setFlag(e.target.value)} aria-label="Flag"><option value="">all flags</option>{flags.map((f) => <option key={f}>{f}</option>)}</select>
          <select value={verdict} onChange={(e) => setVerdict(e.target.value)} aria-label="Verdict"><option value="">all verdicts</option><option>VERIFIED</option><option>FAILED</option><option>UNKNOWN</option></select>
          <button className="btn btn--quiet" onClick={() => { setChain("checking"); api.chainCheck().then(setChain).catch((e) => { setErr(String(e)); setChain(null); }); }}>
            {chain === "checking" ? "Checking the chain…" : "Verify the whole chain"}</button>
          {chain && chain !== "checking" && (
            <span className={`small mono ${chain.valid ? (chain.linear ? "s-VERIFIED" : "s-UNKNOWN") : "s-FAILED"}`} role="status">
              {chain.checked} receipts · {chain.tampered.length} tampered · {chain.dangling.length} missing links · {chain.forks.length} fork(s)
              {chain.forks.length > 0 && " (concurrent sealing before schema v4; each receipt intact)"}
            </span>
          )}
        </div>
        {err && <p className="error">{err}</p>}
        <div className="evidence-grid">
          <table className="history">
            <thead><tr><th>Sealed</th><th>Flag</th><th>Verdict</th><th>Guards</th><th>Why it was sealed</th><th>sha-256</th></tr></thead>
            <tbody>
              {(rows ?? []).map((s) => (
                <tr key={s.id} className={sel?.id === s.id ? "row-sel" : ""} onClick={() => api.sweep(s.id).then(setSel)} style={{ cursor: "pointer" }}>
                  <td className="small">{new Date(s.created_at).toLocaleString()}</td>
                  <td className="mono small">{s.flag}</td>
                  <td><span className={`s-${s.verdict} mono small inline-status`}><Glyph status={s.verdict} size={12} /> {s.verdict}</span></td>
                  <td className="mono small">{s.summary ? `${s.summary.verified}/${s.summary.guards}` : "—"}</td>
                  <td className="small muted">{s.incident_id ? `incident ${s.incident_id.slice(4)}` : s.note ?? "manual sweep"}</td>
                  <td className="mono small">{s.sha256.slice(0, 12)}</td>
                </tr>
              ))}
              {rows && rows.length === 0 && <tr><td colSpan={6} className="muted">No receipt matches.</td></tr>}
            </tbody>
          </table>
          <div>
            <ReceiptPaper receipt={sel} />
            {sel && <a className="btn btn--quiet" href={`/api/sweeps/${sel.id}/receipt.json?ws=${encodeURIComponent(getWorkspace())}`}>Download JSON</a>}
          </div>
        </div>
        {rows && rows.length >= 50 && <button className="btn btn--quiet" onClick={() => load(rows[rows.length - 1].created_at)}>Older receipts</button>}
      </section>
    </div>
  );
}
