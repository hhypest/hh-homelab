"""Транспорт Slack Bolt. Сообщения SDK могут содержать данные запроса."""

import logging
import sqlite3
import time
from pathlib import Path
from threading import Event

from .config import Config, Credentials, load_account, order_user
from .database import heartbeat
from .dialog import handle
from .jellyfin import connect_library
from .menu import BUTTONS
from .seerr import connect as connect_catalog


def application(config: Config, state: Path, client, catalog=None):
    from slack_bolt import App

    auth = client.auth_test()
    if not auth.get("bot_id") or not auth.get("user_id") or auth.get("team_id") != config.workspace_id:
        raise ValueError("Учётная запись Slack не соответствует настройкам")
    app = App(client=client)

    def dispatch(body):
        try:
            handle(body, config, auth["user_id"], state, client.chat_postMessage, client.views_publish, catalog)
        except Exception:
            print("HH Cinema · ошибка обработки события", flush=True)

    @app.event("message")
    def message(body):
        dispatch(body)

    @app.event("app_home_opened")
    def home(body):
        dispatch(body)

    def click(ack, body):
        ack()
        dispatch(body)

    for action in BUTTONS:
        app.action(action)(click)
    return app


def connect(config: Config, state: Path, credentials: Credentials, catalog=None):
    from slack_bolt.adapter.socket_mode import SocketModeHandler
    from slack_sdk import WebClient

    client = WebClient(token=credentials.bot_token, timeout=10, retry_handlers=[])
    handler = SocketModeHandler(
        application(config, state, client, catalog),
        app_token=credentials.app_token,
        ping_interval=5,
        auto_reconnect_enabled=True,
        concurrency=2,
    )
    try:
        handler.connect()
    except Exception:
        handler.close()
        raise
    return handler


def serve(config: Config, state: Path, credentials: Credentials, db: sqlite3.Connection, stop: Event) -> int:
    # Контейнер обслуживает только это приложение. Исключаем вывод тел событий,
    # URL сессии и ответов Web API в журнал библиотеки, включая режим отладки.
    logging.disable(logging.CRITICAL)
    heartbeat(db, int(time.time()), ready=False)
    handler = None
    catalog = None
    try:
        account = load_account(state)
        if account:
            catalog = connect_catalog(account)
            catalog.library = connect_library(state)
            catalog.order_user = order_user(state)
        handler = connect(config, state, credentials, catalog)
        last_ok = time.monotonic()
        previous = None
        while not stop.is_set():
            now = int(time.time())
            connected = handler.client.is_connected()
            if connected:
                last_ok = time.monotonic()
            if previous != connected:
                print("HH Cinema · Socket Mode " + ("подключён" if connected else "переподключение"), flush=True)
                previous = connected
            heartbeat(db, now, ready=connected)
            if time.monotonic() - last_ok >= 90:
                # Если восстановление SDK не помогло, новый процесс получит новый URL.
                return 1
            stop.wait(10)
        return 0
    except Exception:
        print("HH Cinema · проверьте подключение к Slack, токены и базу", flush=True)
        return 1
    finally:
        heartbeat(db, int(time.time()), ready=False)
        if handler:
            handler.close()
        if catalog:
            catalog.close()
