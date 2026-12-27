#!/bin/sh
# Run from the application root. The normal .env and data volumes stay unchanged.
set -eu
make init
mkdir -p .local
pilot_env=.local/login-demo.env
if [ ! -s "$pilot_env" ]; then
    (umask 077; set -C
    printf 'PILOT_DB_PASSWORD=%s\nPILOT_AUTH_SIGNING_KEY=%s\n' \
        "$(openssl rand -hex 24)" "$(openssl rand -hex 32)" > "$pilot_env")
fi
compose() {
    docker compose --env-file .env --env-file "$pilot_env" \
        -f compose.yaml -f compose.login-demo.yaml "$@"
}
if ! docker image inspect aa-agent:local >/dev/null 2>&1; then
    docker build -f infra/agent.Dockerfile -t aa-agent:local .
fi
make migrate
compose up -d --wait --build
