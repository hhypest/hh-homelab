"""Собственная база HH Cinema. Время в целых секундах UTC."""

import sqlite3
from contextlib import closing
from pathlib import Path

DATABASE = "cinema.sqlite3"
VERSION = 1
INTERVAL = 30
MAX_AGE = INTERVAL * 3


def _version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def initialize(db: sqlite3.Connection) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        if _version(db) == 0 and not db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
            db.execute("CREATE TABLE health (id INTEGER PRIMARY KEY CHECK (id = 1), updated INTEGER NOT NULL)")
            db.execute("CREATE TABLE events (event_id TEXT PRIMARY KEY NOT NULL, expires INTEGER NOT NULL)")
            db.execute(f"PRAGMA user_version = {VERSION}")
        if _version(db) != VERSION:
            raise sqlite3.DatabaseError("Неизвестная версия базы HH Cinema")
        db.execute("SELECT event_id, expires FROM events LIMIT 0")
        db.execute("SELECT id, updated FROM health LIMIT 0")


def remember_event(db: sqlite3.Connection, event_id: str, expires: int) -> bool:
    """Регистрирует идентификатор события один раз, без содержимого сообщения."""
    with db:
        return (
            db.execute(
                "INSERT INTO events (event_id, expires) VALUES (?, ?) ON CONFLICT(event_id) DO NOTHING",
                (event_id, expires),
            ).rowcount
            == 1
        )


def heartbeat(db: sqlite3.Connection, now: int, *, ready: bool = True) -> None:
    with db:
        db.execute("DELETE FROM events WHERE expires <= ?", (now,))
        if ready:
            db.execute("INSERT OR REPLACE INTO health (id, updated) VALUES (1, ?)", (now,))
        else:
            db.execute("DELETE FROM health")


def healthy(state: Path, now: int) -> bool:
    uri = (state / DATABASE).resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            if _version(db) != VERSION:
                return False
            row = db.execute("SELECT updated FROM health WHERE id = 1").fetchone()
            return bool(row and type(row[0]) is int and 0 <= now - row[0] <= MAX_AGE)
    except sqlite3.Error:
        return False
