#!/bin/sh
# Requires npm ci in apps/web and Playwright Chromium (or PLAYWRIGHT_EXECUTABLE_PATH).
set -eu
tmp=$(mktemp -d)
cleanup() {
  [ -z "${api:-}" ] || kill "$api" 2>/dev/null || true
  [ -z "${web:-}" ] || kill "$web" 2>/dev/null || true
  [ -z "${db:-}" ] || docker stop "$db" >/dev/null
  rm -rf "$tmp"
}
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$tmp/key" -out "$tmp/cert" -days 1 -subj /CN=localhost 2>/dev/null
db=$(docker run -d --rm -p 127.0.0.1::5432 -e POSTGRES_PASSWORD=fixture -e DB_APP_PASSWORD=fixture \
  -v "$PWD/database:/opt/aa-database:ro" postgres:16-alpine)
for i in $(seq 1 30); do
  if docker exec "$db" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
  sleep 1
done
docker exec -i "$db" psql -X -v ON_ERROR_STOP=1 -U postgres -f /opt/aa-database/schema.sql >/dev/null
docker exec -i -e POSTGRES_USER=postgres -e POSTGRES_DB=postgres "$db" sh < infra/init-db.sh >/dev/null
port=$(docker port "$db" 5432/tcp | cut -d: -f2)
export TEST_DATABASE_URL="postgresql://automation_app:fixture@127.0.0.1:$port/postgres"
VAULT_DIR="$tmp/vault" .venv/bin/python -m tests.acceptance.session_proxy > "$tmp/api.log" 2>&1 &
api=$!
(cd apps/web && API_ORIGIN=http://127.0.0.1:3941 npm run build) > "$tmp/build.log" || { tail -20 "$tmp/build.log"; exit 1; }
cp -R apps/web/.next/static apps/web/.next/standalone/.next/
HOSTNAME=127.0.0.1 PORT=3942 API_ORIGIN=http://127.0.0.1:3941 node apps/web/.next/standalone/server.js > "$tmp/web.log" 2>&1 &
web=$!
for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:3941/healthz >/dev/null 2>&1 && curl -fsS http://127.0.0.1:3942/ >/dev/null 2>&1; then break; fi
  sleep 1
done
kill -0 "$api" && kill -0 "$web" || exit 1
node tests/acceptance/session_proxy.mjs "$tmp/key" "$tmp/cert"
