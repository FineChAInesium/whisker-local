#!/usr/bin/env bash
# ==============================================================================
# whisker-local setup
#
#   ./setup.sh                 ask for your Whisker login, make up the passwords,
#                              start the database, the collector and Grafana
#   ./setup.sh --external-db   the same, but use a MariaDB server you already run
#
# Run it again any time: it keeps your .env and just starts everything.
# To skip a question, set its variable first (WHISKER_EMAIL=... ./setup.sh).
# ==============================================================================
set -euo pipefail
umask 077
cd "$(dirname "$0")"

FILE=docker-compose.yml
[ "${1:-}" = "--external-db" ] && FILE=docker-compose.external-db.yml

command -v docker >/dev/null || { echo "Docker isn't installed: https://docs.docker.com/engine/install/"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker Compose v2 ('docker compose') is needed."; exit 1; }

rnd() { head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24; }
# ask NAME "Question" [default] [secret]: keeps a value that is already set
ask() {
    local value="${!1:-}" reply=""
    if [ -z "$value" ]; then
        if [ "${4:-}" = secret ]; then read -rsp "  $2: " reply; echo
        else read -rp "  $2${3:+ [$3]}: " reply; fi
        value="${reply:-${3:-}}"
    fi
    printf -v "$1" '%s' "$value"
}
# 'single quotes' keep $ and # as they are; a quote inside is written as \'
quote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/\\\\'/g")"; }
zone() {
    cat /etc/timezone 2>/dev/null && return
    readlink /etc/localtime 2>/dev/null | sed -n 's|.*/zoneinfo/||p' | grep . || echo UTC
}

if [ -f .env ]; then
    echo "Using your existing .env."
else
    echo "Your Whisker app login (stored only in .env on this machine):"
    ask WHISKER_EMAIL "Whisker email"
    ask WHISKER_PASSWORD "Whisker password (hidden)" "" secret
    [ -n "$WHISKER_EMAIL" ] && [ -n "$WHISKER_PASSWORD" ] || { echo "Both are needed."; exit 1; }
    ask TZ "Time zone" "$(zone)"
    : "${DISCORD_WEBHOOK_URL=__ask__}"
    if [ "$DISCORD_WEBHOOK_URL" = __ask__ ]; then
        DISCORD_WEBHOOK_URL=""
        echo "Discord alerts are optional: channel settings > Integrations > Webhooks > Copy URL."
        ask DISCORD_WEBHOOK_URL "Discord webhook URL (Enter to skip)"
    fi
    DB_LINES=""
    if [ "$FILE" = docker-compose.external-db.yml ]; then
        echo "Your MariaDB server:"
        ask DB_HOST "Address (not localhost)"
        ask DB_PORT "Port" 3306
        ask DB_ROOT_PASSWORD "Root password, used once to create the database and logins (hidden)" "" secret
        [ -n "$DB_HOST" ] && [ -n "$DB_ROOT_PASSWORD" ] || { echo "Both are needed."; exit 1; }
        DB_LINES="DB_HOST=$(quote "$DB_HOST")
DB_PORT=$DB_PORT"
    fi
    cat > .env <<EOF
# Written by setup.sh. Keep this file private. All settings: see .env.example
WHISKER_EMAIL=$(quote "$WHISKER_EMAIL")
WHISKER_PASSWORD=$(quote "$WHISKER_PASSWORD")
TZ=$TZ
DISCORD_WEBHOOK_URL=$(quote "$DISCORD_WEBHOOK_URL")
URGENT_MENTION=@here
DB_PASSWORD=$(rnd)
GRAFANA_DB_PASSWORD=$(rnd)
GRAFANA_ADMIN_PASSWORD=$(rnd)
DB_ROOT_PASSWORD=$(quote "${DB_ROOT_PASSWORD:-$(rnd)}")
GRAFANA_PORT=${GRAFANA_PORT:-3000}
GRAFANA_ANONYMOUS=false
$DB_LINES
EOF
    chmod 600 .env
    echo "Saved .env."
fi

echo "Starting..."
docker compose -f "$FILE" up -d

echo "Waiting for the first check (loading older history can take a few minutes)..."
result=""
for _ in $(seq 1 120); do
    logs="$(docker compose -f "$FILE" logs --no-log-prefix whisker 2>&1 || true)"
    if grep -q "Visit lengths:" <<<"$logs"; then result=ok; break; fi
    if grep -q "Cycle failed" <<<"$logs"; then result=failed; break; fi
    sleep 5
done

port="$(sed -n 's/^GRAFANA_PORT=//p' .env)"
host="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
case "$result" in
    ok)     echo "It's working:"; grep -E "records fetched|events, status|older events|Inferred" <<<"$logs" | sed 's/^[^A-Z]*INFO whisker-local: //' | sed 's/^/  /' | tail -8 ;;
    failed) echo "The first check failed. The last lines of the log:"; tail -5 <<<"$logs" | sed 's/^/  /'
            echo "It retries every 15 minutes. To change a setting, edit .env and run ./setup.sh again." ;;
    *)      echo "Still starting. Follow it with: docker compose -f $FILE logs -f whisker" ;;
esac
echo
echo "Charts:   http://${host:-localhost}:${port:-3000}   (user: admin)"
echo "Password: grep GRAFANA_ADMIN_PASSWORD .env"
