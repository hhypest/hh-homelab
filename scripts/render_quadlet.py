"""Собирает автономные примеры Quadlet из Compose проекта. Ничего не устанавливает."""

import argparse
import json
import re
import shlex
from ipaddress import IPv4Address
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

ROOT = Path(__file__).resolve().parents[1]
STATE = "/srv/hh-state"
MOUNT = "/srv/media-data"
APP = "localhost/hh-cinema:local"


def unit_name(name):
    return "hh-" + name.removeprefix("hh-")


def validate_source(source):
    # В аргументы systemd пропускаем только простые имена серверов и путей.
    host = r"[A-Za-z0-9][A-Za-z0-9.-]*"
    path = r"(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)+"
    if not re.fullmatch(rf"(?:{host}:|//{host}){path}", source or ""):
        raise ValueError("Укажите источник вида nas.example:/data или //nas.example/data")


def mount_guard(source, uid, gid):
    return [
        f"ExecStartPre=/usr/bin/findmnt -rn -M {MOUNT} -S {source} -t nfs,nfs4,cifs -o FSTYPE",
        f"ExecStartPre=/usr/bin/setpriv --reuid={uid} --regid={gid} --clear-groups "
        f"/usr/bin/grep -Fxq hh-media-v1 {MOUNT}/.hh-media-root",
    ]


def volume(entry, stack, expand):
    if isinstance(entry, str):
        src, dst = expand(entry).split(":", 1)
    else:
        src, dst = entry["source"], entry["target"]
    if src.startswith("./"):
        src = f"{STATE}/{stack}/{src[2:]}"
    elif src == "../slack/notifier":
        src = f"{STATE}/slack/notifier"
    elif src not in (MOUNT, MOUNT + "/media", "/etc/localtime"):
        raise ValueError(f"Неизвестный источник тома {src}")
    return f"{src}:{dst}"


def container(name, service, values, source):
    def expand(text):
        return re.sub(r"\$\{(\w+)(?::\?[^}]*)?\}", lambda m: values[m[1]], text)

    home = name == "homeassistant"
    stack = "homeassistant" if home else "media"
    volumes = [volume(entry, stack, expand) for entry in service.get("volumes", [])]
    remote = any(v.startswith((MOUNT + "/", MOUNT + ":")) for v in volumes)
    unit = ["[Unit]", f"Description=HH Home / {name}"]
    if not home:
        unit += ["Wants=network-online.target", "After=network-online.target"]
    if remote:
        unit += [f"RequiresMountsFor={MOUNT}", f"ConditionPathIsMountPoint={MOUNT}"]
    if service.get("depends_on"):
        unit.append("After=" + " ".join(unit_name(dep) + ".service" for dep in service["depends_on"]))

    image = APP if name == "hh-cinema" else service["image"]
    unit += ["", "[Container]", f"Image={image}", f"ContainerName={unit_name(name)}", "LogDriver=journald"]
    if home:
        unit += ["Network=host", "PodmanArgs=--add-host=media-nas:" + values["MEDIA_HOST"]]
    else:
        unit += ["Network=hh.network", f"PodmanArgs=--network-alias={name}"]
    if image == APP:
        unit.append("Pull=never")
    if service.get("init"):
        unit.append("RunInit=true")
    for item in service.get("environment", []):
        if not item.startswith("DOCKER_PROXY_URL="):
            unit.append("Environment=" + expand(item))
    unit.extend("Volume=" + v for v in volumes)
    unit.extend("PublishPort=" + expand(p) for p in service.get("ports", []))
    if service.get("user"):
        user, group = expand(service["user"]).split(":")
        unit += [f"User={user}", f"Group={group}"]
    if service.get("read_only"):
        unit.extend(["ReadOnly=true", "NoNewPrivileges=true", "DropCapability=ALL"])
    if "command" in service:
        unit += ["WorkingDir=" + service["working_dir"], "Exec=" + shlex.join(service["command"])]
    if health := service.get("healthcheck"):
        if health["test"][0] != "CMD":
            raise ValueError("Неизвестный тип проверки доступности")
        unit += [
            "HealthCmd=" + json.dumps(health["test"][1:]),
            "HealthInterval=" + health["interval"], "HealthTimeout=" + health["timeout"],
            f"HealthRetries={health['retries']}",
        ]
        if period := health.get("start_period"):
            unit.append("HealthStartPeriod=" + period)
    unit += ["", "[Service]", "TimeoutStartSec=600"]
    if remote:
        unit += mount_guard(source, values["PUID"], values["PGID"])
    if home:
        unit.append("MemoryMax=2G")
    if name == "slack-notifier":
        unit += [f"MemoryMax={service['mem_limit'].upper()}", f"TasksMax={service['pids_limit']}"]
    unit += ["Restart=on-failure", "RestartSec=30", "", "[Install]",
             "WantedBy=default.target" if home else "WantedBy=multi-user.target"]
    return "\n".join(unit) + "\n"


def validate_host(host):
    address = IPv4Address(host)
    if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_reserved:
        raise ValueError("Требуется адрес интерфейса мини-ПК")


def render(mode, host, uid, gid, source, timezone, *, slack=False, cinema=False, ports=(), media_host=None):
    validate_host(host)
    if media_host is not None:
        if mode != "home":
            raise ValueError("--media-host предназначен для home")
        validate_host(media_host)
    if not re.fullmatch(r"[A-Za-z0-9_+/-]+", timezone):
        raise ValueError("Проверьте часовой пояс")
    if mode not in {"home", "library", "media"} or (mode != "media" and (slack or cinema)):
        raise ValueError("Профили Slack доступны только для media")
    home = mode == "home"
    if not home:
        validate_source(source)
        if not all(isinstance(n, int) and 0 < n < 4294967295 for n in (uid, gid)):
            raise ValueError("Укажите ненулевые UID и GID пользователя медиастека")

    # Не читаем пользовательский .env, секреты и окружение процесса.
    example = (ROOT / "media/.env.example").read_text(encoding="utf-8")
    values = dict(re.findall(r"^(\w+_PORT)=(\d+)$", example, re.M))
    changed = set()
    for entry in ports:
        key, _, port = entry.partition("=")
        if (home or key not in values or key in changed or (mode == "library" and not key.startswith("JELLYFIN_"))
                or (key == "SLACK_PORT" and not slack) or not re.fullmatch("[1-9][0-9]{0,4}", port)
                or int(port) > 65535):
            raise ValueError("Проверьте --port, требуется имя выбранного порта и число 1–65535")
        values[key] = port
        changed.add(key)
    values.update(NAS_HOST=host, MEDIA_HOST=media_host or host, BIND_ADDR=host, TZ=timezone, MEDIA_ROOT=MOUNT,
                  UMASK="002", FLARESOLVERR_BIND_ADDR="127.0.0.1", PUID=str(uid), PGID=str(gid), HA_NAME="Home")
    path = ROOT / ("homeassistant" if home else "media") / "compose.yaml"
    services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
    selected = {"home": ["homeassistant"], "library": ["jellyfin"],
                "media": [k for k, s in services.items() if not s.get("profiles")]}[mode]
    if slack:
        selected.append("slack-notifier")
    if cinema:
        selected.append("hh-cinema")
    files = {} if home else {"hh.network": "[Network]\nNetworkName=hh-media\nDriver=bridge\n"}
    for name in selected:
        files[unit_name(name) + ".container"] = container(name, services[name], values, source)
    published = set()
    for unit in files.values():
        for host_port, protocol in re.findall(r"^PublishPort=[^:]+:([0-9]+):[0-9]+(/udp)?$", unit, re.M):
            if (host_port, protocol) in published:
                raise ValueError("Повтор порта опубликованных служб")
            published.add((host_port, protocol))
    return files


def save(dest, units):
    dest.mkdir(mode=0o700)
    for name, text in units.items():
        (dest / name).write_text(text, encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["library", "media", "home"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--host", required=True, help="IPv4 мини-ПК")
    parser.add_argument("--timezone", default="UTC")
    parser.add_argument("--media-host", help="IPv4 медиастека для отдельного узла home")
    parser.add_argument("--port", dest="ports", action="append", default=[], help="например JELLYFIN_PORT=18096")
    parser.add_argument("--source", help="Источник из findmnt")
    parser.add_argument("--uid", type=int)
    parser.add_argument("--gid", type=int)
    parser.add_argument("--slack", action="store_true")
    parser.add_argument("--cinema", action="store_true")
    args = vars(parser.parse_args())
    dest = args.pop("out")
    try:
        ZoneInfo(args["timezone"])
        files = render(**args)
        save(dest, files)
    except (ValueError, OSError, ZoneInfoNotFoundError) as error:
        parser.error(str(error))
    print("Подготовлены файлы:", ", ".join(sorted(files)))


if __name__ == "__main__":
    main()
