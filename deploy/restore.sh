#!/usr/bin/env sh
# Restore Jetvo's PostgreSQL database from a backup made by the `backup` service (deploy/compose.prod.yml).
#   ./deploy/restore.sh deploy/backups/jetvo-20261128T020000Z.sql.gz
# Stops Jetvo, replaces the database contents, starts Jetvo again. Migrations run on start, so a backup from an
# older Jetvo version is upgraded in place. Verify afterwards: Evidence -> "Verify the whole chain".
set -eu
f="${1:?usage: restore.sh <backup.sql.gz>}"
here="$(cd "$(dirname "$0")" && pwd)"
dc="docker compose -f $here/compose.prod.yml --env-file $here/../.env"
[ -f "$f" ] || { echo "no such file: $f" >&2; exit 1; }
$dc stop jetvo
$dc exec -T jetvo-db psql -U jetvo -d postgres -c "drop database if exists jetvo with (force)" -c "create database jetvo owner jetvo"
gunzip -c "$f" | $dc exec -T jetvo-db psql -q -U jetvo -d jetvo
$dc start jetvo
echo "restored $f; Jetvo restarted. The first receipt of the new watch session records the unmonitored window."
