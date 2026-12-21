"""Разбор названий и представление черновика в Slack Block Kit."""

import re
from dataclasses import replace

from .database import Draft

HELP = (
    "Напиши название на русском или английском. Можно добавить тип и год.\n"
    "Например, «Фильм Дюна 2021», «Сериал Чернобыль» или «Spider-Man 1994».\n"
    "Если год входит в название, возьми его целиком в кавычки.\n"
    "«Мой запрос» вернёт текущий запрос, «Отмена» очистит его. Новый запрос заменит прежний."
)
STATUS = (
    "🎟 *Состояние HH Cinema*\n"
    "🟢 Slack подключён\n🟢 База данных доступна\n🟢 Владелец подтверждён\n"
    "⚪ Seerr и Jellyfin ожидают подключения\n\nВерсия 1.7.0 · разработка"
)
NOTICE = "Пока доступна подготовка запроса. Поиск в каталоге и загрузки ещё не подключены."
STALE = "Эта кнопка устарела. Текущий запрос не изменён."
KINDS = {"movie": "Фильм", "tv": "Сериал", "": "Фильм или сериал"}
BUTTONS = {
    "cinema_order": "Заказать",
    "cinema_choose": "Выбрать сезоны",
    "cinema_all": "Все вышедшие",
    "cinema_first": "Первый доступный",
    "cinema_review": "К подтверждению",
    "cinema_confirm": "Подтвердить",
    "cinema_edit": "Изменить сезоны",
    **{f"cinema_pick_{i}": str(i) for i in range(40)},
    "cinema_detail": "Подробнее",
    "cinema_check": "Проверить снова",
    "cinema_back": "К результатам",
    "cinema_retry": "Повторить",
    "cinema_status": "Статус",
    "cinema_help": "Помощь",
    "cinema_movie": "🎬 Фильм",
    "cinema_tv": "📺 Сериал",
    "cinema_any": "Любой тип",
    "cinema_new": "Новый запрос",
    "cinema_cancel": "Отмена",
    "cinema_refresh": "Обновить",
}
MUTATIONS = {"cinema_movie", "cinema_tv", "cinema_any", "cinema_new", "cinema_cancel"}
PREFIX = re.compile(r"^(фильм|сериал|movie|series|tv)(?:\s*:\s*|\s+|$)", re.I)
YEAR = re.compile(r"\s+(?:(1[89][0-9]{2}|20[0-9]{2})|\((1[89][0-9]{2}|20[0-9]{2})\))$")


def parse(text: str, previous: Draft) -> Draft | None:
    text = " ".join(text.split()).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    if len(text) > 240 or re.search(r"[<>]|https?://|xox[baprs]-|xapp-", text, re.I):
        return None
    kind = previous.kind if not previous.title else ""
    if prefix := PREFIX.match(text):
        kind = "movie" if prefix[1].casefold() in {"movie", "фильм"} else "tv"
        text = text[prefix.end() :].strip()
        if not text:
            return Draft(kind)
    year = None
    if match := YEAR.search(text):
        year = int(match[1] or match[2])
        text = text[: match.start()].rstrip()
    if (text[0:1], text[-1:]) in {("«", "»"), ('"', '"'), ("“", "”")}:
        text = text[1:-1].strip()
    if not any(c.isalnum() for c in text) or len(text) > 200 or text.startswith("/"):
        return None
    return Draft(kind, text, year)


def summary(draft: Draft) -> str:
    if not draft.title:
        if draft.kind:
            return f"{KINDS[draft.kind]} · Напиши название в личном диалоге. Год можно указать в конце."
        return "Напиши название фильма или сериала в личном диалоге."
    year = f" · {draft.year}" if draft.year else ""
    return f"{draft.title}\n{KINDS[draft.kind]}{year}"


def transition(draft: Draft, text: str, action: str) -> tuple[Draft | None, str]:
    """None сохраняет прежнюю ревизию и срок действия."""
    if action in {"cinema_movie", "cinema_tv", "cinema_any"}:
        kind = action.removeprefix("cinema_")
        return replace(draft, kind="" if kind == "any" else kind), ""
    command = BUTTONS.get(action, text).casefold()
    if command in {"отмена", "cancel", "новый запрос"}:
        return Draft(), "Черновик очищен." if draft != Draft() else "Активного запроса нет."
    if command in {"мой запрос", "черновик"}:
        return None, "Текущий запрос" if draft != Draft() else "Активного запроса нет."
    if command in {"мои заявки", "медиатека"}:
        return None, "Заявки и медиатека появятся после подключения Seerr и Jellyfin."
    if command in {"привет", "старт", "start", "меню", "обновить"}:
        return None, ""
    if command in {"помощь", "help"}:
        return None, HELP
    if command == "статус":
        return None, STATUS
    if command == "ping":
        return None, "Pong 🟢 HH Cinema на связи."
    parsed = parse(text, draft)
    if parsed is None:
        return None, "Укажи название до 200 символов без ссылок, упоминаний и команд Slack."
    return parsed, ""


def plain(text: str) -> dict:
    return {"type": "plain_text", "text": text}


def buttons(names: list[str], revision: str) -> dict:
    elements = [{"type": "button", "action_id": key, "text": plain(BUTTONS[key]), "value": revision} for key in names]
    return {"type": "actions", "elements": elements}


def render(draft: Draft, revision: str, note: str, home: bool, search=False, ordering=False) -> dict:
    notice = "Поиск в Seerr · До пяти вариантов · Заявки и скачивания отключены" if search else NOTICE
    if ordering:
        notice = "Поиск Seerr · Наличие по Jellyfin · Заявка только после подтверждения в личном диалоге"
    active = draft != Draft()
    title = "Твой запрос" if active else "Что посмотрим сегодня?"
    heading = "🎟️ HH Cinema" if home or active or note else "🎟️ Добро пожаловать в HH Cinema!"
    info = summary(draft)
    if not home and not active:
        info = "Напиши название и год, например «Дюна 2021». Можно сначала выбрать тип."
    if home and not active:
        info = "Выбери тип или сразу напиши название и год. Например, «Дюна 2021»."
    if home and not draft.title:
        info += " Открой вкладку «Сообщения»."
    choices = ["cinema_movie", "cinema_tv"]
    if draft.title:
        choices = [key for key in choices if key != "cinema_" + draft.kind]
        if draft.kind:
            choices.append("cinema_any")
        if search:
            choices.append("cinema_back")
        choices.append("cinema_new")
    if draft.kind and not draft.title:
        choices.remove("cinema_" + draft.kind)
    if active:
        choices.append("cinema_cancel")
    blocks = [{"type": "header", "text": plain(heading)}]
    if note:
        blocks.append({"type": "section", "text": plain(note)})
    blocks.extend(
        [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
            {"type": "section", "text": plain(info)},
            buttons(choices, revision),
            {"type": "context", "elements": [plain(notice)]},
        ]
    )
    if home:
        blocks.extend(
            [
                {"type": "divider"},
                {"type": "section", "text": plain("🟢 На связи · Личный диалог")},
                buttons(["cinema_help", "cinema_refresh"], revision),
            ]
        )
        return {"type": "home", "callback_id": "cinema_home", "blocks": blocks}
    if not active:
        blocks.append(buttons(["cinema_status", "cinema_help"], revision))
    fallback = "\n".join(filter(None, (note, heading, info, notice)))
    return {"text": fallback, "mrkdwn": False, "unfurl_links": False, "unfurl_media": False, "blocks": blocks}
