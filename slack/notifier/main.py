"""Один процесс, один отправитель и локальная очередь SQLite."""

import hashlib
import hmac
import http.client
import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import episodes
from .cards import SERVICES, card, event, number, obj, route

LOG = logging.getLogger("slack")
CHANNELS = ("media", "monitoring", "security")
MAX_POSTS = 8
SENDER_TIMEOUT = 45
SCAN_TIMEOUT = episodes.PERIOD + 120


def retry_db(operation):
    """После успешной отправки повторяем отдельно фиксацию, без второго запроса в Slack."""
    for attempt in range(4):
        try:
            return operation()
        except sqlite3.OperationalError:
            if attempt == 3:
                raise
            delay = 2 ** attempt
            LOG.warning("SQLite временно недоступна, повтор через %d с", delay)
            time.sleep(delay)


def payload(channel, body, total, tries):
    if (channel not in CHANNELS or not isinstance(body, str) or type(total) is not int or total < 1
            or type(tries) is not int or not 0 <= tries < 10):
        raise ValueError
    msg = json.loads(body)
    if not isinstance(msg, dict) or not isinstance(msg.get("text"), str):
        raise ValueError
    blocks = msg.get("blocks")
    if not isinstance(blocks, list) or not blocks or not all(isinstance(b, dict) for b in blocks):
        raise ValueError
    if total == 1:
        return body
    summary = f"Событий импорта в группе: {total}"
    if len(blocks) > 1 and blocks[1]["type"] == "section":
        text = blocks[1]["text"]
        text["text"] = text["text"].split("\n", 1)[0][:240] + "\n" + summary
    else:
        blocks.insert(1, {"type": "section", "text": {"type": "plain_text", "text": summary}})
    return json.dumps(msg, ensure_ascii=False)


def config(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for channel in CHANNELS:
        if not re.fullmatch(
            r"https://hooks\.slack\.com/services/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]{16,}",
            cfg["hooks"][channel],
        ):
            raise ValueError("Проверьте адрес Slack")
    tokens = [cfg["tokens"][key] for key in SERVICES]
    if len(set(tokens)) != len(tokens) or any(not re.fullmatch("[a-f0-9]{64}", t) for t in tokens):
        raise ValueError("Для каждого источника нужен собственный ключ")
    if cfg["mode"] not in ("normal", "minimal", "verbose"):
        raise ValueError("Неизвестный режим")
    for key in SERVICES:
        card(key, {}, cfg.get("links", {}).get(key))
    return cfg


def post(hook, payload):
    client = http.client.HTTPSConnection("hooks.slack.com", timeout=10)
    try:
        client.request(
            "POST",
            hook.removeprefix("https://hooks.slack.com"),
            payload.encode(),
            {"Content-Type": "application/json; charset=utf-8"},
        )
        result = client.getresponse()
        return result.status, number(result.getheader("Retry-After"))
    finally:
        client.close()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def batch_key(source, kind, data):
    if source == "sonarr" and kind == "Download" and data.get("downloadId") and obj(data.get("series")).get("tvdbId"):
        return digest([source, data["downloadId"], data["series"]["tvdbId"], data.get("isUpgrade")])
    if source == "jellyfin" and kind == "ItemAdded" and data.get("series") and data.get("episode"):
        return digest([source, data["series"], data.get("season")])
    return ""


class Queue:
    def __init__(self, path, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, timeout=2, check_same_thread=False)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY, expires REAL);
          CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY,channel TEXT,body TEXT,
            due REAL,batch TEXT,total INTEGER DEFAULT 1,attempts INTEGER DEFAULT 0);
          CREATE TABLE IF NOT EXISTS limits(channel TEXT PRIMARY KEY,until REAL);
        """)
        self.tick = time.monotonic()
        self.scan_tick = None
        self.workers = []

    def healthy(self):
        now = time.monotonic()
        return (
            now - self.tick < SENDER_TIMEOUT
            and (self.scan_tick is None or now - self.scan_tick < SCAN_TIMEOUT)
            and all(worker.is_alive() for worker in self.workers)
        )

    def start(self, monitor):
        if monitor:
            self.scan_tick = time.monotonic()
        tasks = [("sender", self.run)]
        if monitor:
            tasks.append(("episodes", lambda: episodes.run(self)))
        for name, task in tasks:
            worker = threading.Thread(target=supervise, args=(name, task), name=name, daemon=True)
            self.workers.append(worker)
            worker.start()

    def add(self, source, data):
        kind = event(source, data)
        channel = route(source, kind, self.cfg["mode"])
        if not channel:
            return
        message = card(source, data, self.cfg.get("links", {}).get(source))
        batch = batch_key(source, kind, data) if self.cfg["mode"] != "verbose" else ""
        key = digest(
            [
                source,
                kind,
                message,
                data.get("downloadId"),
                data.get("itemId"),
                data.get("requestId"),
                obj(data.get("episodeFile")).get("id"),
                obj(data.get("movie")).get("id"),
            ]
        )
        tmdb = number(obj(data.get("movie")).get("tmdbId") or data.get("tmdbId"))
        if (
            self.cfg["mode"] != "verbose"
            and tmdb
            and (
                (source == "radarr"
                and kind == "Download"
                and not data.get("isUpgrade"))
                or (source == "seerr"
                and kind == "MEDIA_AVAILABLE"
                and data.get("mediaType") == "movie")
                or (source == "jellyfin"
                and kind == "ItemAdded"
                and data.get("itemType") == "Movie")
            )
        ):
            key = digest(["ready", tmdb])
        now = time.time()
        with self.lock, self.db as db:
            db.execute("DELETE FROM seen WHERE expires<=?", (now,))
            if not db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (key, now + (120 if tmdb else 30))).rowcount:
                return
            if (
                batch
                and db.execute(
                    "UPDATE jobs SET total=total+1 WHERE batch=? AND due>? AND attempts=0", (batch, now)
                ).rowcount
            ):
                return
            self.enqueue(db, channel, message, now + (30 if batch else 0), batch)

    @staticmethod
    def enqueue(db, channel, message, due, batch):
        if db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] >= 5000:
            raise OverflowError
        db.execute(
            "INSERT INTO jobs(channel,body,due,batch) VALUES(?,?,?,?)",
            (channel, json.dumps(message, ensure_ascii=False), due, batch),
        )

    def _next(self):
        now = time.time()
        with self.lock:
            return self.db.execute(
                """SELECT id,channel,body,total,attempts FROM jobs
              LEFT JOIN limits USING(channel) WHERE due<=? AND coalesce(until,0)<=?
              ORDER BY due,id LIMIT 1""",
                (now, now),
            ).fetchone()

    def _isolate(self, ident):
        with self.lock, self.db as db:
            db.execute("""CREATE TABLE IF NOT EXISTS quarantine(
                saved REAL, job_id INTEGER, channel TEXT, body TEXT, total INTEGER, attempts INTEGER)""")
            db.execute(
                "INSERT INTO quarantine SELECT ?,id,channel,body,total,attempts FROM jobs WHERE id=?",
                (time.time(), ident),
            )
            db.execute("DELETE FROM jobs WHERE id=?", (ident,))
            db.execute(
                "DELETE FROM quarantine WHERE rowid NOT IN (SELECT rowid FROM quarantine ORDER BY rowid DESC LIMIT 100)"
            )
        LOG.error("Некорректное задание %d перемещено в quarantine", ident)

    def step(self, send=post):
        row = retry_db(self._next)
        if row:
            ident, channel, body, total, tries = row
            try:
                message = payload(channel, body, total, tries)
                message.encode("utf-8")  # Проверка кодировки до выхода из обработки повреждённой строки.
            except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
                retry_db(lambda: self._isolate(ident))
            else:
                self._deliver(send, ident, channel, message, tries)
        self.tick = time.monotonic()

    def _deliver(self, send, ident, channel, body, tries):
        try:
            status, wait = send(self.cfg["hooks"][channel], body)
        except (OSError, http.client.HTTPException):
            status, wait = 503, 0
        retry_db(lambda: self._finish(ident, channel, tries, status, wait))

    def _finish(self, ident, channel, tries, status, wait):
        now = time.time()
        with self.lock, self.db as db:
            db.execute("INSERT OR REPLACE INTO limits VALUES(?,?)", (channel, now + max(1.05, wait)))
            retry = status in (408, 429) or status >= 500
            if retry and tries < 9:
                db.execute(
                    "UPDATE jobs SET attempts=attempts+1,due=? WHERE id=?",
                    (now + max(wait, min(900, 2 ** (tries + 1))), ident),
                )
            else:
                db.execute("DELETE FROM jobs WHERE id=?", (ident,))
            if status != 200:
                LOG.warning("Slack %s HTTP %d, попытка %d, повтор %s", channel, status, tries + 1, retry and tries < 9)

    def run(self):
        while True:
            self.step()
            time.sleep(0.25)


def supervise(name, task):
    try:
        task()
    except Exception as exc:
        LOG.error("Поток %s завершился с ошибкой %s", name, type(exc).__name__)


class Server(ThreadingHTTPServer):
    """Ограничиваем потоки до их создания. Два места сверх лимита POST для коротких проверок."""

    def __init__(self, address, queue):
        self.queue = queue
        self.slots = threading.BoundedSemaphore(MAX_POSTS + 2)
        self.posts = threading.BoundedSemaphore(MAX_POSTS)
        super().__init__(address, Handler)

    def service_actions(self):
        if not self.queue.healthy():
            LOG.error("Остановился рабочий поток или истёк срок проверки. Перезапуск уведомителя")
            raise SystemExit(1)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            with suppress(OSError):
                request.settimeout(0.1)
                request.sendall(b"HTTP/1.0 503 Busy\r\nContent-Length: 0\r\n\r\n")
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        LOG.warning("Не удалось обработать входящий запрос")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # URL содержит ключ.

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def reply(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.reply(200 if self.path == "/health" and self.server.queue.healthy() else 503)

    def do_POST(self):
        if not self.server.posts.acquire(blocking=False):
            return self.reply(503)
        try:
            return self.accept_event()
        finally:
            self.server.posts.release()

    def accept_event(self):
        q = self.server.queue
        length = number(self.headers.get("Content-Length"))
        if not 0 < length <= 262144:
            return self.reply(413)
        # Дочитать тело перед отказом, иначе TCP может сбросить соединение до ответа.
        body = self.rfile.read(length)
        parts = self.path.split("/")
        if (
            len(parts) != 3
            or parts[1] not in SERVICES
            or not hmac.compare_digest(parts[2].encode(), q.cfg["tokens"][parts[1]].encode())
        ):
            return self.reply(403)
        try:
            data = json.loads(body)
            if not isinstance(data, dict) or not data:
                raise ValueError
            json.dumps(data, ensure_ascii=False).encode()
            q.add(parts[1], data)
        except (ValueError, TypeError, RecursionError):
            return self.reply(400)
        except (OverflowError, sqlite3.Error):
            return self.reply(503)
        self.reply(200)


if __name__ == "__main__":
    os.umask(0o077)
    queue = Queue("/state/queue.db", config("/state/config.json"))
    logging.basicConfig()
    with Server(("0.0.0.0", 8796), queue) as server:
        queue.start(episodes.SESSION.exists())
        server.serve_forever()
