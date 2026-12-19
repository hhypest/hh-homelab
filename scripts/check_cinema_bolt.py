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
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(
            client,
            "auth_test",
            return_value=SlackResponse(
                client=client, http_verb="POST", api_url="test", req_args={}, data=auth, headers={}, status_code=200
            ),
        ),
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
        for button in greeting["blocks"][1]["elements"]:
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
        auth["team_id"] = "T111111111"
        try:
            application(config, Path(folder), client)
        except ValueError:
            return
        raise AssertionError("Принято другое рабочее пространство")


if __name__ == "__main__":
    main()
