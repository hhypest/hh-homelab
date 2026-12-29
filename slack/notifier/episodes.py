"""Проверка нумерации в Jellyfin. Запуск с именем профиля создаёт отдельный сеанс."""

import getpass
import hashlib
import http.client
import json
import logging
import os
import re
import sys
import time
import uuid
import warnings
from collections import Counter, defaultdict
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlencode

from .cards import clean

SESSION = Path("/state/episodes.json")
LOG = logging.getLogger("slack.episodes")
PERIOD = 300
LABEL = re.compile(r"(?<!\w)S(\d{1,4})E(\d{1,5})(?!\d)", re.I)


def request(path, auth, body=None):
    conn = http.client.HTTPConnection("jellyfin", 8096, timeout=15)
    try:
        payload = json.dumps(body).encode() if body is not None else None
        conn.request(
            "POST" if payload else "GET", path, payload, {"Authorization": auth, "Content-Type": "application/json"}
        )
        reply = conn.getresponse()
        if reply.status == 204:
            return None
        if reply.status != 200:
            raise ValueError(f"HTTP {reply.status}")
        return json.load(reply)
    finally:
        conn.close()


def read_episodes(session):
    params = {
        "userId": session["user"],
        "recursive": "true",
        "includeItemTypes": "Episode",
        "fields": "Path",
        "enableImages": "false",
        "enableUserData": "false",
        "isMissing": "false",
        "limit": 500,
        "sortBy": "SortName",
    }
    rows = {}
    total = None
    while total is None or len(rows) < total:
        page = request("/Items?" + urlencode(dict(params, startIndex=len(rows))), session["auth"])
        if total is None:
            total = page["TotalRecordCount"]
        items = page["Items"]
        if (
            type(total) is not int
            or total < 0
            or total != page["TotalRecordCount"]
            or page["StartIndex"] != len(rows)
            or not isinstance(items, list)
            or (not items and total)
            or len(rows) + len(items) > total
        ):
            raise ValueError("Неполный ответ Jellyfin")
        for item in items:
            if not item["Id"] or item["Id"] in rows or item["Type"] != "Episode":
                raise ValueError("Состав медиатеки изменился во время опроса")
            rows[item["Id"]] = item
    return list(rows.values())


def provision(path, username):
    if path.exists() or path.is_symlink():
        raise ValueError("Сеанс уже существует")
    client = f'MediaBrowser Client="HH Episodes", Device="NAS", DeviceId="{uuid.uuid4().hex}", Version="1"'
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        login = request(
            "/Users/AuthenticateByName", client, {"Username": username, "Pw": getpass.getpass("Jellyfin password: ")}
        )
    auth = client + ', Token="' + login["AccessToken"] + '"'
    try:
        user = login["User"]
        if user["Policy"]["IsAdministrator"] is not False or user["Name"] != username:
            raise ValueError("Нужен профиль без прав администратора")
        session = {"user": user["Id"], "auth": auth}
        count = len(read_episodes(session))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(session, stream)
        return count
    except Exception:
        with suppress(Exception):
            request("/Sessions/Logout", auth, {})
        raise


def valid(value):
    return type(value) is int and value >= 0


def problems(items):
    """Одна запись на сезон. Не считаем пропуски, одинаковые названия и число файлов в диапазоне ошибками."""
    groups = defaultdict(list)
    for row in items:
        if row.get("LocationType") == "Virtual":
            continue
        season = row.get("ParentIndexNumber")
        groups[row.get("SeriesId") or row.get("SeasonId") or row["Id"], season].append(row)
    issues = {}
    for (series, season), rows in groups.items():
        numbers = Counter()
        missing = mismatch = 0
        for row in rows:
            index = row.get("IndexNumber")
            if not valid(season) or not valid(index):
                missing += 1
                continue
            numbers[index] += 1
            name = Path(row.get("Path") or "").name
            label = LABEL.search(name)
            if label and tuple(map(int, label.groups())) != (season, index):
                mismatch += 1
        repeated = sum(n - 1 for n in numbers.values())
        if not any((repeated, missing, mismatch)):
            continue
        key = hashlib.sha256(json.dumps([series, season]).encode()).hexdigest()
        fingerprint = sorted((row["Id"], row.get("IndexNumber"), row.get("Path")) for row in rows)
        signature = hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest()
        title = clean(rows[0].get("SeriesName"))[:160] or "Без названия"
        label = f"Сезон {season}" if valid(season) else "Сезон не определён"
        lines = [f"{title} · {label}", f"Записей в Jellyfin — {len(rows)}, уникальных номеров — {len(numbers)}"]
        if repeated:
            lines.append(f"Повторяющихся номеров — {repeated}")
        if missing:
            lines.append(f"Без номера сезона или серии — {missing}")
        if mismatch:
            lines.append(f"Нумерация расходится с именем файла — {mismatch}")
        lines.append("Сверьте номера в Sonarr и Jellyfin. Проверьте имена файлов и отдельные версии серий.")
        issues[key] = (signature, "\n".join(lines))
    return issues


def record(queue, issues, previous):
    """Одновременно ставим сообщение в очередь и отмечаем отправленную ошибку."""
    with queue.lock, queue.db as db:
        db.execute("CREATE TABLE IF NOT EXISTS episode_alerts (season TEXT PRIMARY KEY, signature TEXT)")
        sent = dict(db.execute("SELECT season, signature FROM episode_alerts"))
        for key in sent.keys() - issues.keys():
            db.execute("DELETE FROM episode_alerts WHERE season=?", (key,))
        for key, (signature, text) in issues.items():
            if previous.get(key) != signature or sent.get(key) == signature:
                continue
            heading = "⚠️ Jellyfin · Проверьте нумерацию серий"
            message = {
                "text": heading,
                "blocks": [
                    {"type": "header", "text": {"type": "plain_text", "text": heading}},
                    {"type": "section", "text": {"type": "plain_text", "text": text}},
                ],
            }
            queue.enqueue(db, "media", message, time.time(), "")
            db.execute("INSERT OR REPLACE INTO episode_alerts VALUES (?, ?)", (key, signature))
    return {key: signature for key, (signature, _) in issues.items()}


def load_session():
    if SESSION.is_symlink() or SESSION.stat().st_mode & 0o077:
        raise ValueError("Проверьте права файла сеанса")
    return json.loads(SESSION.read_text(encoding="utf-8"))


def poll(queue, previous):
    try:
        items = read_episodes(load_session())
        issues = problems(items)
        state = record(queue, issues, previous)
        LOG.info("Jellyfin: записей %d, сезонов с ошибками %d", len(items), len(issues))
        return state
    except Exception as exc:
        LOG.warning("Не удалось проверить серии Jellyfin (%s)", type(exc).__name__)
        return {}


def run(queue):
    LOG.setLevel(logging.INFO)
    previous = {}
    while True:
        previous = poll(queue, previous)
        queue.scan_tick = time.monotonic()
        time.sleep(PERIOD)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.stdin.isatty():
        sys.exit("Запустите в терминале с именем пользователя Jellyfin")
    try:
        print("Jellyfin OK, episodes:", provision(SESSION, sys.argv[1]))
    except Exception as error:
        sys.exit(f"Проверьте профиль, соединение и файл сеанса ({type(error).__name__})")
