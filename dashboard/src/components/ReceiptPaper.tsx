import { useEffect, useState } from "react";
import { api, type Receipt } from "../api";
import { onOff } from "./ui";
import AnimatedContent from "./reactbits/AnimatedContent/AnimatedContent";
import DecryptedText from "./reactbits/DecryptedText/DecryptedText";

/** The evidence receipt, printed. The paper feeds out once per new receipt. */
export default function ReceiptPaper({ receipt }: { receipt: Receipt | null }) {
  const [check, setCheck] = useState<null | "checking" | { valid: boolean }>(null);
  useEffect(() => setCheck(null), [receipt?.id]);

  if (!receipt) {
    return (
      <div className="slot">
        <div className="slot-mouth" />
        <p className="muted small">The receipt prints here after the first verification sweep.</p>
      </div>
    );
  }
  const sha = receipt.integrity.sha256;
  const groups = sha.match(/.{1,8}/g) ?? [];
  const t = new Date(receipt.created_at);

  return (
    <div className="slot">
      <div className="slot-mouth" />
      {/* React Bits AnimatedContent: the paper feeds out of the slot (wipe down) once per new receipt. */}
      <AnimatedContent key={receipt.id} trigger="mount" wipe="down" distance={18} duration={0.7} ease="power2.out" initialOpacity={1}>
      <article className="paper" aria-label={`Evidence receipt ${receipt.id}`}>
        <header className="paper-head">
          <div className="paper-brand">JETVO · EVIDENCE RECEIPT</div>
          <div>{receipt.id}</div>
          <div>{t.toLocaleDateString()} {t.toLocaleTimeString()}</div>
        </header>

        {/* React Bits AnimatedContent: the stamp lands after the paper has fed out. */}
        <AnimatedContent trigger="mount" distance={0} scale={1.7} initialOpacity={0} duration={0.32} delay={0.75} ease="power4.in" rotate={-14}>
          <div className={`stamp stamp--${receipt.verdict}`}>{receipt.verdict}</div>
        </AnimatedContent>

        <dl className="paper-kv">
          <div><dt>flag</dt><dd>{receipt.flag}</dd></div>
          <div><dt>flagsmith requested</dt><dd>{onOff(receipt.requested.enabled)}</dd></div>
          <div><dt>staleness limit</dt><dd>{receipt.policy.max_staleness_ms / 1000}s</dd></div>
          {receipt.incident_id && <div><dt>incident</dt><dd>{receipt.incident_id}</dd></div>}
        </dl>

        <ol className="paper-lines">
          {receipt.guards.map((g) => (
            <li key={`${g.instance_id}-${g.guard}`}>
              <span className="pl-name">{g.service}/{g.guard}</span>
              <span className="pl-dots" aria-hidden />
              <span className="pl-val">{g.decision ? (g.decision === "deny" ? "DENIED" : "ALLOWED") : "NO ANSWER"}</span>
            </li>
          ))}
        </ol>

        <div className="paper-total">
          <span>{receipt.summary.verified} verified · {receipt.summary.failed} failed · {receipt.summary.unknown} unknown</span>
        </div>

        <p className="paper-scope">{receipt.scope}</p>

        <div className="paper-hash">
          <div className="paper-label">sha-256</div>
          <div className="hash-grid">{groups.map((g, i) => (
            <DecryptedText key={i} text={g} animateOn="view" sequential revealDirection="start" speed={28}
              characters="0123456789abcdef" encryptedClassName="hash-enc" />
          ))}</div>
          <div className="paper-label">chained to</div>
          <div className="hash-prev">{receipt.previous_sha256 ? `${receipt.previous_sha256.slice(0, 24)}…` : "genesis (first receipt)"}</div>
        </div>

        <div className="paper-actions">
          <a className="btn btn--paper" href={`/api/sweeps/${receipt.id}/receipt.json`}>Download JSON</a>
          <button
            className="btn btn--paper-quiet"
            onClick={() => { setCheck("checking"); api.check(receipt.id).then((r) => setCheck({ valid: r.valid })).catch(() => setCheck({ valid: false })); }}
          >
            {check === "checking" ? "Recomputing…" : check ? (check.valid ? "Integrity valid ✓" : "Integrity broken ✗") : "Check integrity"}
          </button>
        </div>
      </article>
      </AnimatedContent>
    </div>
  );
}
