"""Проверка smart socket без автозапуска adb и без обращения к приставке."""

import json
import socket
import sys
from pathlib import Path


def local_only(rows):
    listeners = []
    for row in rows:
        fields = row.split()
        if len(fields) >= 4 and fields[3] == "0A" and fields[1].endswith(":13AD"):
            listeners.append(fields[1])
    return listeners == ["0100007F:13AD"]  # Только 127.0.0.1:5037 в /proc/net/tcp.


def read_reply(stream):
    if stream.read(4) != b"OKAY":
        raise ValueError("Нет подтверждения ADB")
    header = stream.read(4)
    size = int(header, 16)
    if len(header) != 4 or not 0 <= size <= 4096:
        raise ValueError("Некорректная длина ответа ADB")
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Неполный ответ ADB")
    return data


def query(command):
    with socket.create_connection(("127.0.0.1", 5037), timeout=2) as sock:
        sock.sendall(f"{len(command):04x}{command}".encode("ascii"))
        with sock.makefile("rb") as stream:
            return read_reply(stream)


if __name__ == "__main__":
    rows = Path("/proc/net/tcp").read_text().splitlines()
    ipv6 = Path("/proc/net/tcp6")
    if ipv6.exists():
        rows.extend(ipv6.read_text().splitlines())
    if not local_only(rows):
        sys.exit("Проверьте адрес привязки ADB")
    version = query("host:version")
    if len(version) != 4 or int(version, 16) <= 0:
        sys.exit("Нет версии ADB")
    if "--empty" in sys.argv and query("host:devices"):
        sys.exit("Обнаружены устройства ADB")
    if "--bridge" in sys.argv:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect("/run/gx1/control.sock")
            client.sendall(b"status\n")
            with client.makefile("rb") as stream:
                if json.loads(stream.readline(512)).get("status") not in {"ready", "busy"}:
                    sys.exit("Нет ответа сервиса GX1")
