#!/usr/bin/env bash
# Только на одноразовом runner. Том с ключом удаляем лишь у этого запуска.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
project="adb-ci-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
compose() { docker compose -p "$project" -f homeassistant/adb/compose.yaml "$@"; }
compose config --quiet
if docker inspect adb-server >/dev/null 2>&1 || docker volume inspect "${project}_keys" >/dev/null 2>&1; then
    echo "Контейнер или том уже существует"
    exit 1
fi
compose build adb-server
trap 'compose down --volumes' EXIT
check() {
    if ! compose up -d --no-build --force-recreate --wait --wait-timeout 80 adb-server; then
        docker inspect --format '{{.State.Status}} {{.State.ExitCode}} {{json .State.Health}}' adb-server
        compose logs --tail 30 adb-server | sed -E 's/[A-Za-z0-9+\/=]{40,}/[hidden]/g'
        return 1
    fi
    compose exec -T adb-server python -IB /probe.py --empty
}
key_hash() {
    compose exec -T adb-server python -IB -c '
import hashlib, pathlib
key = pathlib.Path.home() / ".android/adbkey"
assert key.stat().st_mode & 0o077 == 0 and key.stat().st_size > 0
print(hashlib.sha256(key.read_bytes()).hexdigest())'
}
check
before=$(key_hash)
check
after=$(key_hash)
[[ -n "$before" && "$before" == "$after" ]]
echo "Сервер доступен только локально, список устройств пуст, ключ сохранился"
