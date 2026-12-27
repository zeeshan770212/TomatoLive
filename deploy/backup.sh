#!/usr/bin/env bash
# Saves the database to backups/ and keeps the last 14. Runs every night; see deploy/setup.sh.
# To restore:
#   gunzip -c backups/FILE | docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U tomato -d tomato_live
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p backups
file="backups/tomato-live-$(date -u +%Y%m%d-%H%M%S).sql.gz"
docker compose exec -T postgres pg_dump -U tomato --clean --if-exists tomato_live | gzip > "$file.part"
mv "$file.part" "$file"
ls -1t backups/*.sql.gz | tail -n +15 | xargs -r rm --
echo "$(date -u +%FT%TZ) saved $file ($(du -h "$file" | cut -f1))"
