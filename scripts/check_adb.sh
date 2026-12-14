#!/usr/bin/env bash
# Только на одноразовом runner. Том с ключом удаляем лишь у этого запуска.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
project="adb-ci-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
files=(-f homeassistant/adb/compose.yaml)
compose() { docker compose -p "$project" "${files[@]}" "$@"; }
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
# Включаем дополнительный профиль только после проверки пассивного режима.
# Клиент проверяет канал связи и не посылает команды на приставку.
export GX1_HOST=192.168.10.30
files+=(-f homeassistant/adb/gx1.yaml)
test ! -e homeassistant/config/.gx1
sudo install -d -o 65532 -g 65532 -m 0700 homeassistant/config/.gx1
compose config --quiet
check
[[ "$(key_hash)" == "$before" ]]
compose exec -T adb-server python -IB /probe.py --bridge --empty
compose exec -T adb-server python -IB -c '
import json, socket
with socket.socket(socket.AF_UNIX) as s:
    s.connect("/run/gx1/control.sock")
    s.sendall(b"invalid\n")
    assert json.loads(s.recv(512)) == {"result": "invalid"}
'
# Тот же путь /config и те же права клиента, что в контейнере HA.
image=$(docker compose -f homeassistant/compose.yaml --env-file homeassistant/.env.example config --images homeassistant)
docker run --rm --network none --entrypoint python3 -v "$PWD/homeassistant/config:/config:ro" \
    "$image" -IB /config/bin/gx1.py status | python3 -c '
import json, sys
reply = json.load(sys.stdin)
assert reply == {"status": "ready", "action": "none", "result": "none"}, reply
'
compose exec -T adb-server python -IB /probe.py --empty
