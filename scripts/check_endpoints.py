#!/usr/bin/env python3
"""Сверка опубликованных портов Compose с полным профилем HA без запуска служб."""

import argparse
import ast
import json
import os
import shlex
import subprocess
import sys
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlsplit

import yaml

if __package__:
    from .ha_yaml import HALoader, load_package
else:
    from ha_yaml import HALoader, load_package

ROOT = Path(__file__).resolve().parents[1]
LOOPBACK = "127.0.0.1"
# Сравниваем порт конкретной службы, даже когда два порта просто поменяли местами.
SERVICES = {
    "qbittorrent": ("QBITTORRENT_WEBUI_PORT", 9080, "/"),
    "prowlarr": ("PROWLARR_PORT", 9696, "/ping"),
    "radarr": ("RADARR_PORT", 7878, "/ping"),
    "sonarr": ("SONARR_PORT", 8989, "/ping"),
    "flaresolverr": ("FLARESOLVERR_PORT", 8191, "/"),
    "jellyfin": ("JELLYFIN_PORT", 8096, "/health"),
    "seerr": ("SEERR_PORT", 5055, "/api/v1/status"),
    "slack-notifier": ("SLACK_PORT", 8796, "/health"),
}


def model(project, env_file, split=False):
    # Не подмешиваем переменные терминала и локальный override в проверку образцов.
    keys = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "APPDATA", "PROGRAMFILES", "PROGRAMDATA", "PATHEXT")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    command = ["docker", "compose", "--env-file", str(env_file), "-f", "compose.yaml"]
    if split:
        command += ["-f", "split.yaml"]
    command += ["--profile", "*", "config", "--format", "json"]
    result = subprocess.run(command, cwd=ROOT / project, env=env, capture_output=True, check=True, timeout=30)
    return json.loads(result.stdout)["services"]


def load(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=HALoader)


def resume_matches(config, port):
    # Читаем исходный текст. Скрипт выдачи сеанса не импортируем и не запускаем.
    tree = ast.parse((config / "bin/jellyfin_resume.py").read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "HTTPConnection"]
    return len(calls) == 1 and [ast.literal_eval(arg) for arg in calls[0].args] == ["media-nas", port]


def check(media, home, config, secrets, *, split=False, forwarded=False):
    errors = []

    def require(valid, key, location):
        if not valid:
            errors.append(f"{key} — {location}")

    ha = home["homeassistant"]
    internal = urlsplit(ha["environment"]["HA_INTERNAL_URL"])
    host = internal.hostname
    require(internal.port == 8123, "HA_INTERNAL_URL", "homeassistant/compose.yaml")
    proxy, = home["dockerproxy"]["ports"]
    require(proxy["host_ip"] == LOOPBACK and proxy["target"] == 2375
            and ha["environment"]["DOCKER_PROXY_URL"] == f"http://127.0.0.1:{proxy['published']}",
            "DOCKERPROXY_PORT", "homeassistant/compose.yaml")
    published = urlsplit(media["jellyfin"]["environment"]["JELLYFIN_PublishedServerUrl"])
    server = published.hostname
    for value in (server, host):
        address = IPv4Address(value)
        require(not (address.is_unspecified or address.is_loopback or address.is_multicast),
                "NAS_HOST", "адрес узла")
    aliases = [entry.replace(":", "=", 1) for entry in ha["extra_hosts"]
               if entry.startswith(("media-nas=", "media-nas:"))]
    require(aliases == [f"media-nas={server}"], "NAS_HOST", "homeassistant/compose.yaml · media-nas")
    require((host != server) == split, "HA_HOST / NAS_HOST", "homeassistant · HA_INTERNAL_URL")
    if split and not forwarded:
        errors.append("SLACK_PORT / FLARESOLVERR_PORT — на отдельном узле HA нужны локальные перенаправления")

    panel = load(config / "dashboards/hh-home.yaml")
    cards = [card for view in panel["views"] if view["path"] == "media"
             for section in view["sections"] for card in section["cards"] if card.get("template") == "service"]
    browser = panel["button_card_templates"]["service"]["variables"].get("host")
    require(browser == server or (not split and browser is None), "NAS_HOST", "hh-home.yaml · service.host")

    packages = config / "packages"
    checks = {}
    for filename in ("monitoring.yaml", "slack.yaml"):
        for item in load(packages / filename)["command_line"]:
            sensor = item["binary_sensor"]
            checks.setdefault(sensor["unique_id"], []).append(shlex.split(sensor["command"]))
    ports = {}
    for name, (key, target, path) in SERVICES.items():
        binding, = [p for p in media[name]["ports"] if p["target"] == target and p["protocol"] == "tcp"]
        port = int(binding["published"])
        ports[name] = port
        local = name in {"slack-notifier", "flaresolverr"}
        address = LOOPBACK if local else "media-nas"
        allowed = {LOOPBACK} if local else {server, "0.0.0.0"}
        require(binding.get("host_ip", "0.0.0.0") in allowed and 0 < port <= 65535, key, "media/compose.yaml")
        slack = name == "slack-notifier"
        sensor = "slack_notifier_http" if slack else f"svc_{name}_http"
        expected = ["python3", "/config/bin/http_check.py", f"http://{address}:{port}{path}"]
        if not slack:
            expected.append("--json")
        require(checks.get(sensor) == [expected], key, "slack.yaml" if slack else "monitoring.yaml")
        if not local:
            links = [c["variables"].get("port") for c in cards if c["entity"] == f"binary_sensor.svc_{name}"]
            require(links == [port], key, "hh-home.yaml · " + name)

    port = ports["jellyfin"]
    require(published.port == port, "JELLYFIN_PORT", "JELLYFIN_PublishedServerUrl")
    tv = load_package(packages / "media_tv.yaml")
    posters = [image["url"] for block in tv["template"] for image in block.get("image", [])
               if image["unique_id"] == "gx1_poster"]
    base = f"http://media-nas:{port}"
    urls = {
        "jellyfin_episode": ([tv["rest_command"]["jellyfin_episode"]["url"]], "/Items?ids="),
        "jellyfin_sessions": ([tv["rest_command"]["jellyfin_sessions"]["url"]], "/Sessions"),
        "Resume": ([item["resource"] for item in tv["rest"]], "/UserItems/Resume"),
        "gx1_poster": (posters, "/Items/{{ poster }}/Images/Primary"),
    }
    for field, (values, suffix) in urls.items():
        valid = len(values) == 1 and values[0].startswith(base + suffix)
        if field in {"jellyfin_sessions", "Resume"}:
            valid = values == [base + suffix]
        location = "cinema/templates/poster.yaml" if field == "gx1_poster" else "media_tv.yaml"
        require(valid, "JELLYFIN_PORT", f"{location} · {field}")
    require(resume_matches(config, port), "JELLYFIN_PORT", "bin/jellyfin_resume.py")
    # Не выводим содержимое секретов, даже если YAML или сам URL повреждены.
    try:
        hook = load(secrets)["slack_webhook_url"]
        prefix = f"http://127.0.0.1:{ports['slack-notifier']}/homeassistant/"
        valid = (isinstance(hook, str) and hook.startswith(prefix)
                 and bool(hook[len(prefix):].strip()) and "/" not in hook[len(prefix):])
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
        valid = False
    require(valid, "SLACK_PORT", "secrets.yaml · slack_webhook_url")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--example", action="store_true", help="проверить только штатные образцы")
    source.add_argument("--state", type=Path, default=ROOT, help="корень конфигурации с media и homeassistant")
    parser.add_argument("--split", action="store_true", help="учесть homeassistant/split.yaml")
    parser.add_argument("--forwarded", action="store_true", help="локальные перенаправления уже проверены владельцем")
    args = parser.parse_args()
    if (args.example and args.split) or (args.forwarded and not args.split):
        parser.error("--forwarded требует --split, режим --example рассчитан на один узел")
    state = args.state.resolve()
    config = state / "homeassistant/config"
    env = ".env.example" if args.example else ".env"
    secrets = config / ("secrets.yaml.example" if args.example else "secrets.yaml")
    try:
        media = model("media", state / "media" / env)
        home = model("homeassistant", state / "homeassistant" / env, args.split)
        errors = check(media, home, config, secrets, split=args.split, forwarded=args.forwarded)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, SyntaxError, yaml.YAMLError,
            subprocess.SubprocessError):
        print("Проверьте Docker Compose, файлы .env и структуру конфигурации HA.", file=sys.stderr)
        return 2
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Адреса полного профиля HA согласованы с Compose. Доступность узлов и ключи не проверялись.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
