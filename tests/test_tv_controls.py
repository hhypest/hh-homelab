"""Воспроизведение измеренных состояний LG и GX1 без доступа к оборудованию."""

import pytest
from conftest import BIN, load
from test_ha_audit import automation, package, render, sensor

TV = "media_player.lg_tv"
GX = "media_player.rocktek_gx1"
JF = "media_player.jellyfin_rocktek_gx1"
CAST = "media_player.rocktek_gx1_cast"
APP = "org.jellyfin.androidtv"
HOME = "com.google.android.apps.tv.launcherx"
YT = "com.google.android.youtube.tv"
NIGHT = "input_boolean.tv_night_enabled"
FILE = "media_tv.yaml"


def steps(script):
    return package(FILE)["script"][script]["sequence"]


def test_shutdown_is_one_lg_command_and_requires_evidence():
    seq = steps("tv_off")
    assert [s["target"]["entity_id"] for s in seq if s.get("action", "").endswith(".turn_off")] == [TV]
    wait = next(s for s in seq if "wait_template" in s)
    assert render(wait["wait_template"], {TV: "unavailable"}) == "False"
    assert render(wait["wait_template"], {TV: "off"}) == "True"
    assert "persistent_notification.create" in str(seq)


def test_wake_from_unavailable_without_calling_unavailable_entity():
    seq = steps("tv_on")
    assert "script.tv_wake" in str(seq) and "media_player.turn_on" not in str(seq)
    assert [s["timeout"] for s in seq if "wait_template" in s] == ["00:00:45", "00:01:30", "00:00:30"]
    assert "script.tv_wake" in str(automation(FILE, "tv_lg_wol"))
    wake = [s for s in steps("tv_wake") if s.get("action") == "wake_on_lan.send_magic_packet"]
    assert len(wake) == 1
    assert wake[0]["data"]["mac"] == "tv_lg_mac"


@pytest.mark.parametrize("source,box,app,ready", [
    ("HDMI 2", "on", HOME, True),
    ("HDMI 1", "on", HOME, False),
    ("HDMI 2", "on", "com.android.systemui", False),
    ("HDMI 2", "unavailable", APP, False),
    ("HDMI 2", "on", None, False),
])
def test_ready_requires_hdmi_and_foreground(source, box, app, ready):
    assert render(sensor(FILE, "tv_ready")["state"], {TV: "on", GX: box, "remote.rocktek_gx1": box},
                  {(TV, "source"): source, (GX, "app_id"): app}) == str(ready)


@pytest.mark.parametrize("app,cast,jellyfin,allowed", [
    (HOME, "off", "unavailable", False),
    (APP, "off", "paused", True),
    (APP, "off", "unavailable", False),
    (APP, "off", "off", False),
    (YT, "unavailable", "idle", False),
    (YT, "off", "idle", False),
    (YT, "idle", "idle", False),
    (YT, "paused", "idle", False),
    (YT, "playing", "idle", False),
    (APP, "playing", "idle", False),
    (HOME, "idle", "paused", False),
    ("other.app", "idle", "idle", False),
])
def test_night_needs_known_source(app, cast, jellyfin, allowed):
    expr = sensor(FILE, "tv_night_safe")["state"]
    values = {"binary_sensor.tv_ready": "on", CAST: cast, JF: jellyfin}
    attrs = {(GX, "app_id"): app}
    assert render(expr, values, attrs) == str(allowed)
    values["binary_sensor.tv_ready"] = "off"
    assert render(expr, values, attrs) == "False"


@pytest.mark.parametrize("duration,player_state,watching,action", [
    ("00:03:00", "playing", "on", "media_player.media_pause"),
    ("00:05:00", "paused", "off", "script.tv_off"),
])
def test_night_interruptions_cancel_pending_command(duration, player_state, watching, action):
    seq = automation(FILE, "tv_night_sleep_check")["actions"]
    start = next(i for i, step in enumerate(seq) if step.get("timeout") == duration)
    end = next(i for i, step in enumerate(seq) if step.get("action") == action)
    events = seq[start]["wait_for_trigger"]
    for entity, state in [(JF, player_state), ("binary_sensor.tv_watching", watching),
                          ("binary_sensor.tv_night_safe", "on"), (NIGHT, "on"),
                          ("input_boolean.tv_no_auto_off", "off")]:
        assert any(e.get("from") == state and
                   (entity == e["entity_id"] or (isinstance(e["entity_id"], list) and entity in e["entity_id"]))
                   for e in events)
    for entity, key in [(GX, "app_id"), (JF, "media_content_id")]:
        assert any(e["entity_id"] == entity and e.get("attribute") == key for e in events)
    guards = seq[start + 1:end]
    assert any(step.get("condition") == "time" and step["before"] == "06:00:00" for step in guards)
    guard = next(s["value_template"] for s in guards if "wait.trigger" in s.get("value_template", ""))
    attrs = {(GX, "app_id"): APP, (JF, "media_content_id"): "film"}
    for trigger in (None, {"platform": "state"}):
        assert render(guard, {JF: player_state}, attrs, wait={"trigger": trigger},
                      source=JF, item="film", app=APP) == str(trigger is None)


@pytest.mark.parametrize("item", ["unknown", "unavailable", "  "])
def test_night_never_warns_for_invalid_item(item):
    seq = automation(FILE, "tv_night_sleep_check")["actions"]
    warn = next(i for i, step in enumerate(seq) if step.get("action") == "webostv.command")
    expr = seq[warn - 1]["value_template"]
    attrs = {(GX, "app_id"): APP, (JF, "media_content_id"): item}
    assert render(expr, {JF: "playing"}, attrs, source=JF, app=APP, item=item) == "False"
    attrs[JF, "media_content_id"] = "film"
    assert render(expr, {JF: "playing"}, attrs, source=JF, app=APP, item="film") == "True"


@pytest.mark.parametrize("name", ["tv_night_idle_off", "tv_night_sleep_check", "tv_reset_no_auto_off"])
def test_night_is_opt_in_even_on_manual_run(name):
    row = automation(FILE, name)
    assert row["initial_state"] is False
    assert package(FILE)["input_boolean"]["tv_night_enabled"]["initial"] is False
    for group in ("conditions", "actions"):
        assert row[group][0] == {"condition": "state", "entity_id": NIGHT, "state": "on"}
    if name != "tv_reset_no_auto_off":
        for i, action in enumerate(row["actions"]):
            if action.get("action") in ("media_player.media_pause", "script.tv_off"):
                guards = {s.get("entity_id"): s.get("state") for s in row["actions"][:i]
                          if s.get("condition") == "state"}
                assert guards[NIGHT] == "on"
                assert guards["binary_sensor.tv_night_safe"] == "on"


@pytest.mark.parametrize("result,allowed", [
    ("absent", True), ("offline", True), ("unknown", False), ("busy", False), ("timeout", False),
    ("playback", False), ("library", False), ("unauthorized", False), ("opened", False), ("error", False),
])
def test_youtube_fallback_is_limited_to_known_idle_home(result, allowed):
    seq = steps("tv_youtube")
    branch = next(i for i, s in enumerate(seq) if s.get("if") == "{{ fallback }}")
    expr = seq[branch - 1]["variables"]["fallback"]
    values = {"binary_sensor.tv_ready": "on", "binary_sensor.tv_watching": "off", JF: "idle", CAST: "idle"}
    assert render(expr, values, {(GX, "app_id"): HOME}, result=result) == str(allowed)
    assert render(expr, values, {(GX, "app_id"): APP}, result=result) == "False"
    values[JF] = "paused"
    assert render(expr, values, {(GX, "app_id"): HOME}, result=result) == "False"
    assert seq[branch]["then"][0]["data"]["media_content_id"] == "https://www.youtube.com"
    assert "app_id" in str(seq[branch + 1]) and YT in str(seq)


@pytest.mark.parametrize("pos,elapsed,expected", [
    (487, 0, False), (494, 7, False), (510, 23, False), (500, 2, True),
    (0, 3, True), (None, 5, False), (100, 4, True),
])
def test_resume_only_corrects_real_drift(pos, elapsed, expected):
    seq = next(s["choose"][0]["sequence"] for s in steps("tv_jellyfin_resume") if "choose" in s)
    seek = next(i for i, s in enumerate(seq) if s.get("action") == "media_player.media_seek")
    expr = seq[seek - 1]["value_template"]
    attrs = {(JF, "media_position"): pos, (JF, "media_content_id"): "item"}
    values = {JF: "playing", "binary_sensor.tv_ready": "on"}
    attrs[GX, "app_id"] = APP
    ctx = {"jf_target": JF, "resume_id": "item", "resume_position": 487, "elapsed": elapsed}
    assert render(expr, values, attrs, **ctx) == str(expected)
    attrs[JF, "media_content_id"] = "other"
    assert render(expr, values, attrs, **ctx) == "False"


def test_seek_has_position_check_and_pause_recovery():
    seq = steps("tv_jellyfin_seek")
    seek = next(i for i, s in enumerate(seq) if s.get("action") == "media_player.media_seek")
    assert "media_content_id" in str(seq[:seek])
    wait = next(s["wait_template"] for s in seq[seek + 1:] if "wait_template" in s)
    assert "media_position" in wait and "media_content_id" in wait
    assert "media_player.media_pause" in str(seq[seek + 1:])
    assert "was_paused" in str(seq[seek + 1:])


@pytest.mark.parametrize("session,app,ready,busy,allowed", [
    ("playing", APP, "on", "off", True),
    ("paused", APP, "on", "off", True),
    ("idle", APP, "on", "off", False),
    ("unavailable", APP, "on", "off", False),
    ("playing", YT, "on", "off", False),
    ("playing", APP, "off", "off", False),
    ("paused", APP, "on", "on", False),
])
def test_stop_only_on_active_jellyfin_session(session, app, ready, busy, allowed):
    guard, stop, wait, warning = steps("tv_jellyfin_stop")
    values = {JF: session, "binary_sensor.tv_ready": ready, "script.tv_on": "off", "script.tv_off": "off",
              "script.tv_jellyfin": "off", "script.tv_youtube": "off",
              "script.tv_jellyfin_seek": busy, "script.tv_jellyfin_resume": "off"}
    attrs = {(GX, "app_id"): app, (JF, "media_content_id"): "item"}
    assert render(guard["value_template"], values, attrs) == str(allowed)
    values["script.tv_jellyfin_resume"] = "on"
    assert render(guard["value_template"], values, attrs) == "False"
    assert stop == {"action": "media_player.media_stop", "target": {"entity_id": JF}}
    assert render(wait["wait_template"], {JF: "idle"}) == "True"
    assert render(wait["wait_template"], {JF: "idle"}, {(JF, "media_content_id"): "item"}) == "False"
    assert render(wait["wait_template"], {JF: "unavailable"}) == "False"
    assert wait["timeout"] and wait["continue_on_timeout"]
    assert warning["if"] == "{{ not wait.completed }}"


def test_refresh_after_stop_tracks_gx1_and_leaves_playback_alone():
    rule = automation(FILE, "tv_refresh_resume")
    assert rule["mode"] == "restart"
    trigger, = rule["triggers"]
    assert trigger["entity_id"] == JF
    assert set(trigger["from"]) == {"playing", "paused", "buffering"}
    assert set(trigger["to"]) == {"idle", "off", "unavailable"}
    delay, guard, refresh = rule["actions"]
    assert 1 <= delay["delay"]["seconds"] <= 5
    for session in ("idle", "off", "unavailable", "playing", "paused", "buffering"):
        assert render(guard["value_template"], {JF: session}) == str(session in trigger["to"])
    assert refresh == {"action": "homeassistant.update_entity", "data": {"entity_id": "sensor.jellyfin_resume"}}


def test_rest_rejects_bad_or_missing_items():
    entry = package(FILE)["rest"][0]["sensor"][0]
    for response, ok in [({}, False), ({"Items": None}, False), ({"Items": []}, True),
                         ({"Items": [{"Id": "a", "Type": "Movie", "Name": "Test",
                                      "UserData": {"PlaybackPositionTicks": 4870000000}}]}, True),
                         ({"Items": [{"Type": "Movie"}]}, False)]:
        assert render(entry["availability"], value_json=response) == str(ok)


@pytest.mark.parametrize("admin,valid,existing", [
    (True, True, False), (False, False, False), (False, True, True), (False, True, False),
])
def test_resume_session_is_scoped_and_atomic(tmp_path, monkeypatch, capsys, admin, valid, existing):
    import os

    import yaml

    client = load(BIN / "jellyfin_resume.py")
    path = tmp_path / "secrets.yaml"
    original = b"other: unchanged\n" + (b"jellyfin_user_id: existing\n" if existing else b"")
    path.write_bytes(original)
    path.chmod(0o600)
    if os.name == "nt":
        # У Windows st_mode не передаёт биты доступа группы и остальных.
        stat = type(path).stat
        monkeypatch.setattr(type(path), "stat", lambda p, **kw: (
            os.stat_result((0o100600, *stat(p, **kw)[1:])) if p == path else stat(p, **kw)))
    calls = []

    def fake(url, header, data=None):
        calls.append(url.split("?")[0])
        if url == "/Users/AuthenticateByName":
            assert data == {"Username": "viewer", "Pw": "password-test"}
            return {"AccessToken": "token-test", "User": {
                "Id": "a" * 32, "Name": "viewer", "Policy": {"IsAdministrator": admin}}}
        assert "token-test" in header
        if url.startswith("/UserItems/Resume?"):
            assert "userId=" + "a" * 32 in url
            return {"Items": [] if valid else None}
        assert url == "/Sessions/Logout"

    monkeypatch.setattr(client, "request", fake)
    monkeypatch.setattr(client.getpass, "getpass", lambda _: "password-test")
    if existing or admin or not valid:
        with pytest.raises(ValueError):
            client.provision(path, "viewer")
        assert path.read_bytes() == original
        if existing:
            assert calls == []
        else:
            assert calls[-1] == "/Sessions/Logout"
    else:
        assert client.provision(path, "viewer") == 0
        config = yaml.safe_load(path.read_bytes())
        assert config["other"] == "unchanged" and config["jellyfin_user_id"] == "a" * 32
        assert "token-test" in config["jellyfin_auth_header"]
        assert b"password-test" not in path.read_bytes()
        assert calls == ["/Users/AuthenticateByName", "/UserItems/Resume"]
    assert capsys.readouterr() == ("", "")
