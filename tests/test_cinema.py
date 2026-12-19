"""Автономные проверки HH Cinema без токенов и обращений к NAS или Slack."""

import json
import shutil
import socket
import sqlite3
from contextlib import closing
from threading import Event

import pytest
import yaml
from cinema.config import load_config
from cinema.database import DATABASE, MAX_AGE, healthy, heartbeat, initialize, remember_event
from cinema.main import run
from conftest import ROOT

APP = ROOT / "slack" / "cinema"


@pytest.fixture
def state(tmp_path):
    shutil.copyfile(APP / "config.example.json", tmp_path / "config.json")
    return tmp_path


def test_profile_is_separate():
    services = yaml.safe_load((ROOT / "media" / "compose.yaml").read_text(encoding="utf-8"))["services"]
    service = services["hh-cinema"]
    assert service["profiles"] == ["cinema"]
    assert services["slack-notifier"]["profiles"] == ["slack"]
    assert not {"ports", "expose", "depends_on", "privileged", "env_file", "environment"} & service.keys()
    assert service["read_only"] and service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert "PUID" in service["user"] and "PGID" in service["user"]
    assert service["volumes"] == [
        {"type": "bind", "source": "./config/hh-cinema", "target": "/state", "bind": {"create_host_path": False}}
    ]
    assert service["healthcheck"]["test"][-1] == "cinema.healthcheck"


def test_manifest_only_dm():
    manifest = yaml.safe_load((APP / "app-manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["display_information"]["name"] == "HH Cinema"
    assert manifest["display_information"]["background_color"] == "#111827"
    assert manifest["features"]["bot_user"] == {"display_name": "HH Cinema", "always_online": False}
    assert set(manifest["features"]) == {"app_home", "bot_user"}
    assert manifest["oauth_config"]["scopes"] == {"bot": ["im:history", "chat:write"]}
    settings = manifest["settings"]
    assert settings["socket_mode_enabled"] is True
    assert settings["org_deploy_enabled"] is False
    assert settings["interactivity"] == {"is_enabled": True}
    assert settings["event_subscriptions"] == {"bot_events": ["message.im", "app_home_opened"]}
    assert manifest["features"]["app_home"] == {
        "home_tab_enabled": True,
        "messages_tab_enabled": True,
        "messages_tab_read_only_enabled": False,
    }


def test_example(state):
    config = load_config(state)
    assert config.mode == "diagnostic"
    assert (config.result_limit, config.selection_seconds, config.confirmation_seconds) == (5, 1800, 600)


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "live"},
        {"token": "private"},
        {"result_limit": 2},
        {"result_limit": 6},
        {"result_limit": 3.0},
        {"selection_seconds": 1801},
        {"confirmation_seconds": 601},
        {"selection_seconds": 100},
        {"confirmation_seconds": True},
        {"selection_seconds": "600"},
        {"confirmation_seconds": 0},
    ],
)
def test_invalid_parameters(state, changes):
    path = state / "config.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | changes), encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(state)


@pytest.mark.parametrize("content", [None, b"[]", b"{}", b"\xffprivate", b'{"mode":"private", "mode":"diagnostic"}'])
def test_bad_config_fails_before_database(state, content, capsys):
    path = state / "config.json"
    path.unlink()
    if content is not None:
        path.write_bytes(content)
    assert run(state, Event(), once=True) == 1
    assert not (state / DATABASE).exists()
    error = capsys.readouterr().err
    assert "config.json" in error and "private" not in error


def test_offline_start_and_stop(state, monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("Попытка соединения при диагностике")

    monkeypatch.setattr(socket, "socket", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setattr("cinema.main.time.time", lambda: 1234)
    stop = Event()
    stop.set()
    assert run(state, stop) == 0
    assert healthy(state, 1234)


def test_repeated_event_after_restart(state):
    with closing(sqlite3.connect(state / DATABASE)) as db:
        initialize(db)
        assert remember_event(db, "first", 100)
        assert remember_event(db, "second", 101)
    with closing(sqlite3.connect(state / DATABASE)) as db:
        initialize(db)
        heartbeat(db, 99)
        assert not remember_event(db, "first", 999)
        heartbeat(db, 100)
        assert remember_event(db, "first", 999)
        assert not remember_event(db, "second", 999)


def test_probe_never_creates_database(state):
    assert not healthy(state, 0)
    assert not (state / DATABASE).exists()


def test_probe_freshness(state):
    with closing(sqlite3.connect(state / DATABASE)) as db:
        initialize(db)
        assert not healthy(state, 100)
        heartbeat(db, 100)
        assert not healthy(state, 99)
        assert healthy(state, 100 + MAX_AGE)
        assert not healthy(state, 101 + MAX_AGE)
        heartbeat(db, 102 + MAX_AGE)
        assert healthy(state, 102 + MAX_AGE)


@pytest.mark.parametrize(
    "sql", ["PRAGMA user_version = 77", "CREATE TABLE other(id INTEGER)", "PRAGMA user_version = 1"]
)
def test_unrecognized_database_untouched(state, sql):
    path = state / DATABASE
    with closing(sqlite3.connect(path)) as db:
        db.execute(sql)
    original = path.read_bytes()
    assert run(state, Event(), once=True) == 1
    assert not healthy(state, 0)
    assert path.read_bytes() == original


def test_broken_database_untouched(state):
    path = state / DATABASE
    path.write_bytes(b"broken")
    assert run(state, Event(), once=True) == 1
    assert not healthy(state, 0)
    assert path.read_bytes() == b"broken"
