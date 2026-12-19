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
    values = {"binary_sensor.tv_ready": "on", "binary_sensor.tv_activity_valid": "on", CAST: cast, JF: jellyfin}
    attrs = {(GX, "app_id"): app}
    assert render(expr, values, attrs) == str(allowed)
    values["binary_sensor.tv_activity_valid"] = "off"
    assert render(expr, values, attrs) == "False"
    values["binary_sensor.tv_activity_valid"] = "on"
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


def triggered(name):
    return next(block for block in package(FILE)["template"] if any(
        entry["unique_id"] == name for entry in block.get("sensor", [])
    ))


@pytest.mark.parametrize("window,app,player,audio,age,expected", [
    ("home", HOME, "off", "silent", 1, True),
    ("home", HOME, "unavailable", "silent", 1, True),
    ("home", HOME, "unavailable", "started", 1, False),
    ("home", HOME, "unavailable", "silent", 46, False),
    ("home", HOME, "unavailable", "silent", -1, False),
    ("home", APP, "unavailable", "silent", 1, False),
    ("home", HOME, "unknown", "silent", 1, False),
    ("home", HOME, "off", "started", 1, False),
    ("home", HOME, "paused", "silent", 1, False),
    ("home", HOME, "off", "silent", -3, False),
    ("home", HOME, "off", "silent", 46, False),
    ("home", HOME, "off", "silent", 0, True),
    ("home", HOME, "off", "unknown", 1, False),
    ("jellyfin", APP, "idle", "silent", 1, True),
    ("jellyfin", APP, "playing", "started", 1, True),
    ("jellyfin", APP, "playing", "paused", 1, False),
    ("jellyfin", APP, "paused", "paused", 1, True),
    ("jellyfin", APP, "paused", "started", 1, False),
    ("jellyfin", HOME, "idle", "silent", 1, False),
    ("protected", YT, "idle", "silent", 1, False),
    ("dream", "com.google.android.apps.tv.dreamx", "idle", "silent", 1, False),
])
def test_valid_activity_requires_matching_fresh_evidence(window, app, player, audio, age, expected):
    expr = sensor(FILE, "tv_activity_valid")["state"]
    values = {"binary_sensor.tv_ready": "on", JF: player, CAST: "idle"}
    attrs = {(GX, "app_id"): app, (JF, "media_content_id"): "movie" if player != "idle" else None}
    for key, value in {"window": window, "audio": audio, "sampled": 500 - age, "hint": 123, "result": "ok"}.items():
        attrs["sensor.gx1_activity", key] = value

    def check():
        return render(expr, values, attrs, as_timestamp=float, now=lambda: 500)

    assert check() == str(expected)
    attrs["sensor.gx1_activity", "result"] = "busy"
    assert check() == "False"
    attrs["sensor.gx1_activity", "result"] = "ok"
    values[CAST] = "playing"
    assert check() == "False"


@pytest.mark.parametrize("state,audio,safe,expected", [
    ("home", "silent", "on", True), ("home", "started", "on", False),
    ("navigation", "silent", "on", False), ("paused", "paused", "on", True),
    ("playing", "started", "on", False), ("library", "silent", "off", False),
    ("protected", "silent", "on", False), ("unknown", "silent", "on", False),
])
def test_idle_is_cancelled_by_navigation_and_audio(state, audio, safe, expected):
    values = {"sensor.tv_activity": state, "sensor.gx1_audio": audio,
              "binary_sensor.tv_night_safe": safe, "binary_sensor.tv_watching": "off"}
    assert render(sensor(FILE, "tv_idle_20min")["state"], values) == str(expected)


@pytest.mark.parametrize("minute,ready,expected", [
    (29, "on", False), (30, "on", True), (359, "on", True),
    (360, "on", False), (90, "off", False), (90, "unavailable", False),
])
def test_observation_schedule(minute, ready, expected):
    from types import SimpleNamespace

    seq = triggered("gx1_activity")["actions"]
    cond = next(step["if"] for step in seq if "if" in step)
    values = {"binary_sensor.tv_ready": ready, **{"script.tv_" + key: "off" for key in
              ("jellyfin", "youtube", "jellyfin_resume", "on", "off")}}

    def eligible(event):
        return render(cond, values, {(GX, "app_id"): HOME}, trigger={"id": event},
                      now=lambda: SimpleNamespace(hour=minute // 60, minute=minute % 60))

    assert eligible("poll") == str(expected)
    assert eligible("reset") == "False"
    values["script.tv_jellyfin"] = "on"
    assert eligible("poll") == "False"


def test_interactions_cover_alice_panel_and_remote_without_automatic_pause():
    block = triggered("tv_last_interaction")
    assert any(t.get("attribute") == "hint" for t in block["triggers"])
    expr = block["conditions"][0]["value_template"]

    def matches(source, entity, user=None):
        data = {"entity_id": entity, "service_data": {"entity_id": [entity]}}
        event = {"data": data, "context": {"user_id": user}}
        return render(expr, trigger={"id": source, "event": event}) == "True"

    for profile in ("alice_tv.yaml", "alice_playback.yaml"):
        for entity in package(profile)["yandex_smart_home"]["filter"]["include_entities"]:
            assert matches("script", entity)
    assert matches("script", "script.tv_jellyfin_seek")
    assert matches("script", "script.tv_on", "owner")
    assert not matches("script", "script.tv_off")
    assert not matches("script", "script.tv_wake")
    assert matches("toggle", JF, "owner") and not matches("toggle", JF)
    assert not matches("toggle", TV, "owner")
    assert not matches("script", "script.slack_report", "owner")


@pytest.mark.parametrize("rule", ["tv_night_idle_off", "tv_night_sleep_check"])
def test_observation_cannot_run_legacy_night_actions(rule):
    steps = automation(FILE, rule)["actions"]
    assert "stop" in steps[1]



@pytest.mark.parametrize("app,window,player,last,valid,expected", [
    (HOME, "home", "off", 440, "on", "home"),
    (APP, "jellyfin", "playing", 490, "on", "playing"),
    (APP, "jellyfin", "paused", 440, "on", "paused"),
    (APP, "jellyfin", "idle", 440, "on", "library"),
    (APP, "jellyfin", "idle", 499, "on", "navigation"),
    (APP, "jellyfin", "idle", 0, "on", "unknown"),
    (HOME, "home", "off", 440, "off", "unknown"),
    (YT, "home", "idle", 470, "off", "protected"),
    ("com.google.android.apps.tv.dreamx", "dream", "idle", 455, "off", "dream"),
])
def test_observed_state_labels(app, window, player, last, valid, expected):
    expr = sensor(FILE, "tv_activity")["state"]
    values = {TV: "on", "binary_sensor.tv_ready": "on", JF: player, "sensor.gx1_window": window,
              "sensor.tv_last_interaction": last, "binary_sensor.tv_activity_valid": valid}

    def label():
        return render(expr, values, {(GX, "app_id"): app}, now=lambda: 500, as_timestamp=lambda t, *_: t)

    assert label() == expected
    values[TV] = "off"
    assert label() == "off"


def test_observation_rejects_bad_sample_and_resets_at_start():
    config = triggered("gx1_activity")
    assert any(t["trigger"] == "homeassistant" and t["id"] == "reset" for t in config["triggers"])
    expr = next(a["variables"]["ok"] for a in config["actions"] if "ok" in a.get("variables", {}))
    row = {"result": "ok", "at": 499, "hint": 10, "age_ms": 8, "window": "home", "audio": "silent"}
    for key in row:
        assert render(expr, sample={**row, key: None}, now=lambda: 500, as_timestamp=float) == "False"
    for age in (-1, 0, 15, 16):
        assert render(expr, sample={**row, "at": 500 - age}, now=lambda: 500,
                      as_timestamp=float) == str(0 <= age <= 15)
    gate = config["conditions"][0]["value_template"]
    for sec in (0, 5, 25, 30, 55):
        trigger = {"id": "poll", "now": {"second": sec}}
        assert render(gate, trigger=trigger) == str(sec % 30 == 0)
        assert render(gate, {"input_boolean.tv_night_warning": "on"}, trigger=trigger) == "True"


@pytest.mark.parametrize("server,clear,allowed", [
    ("on", True, True), ("on", False, False), ("on", None, False), ("on", "True", False),
    ("off", True, False), ("unavailable", True, False),
])
def test_home_with_closed_client_separates_screen_from_shutdown(server, clear, allowed):
    values = {TV: "on", JF: "unavailable", CAST: "off", "binary_sensor.tv_ready": "on",
              "binary_sensor.svc_jellyfin": server, "sensor.gx1_window": "home", "sensor.tv_last_interaction": 450}
    attrs = {(GX, "app_id"): HOME}
    sample = {"window": "home", "sampled": 496, "hint": 42, "audio": "silent", "result": "ok", "session_clear": clear}
    for k, v in sample.items():
        attrs["sensor.gx1_activity", k] = v

    def evaluate(name):
        return render(sensor(FILE, name)["state"], values, attrs, now=lambda: 500, as_timestamp=lambda t, *_: t)

    assert evaluate("tv_activity_valid") == "True"
    values["binary_sensor.tv_activity_valid"] = "on"
    assert evaluate("tv_activity") == "home"
    values["sensor.tv_last_interaction"] = 499
    assert evaluate("tv_activity") == "navigation"
    assert evaluate("tv_night_safe") == str(allowed)
    for key, value in [(CAST, "playing"), (JF, "playing"), (GX, "off")]:
        changed = {(GX, "app_id"): YT} if key == GX else {}
        assert render(sensor(FILE, "tv_night_safe")["state"], values | {key: value}, attrs | changed) == "False"


@pytest.mark.parametrize("status,rows,devices,clear", [
    (200, [{"DeviceId": "phone", "NowPlayingItem": {}}], ["box"], True),
    (200, [{"DeviceId": "box"}], ["box"], False),
    (200, [{"DeviceId": "phone"}, {"DeviceId": "box", "NowPlayingItem": {}}], ["box"], False),
    (200, [{"DeviceId": "phone"}], [], False),
    (200, [{"DeviceId": "phone"}], ["box", "other"], False),
    (200, [{"DeviceId": "phone"}], [""], False),
    (200, [{}], ["box"], False), (200, [None], ["box"], False),
    (200, [{"DeviceId": " "}], ["box"], False), (200, [], ["box"], False),
    (200, "[]", ["box"], False), (200, {}, ["box"], False),
    (403, [{"DeviceId": "phone"}], ["box"], False), (200, None, ["box"], False),
])
def test_session_evidence_is_scoped_to_gx1(status, rows, devices, clear):
    expr = sensor(FILE, "gx1_activity")["attributes"]["session_clear"]
    params = {"ok": True, "sample": {"window": "home", "audio": "silent"},
              "device_attr": lambda entity, key: [("jellyfin", dev) for dev in devices]
              if entity == JF and key == "identifiers" else [],
              "sessions": {"status": status, "content": rows}}
    assert render(expr, **params) == str(clear)
    assert render(expr, **(params | {"ok": False})) == "False"
    assert render(expr, **(params | {"sessions": None})) == "False"
    assert render(expr, **(params | {"sample": {"window": "jellyfin"}})) == "False"


def test_session_query_only_with_confirmed_home_and_missing_client():
    actions = triggered("gx1_activity")["actions"]
    assert actions[0]["variables"]["sessions"] == {}
    step = next(a for a in actions if "rest_command.jellyfin_sessions" in str(a))
    assert step["then"] == [{"action": "rest_command.jellyfin_sessions", "response_variable": "sessions",
                              "continue_on_error": True}]
    request = package(FILE)["rest_command"]["jellyfin_sessions"]
    assert request["method"] == "GET" and request["url"] == "http://media-nas:8096/Sessions"
    assert request["headers"]["Authorization"] == "jellyfin_auth_header"
    values = {JF: "unavailable", CAST: "off", "binary_sensor.tv_ready": "on", "binary_sensor.svc_jellyfin": "on"}

    def eligible(*, app=HOME, ok=True, audio="silent", window="home", changes=None):
        return render(step["if"], values | (changes or {}), {(GX, "app_id"): app},
                      ok=ok, sample={"window": window, "audio": audio})

    assert eligible() == "True"
    for change in [{JF: "idle"}, {JF: "playing"}, {CAST: "playing"}, {"binary_sensor.svc_jellyfin": "off"},
                   {"binary_sensor.tv_ready": "off"}]:
        assert eligible(changes=change) == "False"
    assert eligible(ok=False) == eligible(app=YT) == "False"
    assert eligible(window="protected") == eligible(audio="started") == "False"
