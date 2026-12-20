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
from cinema.database import DATABASE, Draft, healthy, heartbeat, initialize
from cinema.dialog import handle
from cinema.main import run
from cinema.menu import parse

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
        ("Мои заявки", "после подключения"),
    ],
)
def test_private_response(state, text, expected, capsys):
    send = Mock()
    handle(event(text=text), CONFIG, BOT, state, send)
    send.assert_called_once()
    kwargs = send.call_args.kwargs
    assert kwargs["channel"] == CHAT and expected in kwargs["text"]
    if text == "Привет":
        assert [
            b["action_id"] for block in kwargs["blocks"] for b in block.get("elements", []) if "action_id" in b
        ] == ["cinema_movie", "cinema_tv", "cinema_status", "cinema_help"]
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


def open_home():
    return event(type="app_home_opened", tab="home")


def click(key, revision, stamp="1700000000.234567", *, home=False):
    payload = action()
    payload["actions"] = [{"type": "button", "action_ts": stamp, "action_id": key, "value": revision}]
    if home:
        del payload["message"], payload["channel"]
        payload["container"] = {"type": "view", "view_id": "V123"}
        payload["view"] = {"type": "home", "id": "V123", "callback_id": "cinema_home"}
    return payload


def button_value(reply, name):
    return next(
        e["value"] for block in reply["blocks"] for e in block.get("elements", []) if e.get("action_id") == name
    )


def dm(state, text, number=1):
    send = Mock()
    handle(event(text=text) | {"event_id": f"Ev{number}"}, CONFIG, BOT, state, send)
    send.assert_called_once()
    return send.call_args.kwargs


@pytest.mark.parametrize(
    ("text", "draft"),
    [
        (" Интерстеллар ", Draft("", "Интерстеллар")),
        ("ФИЛЬМ Дюна 2021", Draft("movie", "Дюна", 2021)),
        ("Сериал: Чернобыль", Draft("tv", "Чернобыль")),
        ("Spider-Man 1994", Draft("", "Spider-Man", 1994)),
        ("TV  Dark (2017)", Draft("tv", "Dark", 2017)),
        ("Movie 1917", Draft("movie", "1917")),
        ("1984 (1984)", Draft("", "1984", 1984)),
        ("«Бегущий по лезвию 2049»", Draft("", "Бегущий по лезвию 2049")),
        ('"Класс 1999" 1990', Draft("", "Класс 1999", 1990)),
        ("Сериализация", Draft("", "Сериализация")),
        ("Dune: Part Two", Draft("", "Dune: Part Two")),
        ("Tom &amp; Jerry", Draft("", "Tom & Jerry")),
        ("Сериал", Draft("tv")),
        ("123", Draft("", "123")),
        ("«»", None),
        ("<@U1234567>", None),
        ("&lt;!channel&gt;", None),
        ("https://example.com", None),
        ("а" * 201, None),
        ("!!!", None),
        ("xapp-" + "s" * 20, None),
    ],
)
def test_title(text, draft):
    assert parse(text, Draft()) == draft


@pytest.mark.parametrize(
    "bad",
    [
        open_home() | {"team_id": "T000000000"},
        open_home() | {"api_app_id": "A000000000"},
        event(type="app_home_opened", tab="messages"),
        event(type="app_home_opened", user=BOT, tab="home"),
        click("cinema_movie", "a" * 24, home=True) | {"user": {"id": "U111111111"}},
        click("cinema_movie", "a" * 24, home=True) | {"team": {"id": "T111111111"}},
        click("cinema_movie", "a" * 24, home=True) | {"container": {"type": "view", "view_id": "V124"}},
        click("cinema_movie", "a" * 24, home=True) | {"view": {"type": "modal", "id": "V123"}},
        click("cinema_movie", "", home=True),
    ],
)
def test_home_owner_only(state, bad):
    send, publish = Mock(), Mock()
    handle(bad, CONFIG, BOT, state, send, publish)
    send.assert_not_called()
    publish.assert_not_called()
    with closing(sqlite3.connect(state / DATABASE)) as db:
        assert db.execute("SELECT count(*) FROM events").fetchone() == (0,)


def test_home_and_messages_restart(state, capsys):
    send, publish = Mock(), Mock()
    handle(open_home(), CONFIG, BOT, state, send, publish)
    handle(open_home(), CONFIG, BOT, state, send, publish)
    publish.assert_called_once()
    page = publish.call_args.kwargs
    assert page["user_id"] == CONFIG.owner_id
    assert page["view"]["type"] == "home"
    rev = button_value(page["view"], "cinema_tv")
    handle(click("cinema_tv", rev, home=True), CONFIG, BOT, state, send, publish)
    assert "Сериал" in str(publish.call_args.kwargs)
    send.assert_not_called()
    with closing(sqlite3.connect(state / DATABASE)) as db:
        initialize(db)
    reply = dm(state, "Dark 2017")
    assert "Dark\nСериал · 2017" in reply["text"]
    assert reply["mrkdwn"] is False and reply["unfurl_links"] is False
    rev = button_value(reply, "cinema_cancel")
    assert "Dark" in dm(state, "Мой запрос", 2)["text"]
    with closing(sqlite3.connect(state / DATABASE)) as db:
        initialize(db)
        assert db.execute("SELECT title, kind, year FROM draft").fetchall() == [("Dark", "tv", 2017)]
    assert "Dark" in dm(state, "Мой запрос", 3)["text"]
    handle(click("cinema_cancel", rev), CONFIG, BOT, state, send, publish)
    assert "очищен" in send.call_args.kwargs["text"]
    assert "Dark" not in dm(state, "Мой запрос", 4)["text"]
    assert "Dark" not in capsys.readouterr().out


def test_new_query_protected_from_old_click(state):
    old = button_value(dm(state, "Фильм Бэтмен"), "cinema_cancel")
    fresh = dm(state, "Сериал Чернобыль", 2)
    send = Mock()
    handle(click("cinema_cancel", old), CONFIG, BOT, state, send)
    assert "устарела" in send.call_args.kwargs["text"]
    assert button_value(fresh, "cinema_cancel") == button_value(dm(state, "Мой запрос", 3), "cinema_cancel")
    assert "Чернобыль" in send.call_args.kwargs["text"]
    assert "Бэтмен" not in send.call_args.kwargs["text"]
    assert "очищен" in dm(state, "Отмена", 4)["text"]


def test_parallel_different_clicks_single_change(state):
    rev = button_value(dm(state, "Spider-Man 1994"), "cinema_movie")
    send = Mock()
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [
            workers.submit(handle, click("cinema_movie", rev, f"1700000000.{i}"), CONFIG, BOT, state, send)
            for i in (1, 2)
        ]
        for future in futures:
            future.result()
    assert send.call_count == 2
    assert sum("устарела" in c.kwargs["text"] for c in send.call_args_list) == 1
    assert "Spider-Man\nФильм · 1994" in dm(state, "Мой запрос", 2)["text"]


def test_expiry_and_purge(state, monkeypatch):
    monkeypatch.setattr("cinema.dialog.time.time", lambda: 100)
    rev = button_value(dm(state, "Солярис"), "cinema_cancel")
    monkeypatch.setattr("cinema.dialog.time.time", lambda: 1899)
    assert "Солярис" in dm(state, "Мой запрос", 2)["text"]
    with closing(sqlite3.connect(state / DATABASE)) as db:
        heartbeat(db, 1900)
        assert db.execute("SELECT count(*) FROM draft").fetchone() == (0,)
    monkeypatch.setattr("cinema.dialog.time.time", lambda: 1900)
    send = Mock()
    handle(click("cinema_cancel", rev), CONFIG, BOT, state, send)
    assert "устарела" in send.call_args.kwargs["text"] and "Солярис" not in send.call_args.kwargs["text"]


def test_revoked_owner_and_upgrade(state):
    with closing(sqlite3.connect(state / DATABASE)) as db:
        db.execute("DROP TABLE draft")
        db.execute("INSERT INTO events VALUES ('EvOld', 9999999999)")
        db.commit()
        initialize(db)
        assert db.execute("SELECT event_id FROM events").fetchall() == [("EvOld",)]
    dm(state, "Кин-дза-дза!")
    other = Config("socket", 5, 1800, 600, CONFIG.workspace_id, "U777777777", CONFIG.app_id)
    publish = Mock()
    handle(event(type="app_home_opened", tab="home", user=other.owner_id), other, BOT, state, Mock(), publish)
    assert publish.call_args.kwargs["user_id"] == other.owner_id
    assert "Кин-дза-дза!" not in str(publish.call_args.kwargs)


def test_catalog_navigation(state):
    catalog = Mock(library=None)
    row = {"mediaType": "movie", "id": 42, "title": "Дюна"}
    catalog.search.return_value = [row]
    catalog.detail.return_value = row | {"runtime": 155}
    send, publish = Mock(), Mock()

    def dispatch(body):
        handle(body, CONFIG, BOT, state, send, publish, catalog)

    dispatch(event(text="Фильм Дюна 2021"))
    catalog.search.assert_called_once_with(Draft("movie", "Дюна", 2021), 5)
    value = button_value(send.call_args.kwargs, "cinema_detail")
    dispatch(click("cinema_detail", value))
    catalog.detail.assert_called_once_with("movie", "42")
    assert "155 мин" in send.call_args.kwargs["text"]
    rev = button_value(send.call_args.kwargs, "cinema_back")
    dispatch(click("cinema_back", rev, home=True))
    assert button_value(publish.call_args.kwargs["view"], "cinema_detail") == value
    dispatch(click("cinema_cancel", rev))
    dispatch(click("cinema_detail", value, "1700000001.123456"))
    assert "устарела" in send.call_args.kwargs["text"]
    assert catalog.detail.call_count == 1


def test_cancel_in_flight(state):
    catalog = Mock(library=None)
    catalog.search.side_effect = lambda *_: (dm(state, "Отмена", 2), [])[1]
    send = Mock()
    handle(event(text="Dune"), CONFIG, BOT, state, send, catalog=catalog)
    catalog.search.assert_called_once()
    send.assert_not_called()


@pytest.mark.parametrize("value", ["", "a" * 24 + ":user:1", "a" * 24 + ":tv:../1", "a" * 24 + ":movie:0"])
def test_bad_detail_action(state, value):
    send, catalog = Mock(), Mock(library=None)
    handle(click("cinema_detail", value), CONFIG, BOT, state, send, catalog=catalog)
    send.assert_not_called()
    catalog.detail.assert_not_called()
