#!/usr/bin/env bash
# Проверяем базовый профиль, ТВ и голосовой фильтр текущего коммита без рабочих данных NAS.
set -euo pipefail

image=$(docker compose -f homeassistant/compose.yaml --env-file homeassistant/.env.example config --images homeassistant)
[[ "$image" =~ ^ghcr.io/home-assistant/home-assistant:[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}$ ]] || {
    echo 'Не удалось определить стабильный образ Home Assistant из Compose' >&2
    exit 1
}

# Тот же архив компонента, что при ручной установке на NAS. Не передаём ему сеть.
archive=$(mktemp)
trap 'rm -f -- "$archive"' EXIT
curl -fsSL --retry 3 --max-time 60 --proto '=https' \
    https://github.com/dext0r/yandex_smart_home/releases/download/v1.1.3/yandex_smart_home.zip -o "$archive"
echo "10945c903fa6ca7a620f465801357b6699398766e1f64b7ef45fa86a0cf36b23  $archive" | sha256sum -c -

# Архив из git не содержит локальных secrets.yaml, .storage и профиля метрик Docker.
# /config существует только в этой проверке. Сеть и сокет Docker не нужны.
git archive HEAD:homeassistant/config | docker run --rm -i --network none \
    --tmpfs /config --entrypoint /bin/sh \
    --mount "type=bind,source=$archive,target=/alice.zip,readonly" \
    --mount "type=bind,source=$PWD/docs/tos-homeassistant.html,target=/tos.html,readonly" \
    --mount "type=bind,source=$PWD/docs/truenas-homeassistant.html,target=/truenas.html,readonly" \
    --mount "type=bind,source=$PWD/docs/podman-homeassistant.html,target=/podman.html,readonly" \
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
    # Первый запуск без пакетов проекта. Рабочие файлы NAS здесь недоступны.
    cp configuration.yaml /tmp/full.yaml
    cp secrets.yaml /tmp/full-secrets.yaml
    sed -i "s/^  packages: !include_dir_merge_named profiles$/  # packages: !include_dir_merge_named profiles/" configuration.yaml
    grep -q "^  # packages: !include_dir_merge_named profiles$" configuration.yaml
    sed -i "/^slack_/d" secrets.yaml
    echo "HA standalone"
    python3 -m homeassistant --script check_config --fail-on-warnings -c /config

    # Проверим пример со страницы на той же временной конфигурации без сети.
    echo "HA TOS Docker sensor + TrueNAS SNMP + Podman Jellyfin REST"
    python3 - <<PY
from html import unescape
from pathlib import Path

guide = Path("/tos.html").read_text(encoding="utf-8")
section = guide.split("""<section id="docker-sensor">""")[1].split("</section>")[0]
sample = unescape(section.split("""<code class="language-yaml">""")[1].split("</code>")[0])
if not sample.startswith("command_line:"):
    raise ValueError("Нет примера датчика TOS")
with Path("configuration.yaml").open("a", encoding="utf-8") as config:
    print(file=config)
    print(sample, file=config)
guide = Path("/truenas.html").read_text(encoding="utf-8")
section = guide.split("""<section id="snmp">""")[1].split("</section>")[0]
sample = unescape(section.split("""<code class="language-yaml">""")[1].split("</code>")[0])
if not sample.startswith("sensor:"):
    raise ValueError("Нет примера датчика TrueNAS")
with Path("configuration.yaml").open("a", encoding="utf-8") as config:
    print(file=config)
    print(sample, file=config)
guide = Path("/podman.html").read_text(encoding="utf-8")
section = guide.split("""<section id="monitor">""")[1].split("</section>")[0]
sample = unescape(section.split("""<code class="language-yaml">""")[1].split("</code>")[0])
if not sample.startswith("binary_sensor:"):
    raise ValueError("Нет примера проверки Jellyfin на Podman")
with Path("configuration.yaml").open("a", encoding="utf-8") as config:
    print(file=config)
    print(sample, file=config)
PY
    cat >>secrets.yaml <<EOF
tn_host: "192.0.2.10"
tn_user: "example"
tn_auth: "example-auth-only"
tn_priv: "example-priv-only"
EOF
    python3 -m homeassistant --script check_config --fail-on-warnings -c /config
    cp /tmp/full.yaml configuration.yaml
    cp /tmp/full-secrets.yaml secrets.yaml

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
jellyfin_auth_header: "MediaBrowser Token=test"
jellyfin_user_id: "00000000000000000000000000000000"
EOF
    echo "media_tv: !include ../packages/media_tv.yaml" >profiles/local.yaml
    echo "infrastructure_ui: !include ../dashboards/profile.yaml" >>profiles/local.yaml
    python3 -m homeassistant --script check_config --fail-on-warnings -c /config
    echo "HA media_tv + media_night"
    echo "media_night: !include ../packages/media_night.yaml" >>profiles/local.yaml
    python3 -m homeassistant --script check_config --fail-on-warnings -c /config
    python3 -m zipfile -e /alice.zip custom_components/yandex_smart_home
    echo "alice_tv: !include ../packages/alice_tv.yaml" >>profiles/local.yaml
    python3 -m homeassistant --script check_config --fail-on-warnings -c /config
    echo "alice_playback: !include ../packages/alice_playback.yaml" >>profiles/local.yaml
    python3 - <<PY
import asyncio
from pathlib import Path

import yaml
from homeassistant import loader
from homeassistant.config import merge_packages_config
from homeassistant.core import HomeAssistant
from custom_components.yandex_smart_home import CONFIG_SCHEMA, YandexSmartHome

async def check_filter():
    hass = HomeAssistant("/config")
    loader.async_setup(hass)
    packages = {key: yaml.safe_load(Path(f"packages/{key}.yaml").read_text(encoding="utf-8"))
                for key in ("alice_tv", "alice_playback")}
    raw = await merge_packages_config(hass, {}, packages)
    config = CONFIG_SCHEMA(raw)["yandex_smart_home"]
    allowed = YandexSmartHome(hass, config).get_entity_filter_from_yaml()
    assert allowed is not None
    jumps = {"tv_back_30", "tv_forward_30", "tv_back_120", "tv_forward_120"}
    assert set(raw["script"]) == jumps
    expected = {"script." + name for name in jumps | {"tv_jellyfin", "tv_youtube", "tv_jellyfin_resume", "tv_jellyfin_stop"}}
    assert sorted(config["filter"]["include_entities"]) == sorted(expected)
    assert set(config["entity_config"]) == expected
    for entity in expected:
        assert allowed(entity), entity
    for entity in ("script.tv_off", "script.tv_on", "script.tv_wake", "script.tv_jellyfin_seek", "script.alice_server_report",
                   "script.tv_volume", "script.tv_home", "script.slack_report", "remote.rocktek_gx1", "sensor.jellyfin_resume", "media_player.xiaomi_tv", "remote.xiaomi_tv"):
        assert not allowed(entity), entity

asyncio.run(check_filter())
PY
    exec python3 -m homeassistant --script check_config --fail-on-warnings -c /config
'
