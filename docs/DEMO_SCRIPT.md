# Demo video script (about 2.5 minutes)

**0:00 – The problem (20 s)**
Show the Flagsmith dashboard at localhost:8000 with `payments_v2` ON.
"It's 2 AM. Payments v2 is broken. You hit the kill switch. The dashboard says OFF. But did the payments actually stop?"

**0:20 – Setup (20 s)**
Show `docker compose ps`: self-hosted Flagsmith, Postgres, Toxiproxy, checkout, billing, Jetvo.
Show `jetvo.yaml`: protected operations, allowed operations, 8 s budget, unknown state = block.

**0:40 – Drill the buggy code (40 s)**
Jetvo dashboard → Run emergency drill. Narrate as the cards fill in:
- Normal toggle: billing FAILs. Local evaluation polls every 60 s, so it keeps capturing for a minute.
- Control-plane disconnect: checkout FAILs. Fail-open fallback, 23 payments authorised after the kill.
- Point at the live "Services" panel: Flagsmith says OFF, billing still believes ON, capturePayment still 4/s (red).

**1:20 – Diagnosis (20 s)**
Open a failing card: the finding, plus the fix ("Treat unknown flag state as OFF…").

**1:40 – Fix (20 s)**
Show the 10-line `SafeFlagsmith` diff. Run `USE_JETVO_GUARD=true docker compose up -d checkout billing`.

**2:00 – Prove it (25 s)**
Run the drill again. Every scenario is PROVEN; the timeline drops to zero before the budget line.
Open the HTML report.

**2:25 – Reuse (10 s)**
Show the GitHub Action job summary failing or passing the build. "Three lines in your service, one YAML file, one Action."
