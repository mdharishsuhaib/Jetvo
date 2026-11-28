import { useEffect, useState } from "react";
import { api, type Incident, type Instance, type Receipt, type SweepSummary, type VStatus } from "../api";
import ProbeMap from "./ProbeMap";
import ReceiptPaper from "./ReceiptPaper";
import Ledger from "./Ledger";
import { Glyph, HoldButton, fmtAge } from "./ui";
import SplitFlapText from "./reactbits/SplitFlapText/SplitFlapText";

const VCOL: Record<VStatus | "none", string> = { VERIFIED: "#3ddc97", FAILED: "#ff5a36", UNKNOWN: "#f5b83d", none: "#6e7873" };

const HEAD: Record<VStatus, string> = {
  VERIFIED: "All registered guards blocked.",
  FAILED: "Kill switch not fully enforced.",
  UNKNOWN: "Not enough evidence to say.",
};

interface Props {
  flag: string;
  flagsmithOn: boolean | null | undefined;
  sweeps: SweepSummary[] | null;
  registry: Instance[] | null;
  incident: Incident | null;
}

type Stage = 0 | 1 | 2 | 3;

export default function VerifyPanel({ flag, flagsmithOn, sweeps, registry, incident }: Props) {
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const mine = (sweeps ?? []).filter((s) => s.flag === flag);
  const latestId = mine[0]?.id;
  const showId = pinned ?? latestId;

  useEffect(() => {
    if (showId && showId !== receipt?.id) api.sweep(showId).then(setReceipt).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showId]);
  useEffect(() => { setPinned(null); }, [latestId]);

  const running = incident?.status === "running";
  const probing = running || busy === "sweep" || busy.startsWith("resync");
  // The latest receipt describes the world at the time it was taken. If Flagsmith's state has since
  // changed, it is no longer the current answer: say so instead of showing an old VERIFIED.
  const stale = !pinned && !!receipt && flagsmithOn != null && receipt.requested.enabled !== flagsmithOn;
  const v = receipt?.verdict;

  async function act(label: string, fn: () => Promise<unknown>) {
    setErr(""); setBusy(label);
    try { await fn(); } catch (e) { setErr(String(e).replace(/^Error: /, "")); } finally { setBusy(""); }
  }

  const stage: Stage = flagsmithOn !== false ? 0 : running ? 1 : v === "VERIFIED" ? 3 : 2;
  const risks = receipt && receipt.requested.enabled === false ? receipt.guards.filter((g) => g.status !== "VERIFIED") : [];
  const guardsN = (registry ?? []).filter((i) => i.guards.some((g) => g.flag === flag)).length;

  return (
    <div className={`console ${v ? `is-${v}` : ""} ${probing ? "is-probing" : ""}`}>
      {/* ---- 1. the incident line: where am I, what next ---- */}
      <section className="rail" aria-label="Incident progress">
        {["Kill switch", "Probe guards", "Fix the gaps", "Evidence"].map((label, i) => (
          <div key={label} className={`rail-step ${i < stage ? "done" : i === stage ? "now" : ""}`}>
            <span className="rail-n mono">{String(i + 1).padStart(2, "0")}</span>
            <span>{label}</span>
          </div>
        ))}
      </section>

      {/* ---- 2. the verdict: the answer, large, with its reason ---- */}
      <section className="verdict" aria-live="polite">
        <div className="verdict-main">
          <div className="eyebrow">
            {receipt ? <>Sweep {receipt.id.slice(4)} · {new Date(receipt.created_at).toLocaleTimeString()}{receipt.note?.startsWith("watch:") && <> · recorded by the 24/7 watch</>}{pinned && <> · <button className="linkish" onClick={() => setPinned(null)}>back to latest</button></>}</> : "No sweep yet"}
          </div>
          {stale && (
            <div className="stale-note" role="status">
              <Glyph status="UNKNOWN" size={14} />
              Out of date: Flagsmith is now {flagsmithOn ? "ON" : "OFF"}, this sweep saw {receipt!.requested.enabled ? "ON" : "OFF"}.
            </div>
          )}
          {/* React Bits SplitFlapText: the board flips from the previous verdict to the new one, like a departure board.
              The tiles are decorative; screen readers get the plain word. */}
          <h2 className={`verdict-word ${v ? `s-${v}` : ""} ${stale ? "is-stale" : ""}`}>
            <SplitFlapText
              text={probing && !receipt ? "PROBING" : v ?? "NO PROOF"}
              padTo={8}
              align="left"
              charset="ABCDEFGHIJKLMNOPQRSTUVWXYZ"
              flipDuration={0.07}
              stagger={0.045}
              flipsPerChar={5}
              tileColor="#121513"
              textColor={VCOL[v ?? "none"]}
              tileRadius={3}
              gap="0.06em"
              fontSize="clamp(44px, 8.4vw, 118px)"
              depth={0.8}
              glare={0.25}
              order="left"
            />
          </h2>
          <p className="verdict-line">
            {stale ? "Run a new sweep to get the current answer." : v ? HEAD[v] : "Jetvo hasn't asked any guard yet. Silence is not evidence."}
            {receipt && !stale && <span className="muted"> {receipt.headline.replace(HEAD[receipt.verdict].replace(".", ""), "").replace(/^[:.\s]+/, "")}</span>}
          </p>
          {receipt && (
            <div className="tally" role="list">
              {(["verified", "failed", "unknown"] as const).map((k) => (
                <div key={k} role="listitem" className={`tally-cell s-${k.toUpperCase()}`}>
                  <Glyph status={k.toUpperCase() as VStatus} size={14} />
                  <strong>{receipt.summary[k]}</strong><span>{k}</span>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="verdict-act">
          {flagsmithOn !== false ? (
            <>
              <HoldButton
                label="Hold to activate kill switch"
                doneLabel={`Killing ${flag}…`}
                disabled={running || !!busy || flagsmithOn == null}
                onConfirm={() => act("kill", () => api.killAndVerify(flag))}
              />
              <p className="small muted">Switches <code>{flag}</code> OFF through the Flagsmith Admin API, then probes all {guardsN} registered guards every second until they all deny.</p>
            </>
          ) : (
            <>
              <button className="btn btn--primary" disabled={running || !!busy} onClick={() => act("sweep", () => api.sweepNow(flag))}>
                {busy === "sweep" ? "Probing guards…" : running ? "Incident sweeping…" : "Run a verification sweep"}
              </button>
              <p className="small muted">Flag is OFF in Flagsmith. A sweep asks every registered guard whether it would run the operation now. Nothing is executed.</p>
            </>
          )}
          {incident?.incident_id && (
            <div className="incident mono small">
              <span>{incident.incident_id}</span>
              <span className="beads" aria-label={`${incident.sweeps.length} sweeps`}>
                {incident.sweeps.slice(-24).map((s) => <i key={s.id} className={`bead s-${s.verdict}`} />)}
              </span>
              {incident.status === "done" && (
                <span>{incident.verdict === "VERIFIED" && incident.time_to_verified_ms != null
                  ? `verified ${fmtAge(incident.time_to_verified_ms)} after kill`
                  : `stopped at ${incident.verdict}`}</span>
              )}
            </div>
          )}
          {err && <p className="error" role="alert">{err}</p>}
        </div>
      </section>

      {/* ---- 3. the probe map: who answered what ---- */}
      <section className="block-sec">
        <div className="sec-head">
          <h3>Every registered guard, asked directly</h3>
          <p className="muted small">Dry-run probes go through each guard's real decision path. The protected handler never runs.</p>
        </div>
        <ProbeMap
          receipt={receipt} registry={registry} flag={flag} requestedOn={receipt ? receipt.requested.enabled : flagsmithOn}
          probing={probing} busy={busy}
          onResync={(id) => act(`resync-${id}`, async () => { await api.resync(id); await api.sweepNow(flag); })}
        />
        {risks.length > 0 && (
          <div className="risks" role="list" aria-label="Open risks">
            {risks.map((g) => (
              <div key={`${g.instance_id}-${g.guard}`} role="listitem" className={`risk s-${g.status}`}>
                <Glyph status={g.status} size={14} />
                <strong>{g.service}</strong><span className="muted">{g.reason}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* ---- 4. evidence: receipt + chain ---- */}
      <section className="block-sec evidence">
        <div className="sec-head">
          <h3>Evidence that holds up later</h3>
          <p className="muted small">Each sweep prints a sealed receipt, linked by sha-256 to the one before it. Change one byte and the check fails.</p>
        </div>
        <div className="evidence-grid">
          <ReceiptPaper receipt={receipt} />
          <div className="chain">
            <div className="eyebrow">Audit chain · {mine.length} sweeps</div>
            <Ledger sweeps={mine} selected={receipt?.id ?? null} onSelect={(id) => setPinned(id)} />
            <div className="cli">
              <div className="cli-head">
                <span className="eyebrow">Same proof, from CI or a terminal</span>
                <span className="cli-codes mono small"><b className="s-VERIFIED">0</b> verified <b className="s-FAILED">1</b> failed <b className="s-UNKNOWN">2</b> unknown</span>
              </div>
              <pre className="mono"><span className="cli-p">$</span> jetvo verify --flag {flag} --kill --wait 30 --out receipt.json{"\n"}<span className="cli-p">$</span> jetvo receipt receipt.json</pre>
              <p className="small muted">The exit code is the verdict, so a pipeline can block a deploy until the kill switch is proven.</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
