#!/usr/bin/env python3
"""Проверка внешнего состояния полного стенда DSM без запуска контейнеров."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADB = "homeassistant/adb"
APPS = ("qbittorrent", "prowlarr", "radarr", "sonarr", "jellyfin", "seerr")
# Сервис и точка монтирования образуют ключ при объединении файлов Compose.
MOUNTS = {
    **{(app, "/config"): f"media/config/{app}" for app in APPS if app != "seerr"},
    ("seerr", "/app/config"): "media/config/seerr",
    ("qbittorrent", "/watch"): "media/watch",
    ("jellyfin", "/cache"): "media/cache/jellyfin",
    ("slack-notifier", "/state"): "media/config/slack",
    ("hh-cinema", "/state"): "media/config/hh-cinema",
    ("homeassistant", "/config"): "homeassistant/config",
    ("adb-server", "/run/gx1"): "homeassistant/config/.gx1",
}
MARKERS = (
    "media/.env", "homeassistant/.env", "homeassistant/adb/.env",
    "media/config/slack/config.json", "media/config/slack/queue.db", "media/config/slack/episodes.json",
    "media/config/hh-cinema/config.json", "media/config/hh-cinema/requests.json",
    "media/config/hh-cinema/seerr.json", "media/config/hh-cinema/jellyfin.json",
    "media/config/hh-cinema/cinema.sqlite3",
    "homeassistant/config/configuration.yaml", "homeassistant/config/secrets.yaml",
    "homeassistant/config/profiles/local.yaml", "homeassistant/config/.storage/core.config_entries",
    "homeassistant/config/home-assistant_v2.db", "homeassistant/config/healthchecks.token",
    "homeassistant/config/local_integrations/hh_dsm_monitor/manifest.json",
)


class LayoutError(Exception):
    """Сообщение без закрытых путей, содержимого .env и вывода Docker."""


def check_files(state: Path, library: Path) -> None:
    roots = (ROOT, state, library)
    for i, path in enumerate(roots):
        if not path.is_absolute() or not path.is_dir() or path.resolve(strict=True) != path:
            raise LayoutError("Нужны существующие абсолютные каталоги без перенаправлений.")
        if any(path.is_relative_to(p) or p.is_relative_to(path) for p in roots[:i]):
            raise LayoutError("Исходники, состояние и библиотека должны быть раздельными.")
    for name in ("media", "torrents"):
        folder = library / name
        if not folder.is_dir() or folder.resolve(strict=True) != folder:
            raise LayoutError(f"Проверьте каталог библиотеки {name}.")
    for name in MOUNTS.values():
        folder = state / name
        if not folder.is_dir() or folder.resolve(strict=True) != folder:
            raise LayoutError(f"Нет отдельного каталога {name}.")
    for app in APPS:
        folder = state / "media/config" / app
        extensions = {".conf"} if app == "qbittorrent" else {".db", ".sqlite", ".sqlite3"}
        if not any(
            f.suffix.lower() in extensions and not f.is_symlink() and f.is_file() and f.stat().st_size
            for f in folder.rglob("*")
        ):
            raise LayoutError(f"Нет файлов состояния {app}.")
    for name in MARKERS:
        file = state / name
        if not file.is_file() or file.resolve(strict=True) != file or not file.stat().st_size:
            raise LayoutError(f"Нет файла, файл пуст или подменён ссылкой — {name}.")
    config = state / "homeassistant/config"
    link = config / "custom_components/hh_dsm_monitor"
    if (link.parent.is_symlink() or not link.is_symlink() or not (link / "manifest.json").is_file()
            or link.readlink() != Path("../local_integrations/hh_dsm_monitor")):
        raise LayoutError("Проверьте относительную ссылку hh_dsm_monitor.")


def render(project: str, state: str, *, example: bool) -> dict:
    directory = ROOT / project
    # Явные аргументы исключают случайное подключение локального override и старого .env.
    keys = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "APPDATA", "PROGRAMFILES", "PROGRAMDATA", "PATHEXT")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env["HH_STATE_ROOT"] = state
    env_file = Path(state) / project / ".env"
    if example:
        env_file = directory / ".env.example"
        if project == ADB:
            env_file = ROOT / "homeassistant/.env.example"
            env["GX1_HOST"] = "192.0.2.19"
    command = ["docker", "compose", "--env-file", str(env_file), "-f", "compose.yaml"]
    if project == ADB:
        command += ["-f", "gx1.yaml"]
    command += ["-f", "state.yaml", "--profile", "*", "config", "--format", "json"]
    try:
        result = subprocess.run(command, cwd=directory, env=env, capture_output=True, timeout=30, check=True)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise LayoutError(f"Проверьте Docker Compose, файлы и переменные проекта {project}.") from None


def check_models(models: dict, state: str, library: str) -> None:
    # Не разрешаем незамеченные новые bind mounts или подмену тома с ключом.
    expected = {key: ("bind", f"{state}/{name}", False) for key, name in MOUNTS.items()}
    for app in ("qbittorrent", "radarr", "sonarr"):
        expected[app, "/data"] = ("bind", library, False)
    expected.update({
        ("jellyfin", "/data/media"): ("bind", library + "/media", True),
        ("slack-notifier", "/app/notifier"): ("bind", str(ROOT / "slack/notifier"), True),
        ("homeassistant", "/etc/localtime"): ("bind", "/etc/localtime", True),
        ("dockerproxy", "/var/run/docker.sock"): ("bind", "/var/run/docker.sock", True),
        ("adb-server", "/home/adb/.android"): ("volume", "keys", False),
    })
    if models[ADB]["volumes"]["keys"]["name"] != "hh-adb_keys":
        raise LayoutError("Изменилось имя тома ключа ADB.")
    services = {
        "media": {*APPS, "slack-notifier", "hh-cinema", "flaresolverr"},
        "homeassistant": {"homeassistant", "dockerproxy"},
        ADB: {"adb-server"},
    }
    if set(models) != set(services):
        raise LayoutError("Проверьте состав проектов.")
    for project, model in models.items():
        if set(model["services"]) != services[project]:
            raise LayoutError(f"Изменился состав сервисов {project}.")
        for service, spec in model["services"].items():
            for vol in spec.get("volumes", []):
                key = service, vol["target"]
                actual = vol["type"], vol["source"], vol.get("read_only", False)
                if expected.pop(key, None) != actual:
                    raise LayoutError("Лишний, повторный или изменённый том Compose.")
                if key in MOUNTS and vol.get("bind", {}).get("create_host_path") is not False:
                    raise LayoutError("Включено автосоздание рабочего каталога.")
    if expected:
        raise LayoutError("Не все подключения полного стенда найдены.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--example", action="store_true", help="только модель Compose на образцах")
    parser.add_argument("--state-root", type=Path)
    parser.add_argument("--media-root", type=Path)
    args = parser.parse_args()
    if args.example:
        if args.state_root or args.media_root:
            parser.error("Для образца пути не нужны.")
        state, library = "/srv/hh-state", "/volume1/data"
    else:
        if not args.state_root or not args.media_root:
            parser.error("Укажите --state-root и --media-root вместе.")
        check_files(args.state_root, args.media_root)
        state, library = args.state_root.as_posix(), args.media_root.as_posix()
    models = {p: render(p, state, example=args.example) for p in ("media", "homeassistant", ADB)}
    check_models(models, state, library)
    print("Модель образцов согласована." if args.example else "Пути, обязательные файлы и модель согласованы.")
    print("Содержимое баз, права служб и восстановление томов проверяются отдельно.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LayoutError as exc:
        sys.exit(str(exc))
    except (KeyError, TypeError, AttributeError, OSError, RuntimeError, ValueError):
        sys.exit("Не удалось проверить каталоги или структуру ответа Compose.")
