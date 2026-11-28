# Restore Jetvo's PostgreSQL database from a backup made by the `backup` service (deploy/compose.prod.yml).
# Windows twin of restore.sh (same steps):   .\deploy\restore.ps1 deploy\backups\jetvo-20261128T020000Z.sql.gz
# Stops Jetvo, replaces the database contents, starts Jetvo again. Migrations run on start, so an older
# backup is upgraded in place. Verify afterwards: Evidence -> "Verify the whole chain".
# Laptop profile (deploy/compose.laptop.yml): add -Laptop.
param([Parameter(Mandatory = $true)][string]$Backup, [switch]$Laptop)
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$file = if ($Laptop) { "compose.laptop.yml" } else { "compose.prod.yml" }
$dc = @("compose", "-f", (Join-Path $here $file), "--env-file", (Join-Path $here "..\.env"))
if (-not (Test-Path $Backup)) { throw "no such file: $Backup" }
$name = Split-Path $Backup -Leaf

docker @dc stop jetvo
if ($LASTEXITCODE) { throw "could not stop jetvo" }
docker @dc exec -T jetvo-db psql -U jetvo -d postgres -c "drop database if exists jetvo with (force)" -c "create database jetvo owner jetvo"
if ($LASTEXITCODE) { throw "could not recreate the database" }
# the backups folder is mounted in the backup service: decompress + load inside the container (no host gunzip needed)
docker @dc exec -T backup sh -c "gunzip -c /backups/$name | psql -q -h jetvo-db -U jetvo -d jetvo"
if ($LASTEXITCODE) { throw "restore failed" }
docker @dc start jetvo
Write-Host "restored $name; Jetvo restarted. The first receipt of the new watch session records the unmonitored window."
