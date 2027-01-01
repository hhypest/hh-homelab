#!/usr/bin/env bash
# Создаём только временные файлы. Системные каталоги и контейнеры не меняем.
set -euo pipefail
cd "$(dirname "$0")/.."
generator=/usr/lib/systemd/system-generators/podman-system-generator
test -x "$generator"
podman --version
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for mode in library media home; do
    options=()
    flags=()
    case "$mode" in
        home) flags=(--user); options+=(--media-host 192.0.2.21) ;;
        *) options=(--uid 1200 --gid 1300 --source 192.0.2.10:/data) ;;
    esac
    if [[ "$mode" == media ]]; then
        options+=(--slack --cinema --port JELLYFIN_PORT=18096 --port SLACK_PORT=18796)
    fi
    python3 scripts/render_quadlet.py "$mode" --host 192.0.2.20 --out "$work/$mode" "${options[@]}"
    output="$work/$mode-units"
    mkdir "$output"
    QUADLET_UNIT_DIRS="$work/$mode" "$generator" "${flags[@]}" "$output"
    for file in "$work/$mode"/*.container; do
        name=$(basename "$file" .container)
        grep -q '^ExecStart=.*podman' "$output/$name.service"
    done
    if [[ "$mode" != home ]]; then
        test -s "$output/hh-network.service"
        grep -q '^ExecStartPre=.*findmnt' "$output/hh-jellyfin.service"
        grep -q 'hh-network.service' "$output/hh-jellyfin.service"
    fi
    systemd-analyze --man=no --generators=no verify "$output"/*.service
done
