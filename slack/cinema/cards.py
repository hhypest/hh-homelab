"""Карточки выдачи и подробностей. Текст каталога не интерпретируется как разметка Slack."""

import re

from . import orders
from .availability import UNKNOWN, annotate
from .menu import KINDS, buttons, plain
from .seerr import CatalogError, clean, names, year

STATES = {
    2: "🟠 Ожидает одобрения",
    3: "🔵 В обработке",
    4: "🟡 Частично доступно",
    5: "🟢 Доступно",
    6: "🔴 Заблокировано",
    7: "⚫ Удалено",
}
NOTICE = "Наличие по данным Seerr · Сверка с Jellyfin и заявки пока отключены"


def info(item, detailed):
    movie = item["mediaType"] == "movie"
    name, original = names(item)
    label = name or original
    date = year(item)
    lines = [label + (f" ({date})" if date else "")]
    if name and original and original.casefold() != name.casefold():
        lines.append(original)
    facts = ["🎬 Фильм" if movie else "📺 Сериал"]
    genres = item.get("genres")
    if isinstance(genres, list):
        labels = [clean(g.get("name"), 40) for g in genres if isinstance(g, dict)]
        facts.extend([g for g in labels if g][:2])
    rating, votes = item.get("voteAverage"), item.get("voteCount")
    if type(votes) is int and votes > 0 and type(rating) in (float, int) and 0 < rating <= 10:
        facts.append(f"⭐ {rating:.1f}".replace(".", ","))
    if detailed:
        runtime = item.get("runtime")
        if movie and type(runtime) is int and runtime > 0:
            facts.append(f"{runtime} мин")
        seasons = item.get("seasons")
        if not movie and isinstance(seasons, list):
            counts = [
                s["episodeCount"]
                for s in seasons
                if isinstance(s, dict)
                and type(s.get("seasonNumber")) is int
                and s["seasonNumber"] > 0
                and type(s.get("episodeCount")) is int
                and s["episodeCount"] > 0
            ]
            if counts:
                facts.extend([f"Сезонов — {len(counts)}", f"Серий — {sum(counts)}"])
    lines.append(" · ".join(facts))
    media = item.get("mediaInfo")
    status = media.get("status") if isinstance(media, dict) else None
    if "_availability" in item:
        lines.append(item["_availability"])
        if type(status) is int and status in (2, 3, 6):
            lines.append("Seerr · " + STATES[status])
    else:
        lines.append(STATES.get(status if type(status) is int else 0, "⚪ Наличие не подтверждено"))
    return "\n".join(lines)


def section(item, detailed):
    text = info(item, detailed)
    block = {"type": "section", "text": plain(text)}
    path = item.get("posterPath")
    if isinstance(path, str) and re.fullmatch(r"/[a-zA-Z0-9_-]{1,128}\.(?:jpg|jpeg|png)", path):
        block["accessory"] = {
            "type": "image",
            "image_url": "https://image.tmdb.org/t/p/w342" + path,
            "alt_text": text.splitlines()[0],
        }
    return block


def catalog_page(catalog, draft, revision, target, limit, home, fresh=False):
    detail = bool(target)
    heading = "🎟️ Подробнее" if detail else "🔎 Результаты поиска"
    blocks = [{"type": "header", "text": plain(heading)}]
    query = " · ".join(filter(None, (draft.title, KINDS[draft.kind], str(draft.year or ""))))
    blocks.append({"type": "context", "elements": [plain(query)]})
    summary = [heading, query]
    try:
        rows = [catalog.detail(*target)] if detail else catalog.search(draft, limit)
    except CatalogError as exc:
        rows = []
        reason = str(exc)
    else:
        reason = "Совпадений нет. Уточни название, измени тип или попробуй без года."
    if not rows:
        summary.append(reason)
        blocks.append({"type": "section", "text": plain(reason)})
    enabled = catalog.library is not None
    if enabled:
        rows = [r.copy() for r in rows]
        annotate(catalog, rows, detail, fresh)
    retry = any(r.get("_availability") == UNKNOWN for r in rows)
    for row in rows:
        card = section(row, detail)
        blocks.extend([{"type": "divider"}, card])
        summary.append(card["text"]["text"])
        value = f"{revision}:{row['mediaType']}:{row['id']}"
        order = orders.offer(row) if not home and orders.enabled(catalog) else None
        if detail:
            overview = clean(row.get("overview"), 900)
            if overview:
                blocks.append({"type": "section", "text": plain(overview)})
            if order:
                blocks.append(buttons([order], value))
        else:
            blocks.append(buttons(["cinema_detail"] + ([order] if order else []), value))
    blocks.append({"type": "divider"})
    if detail:
        if retry:
            blocks.append(buttons(["cinema_check"], f"{revision}:{target[0]}:{target[1]}"))
        controls = ["cinema_back"]
    else:
        controls = ["cinema_retry"] if not rows or retry else []
        controls += ["cinema_any"] if draft.kind else ["cinema_movie", "cinema_tv"]
    blocks.append(buttons([*controls, "cinema_new", "cinema_cancel"], revision))
    notice = "Наличие по Jellyfin · Заявки и загрузки отключены" if enabled else NOTICE
    if orders.enabled(catalog):
        notice = "Наличие по Jellyfin · Заказ только после подтверждения в личном диалоге"
    blocks.append({"type": "context", "elements": [plain(notice)]})
    if home:
        blocks.append(buttons(["cinema_help", "cinema_refresh"], revision))
        return {"type": "home", "callback_id": "cinema_home", "blocks": blocks}
    return {
        "text": "\n\n".join(summary)[:3500],
        "blocks": blocks,
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
    }
