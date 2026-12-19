"""Личные диагностические команды. Текст запросов не сохраняется."""

import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .config import Config
from .database import DATABASE, remember_event

DAY = 86400
HELP = "Напиши «статус», «помощь» или ping. Поиск фильмов и сериалов пока в разработке."
STATUS = (
    "🎟 *Состояние HH Cinema*\n"
    "🟢 Slack подключён\n🟢 База данных доступна\n🟢 Владелец подтверждён\n"
    "⚪ Seerr и Jellyfin ожидают подключения\n\nВерсия 1.7.0 · разработка"
)
BUTTONS = {"cinema_status": "Статус", "cinema_help": "Помощь"}


def identify(body: dict, config: Config, bot_user: str) -> tuple[str, str, str] | None:
    """Доверяем только событиям собственного Socket Mode после проверки источника."""
    if config.mode != "socket" or body.get("api_app_id") != config.app_id:
        return None
    if body.get("type") == "event_callback":
        event = body.get("event")
        if not isinstance(event, dict) or body.get("team_id") != config.workspace_id:
            return None
        if (
            event.get("type") != "message"
            or event.get("channel_type") != "im"
            or event.get("user") != config.owner_id
            or event.get("user") == bot_user
            or event.get("team", config.workspace_id) != config.workspace_id
            or any(key in event for key in ("subtype", "bot_id", "bot_profile", "app_id", "hidden"))
            or body.get("is_ext_shared_channel")
        ):
            return None
        key, channel, text = body.get("event_id"), event.get("channel"), event.get("text")
        if not isinstance(key, str) or not re.fullmatch(r"Ev[A-Za-z0-9]{1,64}", key):
            return None
        if not isinstance(text, str) or not text.strip():
            return None
    elif body.get("type") == "block_actions":
        if not all(isinstance(body.get(k), dict) for k in ("team", "user", "message", "channel", "container")):
            return None
        channel = body["channel"].get("id")
        actions = body.get("actions")
        if (
            body["team"].get("id") != config.workspace_id
            or body["user"].get("id") != config.owner_id
            or body["user"].get("team_id", config.workspace_id) != config.workspace_id
            or body["message"].get("user") != bot_user
            or body["container"].get("type") != "message"
            or body["container"].get("channel_id") != channel
            or not isinstance(actions, list)
            or len(actions) != 1
            or not isinstance(actions[0], dict)
            or actions[0].get("type") != "button"
        ):
            return None
        action, stamp = actions[0].get("action_id"), actions[0].get("action_ts")
        if not isinstance(action, str) or action not in BUTTONS:
            return None
        if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{10}\.[0-9]{1,9}", stamp):
            return None
        key, text = f"{action}:{stamp}", BUTTONS[action]
    else:
        return None
    if not isinstance(channel, str) or not re.fullmatch("D[A-Z0-9]{8,20}", channel):
        return None
    return key, channel, text.strip().casefold()


def reply(command: str) -> dict:
    if command == "ping":
        return {"text": "Pong 🟢 HH Cinema на связи."}
    if command == "статус":
        return {"text": STATUS}
    if command == "помощь":
        return {"text": HELP}
    if command not in {"привет", "старт", "start"}:
        return {"text": "Пока такой команды нет. " + HELP}
    text = "🎟 *Добро пожаловать в HH Cinema!*\n\nЯ твой помощник в домашнем кинотеатре.\n" + HELP
    return {
        "text": text,
        "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
            {
                "type": "actions",
                "elements": [
                    {"type": "button", "action_id": key, "text": {"type": "plain_text", "text": label}}
                    for key, label in BUTTONS.items()
                ],
            },
        ],
    }


def handle(body: dict, config: Config, bot_user: str, state: Path, send) -> None:
    request = identify(body, config, bot_user)
    if request is None:
        return
    key, channel, text = request
    # У потока Bolt своё соединение. Сначала резервируем событие, затем отправляем
    # один ответ. При неопределённом исходе отправки не повторяем её вслепую.
    with closing(sqlite3.connect(state / DATABASE)) as db:
        if not remember_event(db, key, int(time.time()) + DAY):
            return
    send(channel=channel, **reply(text))
    print("HH Cinema · ответ отправлен", flush=True)
