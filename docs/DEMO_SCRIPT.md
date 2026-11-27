# Jetvo demo video script (about 2 minutes)

Before recording: `docker compose up -d --build`, wait about 90 s (the background processor must have seen
`payments_v2 = ON`). Open the Jetvo dashboard (:7070) and the Flagsmith dashboard (:8000) side by side.
If you rehearsed, re-enable the flag in Flagsmith and wait 60 s again.

**0:00–0:15 · The problem**
"During an incident you switch a feature off in Flagsmith. The dashboard says OFF. But did every service actually
stop? A cached worker, a disconnected instance or a missing guard can keep running it. Jetvo checks."

**0:15–0:35 · Working application**
Flagsmith UI: `payments_v2` is ON. Jetvo: guard registry with Payment API, Refund Worker and Background Processor,
all heartbeating. Click **Run verification sweep**: FAILED, "flag still ON". "Every guard would currently allow it."

**0:35–1:05 · Emergency shutdown**
Click **Activate kill switch + verify**. Jetvo flips the flag OFF through the Flagsmith Admin API and sweeps every
second. Payment API and Refund Worker turn VERIFIED. Background Processor stays **ALLOWED**, observed flag **ON**,
data 40 s old → **FAILED: Kill switch not fully enforced**.
"The dashboard says OFF. Jetvo proves one execution point would still capture payments."

**1:05–1:35 · Actual verification**
Click **resync** on the Background Processor row. It refreshes from Flagsmith, the guard denies the probe →
**VERIFIED: All registered guards blocked**.
Then `docker compose stop background-processor` → sweep → **UNKNOWN**. "Silence is not safety. An offline
service is never counted as stopped."

**1:35–1:50 · Evidence**
Evidence timeline: FAILED → VERIFIED → UNKNOWN, each with a sha256. **Download receipt**, show the JSON
(requested vs observed state, nonce, data age, scope). Terminal: `jetvo receipt` VALID, edit the verdict → TAMPERED.

**1:50–2:05 · Reusability**
Show the 10-line guard integration from the README, `jetvo verify --kill` exit codes, the GitHub Actions workflow
and `docker compose up`. "Self-hosted Flagsmith, open source, one command. Don't just switch it off. Prove it's off."
