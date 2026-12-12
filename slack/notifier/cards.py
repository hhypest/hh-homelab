"""Карточки Slack. Внешние поля выводятся только как plain_text."""

import re
from urllib.parse import urlsplit

SERVICES = ("radarr", "sonarr", "prowlarr", "jellyfin", "seerr", "homeassistant")
EVENTS = {
    "Grab": "📥 Началась загрузка",
    "Download": "✅ Импорт в библиотеку",
    "ImportComplete": "✅ Импорт завершён",
    "MovieAdded": "🎬 Фильм добавлен",
    "SeriesAdd": "📺 Сериал добавлен",
    "SeriesDelete": "🗑 Сериал удалён",
    "Rename": "📝 Файлы переименованы",
    "MovieDelete": "🗑 Фильм удалён",
    "MovieFileDelete": "🗑 Файл фильма удалён",
    "EpisodeFileDelete": "🗑 Файл серии удалён",
    "ManualInteractionRequired": "⚠️ Требуется ручное вмешательство",
    "Health": "⚠️ Обнаружена проблема",
    "HealthRestored": "✅ Работа восстановлена",
    "ApplicationUpdate": "📦 Приложение обновлено",
    "Test": "🧪 Проверка связи",
    "MEDIA_PENDING": "📩 Новая заявка",
    "MEDIA_AUTO_REQUESTED": "📩 Автоматическая заявка",
    "MEDIA_AUTO_APPROVED": "✅ Заявка одобрена автоматически",
    "MEDIA_APPROVED": "✅ Заявка одобрена",
    "MEDIA_DECLINED": "⛔ Заявка отклонена",
    "MEDIA_AVAILABLE": "🎬 Доступно для просмотра",
    "MEDIA_FAILED": "⚠️ Ошибка обработки заявки",
    "ISSUE_CREATED": "💬 Новое обращение",
    "ISSUE_COMMENT": "💬 Новый комментарий",
    "ISSUE_RESOLVED": "✅ Обращение закрыто",
    "ISSUE_REOPENED": "💬 Обращение открыто повторно",
    "TEST_NOTIFICATION": "🧪 Проверка связи",
    "ItemAdded": "🎬 Новинка в Jellyfin",
    "PlaybackStart": "▶️ Начало просмотра",
    "PlaybackStop": "⏹ Просмотр остановлен",
    "AuthenticationFailure": "🔴 Неудачный вход",
    "AuthenticationSuccess": "🔑 Успешный вход",
    "UserLockedOut": "🔒 Учётная запись заблокирована",
    "PluginInstalled": "📦 Установлен плагин",
    "Generic": "ℹ️ Событие сервера",
    "Report": "📊 Состояние инфраструктуры",
}
ALERTS = {
    "Health",
    "HealthRestored",
    "ManualInteractionRequired",
    "ApplicationUpdate",
    "MEDIA_FAILED",
    "EpisodeFileDelete",
    "MovieFileDelete",
    "PluginInstalled",
    "Generic",
}
SECURITY = {"AuthenticationFailure", "AuthenticationSuccess", "UserLockedOut"}
QUIET = {"PlaybackStop", "AuthenticationSuccess", "Rename"}
IMPORTANT = {
    "MEDIA_AVAILABLE",
    "MEDIA_PENDING",
    "MEDIA_APPROVED",
    "MEDIA_DECLINED",
    "ISSUE_CREATED",
    "ItemAdded",
    "Test",
    "TEST_NOTIFICATION",
    "Download",
    "ImportComplete",
}


def clean(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = str(value).strip()
    if text.lower() in {"null", "none", "nil"} or "{{" in text or "}}" in text:
        return ""
    text = re.sub(
        r"(?i)(?:https?://|hooks\.slack\.com/|www\.)\S+|\b(?:xox\w-|xapp-)\S+|\b[a-f0-9]{32,}\b", "[скрыто]", text
    )
    text = re.sub(
        r"(?i)\b(?:api[ _-]?key|pass(?:word|key)|token|secret|authorization|bearer|пароль)\b.*", "[скрыто]", text
    )
    return text.replace("<", "‹").replace(">", "›").replace("@", "＠").replace("**", "").replace(chr(96), "")[:2600]


def join(*parts):
    return " · ".join(filter(None, map(clean, parts)))


def number(v):
    return int(str(v)) if re.fullmatch(r"[0-9]{1,16}", str(v)) else 0


def obj(value):
    return value if isinstance(value, dict) else {}


def jelly(data):
    width, height = number(data.get("width")), number(data.get("height"))
    if width and height:
        width, height = max(width, height), min(width, height)
    edge = max(width, height * 16 / 9)
    quality = next(
        (
            v
            for limit, v in [
                (3600, "2160p (4K)"),
                (2400, "1440p"),
                (1700, "1080p"),
                (1200, "720p"),
                (900, "576p"),
                (600, "480p"),
                (1, "SD"),
            ]
            if edge >= limit
        ),
        "",
    )
    codes = {
        "HEVC": "HEVC",
        "H265": "HEVC",
        "X265": "HEVC",
        "H264": "H.264",
        "X264": "H.264",
        "AC3": "AC-3",
        "EAC3": "E-AC-3",
        "TRUEHD": "TrueHD",
        "DCA": "DTS",
        "MPEG2VIDEO": "MPEG-2",
        "VC1": "VC-1",
    }

    def codec(key):
        value = clean(data.get(key)).upper()
        return codes.get(value, value)

    channels = {"1": "1.0", "2": "2.0", "6": "5.1", "8": "7.1"}.get(str(data.get("audioChannels")), "")
    audio = (codec("audioCodec") + " " + channels).strip() if codec("audioCodec") else ""
    method = clean(data.get("playMethod"))
    play = {
        "DirectPlay": "Прямое воспроизведение",
        "DirectStream": "🔄 DirectStream · копирование видео через кэш",
        "Transcode": "⚠️ транскодирование · может занять процессор NAS целиком.",
    }.get(method, method)
    ep = f"S{number(data.get('season')):02}E{number(data.get('episode')):02}" if data.get("episode") else ""
    return [
        join(data.get("series"), ep, data.get("item"), data.get("year")),
        join(data.get("user"), data.get("device"), data.get("client")),
        join(quality, codec("videoCodec"), audio),
        play,
        join(
            data.get("position"),
            "Просмотрено полностью" if str(data.get("playedToCompletion")).lower() == "true" else "",
        ),
    ]


def arr_lines(data):
    media = obj(data.get("movie")) or obj(data.get("series"))
    file = obj(data.get("movieFile")) or obj(data.get("episodeFile")) or obj(data.get("release"))
    size = number(file.get("size"))
    episodes = data.get("episodes")
    parts = []
    if isinstance(episodes, list):
        for ep in episodes[:60]:
            if isinstance(ep, dict):
                parts.append(f"S{number(ep.get('seasonNumber')):02}E{number(ep.get('episodeNumber')):02}")
    return [
        join(media.get("title"), media.get("year")),
        ", ".join(parts),
        join(file.get("quality"), f"{size / 1073741824:.1f} ГБ" if size else "", file.get("releaseGroup")),
        join(file.get("indexer"), data.get("downloadClient")),
        clean(file.get("releaseTitle")) if not media else "",
        join(data.get("level"), data.get("type"), data.get("previousVersion"), data.get("version")),
        clean(data.get("message")),
    ]


def event(source, data):
    if source == "homeassistant":
        return "Report"
    return clean(data.get({"seerr": "type", "jellyfin": "event"}.get(source, "eventType")))


def route(source, kind, mode):
    if kind in SECURITY:
        return "security" if mode == "verbose" or kind not in QUIET else None
    if source in {"prowlarr", "homeassistant"} or kind in ALERTS:
        return None if source == "prowlarr" and kind == "Grab" and mode != "verbose" else "monitoring"
    if (mode == "minimal" and kind not in IMPORTANT) or (mode == "normal" and kind in QUIET):
        return None
    return "media"


def card(source, data, base=""):
    kind = event(source, data)
    label = "Home Assistant" if source == "homeassistant" else source.capitalize()
    heading = EVENTS.get(kind, "ℹ️ " + (kind or "Неопознанное событие"))
    if kind in {"Download", "ImportComplete"} and data.get("isUpgrade") is True:
        heading = "⬆️ Улучшено качество"
    if source == "jellyfin":
        lines = jelly(data)
    elif source == "seerr":
        manager = "Sonarr" if data.get("mediaType") == "tv" else "Radarr"
        lines = [
            clean(data.get("subject")),
            join(data.get("requestedBy"), data.get("issueBy")),
            clean(data.get("comment")),
            clean(data.get("message")),
            manager + " · Activity → Queue" if kind == "MEDIA_FAILED" else manager,
        ]
    elif source == "homeassistant":
        lines = [clean(data.get("message"))]
    else:
        lines = arr_lines(data)
    title = f"{label} · {heading}"[:145]
    body = "\n".join(filter(None, lines))[:2850].strip()
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": title}}]
    if body:
        blocks.append({"type": "section", "text": {"type": "plain_text", "text": body}})
    if base:
        url = urlsplit(base)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query:
            raise ValueError("Недопустимый адрес сервиса")
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Открыть " + label},
                        "url": base,
                        "action_id": "open_" + source,
                    }
                ],
            }
        )
    return {"text": title, "blocks": blocks, "unfurl_links": False, "unfurl_media": False}
