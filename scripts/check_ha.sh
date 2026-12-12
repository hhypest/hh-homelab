#!/usr/bin/env bash
# Проверяем только базовый профиль текущего коммита, без рабочих данных NAS.
set -euo pipefail

image=$(docker compose -f homeassistant/compose.yaml --env-file homeassistant/.env.example config --images homeassistant)
[[ "$image" =~ ^ghcr.io/home-assistant/home-assistant:[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
    echo 'Не удалось определить стабильный образ Home Assistant из Compose' >&2
    exit 1
}

# Архив из git не содержит локальных secrets.yaml, .storage и профиля HACS.
# /config существует только в этой проверке. Сеть и сокет Docker не нужны.
git archive HEAD:homeassistant/config | docker run --rm -i --network none \
    --tmpfs /config --entrypoint /bin/sh \
    -e HA_NAME=Test -e HA_INTERNAL_URL=http://192.0.2.1:8123 \
    -e DOCKER_PROXY_URL=http://127.0.0.1:2375 "$image" -ec '
    cd /config
    tar -xf -
    test -s configuration.yaml
    test -s profiles/base.yaml
    test ! -e profiles/local.yaml
    cat >secrets.yaml <<EOF
home_latitude: 0.0
home_longitude: 0.0
home_elevation: 0
slack_webhook_url: "http://127.0.0.1:8796/homeassistant/test"
slack_emergency_url: "https://example.invalid/test"
EOF
    exec python3 -m homeassistant --script check_config --fail-on-warnings -c /config
'
