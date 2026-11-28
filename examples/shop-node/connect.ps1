# Connect Lumen Tickets to a running Jetvo, the way an operator connects any existing application:
#   1. create an application credential for service "shop-node" through Jetvo's authenticated API
#   2. take the Flagsmith environment key (here from the local Jetvo stack; normally copied from
#      Flagsmith -> Environment settings -> SDK keys)
#   3. write ./.env for this app (never committed)
# Usage: .\connect.ps1 [-JetvoUrl http://localhost:7070] [-Service shop-node]
param([string]$JetvoUrl = "http://localhost:7070", [string]$Service = "shop-node")
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$root = Resolve-Path (Join-Path $here "..\..")
$envOut = Join-Path $here ".env"

$adminToken = $env:JETVO_ADMIN_TOKEN
if (-not $adminToken) {
    $line = Get-Content (Join-Path $root ".env") | Where-Object { $_ -match '^JETVO_ADMIN_TOKEN=' } | Select-Object -First 1
    if (-not $line) { throw "JETVO_ADMIN_TOKEN not found: run scripts\init-env.ps1 in the Jetvo folder first" }
    $adminToken = $line.Substring("JETVO_ADMIN_TOKEN=".Length)
}

if (Test-Path $envOut) {
    Write-Host ".env already exists for this app; delete it to reconnect with a new credential."
    return
}

$cred = Invoke-RestMethod -Method Post -Uri "$JetvoUrl/api/credentials" -ContentType "application/json" `
    -Headers @{ Authorization = "Bearer $adminToken" } `
    -Body (@{ service = $Service; label = "Lumen Tickets (examples/shop-node)" } | ConvertTo-Json)

Push-Location $root
try { $state = docker compose exec -T jetvo cat /state/flagsmith.json | ConvertFrom-Json } finally { Pop-Location }
if (-not $state.environment_key) { throw "could not read the Flagsmith environment key from the Jetvo stack" }

$lines = @(
    "# Written by connect.ps1 on $((Get-Date).ToUniversalTime().ToString('s'))Z. Secrets: do not commit.",
    "JETVO_SERVICE=$Service",
    "JETVO_APP_TOKEN=$($cred.token)",
    "FLAGSMITH_ENVIRONMENT_KEY=$($state.environment_key)"
)
[IO.File]::WriteAllLines($envOut, $lines)
Write-Host "created credential $($cred.id) for service '$Service' and wrote $envOut"
Write-Host "next: docker compose up -d --build   (in $here)"
