#!/usr/bin/env bash
# Puts Tomato Live on a fresh Ubuntu 24.04 server, or updates it after `git pull`:
#
#   sudo deploy/setup.sh your-name.duckdns.org
#
# The first run asks for the email account and AI key, and makes every other secret itself.
# They stay in .env on this server.
set -euo pipefail
cd "$(dirname "$0")/.."

SITE=${1:-$(sed -n 's/^SITE_ADDRESS=//p' .env 2>/dev/null || true)}
[[ $SITE =~ ^[a-z0-9.-]+\.[a-z]+$ ]] || { echo "Usage: sudo deploy/setup.sh your-name.duckdns.org"; exit 1; }
[[ $EUID -eq 0 ]] || { echo "Run this with sudo"; exit 1; }

if ! docker compose version >/dev/null 2>&1; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -yq docker.io docker-compose-v2
fi
if [[ ! -e /etc/docker/daemon.json ]]; then
  # Otherwise logs grow until the disk is full.
  echo '{"log-driver": "json-file", "log-opts": {"max-size": "20m", "max-file": "3"}}' > /etc/docker/daemon.json
  systemctl restart docker
fi

if [[ ! -e .env ]]; then
  read -rp "Gmail address that sends the sign-in codes: " mail
  read -rsp "Its app password (not shown): " mail_password; echo
  read -rsp "Gemini API key (not shown; empty for answers without AI): " ai_key; echo
  mail_password=${mail_password// /}
  db_password=$(openssl rand -hex 24)
  umask 077
  cp .env.example .env.new
  put() { # Values travel through the environment, so they never show up in the process list.
    NAME=$1 VALUE=$2 python3 - <<'PY'
import os, re
name, value = os.environ["NAME"], os.environ["VALUE"]
text = open(".env.new").read()
text, found = re.subn(rf"^{name}=.*$", lambda _: f"{name}={value}", text, flags=re.M)
open(".env.new", "w").write(text if found else f"{text}{name}={value}\n")
PY
  }
  put APP_ENV evaluation
  put ENABLE_EVAL_ENDPOINTS true
  put ENABLE_TEST_LOGINS true
  put POSTGRES_PASSWORD "$db_password"
  put DATABASE_URL "postgresql://tomato:$db_password@postgres:5432/tomato_live"
  put JWT_SECRET_KEY "$(openssl rand -hex 32)"
  put DATA_ENCRYPTION_KEY "$(openssl rand -hex 32)"
  put EMAIL_FROM "Tomato Live <$mail>"
  put SMTP_HOST smtp.gmail.com
  put SMTP_PORT 587
  put SMTP_STARTTLS true
  put SMTP_USERNAME "$mail"
  put SMTP_PASSWORD "$mail_password"
  if [[ -n $ai_key ]]; then
    put AI_PROVIDER gemini
    put AI_API_KEY "$ai_key"
  fi
  put COMPOSE_FILE docker-compose.yml:docker-compose.server.yml
  mv .env.new .env
fi
# API processes: all but two cores, and no more than the database has connections for.
api=$(($(nproc) - 2)); api=$((api < 2 ? 2 : api > 6 ? 6 : api))
sed -i '/^SITE_ADDRESS=/d; /^PUBLIC_URL=/d; /^WEB_CONCURRENCY=/d' .env
printf 'SITE_ADDRESS=%s\nPUBLIC_URL=https://%s\nWEB_CONCURRENCY=%s\n' "$SITE" "$SITE" "$api" >> .env

docker compose up -d --build --wait --remove-orphans
docker compose exec -T api python -m app.modules.auth.test_logins
docker image prune -f >/dev/null

mkdir -p backups && chmod 700 backups
cat > /etc/cron.d/tomato-live <<CRON
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
20 21 * * * root cd '$PWD' && deploy/backup.sh >> backups/backup.log 2>&1
7 * * * * root cd '$PWD' && docker compose exec -T api python -m app.modules.auth.test_logins >/dev/null 2>&1
CRON

for _ in {1..30}; do
  if curl -fsS -m 5 "https://$SITE/health/ready" >/dev/null 2>&1; then
    echo "Tomato Live is at https://$SITE"
    exit 0
  fi
  sleep 3
done
echo "The app is running, but https://$SITE does not answer yet. Check that the name points to"
echo "this server and that ports 80 and 443 are open, then see: docker compose logs caddy"
exit 1
