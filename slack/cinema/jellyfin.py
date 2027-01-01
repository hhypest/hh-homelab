"""Чтение закрытой медиатеки. Токен передаётся только локальному Jellyfin."""

import http.client
import json
import re
import time
from threading import Lock
from urllib.parse import urlencode

from .config import load_library

DENY = (
    "IsAdministrator",
    "EnableAllFolders",
    "EnableMediaPlayback",
    "EnableContentDeletion",
    "EnableContentDownloading",
    "EnableRemoteControlOfOtherUsers",
    "EnableRemoteAccess",
)


def verify(me, config):
    policy = me["Policy"]
    if (
        me["Id"] != config["user"]
        or me["Name"] != "hh_cinema"
        or policy["IsHidden"] is not True
        or any(policy[k] is not False for k in DENY)
        or policy.get("EnableContentDeletionFromFolders")
        or sorted(policy["EnabledFolders"]) != sorted(config["folders"])
    ):
        raise ValueError("Проверьте профиль HH Cinema")


def client_header(device):
    return f'MediaBrowser Client="HH Cinema", Device="NAS", DeviceId="{device}", Version="1"'


def get_json(config, path):
    conn = http.client.HTTPConnection("jellyfin", 8096, timeout=4)
    auth = client_header(config["device"]) + ', Token="' + config["token"] + '"'
    try:
        conn.request("GET", path, headers={"Authorization": auth})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError
        return json.load(response)
    except http.client.HTTPException:
        raise OSError from None
    finally:
        conn.close()


def local(row):
    if row.get("LocationType") != "FileSystem" or row.get("IsVirtualItem") or row.get("IsMissing"):
        return False
    sources = row.get("MediaSources")
    return isinstance(sources, list) and any(
        isinstance(src, dict) and type(src.get("Size")) is int and src["Size"] > 0 for src in sources
    )


class Library:
    def __init__(self, config, get=get_json):
        self.config = config
        self.get = get
        self.cache = {}
        self.lock = Lock()

    def rows(self, kind, parent="", *, fresh=False):
        key = kind, parent
        with self.lock:
            now = time.monotonic()
            self.cache = {k: v for k, v in self.cache.items() if v[0] > now}
            if not fresh and key in self.cache:
                return self.cache[key][1]
            self.cache.pop(key, None)
            verify(self.get(self.config, "/Users/Me"), self.config)
            rows = self._pages(kind, parent)
            if not rows:
                raise ValueError("Пустая выборка")
            self.cache[key] = now + 60, rows
            return rows

    def _pages(self, kind, parent):
        params = {
            "userId": self.config["user"],
            "includeItemTypes": kind,
            "recursive": "true",
            "isMissing": "false",
            "limit": 100,
            "sortBy": "SortName",
            "enableImages": "false",
            "enableUserData": "false",
            "fields": "ProviderIds" if kind == "Series" else "ProviderIds,MediaSources",
        }
        if parent:
            params["parentId"] = parent
        result = {}
        total = None
        while total is None or len(result) < total:
            page = self.get(self.config, "/Items?" + urlencode(dict(params, startIndex=len(result))))
            count = page["TotalRecordCount"]
            items = page["Items"]
            if (
                type(count) is not int
                or not 0 <= count <= 10000
                or (total is not None and total != count)
                or page["StartIndex"] != len(result)
                or not isinstance(items, list)
                or (not items and count)
                or len(items) + len(result) > count
            ):
                raise ValueError("Неполный каталог")
            total = count
            for item in items:
                ident = item["Id"]
                if (
                    not re.fullmatch("[a-f0-9]{32}", ident)
                    or ident in result
                    or item["Type"] != kind
                    or (parent and item["SeriesId"] != parent)
                ):
                    raise ValueError("Состав изменился")
                # Не сохраняем пути к файлам и подробности дорожек в кэше.
                result[ident] = {
                    k: item.get(k) for k in ("Id", "ProviderIds", "IndexNumber", "ParentIndexNumber", "IndexNumberEnd")
                } | {"local": local(item)}
        return list(result.values())


def connect_library(state):
    config = load_library(state)
    return Library(config) if config else None
