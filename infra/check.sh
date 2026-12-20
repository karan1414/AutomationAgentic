#!/bin/sh
# Disposable PostgreSQL + real browser and agent runtime. No hosted model or GitHub access.
set -eu
database=$(docker run -d --rm -e POSTGRES_PASSWORD=fixture -p 127.0.0.1::5432 postgres:16-alpine)
trap 'docker stop "$database" >/dev/null' EXIT
for i in $(seq 1 30); do
  if docker exec "$database" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
  sleep 1
done
port=$(docker port "$database" 5432/tcp | cut -d: -f2)
export TEST_DATABASE_URL="postgresql://postgres:fixture@127.0.0.1:$port/postgres"
docker exec -i "$database" psql -U postgres -X -v ON_ERROR_STOP=1 < database/schema.sql
docker exec -i "$database" psql -U postgres -X -v ON_ERROR_STOP=1 < database/verify.sql
npm ci --prefix packages/generation --ignore-scripts
export CHECK_MCP=1 CHECK_DOCKER=1 CHECK_IMAGE=1
make check
