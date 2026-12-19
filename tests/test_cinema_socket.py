"""Личный диалог, отказы и восстановление без соединения со Slack."""

import json
import logging
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from threading import Event
from unittest.mock import Mock

import pytest
from cinema import transport
from cinema.config import Config, Credentials, load_config, load_credentials
from cinema.database import DATABASE, healthy, initialize
from cinema.dialog import handle
from cinema.main import run

CONFIG = Config("socket", 5, 1800, 600, "T123456789", "U123456789", "A123456789")
BOT = "U999999999"
CHAT = "D123456789"
KEYS = Credentials("xoxb-" + "example" * 4, f"xapp-1-{CONFIG.app_id}-" + "example" * 4)


@pytest.fixture
def state(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps(asdict(CONFIG)))
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps(asdict(KEYS)))
    path.chmod(0o600)
    with closing(sqlite3.connect(tmp_path / DATABASE)) as db:
        initialize(db)
    return tmp_path


def event(**changes):
    return {
        "type": "event_callback",
        "team_id": CONFIG.workspace_id,
        "api_app_id": CONFIG.app_id,
        "event_id": "Ev123456",
        "event": {
            "type": "message",
            "channel_type": "im",
            "channel": CHAT,
            "user": CONFIG.owner_id,
            "text": "ping",
            **changes,
        },
    }


def action():
    return {
        "type": "block_actions",
        "team": {"id": CONFIG.workspace_id},
        "api_app_id": CONFIG.app_id,
        "user": {"id": CONFIG.owner_id},
        "message": {"user": BOT},
        "channel": {"id": CHAT},
        "container": {"type": "message", "channel_id": CHAT},
        "actions": [{"type": "button", "action_id": "cinema_status", "action_ts": "1700000000.123456"}],
    }


def test_config_and_offline_check(state, monkeypatch):
    assert load_config(state) == CONFIG
    assert load_credentials(state, CONFIG) == KEYS
    assert KEYS.bot_token not in repr(KEYS)
    monkeypatch.setattr(transport, "connect", lambda *_: pytest.fail("Сетевой запрос"))
    assert run(state, Event(), once=True) == 0
    assert not healthy(state, 0)


@pytest.mark.parametrize(
    "bad",
    [{"workspace_id": ""}, {"workspace_id": "U123456789"}, {"owner_id": None}, {"app_id": "*"}, {"mode": "diagnostic"}],
)
def test_missing_identity(state, bad):
    (state / "config.json").write_text(json.dumps(asdict(CONFIG) | bad))
    with pytest.raises(ValueError):
        load_config(state)


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"bot_token": "private"},
        {"bot_token": KEYS.app_token},
        {"app_token": KEYS.app_token.replace(CONFIG.app_id, "A111111111")},
        {"bot_token": KEYS.bot_token + "\n"},
    ],
)
def test_bad_credentials(state, bad, capsys):
    (state / "secrets.json").write_text(json.dumps((asdict(KEYS) | bad) if bad else {}))
    assert run(state, Event(), once=True) == 1
    output = capsys.readouterr()
    assert "private" not in output.err and "example" not in output.err and not output.out


def test_closed_file(state):
    path = state / "secrets.json"
    if os.name == "posix":
        path.chmod(0o644)
        with pytest.raises(ValueError):
            load_credentials(state, CONFIG)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        load_credentials(state, CONFIG)


@pytest.mark.parametrize(
    "body",
    [
        event(user="U888888888"),
        event(user=BOT),
        event(bot_id="B1"),
        event(subtype="message_changed"),
        event(app_id=CONFIG.app_id),
        event(channel_type="channel"),
        event(channel="C123456789"),
        event(channel_type="mpim"),
        event(team="T987654321"),
        event(type="app_home_opened"),
        event() | {"is_ext_shared_channel": True},
        event() | {"team_id": "T987654321"},
        event() | {"api_app_id": "A987654321"},
        event() | {"event_id": None},
        event() | {"event": None},
        event(text=None),
        action() | {"team": {"id": "T000000000"}},
        action() | {"user": {"id": "U000000000"}},
        action() | {"message": {"user": "U000000000"}},
        action() | {"container": {"type": "view"}},
        action() | {"actions": []},
        action() | {"actions": [{"type": "button", "action_id": "other", "action_ts": "1700000000.000001"}]},
    ],
)
def test_rejected_no_write_no_send(state, body):
    send = Mock()
    handle(body, CONFIG, BOT, state, send)
    send.assert_not_called()
    with closing(sqlite3.connect(state / DATABASE)) as db:
        assert db.execute("SELECT count(*) FROM events").fetchone() == (0,)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (" PING ", "Pong"),
        ("Статус", "Состояние"),
        ("помощь", "Напиши"),
        ("Привет", "Добро пожаловать"),
        ("личный запрос", "такой команды нет"),
    ],
)
def test_private_response(state, text, expected, capsys):
    send = Mock()
    handle(event(text=text), CONFIG, BOT, state, send)
    send.assert_called_once()
    kwargs = send.call_args.kwargs
    assert kwargs["channel"] == CHAT and expected in kwargs["text"]
    if text == "Привет":
        assert [b["action_id"] for b in kwargs["blocks"][1]["elements"]] == ["cinema_status", "cinema_help"]
    assert text not in capsys.readouterr().out
    assert text.encode() not in (state / DATABASE).read_bytes()


@pytest.mark.parametrize("body", [event(), action()])
def test_concurrent_retry(state, body):
    send = Mock()
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(lambda _: handle(body, CONFIG, BOT, state, send), range(10)))
    send.assert_called_once()


def test_connected_reconnecting_connected(state, monkeypatch):
    handler = Mock()
    handler.client.is_connected.side_effect = [True, False, True]
    monkeypatch.setattr(transport, "connect", lambda *_: handler)
    monkeypatch.setattr(transport.time, "time", lambda: 1000)
    monkeypatch.setattr(logging, "disable", lambda *_: None)
    states = []
    stop = Event()

    def wait(_):
        states.append(healthy(state, 1000))
        if len(states) == 3:
            stop.set()

    monkeypatch.setattr(stop, "wait", wait)
    assert run(state, stop) == 0
    assert states == [True, False, True] and not healthy(state, 1000)
    handler.close.assert_called_once()


def test_no_log_of_exceptions(state, monkeypatch, capsys):
    monkeypatch.setattr(logging, "disable", lambda *_: None)
    monkeypatch.setattr(transport, "connect", Mock(side_effect=RuntimeError(KEYS.app_token)))
    assert run(state, Event()) == 1
    assert KEYS.app_token not in str(capsys.readouterr())
