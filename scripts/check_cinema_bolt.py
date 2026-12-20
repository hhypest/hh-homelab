"""Проверяем диспетчер Bolt в собранном образе без настоящего подключения."""

import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from cinema.config import Config
from cinema.database import DATABASE, initialize
from cinema.transport import application
from slack_bolt.request import BoltRequest
from slack_sdk import WebClient
from slack_sdk.web.slack_response import SlackResponse


def main():
    config = Config("socket", 5, 1800, 600, "T123456789", "U123456789", "A123456789")
    auth = {"ok": True, "team_id": config.workspace_id, "user_id": "U999999999", "bot_id": "B123456789"}
    client = WebClient(token="local-test")
    sent = Queue()
    published = Queue()
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(
            client,
            "auth_test",
            return_value=SlackResponse(
                client=client, http_verb="POST", api_url="test", req_args={}, data=auth, headers={}, status_code=200
            ),
        ),
        patch.object(client, "views_publish", side_effect=lambda **kw: published.put(kw)),
        patch.object(client, "chat_postMessage", side_effect=lambda **kw: sent.put(kw)),
    ):
        with closing(sqlite3.connect(Path(folder) / DATABASE)) as db:
            initialize(db)
        app = application(config, Path(folder), client)
        channel = "D123456789"
        body = {
            "type": "event_callback",
            "api_app_id": config.app_id,
            "team_id": config.workspace_id,
            "event_id": "Ev1234",
            "event": {
                "type": "message",
                "channel": channel,
                "user": config.owner_id,
                "text": "привет",
                "channel_type": "im",
                "ts": "1700000000.000001",
            },
        }
        assert app.dispatch(BoltRequest(body=body, mode="socket_mode")).status == 200
        greeting = sent.get(timeout=3)
        assert greeting["channel"] == channel
        buttons = [e for b in greeting["blocks"] if b["type"] == "actions" for e in b["elements"]]
        assert len(buttons) == 4
        for button in buttons:
            action = {
                "type": "block_actions",
                "api_app_id": config.app_id,
                "team": {"id": config.workspace_id},
                "user": {"id": config.owner_id},
                "message": {"user": auth["user_id"]},
                "channel": {"id": channel},
                "container": {"type": "message", "channel_id": channel},
                "actions": [dict(button, action_ts="1700000001.000001")],
            }
            assert app.dispatch(BoltRequest(body=action, mode="socket_mode")).status == 200
            assert sent.get(timeout=3)["channel"] == channel
        opened = body | {
            "event_id": "Ev1235",
            "event": {"type": "app_home_opened", "user": config.owner_id, "tab": "home"},
        }
        assert app.dispatch(BoltRequest(body=opened, mode="socket_mode")).status == 200
        page = published.get(timeout=3)
        assert page["user_id"] == config.owner_id and page["view"]["type"] == "home"
        choices = [e for b in page["view"]["blocks"] if b["type"] == "actions" for e in b["elements"]]
        cancel = next(e for e in choices if e["action_id"] == "cinema_cancel")
        view_click = {
            "type": "block_actions",
            "api_app_id": config.app_id,
            "team": {"id": config.workspace_id},
            "user": {"id": config.owner_id},
            "container": {"type": "view", "view_id": "V123456789"},
            "view": page["view"] | {"id": "V123456789"},
            "actions": [dict(cancel, action_ts="1700000002.100000")],
        }
        assert app.dispatch(BoltRequest(body=view_click, mode="socket_mode")).status == 200
        assert "очищен" in str(published.get(timeout=3)) and sent.empty()
        auth["team_id"] = "T111111111"
        try:
            application(config, Path(folder), client)
        except ValueError:
            return
        raise AssertionError("Принято другое рабочее пространство")


if __name__ == "__main__":
    main()
