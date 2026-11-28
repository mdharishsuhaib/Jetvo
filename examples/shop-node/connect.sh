#!/usr/bin/env bash
# Connect Lumen Tickets to a running Jetvo, the way an operator connects any existing application:
#   1. create an application credential for service "shop-node" through Jetvo's authenticated API
#   2. take the Flagsmith environment key (here from the local Jetvo stack; normally copied from
#      Flagsmith -> Environment settings -> SDK keys)
#   3. write ./.env for this app (never committed)
# Usage: ./connect.sh [JETVO_URL] [SERVICE]
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
jetvo="${1:-http://localhost:7070}"
service="${2:-shop-node}"

token="${JETVO_ADMIN_TOKEN:-$(grep -E '^JETVO_ADMIN_TOKEN=' "$root/.env" | head -1 | cut -d= -f2-)}"
[ -n "$token" ] || { echo "JETVO_ADMIN_TOKEN not found: run scripts/init-env.sh in the Jetvo folder first"; exit 1; }
[ -f "$here/.env" ] && { echo ".env already exists for this app; delete it to reconnect with a new credential."; exit 0; }

cred="$(curl -fsS -X POST "$jetvo/api/credentials" -H "Authorization: Bearer $token" -H 'content-type: application/json' \
  -d "{\"service\":\"$service\",\"label\":\"Lumen Tickets (examples/shop-node)\"}")"
app_token="$(printf '%s' "$cred" | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')"
env_key="$(cd "$root" && docker compose exec -T jetvo cat /state/flagsmith.json | python3 -c 'import sys,json;print(json.load(sys.stdin)["environment_key"])')"

umask 077
cat > "$here/.env" <<EOF
# Written by connect.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ). Secrets: do not commit.
JETVO_SERVICE=$service
JETVO_APP_TOKEN=$app_token
FLAGSMITH_ENVIRONMENT_KEY=$env_key
EOF
echo "created a credential for service '$service' and wrote $here/.env"
echo "next: (cd $here && docker compose up -d --build)"
