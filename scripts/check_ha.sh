#!/usr/bin/env bash
# Проверяем базовый профиль и профиль ТВ текущего коммита, без рабочих данных NAS.
set -euo pipefail

image=$(docker compose -f homeassistant/compose.yaml --env-file homeassistant/.env.example config --images homeassistant)
[[ "$image" =~ ^ghcr.io/home-assistant/home-assistant:[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
    echo 'Не удалось определить стабильный образ Home Assistant из Compose' >&2
    exit 1
}

# Архив из git не содержит локальных secrets.yaml, .storage и профиля метрик Docker.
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
    # Проверяем реестр действий на той же версии HA. Вызовов к NAS нет.
    mkdir -p custom_components
    ln -s ../local_integrations/hh_dsm_monitor custom_components/hh_dsm_monitor
    python3 - <<PY
import asyncio
from homeassistant.core import HomeAssistant
from homeassistant.components.synology_dsm.services import async_setup_services
from custom_components import hh_dsm_monitor

async def check():
    hass = HomeAssistant("/config")
    async_setup_services(hass)
    actions = ("reboot", "shutdown")
    for action in actions:
        assert hass.services.has_service("synology_dsm", action)
    assert await hh_dsm_monitor.async_setup(hass, {})
    for action in actions:
        assert not hass.services.has_service("synology_dsm", action)
    assert await hh_dsm_monitor.async_setup(hass, {})

asyncio.run(check())
PY
    python3 -m homeassistant --script check_config --fail-on-warnings -c /config
    cat >>secrets.yaml <<EOF
tv_lg_mac: "AA:BB:CC:DD:EE:FF"
jellyfin_auth_header: "MediaBrowser Token=test"
jellyfin_user_id: "00000000000000000000000000000000"
EOF
    echo "media_tv: !include ../packages/media_tv.yaml" >profiles/local.yaml
    echo "infrastructure_ui: !include ../dashboards/profile.yaml" >>profiles/local.yaml
    exec python3 -m homeassistant --script check_config --fail-on-warnings -c /config
'
