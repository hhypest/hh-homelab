"""Сверка доступности по типу, внешним идентификаторам и номерам вышедших эпизодов."""

import re
import time
from datetime import date, datetime, timedelta, timezone

from .seerr import CatalogError

UNKNOWN = "⚠️ Наличие не подтверждено"
ABSENT = "⚪ Нет в медиатеке"
PRESENT = "🟢 В медиатеке"
MOSCOW = timezone(timedelta(hours=3))
ERRORS = (OSError, CatalogError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError)


def match(item, rows):
    media = item.get("mediaInfo") or {}
    extra = item.get("externalIds") or {}
    target = {"tmdb": str(item["id"])}
    for name in ("imdb", "tvdb"):
        values = {str(v).lower() for obj in (item, extra, media) if (v := obj.get(name + "Id"))}
        if len(values) > 1:
            raise ValueError
        if values:
            target[name] = values.pop()
    if media.get("tmdbId") and str(media["tmdbId"]) != target["tmdb"]:
        raise ValueError
    internal = (media.get("jellyfinMediaId") or "").lower().replace("-", "")
    matches = []
    uncertain = False
    for row in rows:
        ids = {k.lower(): str(v).lower() for k, v in (row["ProviderIds"] or {}).items() if v}
        common = ids.keys() & target.keys()
        if not re.fullmatch("[1-9][0-9]*", ids.get("tmdb", "")):
            uncertain = True
        if any(ids[k] == target[k] for k in common) or row["Id"] == internal:
            if not common or any(ids[k] != target[k] for k in common) or (internal and internal != row["Id"]):
                raise ValueError
            matches.append(row)
    if len(matches) > 1 or (not matches and (internal or uncertain or media.get("status") in (4, 5))):
        raise ValueError
    return matches[0] if matches else None


def number(value, low=1):
    if type(value) is not int or not low <= value <= 9999:
        raise ValueError
    return value


def episodes(rows):
    found = set()
    for row in rows:
        sn = number(row["ParentIndexNumber"], 0)
        if not sn:
            continue
        start = number(row["IndexNumber"])
        end = start if row["IndexNumberEnd"] is None else number(row["IndexNumberEnd"], start)
        if not row["local"] or end - start > 100:
            raise ValueError
        found.update((sn, num) for num in range(start, end + 1))
    if not found:
        raise ValueError
    return found


def aired(catalog, ident, sn, expected, today, fresh):
    key = ident, sn
    now = time.monotonic()
    with catalog.lock:
        cached = catalog.seasons.get(key)
    if fresh or not cached or cached[0] <= now or len(cached[1]) != expected:
        data = catalog.get(f"tv/{ident}/season/{sn}?language=ru-RU")
        dates = {}
        for episode in data["episodes"]:
            num = number(episode["episodeNumber"])
            if (
                num in dates
                or number(episode["seasonNumber"]) != sn
                or number_id(episode.get("showId", ident)) != ident
            ):
                raise ValueError
            dates[num] = date.fromisoformat(episode["airDate"])
        if len(dates) != expected:
            raise ValueError
        with catalog.lock:
            if len(catalog.seasons) >= 128:
                catalog.seasons.clear()
            catalog.seasons[key] = now + 900, dates
    else:
        dates = cached[1]
    return {(sn, n) for n, d in dates.items() if d <= today}


def number_id(value):
    if type(value) is not int or not 0 < value < 10**10:
        raise ValueError
    return value


def breakdown(catalog, item, found, fresh):
    today = datetime.now(MOSCOW).date()
    counts = {}
    for season in item["seasons"]:
        sn = number(season["seasonNumber"], 0)
        if not sn:
            continue
        if sn in counts:
            raise ValueError
        counts[sn] = number(season["episodeCount"], 0)
    if not counts or len(counts) > 40:
        raise ValueError
    needed = set()
    lines = []
    deadline = time.monotonic() + 12
    for sn, count in sorted(counts.items()):
        if not count:
            continue
        if time.monotonic() > deadline:
            raise ValueError
        expected = aired(catalog, number_id(item["id"]), sn, count, today, fresh)
        if not expected:
            continue
        needed.update(expected)
        have = len(expected & found)
        icon = "🟢" if have == len(expected) else "🟡" if have else "⚪"
        lines.append(f"{icon} Сезон {sn} · {have}/{len(expected)}")
    if not needed or found - needed:
        raise ValueError
    status = "🟢 Все вышедшие серии в медиатеке" if found == needed else "🟡 Частично в медиатеке"
    return "\n".join([status, *lines, f"Всего серий · {len(found)}/{len(needed)}"])


def check(catalog, item, detail, rows, fresh):
    row = match(item, rows)
    if not row:
        return ABSENT
    if item["mediaType"] == "movie":
        return PRESENT if row["local"] else UNKNOWN
    found = episodes(catalog.library.rows("Episode", row["Id"], fresh=fresh))
    if not detail:
        return (
            f"🟢 В медиатеке · серий {len(found)}"
            if (item.get("mediaInfo") or {}).get("status") != 4
            else f"🟡 Частично в медиатеке · серий {len(found)}"
        )
    return breakdown(catalog, item, found, fresh)


def annotate(catalog, items, detail, fresh=False):
    groups = {}
    for item in items:
        kind = "Movie" if item["mediaType"] == "movie" else "Series"
        try:
            if kind not in groups:
                groups[kind] = None
                groups[kind] = catalog.library.rows(kind, fresh=fresh)
            status = check(catalog, item, detail, groups[kind], fresh) if groups[kind] else UNKNOWN
        except ERRORS:
            status = UNKNOWN
        item["_availability"] = status
