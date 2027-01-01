"""Однократное подключение выделенной локальной учётной записи через терминал."""

import getpass
import http.client
import json
import os
import uuid
import warnings
from contextlib import suppress

from .config import STATE, validate_library
from .jellyfin import client_header, verify


def call(path, auth, body=None):
    conn = http.client.HTTPConnection("jellyfin", 8096, timeout=10)
    try:
        payload = json.dumps(body).encode() if body is not None else None
        conn.request(
            "POST" if payload or path == "/Sessions/Logout" else "GET",
            path,
            payload,
            {"Authorization": auth, "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status == 204:
            return None
        if response.status != 200:
            raise ValueError("HTTP " + str(response.status))
        return json.load(response)
    finally:
        conn.close()


def enroll(password, state=STATE):
    path = state / "jellyfin.json"
    if os.path.lexists(path):
        raise ValueError("Файл уже существует")
    device = uuid.uuid4().hex
    client = client_header(device)
    login = call("/Users/AuthenticateByName", client, {"Username": "hh_cinema", "Pw": password})
    token = login["AccessToken"]
    auth = client + ', Token="' + token + '"'
    try:
        me = call("/Users/Me", auth)
        data = {"user": me["Id"], "token": token, "device": device, "folders": me["Policy"]["EnabledFolders"]}
        validate_library(data)
        verify(me, data)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception:
            path.unlink()
            raise
    except Exception:
        with suppress(Exception):
            call("/Sessions/Logout", auth)
        raise


def main():
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            enroll(getpass.getpass("Пароль hh_cinema: "))
    except Exception:
        raise SystemExit("Проверьте вход, права профиля и отсутствие jellyfin.json") from None
    print("Сеанс Jellyfin сохранён")


if __name__ == "__main__":
    main()
