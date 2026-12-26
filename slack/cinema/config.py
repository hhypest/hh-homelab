"""Строгая проверка локальных настроек до открытия базы."""

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

STATE = Path("/state")


@dataclass(frozen=True)
class Config:
    mode: str
    result_limit: int
    selection_seconds: int
    confirmation_seconds: int
    workspace_id: str = ""
    owner_id: str = ""
    app_id: str = ""


@dataclass(frozen=True, repr=False)
class Credentials:
    bot_token: str
    app_token: str


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Повторяющиеся ключи")
    return data


def load_config(state: Path) -> Config:
    data = json.loads((state / "config.json").read_text(encoding="utf-8"), object_pairs_hook=_unique)
    required = {"mode", "result_limit", "selection_seconds", "confirmation_seconds"}
    if not isinstance(data, dict) or data.get("mode") not in ("diagnostic", "socket"):
        raise ValueError("Неизвестный режим")
    if data["mode"] == "socket":
        for key, prefix in (("workspace_id", "T"), ("owner_id", "[UW]"), ("app_id", "A")):
            required.add(key)
            if not isinstance(data.get(key), str) or not re.fullmatch(prefix + "[A-Z0-9]{8,20}", data[key]):
                raise ValueError("Проверьте идентификаторы Slack")
    if set(data) != required:
        raise ValueError("Неверный набор параметров")
    config = Config(**data)
    for value, low, high in (
        (config.result_limit, 3, 5),
        (config.selection_seconds, 60, 1800),
        (config.confirmation_seconds, 60, 600),
    ):
        if type(value) is not int or not low <= value <= high:
            raise ValueError("Значение вне диапазона")
    if config.confirmation_seconds > config.selection_seconds:
        raise ValueError("Подтверждение действует дольше выбора")
    return config


def _closed_json(path: Path) -> dict:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and info.st_mode & 0o077):
        raise ValueError("Требуется закрытый файл")
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError("Неверный формат файла")
    return data


def order_user(state: Path):
    path = state / "requests.json"
    if not os.path.lexists(path):
        return None
    data = _closed_json(path)
    if set(data) != {"user_id"} or type(data["user_id"]) is not int or data["user_id"] <= 1:
        raise ValueError("Неверный идентификатор Seerr")
    return data["user_id"]


def load_account(state: Path) -> dict | None:
    path = state / "seerr.json"
    if not os.path.lexists(path):
        return None
    data = _closed_json(path)
    if (
        set(data) != {"email", "password"}
        or not isinstance(data["email"], str)
        or not re.fullmatch(r"[^@\s]+@[^@\s]+", data["email"])
        or not isinstance(data["password"], str)
        or not data["password"].strip()
    ):
        raise ValueError("Проверьте учётную запись Seerr")
    return data


def validate_library(data):
    if set(data) != {"token", "user", "device", "folders"}:
        raise ValueError("Неверный состав файла")
    folders = data["folders"]
    if (
        not isinstance(folders, list)
        or len(folders) != 2
        or folders[0] == folders[1]
        or not all(
            isinstance(v, str) and re.fullmatch("[a-f0-9]{32}", v) for v in [data["user"], data["device"], *folders]
        )
        or not isinstance(data["token"], str)
        or not re.fullmatch("[a-zA-Z0-9_-]{24,256}", data["token"])
    ):
        raise ValueError("Неверный сеанс Jellyfin")


def load_library(state: Path):
    path = state / "jellyfin.json"
    if not os.path.lexists(path):
        return None
    data = _closed_json(path)
    validate_library(data)
    return data


def load_credentials(state: Path, config: Config) -> Credentials:
    data = _closed_json(state / "secrets.json")
    if set(data) != {"bot_token", "app_token"}:
        raise ValueError("Проверьте состав файла")
    for name, prefix in (("bot_token", "xoxb-"), ("app_token", f"xapp-1-{config.app_id}-")):
        if not isinstance(data[name], str) or not re.fullmatch(
            re.escape(prefix) + r"[A-Za-z0-9_-]{12,512}", data[name]
        ):
            raise ValueError("Проверьте типы ключей и приложение")
    return Credentials(**data)
