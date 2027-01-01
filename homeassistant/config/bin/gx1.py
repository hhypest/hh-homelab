"""Клиент HH Home. При опросе статуса запроса на Android нет."""

import json
import socket
import sys

PATH = "/config/.gx1/control.sock"


def request(operation):
    if operation not in ("status", "observe", "jellyfin", "youtube"):
        raise ValueError("Недопустимая операция")
    with socket.socket(socket.AF_UNIX) as sock:
        try:
            sock.settimeout(2)
            sock.connect(PATH)
        except (FileNotFoundError, ConnectionRefusedError):
            return {"status": "unavailable", "result": "absent"}
        sock.settimeout({"status": 2, "observe": 15}.get(operation, 53))
        sock.sendall(operation.encode() + b"\n")
        with sock.makefile("rb") as stream:
            return json.loads(stream.readline(512))


if __name__ == "__main__":
    try:
        data = request(sys.argv[1])
        print(json.dumps(data) if sys.argv[1] in ("status", "observe") else data["result"])
    except (OSError, ValueError, IndexError, KeyError, TypeError):
        print('{"status":"unavailable"}' if sys.argv[1:] in (["status"], ["observe"]) else "error")
