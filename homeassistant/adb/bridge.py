"""Один запрос на запуск за раз, без очереди отложенных нажатий и без сетевого API."""

import json
import os
import signal
import socket
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import suppress
from pathlib import Path

import probe
from gx1 import TARGET, BlockedError, Box, destination

PATH = Path("/run/gx1/control.sock")
OPERATIONS = frozenset(TARGET) | {"observe"}


def run(box, operation):
    if operation not in OPERATIONS:
        return "invalid"
    if probe.query("host:devices"):
        return "busy"
    try:
        try:
            box.adb("connect", box.dest)
        except subprocess.CalledProcessError:
            return "offline"
        for _ in range(8):
            rows = probe.query("host:devices").splitlines()
            if rows == [f"{box.dest}\tdevice".encode()]:
                break
            if any(b"unauthorized" in row for row in rows):
                return "unauthorized"
            time.sleep(0.35)
        else:
            return "offline"
        box.verify()
        return box.observe() if operation == "observe" else box.launch(operation)
    finally:
        with suppress(subprocess.CalledProcessError):
            box.adb("disconnect", box.dest, cleanup=True)
        if probe.query("host:devices"):
            raise BlockedError("disconnect")


def send(conn, payload):
    with suppress(OSError):
        conn.sendall(json.dumps(payload).encode() + b"\n")


class Bridge:
    def __init__(self, host):
        destination(host)
        self.host = host
        self.lock = threading.Lock()
        self.last = {"action": "none", "result": "none"}

    def process(self, conn, operation):
        with conn:
            result = "error"
            try:
                box = Box(self.host)
                if operation == "observe":
                    box.deadline = time.monotonic() + 8
                result = run(box, operation)
            except BlockedError as error:
                result = str(error)
            except subprocess.TimeoutExpired:
                result = "timeout"
            except (OSError, ValueError, subprocess.SubprocessError, ET.ParseError):
                result = "error"
            finally:
                if isinstance(result, dict):
                    reply = {**result, "result": "ok", "at": int(time.time())}
                else:
                    reply = {"action": operation, "result": result, "at": int(time.time())}
                if operation != "observe":
                    self.last = reply
                self.lock.release()
            send(conn, reply)

    def accept(self, conn):
        conn.settimeout(1)
        try:
            with conn.makefile("rb") as stream:
                request = stream.readline(32).decode("ascii")
        except (OSError, UnicodeError):
            conn.close()
            return
        if request == "status\n":
            send(conn, {**self.last, "status": "busy" if self.lock.locked() else "ready"})
        elif request not in {name + "\n" for name in OPERATIONS}:
            send(conn, {"result": "invalid"})
        elif not self.lock.acquire(blocking=False):
            send(conn, {"result": "busy"})
        else:
            threading.Thread(target=self.process, args=(conn, request.strip()), daemon=True).start()
            return
        conn.close()


def main():
    os.umask(0o077)
    bridge = Bridge(os.environ["GX1_HOST"])
    if PATH.parent.stat().st_uid != os.getuid() or PATH.parent.stat().st_mode & 0o077:
        raise SystemExit("Для /run/gx1 требуется владелец 65532 и режим 0700")
    if PATH.is_socket():
        PATH.unlink()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(PATH))
        server.settimeout(1)
        child = subprocess.Popen(["adb", "-L", "tcp:localhost:5037", "server", "nodaemon"])
        try:
            signal.signal(signal.SIGTERM, signal.default_int_handler)
            for _ in range(30):
                if child.poll() is not None:
                    raise SystemExit("ADB завершился")
                with suppress(OSError):
                    if probe.query("host:version"):
                        break
                time.sleep(0.2)
            else:
                raise SystemExit("ADB не отвечает")
            server.listen(4)
            while child.poll() is None:
                with suppress(TimeoutError):
                    conn, _ = server.accept()
                    bridge.accept(conn)
            raise SystemExit("ADB завершился")
        except KeyboardInterrupt:
            pass
        finally:
            PATH.unlink(missing_ok=True)
            child.terminate()
            child.wait(timeout=5)


if __name__ == "__main__":
    main()
