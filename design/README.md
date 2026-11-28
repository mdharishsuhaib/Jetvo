# Jetvo design system: "Evidence Console"

Jetvo is used at the worst moment of someone's week: payments are going wrong and a kill switch has
just been pulled. The interface has to answer one question faster than anything else: **is it really
off, everywhere?** Everything below follows from that.

## Research → decisions

| Finding (who and when) | Design decision |
|---|---|
| The on-call engineer is stressed, scanning rather than reading, and often sharing their screen with an incident channel. | One giant verdict word (148px, condensed Archivo), readable from across a call. One sentence of reason under it. Details below the fold. |
| A dashboard that still says "VERIFIED" after the flag was switched back ON is worse than no dashboard. | **Stale verdicts are struck through** with a dashed-amber "out of date" notice whenever Flagsmith's state differs from the state the receipt measured. |
| Silence (an unreachable service) is the classic false negative: no events looks the same as stopped. | **The lost probe:** a packet sent to an unreachable guard dies on the wire and never comes back. UNKNOWN guards get dashed borders. Silence becomes visible. |
| Destructive action + panic = misclicks. Confirmation dialogs get clicked through on reflex. | **Hold to confirm** (1.2s) on the kill switch. A deliberate physical gesture, keyboard-accessible (hold Space/Enter), no modal. |
| About 1 in 12 men can't reliably tell red from green. | Every state is **colour + shape + word**: VERIFIED is a closed gate, FAILED an open gate, UNKNOWN a dashed ring. |
| Engineers trust what they can re-run. | The receipt shows its SHA-256, the hash it chains to, a **Check integrity** button, and the exact CLI command whose exit code is the verdict. |
| Incidents have a sequence; people lose their place. | A four-step **incident rail** (kill → probe → fix → evidence) always shows the current step. |

## Principles

1. **The answer first.** Verdict → reason → who → proof, in that order, top to bottom.
2. **Motion only where it carries meaning.** Probes travel, echoes return, receipts print, stamps land. No scroll reveals, no parallax, no decorative loops. Everything rests under `prefers-reduced-motion`.
3. **Never colour alone.** Every status has a glyph and a word.
4. **Honest scope.** The page says what it does *not* verify (uninstrumented code paths) in the receipt and footer.

## Tokens

Machine-readable tokens (W3C DTCG, importable into Figma through Tokens Studio) live in
[`tokens.json`](tokens.json); the CSS source is `dashboard/src/styles/tokens.css`.

- **Colour, 60-30-10:** ink ground (60%), graphite panels (30%), signal colours (10%), used only for verdicts and the one destructive action. No violet or gradients.
- **Type:** Archivo Variable (width axis: 62 for the verdict, 80 for the wordmark, 100 for body) and JetBrains Mono for every number, hash and identifier. Body line height 1.5; display 0.86 to 1.1.
- **Space:** 4px base (4, 8, 12, 16, 24, 32, 48, 64). Equal 32px page edges, 1240px content width.
- **Radius:** sharp (2, 4, 6px). This is an instrument, not a toy.
- **Motion:** 150ms in / 120ms out / 90ms press with `cubic-bezier(.2,.8,.2,1)`. Only transform, opacity and clip-path animate.

## Signature components

| Component | File | What it does |
|---|---|---|
| Verdict | `VerifyPanel.tsx` | Condensed verdict word, reason, tally, stale handling |
| Hold-to-confirm | `ui.tsx` → `HoldButton` | Fill grows across 1.2s; release cancels |
| Probe map | `ProbeMap.tsx` | Control plane → wires → guards; packets travel out and back via CSS `offset-path` |
| Printed receipt | `ReceiptPaper.tsx` | Thermal paper feeds out of a slot, stamp lands, integrity check |
| Hash-chain ledger | `Ledger.tsx` | Sweeps as linked blocks; a link breaks if `previous_sha256` doesn't match |

## Checked at

1440, 1024, 768 and 390px wide: no horizontal overflow, 44px minimum tap targets on actions, visible focus ring on every control.
