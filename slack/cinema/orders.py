"""Одноразовое подтверждение заявки владельцем из личного диалога."""

import json
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime

from .availability import ABSENT, ERRORS, MOSCOW, UNKNOWN, aired, episodes, match, number, number_id
from .database import DATABASE, save_draft
from .menu import STALE, buttons, plain
from .seerr import CatalogError, names, year

START = {"cinema_order": "movie", "cinema_choose": "tv"}
ACTIONS = {
    *START,
    "cinema_all",
    "cinema_first",
    "cinema_review",
    "cinema_confirm",
    "cinema_edit",
    *(f"cinema_pick_{i}" for i in range(40)),
}
BLOCKED = "Заказ недоступен. Проверь наличие и текущие заявки в Seerr."
CHANGED = "Состав или доступность изменились. Обнови поиск. Заявка не отправлена."
UNCERTAIN = "Не удалось сверить данные. Заявка не отправлена. Повтори поиск позже."


def enabled(catalog):
    return catalog is not None and catalog.ordering is True


def offer(item):
    status = (item.get("mediaInfo") or {}).get("status")
    state = item.get("_availability")
    if state is None or state == UNKNOWN:
        return None
    if item["mediaType"] == "movie":
        return "cinema_order" if state == ABSENT and status in (None, 1, 7) else None
    if status in (5, 6) or "Все вышедшие" in state:
        return None
    if state == ABSENT or "Частично" in state:
        return "cinema_choose"
    return None


def unrequested(media, kind):
    """Seerr не принимает повторную заявку даже на частично занятый сезон."""
    status = media.get("status")
    if media and (type(status) is not int or status not in (1, 2, 3, 4, 7)):
        raise CatalogError(BLOCKED)
    if kind == "movie" and status not in (None, 1, 7):
        raise CatalogError(BLOCKED)
    blocked = set()
    for season in media.get("seasons") or []:
        sn = number(season["seasonNumber"], 0)
        if type(season.get("status")) is not int or season["status"] not in (1, 7):
            blocked.add(sn)
    for request in media.get("requests") or []:
        if request.get("is4k") is True or request.get("status") in (3, 5):
            continue
        if kind == "movie" or not request.get("seasons"):
            raise CatalogError(BLOCKED)
        blocked.update(number(s["seasonNumber"], 0) for s in request["seasons"])
    if status in (2, 3) and not blocked:
        raise CatalogError(BLOCKED)
    return blocked


def inspect_title(api, kind, ident):
    item = api.detail(kind, str(ident))
    if item["mediaType"] != kind or number_id(item["id"]) != ident:
        raise ValueError
    media = item.get("mediaInfo") or {}
    blocked = unrequested(media, kind)
    today = datetime.now(MOSCOW).date()
    title = names(item)[0] or names(item)[1]
    if not title or not year(item):
        raise ValueError
    options = []
    if kind == "movie":
        if date.fromisoformat(item["releaseDate"]) > today:
            raise CatalogError("Фильм ещё не вышел. Заявка не отправлена.")
        if match(item, api.library.rows("Movie", fresh=True)):
            raise CatalogError("Фильм уже есть в Jellyfin. Заявка не отправлена.")
    else:
        row = match(item, api.library.rows("Series", fresh=True))
        present = set()
        if row:
            present = {sn for sn, _ in episodes(api.library.rows("Episode", row["Id"], fresh=True))}
        seen = set()
        deadline = time.monotonic() + 12
        for season in item["seasons"]:
            sn = number(season["seasonNumber"], 0)
            if not sn:
                continue
            if sn in seen:
                raise ValueError
            seen.add(sn)
            if len(seen) > 40:
                raise CatalogError("Слишком много сезонов для выбора в Slack. Открой сериал в Seerr.")
            if sn in blocked or sn in present:
                continue
            count = number(season["episodeCount"], 0)
            if not count:
                continue
            # В Seerr дата сезона иногда пустая даже у завершённых сериалов.
            if season.get("airDate"):
                started = date.fromisoformat(season["airDate"]) <= today
            else:
                if time.monotonic() > deadline:
                    raise ValueError
                started = bool(aired(api, ident, sn, count, today, fresh=True))
            if started:
                options.append(sn)
        if not present.issubset(seen):
            raise ValueError
        if not options:
            raise CatalogError("Нет вышедших сезонов для заказа. Уже начатые сезоны проверяй в Sonarr.")
        options.sort()
    return {"title": title, "year": year(item), "kind": kind, "id": ident, "options": options}


def preview(data, revision, seconds):
    tv = data["kind"] == "tv"
    chosen = data["chosen"]
    lines = [
        ("📺 Сериал" if tv else "🎬 Фильм") + f" · {data['title']} ({data['year']})",
        f"TMDB {data['id']} · Обычная версия без 4K",
    ]
    if tv:
        lines.append("Выбранные сезоны — " + (", ".join(map(str, chosen)) or "пока нет"))
    actions = []
    if data["review"]:
        heading = "Подтвердить заявку?"
        lines.append(
            f"После подтверждения Seerr автоматически одобрит заявку и передаст её в {'Sonarr' if tv else 'Radarr'}."
        )
        lines.append(f"На подтверждение — {seconds} с. Загрузка зависит от наличия подходящей раздачи.")
        controls = ["cinema_confirm"]
        if tv:
            controls.append("cinema_edit")
        controls += ["cinema_back", "cinema_cancel"]
        actions.append(buttons(controls, revision))
        actions[-1]["elements"][0]["style"] = "primary"
    else:
        heading = "Выбор сезонов"
        lines.append(
            "Нажми номер, чтобы изменить выбор. Показаны только отсутствующие сезоны, которые начали выходить."
        )
        lines.append("Частично доступные сезоны и спецвыпуски исключены.")
        options = data["options"]
        for start in range(0, len(options), 5):
            group = buttons([f"cinema_pick_{i}" for i in range(start, min(start + 5, len(options)))], revision)
            for element, sn in zip(group["elements"], options[start : start + 5], strict=True):
                element["text"] = plain(f"✓ {sn}" if sn in chosen else str(sn))
                if sn in chosen:
                    element["style"] = "primary"
            actions.append(group)
        actions.append(buttons(["cinema_first", "cinema_all"], revision))
        actions.append(buttons((["cinema_review"] if chosen else []) + ["cinema_back", "cinema_cancel"], revision))
    return {
        "text": "\n".join([heading, *lines]),
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
        "blocks": [
            {"type": "header", "text": plain(heading)},
            {"type": "section", "text": plain("\n".join(lines))},
            *actions,
        ],
    }


def update(data, action):
    if data["kind"] != "tv" or data["review"] != (action == "cinema_edit"):
        raise CatalogError(STALE)
    options = data["options"]
    data["review"] = False
    if action.startswith("cinema_pick_"):
        index = int(action.split("_")[-1])
        if index >= len(options):
            raise CatalogError(STALE)
        data["chosen"] = sorted(set(data["chosen"]) ^ {options[index]})
    elif action == "cinema_all":
        data["chosen"] = options[:]
    elif action == "cinema_first":
        data["chosen"] = options[:1]
    elif action == "cinema_review" and data["chosen"]:
        data["review"] = True
    elif action != "cinema_edit":
        raise CatalogError(STALE)


def current(db, scope, rev, now):
    row = db.execute(
        "SELECT expires FROM draft WHERE scope=? AND revision=? AND expires>?", (scope, rev, now)
    ).fetchone()
    if not row:
        raise CatalogError(STALE)
    return row[0]


def reserve(db, scope, data, now):
    # Сохраняем блокировку до POST. После тайм-аута результат на сервере может быть успешным.
    keys = [f"submit:{scope}:{data['kind']}:{data['id']}:{sn}" for sn in (data["chosen"] or [0])]
    for key in keys:
        if db.execute("SELECT 1 FROM events WHERE event_id=? AND expires>?", (key, now)).fetchone():
            raise CatalogError("Заявка уже отправлялась. Проверь Seerr. Повтор заблокирован на сутки.")
    db.executemany("INSERT OR REPLACE INTO events VALUES (?,?)", [(k, now + 86400) for k in keys])


def advance(api, config, state, scope, request, draft):
    action = request.action
    rev = request.revision
    if not enabled(api) or not request.channel or not draft.title:
        raise CatalogError(STALE)
    if action in START:
        kind, ident = request.target
        if kind != START[action] or (draft.kind and draft.kind != kind):
            raise CatalogError(STALE)
        data = inspect_title(api, kind, int(ident))
        data.update(chosen=data["options"][:1], review=kind == "movie", channel=request.channel)
    else:
        with closing(sqlite3.connect(state / DATABASE)) as db:
            row = db.execute(
                "SELECT data FROM checkout WHERE revision=? AND expires>?", (rev, int(time.time()))
            ).fetchone()
        if not row:
            raise CatalogError(STALE)
        data = json.loads(row[0])
        if data["channel"] != request.channel:
            raise CatalogError(STALE)
        if action == "cinema_confirm":
            if not data["review"]:
                raise CatalogError(STALE)
            check = inspect_title(api, data["kind"], data["id"])
            if any(data[k] != v for k, v in check.items()) or not set(data["chosen"]).issubset(check["options"]):
                raise CatalogError(CHANGED)
        else:
            update(data, action)
    with closing(sqlite3.connect(state / DATABASE)) as db, db:
        db.execute("PRAGMA secure_delete = ON")
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        expires = current(db, scope, rev, now)
        if (
            action not in START
            and not db.execute("SELECT 1 FROM checkout WHERE revision=? AND expires>?", (rev, now)).fetchone()
        ):
            raise CatalogError(STALE)
        revision = save_draft(db, scope, draft, expires)
        if action == "cinema_confirm":
            reserve(db, scope, data, now)
        else:
            until = min(expires, now + config.confirmation_seconds) if data["review"] else expires
            db.execute("INSERT INTO checkout VALUES(1,?,?,?)", (revision, until, json.dumps(data)))
            return preview(data, revision, until - now)
    result = api.submit(data["kind"], data["id"], data["chosen"])
    return {
        "text": f"{data['title']} ({data['year']})\n{result}",
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
    }


def order_page(*args):
    try:
        return advance(*args)
    except CatalogError as exc:
        return {"text": str(exc)}
    except ERRORS:
        return {"text": UNCERTAIN}
