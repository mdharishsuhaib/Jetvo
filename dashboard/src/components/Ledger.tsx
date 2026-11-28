import { useEffect, useRef } from "react";
import type { SweepSummary } from "../api";
import { Glyph } from "./ui";

/** The audit trail as a hash chain: each block links to the one before it by sha-256. */
export default function Ledger({ sweeps, selected, onSelect }: {
  sweeps: SweepSummary[]; selected: string | null; onSelect: (id: string) => void;
}) {
  const chain = [...sweeps].reverse().slice(-14); // oldest → newest, newest on the right
  const ref = useRef<HTMLOListElement>(null);
  const newest = chain[chain.length - 1]?.id;
  useEffect(() => { ref.current?.scrollTo({ left: ref.current.scrollWidth, behavior: "smooth" }); }, [newest]);

  if (!chain.length) return <p className="muted">No sweeps recorded yet. The first one starts the chain.</p>;

  return (
    <ol className="ledger" ref={ref}>
      {chain.map((s, i) => {
        const prev = chain[i - 1];
        const linked = prev ? s.previous_sha256 === prev.sha256 : true;
        return (
          <li key={s.id} className="ledger-item">
            {i > 0 && (
              <span className={`link ${linked ? "link--ok" : "link--gap"}`} title={linked ? "sha-256 chain intact" : "a sweep outside this view sits between these"} aria-hidden>
                <svg width="34" height="14" viewBox="0 0 34 14"><rect x="1" y="3" width="14" height="8" rx="4" /><rect x="19" y="3" width="14" height="8" rx="4" /><path d="M11 7h12" /></svg>
              </span>
            )}
            <button
              className={`block block--${s.verdict} ${selected === s.id ? "block--sel" : ""}`}
              onClick={() => onSelect(s.id)}
              aria-pressed={selected === s.id}
              aria-label={`Sweep ${s.id}, ${s.verdict}, ${new Date(s.created_at).toLocaleTimeString()}`}
            >
              {s.note === "kill switch activated" && <span className="block-tag">KILL</span>}
              {s.note?.startsWith("watch:") && <span className="block-tag block-tag--watch" title={s.note.slice(7)}>WATCH</span>}
              <span className={`block-v s-${s.verdict}`}><Glyph status={s.verdict} size={14} />{s.verdict}</span>
              <span className="block-t mono">{new Date(s.created_at).toLocaleTimeString()}</span>
              <span className="block-h mono">{s.sha256.slice(0, 8)}</span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}
