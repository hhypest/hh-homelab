#!/usr/bin/env bash
# Запускаем только HH Cinema с временным хранилищем и отдельной сетью.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
cd "$(dirname "$0")/.."
work=$(mktemp -d)
project="cinema-check-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
export PUID="$(id -u)" PGID="$(id -g)" MEDIA_NETWORK="$project"
export COMPOSE_PROFILES=""
mkdir "$work/state"
cp slack/cinema/config.example.json "$work/state/config.json"
cat > "$work/override.yaml" <<EOF
services:
  hh-cinema:
    container_name: $project
    volumes:
      - type: bind
        source: $work/state
        target: /state
networks:
  media:
    internal: true
EOF
compose=(docker compose -p "$project" --env-file media/.env.example -f media/compose.yaml -f "$work/override.yaml")
cleanup() {
  "${compose[@]}" --profile cinema down
  rm -rf -- "$work"
}
trap cleanup EXIT
services=$("${compose[@]}" config --services)
if grep -qx hh-cinema <<< "$services"; then
  echo "HH Cinema включён без профиля" >&2
  exit 1
fi
compose+=(--profile cinema)
"${compose[@]}" up --build --wait --wait-timeout 60 --no-deps hh-cinema
run=("${compose[@]}" exec -T hh-cinema python -B)
"${compose[@]}" exec -T -e TMPDIR=/state hh-cinema python -B - < scripts/check_cinema_bolt.py
"${run[@]}" -c 'import httpx, os
from slack_bolt.adapter.socket_mode import SocketModeHandler
from cinema.database import DATABASE, remember_event
import sqlite3, time
assert os.getuid() != 0
with sqlite3.connect("/state/" + DATABASE) as db:
    assert remember_event(db, "test", int(time.time()) + 600)
    assert db.execute("SELECT updated FROM health").fetchone()[0] > 0'
"${compose[@]}" up --force-recreate --wait --wait-timeout 60 --no-deps hh-cinema
"${run[@]}" -c 'import sqlite3
from cinema.database import DATABASE, remember_event
with sqlite3.connect("/state/" + DATABASE) as db:
    assert not remember_event(db, "test", 0)'
