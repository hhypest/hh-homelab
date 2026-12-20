"""Проверка источника и атомарные переходы личного диалога HH Cinema."""

import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .database import DATABASE, load_draft, reserve_event, save_draft
from .menu import BUTTONS, MUTATIONS, STALE, render, transition

DAY = 86400


@dataclass(frozen=True)
class Request:
    key: str
    channel: str = ""
    text: str = ""
    action: str = ""
    revision: str = ""


def identify(body: dict, config: Config, bot_user: str) -> Request | None:
    if (
        config.mode != "socket"
        or body.get("api_app_id") != config.app_id
        or body.get("is_ext_shared_channel")
        or config.owner_id == bot_user
    ):
        return None
    if body.get("type") == "event_callback":
        event, key = body.get("event"), body.get("event_id")
        if (
            not isinstance(event, dict)
            or body.get("team_id") != config.workspace_id
            or event.get("user") != config.owner_id
            or event.get("team", config.workspace_id) != config.workspace_id
            or any(k in event for k in ("subtype", "bot_id", "bot_profile", "app_id", "hidden"))
            or not isinstance(key, str)
            or not re.fullmatch(r"Ev[A-Za-z0-9]{1,64}", key)
        ):
            return None
        if event.get("type") == "app_home_opened":
            return Request(key, action="cinema_refresh") if event.get("tab") == "home" else None
        if event.get("type") != "message" or event.get("channel_type") != "im":
            return None
        channel, text = event.get("channel"), event.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        request = Request(key, channel, text.strip())
    elif body.get("type") == "block_actions":
        if not all(isinstance(body.get(k), dict) for k in ("team", "user", "container")):
            return None
        actions = body.get("actions")
        if (
            body["team"].get("id") != config.workspace_id
            or body["user"].get("id") != config.owner_id
            or body["user"].get("team_id", config.workspace_id) != config.workspace_id
            or not isinstance(actions, list)
            or len(actions) != 1
            or not isinstance(actions[0], dict)
            or actions[0].get("type") != "button"
        ):
            return None
        action, stamp = actions[0].get("action_id"), actions[0].get("action_ts")
        revision = actions[0].get("value", "")
        if not isinstance(action, str) or action not in BUTTONS:
            return None
        if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{10}\.[0-9]{1,9}", stamp):
            return None
        if not isinstance(revision, str) or (action in MUTATIONS and not re.fullmatch("[a-f0-9]{24}", revision)):
            return None
        key = f"{action}:{stamp}"
        container = body["container"]
        if container.get("type") == "view":
            view = body.get("view")
            if (
                not isinstance(view, dict)
                or view.get("type") != "home"
                or view.get("callback_id") != "cinema_home"
                or not view.get("id")
                or container.get("view_id") != view["id"]
                or view.get("app_id", config.app_id) != config.app_id
                or view.get("team_id", config.workspace_id) != config.workspace_id
            ):
                return None
            return Request(key, action=action, revision=revision)
        if not all(isinstance(body.get(k), dict) for k in ("message", "channel")):
            return None
        channel = body["channel"].get("id")
        if (
            body["message"].get("user") != bot_user
            or container.get("type") != "message"
            or container.get("channel_id") != channel
            or action == "cinema_refresh"
        ):
            return None
        request = Request(key, channel, action=action, revision=revision)
    else:
        return None
    if isinstance(channel, str) and re.fullmatch("D[A-Z0-9]{8,20}", channel):
        return request
    return None


def handle(body: dict, config: Config, bot_user: str, state: Path, send, publish=None) -> None:
    request = identify(body, config, bot_user)
    if request is None or (not request.channel and publish is None):
        return
    scope = f"{config.workspace_id}:{config.app_id}:{config.owner_id}"
    # Один писатель проверяет ревизию и меняет черновик вместе с резервированием события.
    # Сетевой вызов выполняется после фиксации изменений, без блокировки базы.
    with closing(sqlite3.connect(state / DATABASE)) as db, db:
        db.execute("PRAGMA secure_delete = ON")
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        if not reserve_event(db, request.key, now + DAY):
            return
        revision, draft = load_draft(db, scope, now)
        changed = None
        if request.action in MUTATIONS and request.revision != revision:
            note = STALE
        else:
            changed, note = transition(draft, request.text, request.action)
            if changed is not None:
                draft = changed
                revision = save_draft(db, scope, draft, now + config.selection_seconds)
    if request.channel:
        if changed is None and note not in {"", STALE, "Текущий запрос"}:
            send(channel=request.channel, text=note)
        else:
            send(channel=request.channel, **render(draft, revision, note, False))
        print("HH Cinema · ответ отправлен", flush=True)
    else:
        publish(user_id=config.owner_id, view=render(draft, revision, note, True))
        print("HH Cinema · главная обновлена", flush=True)
