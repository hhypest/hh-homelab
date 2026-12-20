"""Поиск в локальном Seerr. Запись разрешена только для входа в сеанс."""

import re
import time
from threading import Lock
from urllib.parse import quote, urlencode

from .database import Draft

BASE = "http://seerr:5055/api/v1/"
DENIED = "Нет доступа к каталогу. Проверь учётную запись HH Cinema и её права в Seerr."
UNAVAILABLE = "Seerr временно недоступен. Повтори поиск чуть позже."
LIMITED = "Слишком много запросов к каталогу. Подожди немного и повтори поиск."
INVALID = "Seerr вернул неожиданные данные. Попробуй повторить поиск."


class CatalogError(Exception):
    """Только безопасные сообщения для владельца."""


def clean(value, limit=200):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def names(item):
    return (clean(item.get("title") or item.get("name")), clean(item.get("originalTitle") or item.get("originalName")))


def year(item):
    date = clean(item.get("releaseDate") or item.get("firstAirDate"))
    return int(date[:4]) if re.match(r"^[12][0-9]{3}(?:-|$)", date) else None


def normal(text):
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def ranked(rows, draft: Draft, limit: int):
    needle = normal(draft.title)
    found = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, ident = row.get("mediaType"), row.get("id")
        if kind not in ("movie", "tv") or type(ident) is not int or not 0 < ident < 10**10:
            continue
        if (draft.kind and kind != draft.kind) or (draft.year and year(row) != draft.year):
            continue
        local, original = map(normal, names(row))
        if not (local or original):
            continue
        match = (
            3
            if local == needle
            else 2
            if original == needle
            else int(local.startswith(needle) or original.startswith(needle))
        )
        popularity = row.get("popularity")
        score = (match, popularity if type(popularity) in (float, int) else 0)
        key = (kind, ident)
        if key not in found or score > found[key][0]:
            found[key] = (score, row.copy())
    return [row for _, row in sorted(found.values(), key=lambda pair: pair[0], reverse=True)[:limit]]


def connect(account):
    import httpx

    client = httpx.Client(timeout=8, follow_redirects=False, trust_env=False)

    def request(method, url, **kwargs):
        try:
            return client.request(method, url, **kwargs)
        except httpx.TransportError:
            raise OSError from None

    return Catalog(account, request, client.close)


class Catalog:
    def __init__(self, account, request, close=None):
        self.account = account
        self.request = request
        self.close = close
        self.ready = False
        self.lock = Lock()
        self.genres = {}
        self.library = None
        self.seasons = {}
        self.retry_at = 0

    def _call(self, path, *, login=False):
        if self.retry_at > time.monotonic():
            raise CatalogError(LIMITED)
        for attempt in range(1 if login else 2):
            try:
                if login:
                    response = self.request("POST", BASE + "auth/local", json=self.account)
                else:
                    response = self.request("GET", BASE + path)
            except OSError:
                if not login and attempt == 0:
                    continue
                raise CatalogError(UNAVAILABLE) from None
            if response.status_code == 429:
                self.retry_at = time.monotonic() + 30
                raise CatalogError(LIMITED)
            if response.status_code in (401, 403):
                if not login and self.ready and not attempt:
                    self._login()
                    continue
                raise CatalogError(DENIED)
            if response.status_code >= 500 and not login and not attempt:
                continue
            if response.status_code != 200:
                raise CatalogError(UNAVAILABLE if response.status_code >= 500 else INVALID)
            try:
                return response.json()
            except ValueError:
                raise CatalogError(INVALID) from None
        raise CatalogError(UNAVAILABLE)

    def _login(self):
        self.ready = False
        self._call("auth/local", login=True)
        me = self._call("auth/me")
        if (
            not isinstance(me, dict)
            or type(me.get("permissions")) is not int
            or me["permissions"] != 0
            or me.get("email") != self.account["email"]
            or type(me.get("id")) is not int
            or me["id"] <= 1
        ):
            raise CatalogError(DENIED)
        self.ready = True

    def get(self, path):
        with self.lock:
            if not self.ready:
                self._login()
            return self._call(path)

    def labels(self, kind):
        cached = self.genres.get(kind)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            rows = self.get(f"genres/{kind}?language=ru-RU")
        except CatalogError:
            return cached[1] if cached else {}
        if not isinstance(rows, list):
            return {}
        labels = {g["id"]: clean(g.get("name"), 40) for g in rows if isinstance(g, dict) and type(g.get("id")) is int}
        self.genres[kind] = (time.monotonic() + 86400, labels)
        return labels

    def search(self, draft, limit):
        terms = [draft.title]
        if draft.year:
            terms.insert(0, f"{draft.title} year:{draft.year}")
        for term in terms:
            # Seerr отклоняет пробел в форме «+». Литерал «+» при этом должен остаться %2B.
            query = urlencode({"query": term, "page": 1, "language": "ru-RU"}, quote_via=quote)
            data = self.get("search?" + query)
            if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                raise CatalogError(INVALID)
            items = ranked(data["results"], draft, limit)
            if items:
                break
        for item in items:
            ids = item.get("genreIds")
            if isinstance(ids, list) and ids:
                labels = self.labels(item["mediaType"])
                item["genres"] = [{"name": labels[n]} for n in ids if type(n) is int and n in labels]
        return items

    def detail(self, kind, ident):
        if kind not in ("movie", "tv") or not re.fullmatch("[1-9][0-9]{0,9}", ident):
            raise CatalogError(INVALID)
        item = self.get(f"{kind}/{ident}?language=ru-RU")
        if not isinstance(item, dict) or item.get("id") != int(ident) or not any(names(item)):
            raise CatalogError(INVALID)
        return item | {"mediaType": kind}
