"""Создать отдельный пользовательский сеанс Jellyfin из контейнера HA."""

import getpass
import json
import os
import re
import sys
import tempfile
import uuid
import warnings
from contextlib import suppress
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import yaml


def request(path, header, data=None):
    """Только локальный медиасервер. Не переходим по редиректам с паролем."""
    conn = HTTPConnection("media-nas", 8096, timeout=15)
    try:
        body = json.dumps(data).encode() if data is not None else None
        conn.request("GET" if body is None else "POST", path, body,
                     {"Authorization": header, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status == 204:
            return None
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def provision(path, username):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("Нужен обычный закрытый secrets.yaml")
    original = path.read_bytes()
    config = yaml.safe_load(original)
    if not isinstance(config, dict) or config.keys() & {"jellyfin_auth_header", "jellyfin_user_id"}:
        raise ValueError("Проверьте secrets.yaml и существующие ключи Jellyfin")
    client = f'MediaBrowser Client="HH Resume", Device="HA", DeviceId="{uuid.uuid4().hex}", Version="1"'
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        result = request("/Users/AuthenticateByName", client,
                         {"Username": username, "Pw": getpass.getpass("Jellyfin password: ")})
    header = client + ', Token="' + result["AccessToken"] + '"'
    saved = False
    try:
        user = result["User"]
        uid = user["Id"]
        if user["Name"] != username or user["Policy"]["IsAdministrator"] is not False:
            raise ValueError("Нужен профиль приставки без прав администратора")
        if not re.fullmatch("[0-9a-fA-F]{32}", uid):
            raise ValueError("Некорректный ID")
        params = urlencode({"userId": uid, "limit": 1, "mediaTypes": "Video",
                            "enableImages": "false", "enableUserData": "true"})
        items = request("/UserItems/Resume?" + params, header)["Items"]
        if not isinstance(items, list):
            raise ValueError("Нет списка продолжения")
        values = {"jellyfin_user_id": uid, "jellyfin_auth_header": header}
        extra = "".join(f"{key}: {json.dumps(value)}\n" for key, value in values.items())
        content = original + b"\n" + extra.encode()
        if yaml.safe_load(content) != config | values or path.read_bytes() != original:
            raise ValueError("Файл изменился")
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            target = Path(temp) / "secrets.yaml"
            target.write_bytes(content)
            target.chmod(0o600)
            os.replace(target, path)
            saved = True
        return len(items)
    finally:
        if not saved:
            with suppress(Exception):
                request("/Sessions/Logout", header, {})


if __name__ == "__main__":
    if not sys.stdin.isatty() or len(sys.argv) != 2:
        sys.exit("Запустите из терминала с именем профиля Jellyfin")
    try:
        count = provision(Path("/config/secrets.yaml"), sys.argv[1])
    except Exception as exc:
        sys.exit(f"Проверка Jellyfin не пройдена ({type(exc).__name__}). Проверьте профиль и доступ к серверу.")
    print(f"Jellyfin OK, items={count}")
