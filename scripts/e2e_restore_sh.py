"""Round-trip test of deploy/restore.sh (the Linux script) against the running production profile.

Runs the real script inside a Linux container that has the Docker CLI (docker:27-cli, talking to this host's Docker).
Creates a marker workspace, backs up, deletes the marker, restores with restore.sh, checks the marker is back,
then removes it. Touches only the local production-profile stack.
Usage:  $env:JETVO_DOMAIN="localhost"; .venv\\Scripts\\python scripts\\e2e_restore_sh.py
"""

from __future__ import annotations

import subprocess
import sys
import time
import warnings
from pathlib import Path

import httpx

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
DC = ["docker", "compose", "-f", str(ROOT / "deploy" / "compose.prod.yml"), "--env-file", str(ROOT / ".env")]
env = {k.strip(): v.strip() for k, v in (ln.split("=", 1) for ln in (ROOT / ".env").read_text().splitlines()
                                         if "=" in ln and not ln.startswith("#"))}
s = httpx.Client(base_url="https://localhost", verify=False, timeout=20, headers={"X-Jetvo-CSRF": "1"})
assert s.post("/api/auth/login", json={"user": "admin", "password": env["JETVO_ADMIN_PASSWORD"]}).status_code == 200

ws = s.post("/api/workspaces", json={"name": "Restore Marker"}).json()["id"]
s.headers["X-Jetvo-Workspace"] = ws
s.post("/api/credentials", json={"service": "marker-app", "label": "restore test"})
name = "jetvo-restore-sh-test.sql.gz"
subprocess.run([*DC, "exec", "-T", "backup", "sh", "-c",
                f"pg_dump -h jetvo-db -U jetvo -d jetvo --no-owner | gzip > /backups/{name}"], check=True)
assert s.delete("/api/workspace").status_code == 200
gone = ws not in [w["workspace"] for w in s.get("/api/workspaces").json()]

r = subprocess.run(["docker", "run", "--rm", "-v", "//var/run/docker.sock:/var/run/docker.sock",
                    "-v", f"{ROOT}:/work", "-w", "/work", "-e", "JETVO_DOMAIN=localhost",
                    "docker:27-cli", "sh", "deploy/restore.sh", f"deploy/backups/{name}"],
                   capture_output=True, text=True, timeout=300)
print("restore.sh exit", r.returncode, (r.stdout.strip().splitlines() or [""])[-1], r.stderr[-300:] if r.returncode else "")
for _ in range(60):
    try:
        if httpx.get("https://localhost/api/health", verify=False, timeout=5).status_code == 200:
            break
    except httpx.HTTPError:
        pass
    time.sleep(2)
s.post("/api/auth/login", json={"user": "admin", "password": env["JETVO_ADMIN_PASSWORD"]})
back = ws in [w["workspace"] for w in s.get("/api/workspaces").json()]
creds = [c["service"] for c in s.get("/api/credentials").json()] if back else []
print({"marker_deleted_before_restore": gone, "marker_back_after_restore_sh": back, "its_credentials": creds})
s.delete("/api/workspace")
(ROOT / "deploy" / "backups" / name).unlink(missing_ok=True)
sys.exit(0 if (r.returncode == 0 and gone and back and creds == ["marker-app"]) else 1)
