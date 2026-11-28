# Jetvo demo video script (2:30)

Most of the video is the working tool. The signature moment is the Background Processor being stale, Jetvo
catching it, and the resync turning it VERIFIED. Don't spend time on the animations; show the evidence.

## Before recording

1. `./scripts/init-env.sh` (Windows: `.\scripts\init-env.ps1`), then `docker compose up -d --build --wait`.
2. Make sure the demo services run the **buggy** code (`USE_JETVO_GUARD` unset or `false`), so the Background
   Processor uses the SDK's default 60 s local-evaluation refresh.
3. In Flagsmith (:8000), set `payments_v2` **ON**, then wait **at least 70 s** so the Background Processor has
   cached ON. If you rehearse, repeat this step before every take.
4. Open side by side: Jetvo (:7070), Flagsmith (:8000), and a terminal in the repo.

Don't send requests to the services to make the shot look busy. The verdicts in this video come from Jetvo's
dry-run probes, which execute nothing and create no records. If a real person uses an app during the recording,
its counters show that; otherwise they correctly stay at zero.

## Script

| Time | On screen | Say |
|---|---|---|
| 0:00–0:15 | Title card, then the Flagsmith flag page | "A feature flag says OFF. But does that mean every running service has actually stopped executing the protected functionality? Stale configuration and disconnected services can keep dangerous operations running after an emergency shutdown." |
| 0:15–0:35 | Flagsmith: `payments_v2` ON. Jetvo: three registered guards (Payment API, Refund Worker, Background Processor), each heartbeating | "Jetvo is an open-source, self-hosted Flagsmith verification toolkit. Each service registers its guard with Jetvo. Here are three, all reading the same Flagsmith flag." |
| 0:35–1:10 | Jetvo: press and hold **Hold to activate kill switch**. Sweeps run every second. Two guards turn VERIFIED; Background Processor stays **FAILED**: observed flag ON, data ~40 s old | "Jetvo switches the flag off through the Flagsmith Admin API, then sends every guard a dry-run probe. The probe runs the guard's real decision path, but never runs the payment. Flagsmith says OFF, but the background processor would still capture payments. Verdict: FAILED." |
| 1:10–1:45 | Click **Resync and re-probe** on the Background Processor. It turns **VERIFIED**; the guard card reads "Protected · proven: received the OFF" | "One click forces that worker to refresh from Flagsmith. Jetvo probes it again with a fresh nonce: it now denies, on fresh data showing OFF. That's proof, not just a dashboard setting." |
| 1:45–2:10 | Terminal: `jetvo verify --flag payments_v2 --out r.json; echo $?` → VERIFIED, exit 0. `jetvo receipt r.json` → VALID. Edit the verdict in `r.json`, run again → TAMPERED. Dashboard: receipt and audit chain | "The same check runs from the CLI and in CI: the exit code is the verdict. Every sweep is a sealed receipt, hash-linked to the one before it. Edit one byte and the check fails." |
| 2:10–2:30 | `docker compose stop background-processor` → sweep → **UNKNOWN**. Then the README quick start and the GitHub Actions run | "If a service goes silent, Jetvo says UNKNOWN, never safe. The watch keeps checking while Jetvo runs, it's one `docker compose up`, and it works with your self-hosted Flagsmith. Don't just switch it off. Prove it's off." |

## Accuracy notes (keep the narration honest)

- **Receipts** are tamper-evident and hash-linked. Don't say "immutable" or "cryptographically proven".
- **The watch** monitors continuously while the Jetvo host is running, not through sleep or shutdown.
- **Payments** are real stored HTTP requests in the demo services. No payment provider is called; no money moves.
- **Scope**: Jetvo verifies registered, instrumented guards only.
- **Fail-closed is not proof**: a guard that denies because Flagsmith is unreachable shows UNKNOWN with
  "Protected by fail-closed · not proven it received the OFF". If you stop Flagsmith on camera, say that.
