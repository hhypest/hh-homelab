"""Автономная диагностика HH Cinema. Внешних подключений нет."""

import argparse
import os
import signal
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from threading import Event

from .config import STATE, load_config
from .database import DATABASE, INTERVAL, heartbeat, initialize


def run(state: Path, stop: Event, *, once: bool = False) -> int:
    try:
        config = load_config(state)
    except (OSError, ValueError, RecursionError):
        print("HH Cinema · проверьте config.json и права чтения", file=sys.stderr)
        return 1
    try:
        with closing(sqlite3.connect(state / DATABASE)) as db:
            initialize(db)
            heartbeat(db, int(time.time()))
            print(f"HH Cinema · {config.mode} · SQLite готова · внешние подключения выключены")
            if not once:
                while not stop.wait(INTERVAL):
                    heartbeat(db, int(time.time()))
    except sqlite3.Error:
        print("HH Cinema · проверьте версию SQLite, состояние базы и права записи", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="проверить настройки и запись в базу, затем выйти")
    args = parser.parse_args()
    os.umask(0o077)
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    return run(STATE, stop, once=args.once)


if __name__ == "__main__":
    sys.exit(main())
