"""Прямой запуск, подтверждение медиатеки и сохранение активной сессии GX1."""

import json
import re
import subprocess

import jinja2
import pytest
import yaml
from conftest import BIN
from test_ha_audit import package, render

REMOTE = "media_player.rocktek_gx1"
JELLYFIN_PACKAGE = "org.jellyfin.androidtv"
LAUNCHER = "com.google.android.apps.tv.launcherx"


def scenario(name):
    return package("media_tv.yaml")["script"][name]["sequence"]


def test_fixed_actions_only_and_confirmation_after_launch():
    tv = package("media_tv.yaml")
    assert tv["shell_command"] == {
        "gx1_" + app: "python3 -IB /config/bin/gx1.py " + app for app in ("jellyfin", "youtube", "observe")
    }
    for app in ("jellyfin", "youtube"):
        steps = scenario("tv_" + app)
        actions = [step.get("action") for step in steps]
        call = "shell_command.gx1_" + app
        assert actions.count(call) == 1
        pos = actions.index(call)
        assert actions.index("script.tv_on") < pos
        assert "binary_sensor.tv_ready" in str(steps[:pos])
        assert "app_id" in str(steps[pos + 1:]) and "wait.completed" in str(steps[pos + 1:])
        assert actions[-1] == "persistent_notification.create"
        assert "repeat" not in str(steps)
    assert "media_player.play_media" not in str(scenario("tv_jellyfin"))


@pytest.mark.parametrize("session,keep", [
    ("paused", True), ("playing", True), ("buffering", True), ("idle", False), ("unavailable", False),
])
def test_existing_player_does_not_restart(session, keep):
    steps = scenario("tv_jellyfin")
    guard = next(i for i, step in enumerate(steps) if "if" in step)
    assert guard < next(i for i, step in enumerate(steps) if step.get("action") == "shell_command.gx1_jellyfin")
    assert steps[guard]["then"][0]["response_variable"] == "confirmed"
    assert render(steps[guard]["if"], {"media_player.jellyfin_rocktek_gx1": session},
                  {(REMOTE, "app_id"): JELLYFIN_PACKAGE}, jellyfin_app=JELLYFIN_PACKAGE) == str(keep)


@pytest.mark.parametrize("app,launch,stop", [
    (LAUNCHER, {"ready": True}, True), (JELLYFIN_PACKAGE, {}, True),
    (JELLYFIN_PACKAGE, None, True), (JELLYFIN_PACKAGE, {"ready": True}, False),
])
def test_resume_needs_both_front_app_and_verified_launch(app, launch, stop):
    steps = scenario("tv_jellyfin_resume")
    call = next(i for i, s in enumerate(steps) if s.get("action") == "script.tv_jellyfin")
    assert steps[call]["response_variable"] == "launch"
    guard = steps[call + 1]
    assert "stop" in guard["then"][0]
    assert render(guard["if"][0]["value_template"], attrs={(REMOTE, "app_id"): app}, launch=launch) == str(stop)


def cinema_panel():
    config = package("media_tv.yaml")["lovelace"]["dashboards"]["hh-cinema"]
    return yaml.safe_load((BIN.parent / config["filename"]).read_text(encoding="utf-8"))


def cinema_cards():
    panel = cinema_panel()
    return [c for section in panel["views"][0]["sections"] for c in section["cards"]]


def test_cinema_panel_is_opt_in_and_confirms_power_off():
    cards = cinema_cards()
    actions = [card["tap_action"] for card in cards if "tap_action" in card]
    assert {act["perform_action"] for act in actions if "perform_action" in act} == {
        "script.tv_on", "script.tv_off", "script.tv_jellyfin", "script.tv_youtube", "script.tv_jellyfin_resume",
        "script.tv_home", "script.tv_volume",
    }
    assert next(a for a in actions if a.get("perform_action") == "script.tv_off")["confirmation"]["text"]
    panel = cinema_panel()
    assert "shell_command" not in str(panel) and "tv_night" not in str(panel)


def cinema_player():
    (card,) = [c for c in cinema_cards() if "film" in c.get("custom_fields", {})]
    return card


def test_cinema_transport_requires_active_player_and_exact_offsets():
    card = cinema_player()
    assert card["entity"] == "media_player.jellyfin_rocktek_gx1"
    assert card["visibility"] == [{"condition": "state", "entity": "binary_sensor.tv_ready", "state": "on"}]
    buttons = card["variables"]["controls"]
    seek = "script.tv_jellyfin_seek"
    assert [(c["service"], c.get("offset")) for c in buttons] == [
        (seek, -120), (seek, -30), ("media_player.media_play_pause", None),
        (seek, 30), (seek, 120), ("script.tv_jellyfin_stop", None),
    ]
    assert len({c["label"] for c in buttons}) == 6
    assert all(c["icon"] for c in buttons)
    assert "pointer-events:auto" in card["extra_styles"]
    assert "aria-label=" in card["custom_fields"]["film"]
    assert "jellyfin_auth_header" not in str(card)


def test_live_cinema_template_in_node():
    result = subprocess.run(
        ["node", str(BIN.parents[2] / "tests" / "cinema_card.cjs")],
        input=json.dumps(cinema_player()), capture_output=True, text=True, encoding="utf-8", timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK"


def poster_block():
    return next(b for b in package("media_tv.yaml")["template"] if b.get("image"))


def poster_render(template, **variables):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
    env.globals.update(
        is_state=lambda name, state: variables.get(name) == state,
        states=lambda name: variables.get(name),
        state_attr=lambda name, key: variables["content_id"],
    )
    return env.from_string(template).render(**variables).strip()


def test_poster_fetch_is_scoped_to_current_episode():
    package_tv = package("media_tv.yaml")
    cmd = package_tv["rest_command"]["jellyfin_episode"]
    assert cmd["headers"]["Authorization"] == "jellyfin_auth_header"
    assert cmd["method"] == "GET" and cmd["timeout"] == 4
    assert poster_render(cmd["url"], video="a" * 32) == (
        "http://media-nas:8096/Items?ids=" + "a" * 32 + "&limit=1&enableUserData=false&enableImages=false"
    )
    assert "invalid" in poster_render(cmd["url"], video="a" * 32 + "&other=true")
    block = poster_block()
    assert all(t["trigger"] in {"homeassistant", "state"} for t in block["triggers"])
    assert any(t.get("attribute") == "media_content_id" for t in block["triggers"])
    step = block["actions"][1]
    assert step["then"] == [{"action": "rest_command.jellyfin_episode", "response_variable": "reply",
                              "data": {"video": "{{ video }}"}, "continue_on_error": True}]
    assert render(step["if"], video="a" * 32, kind="movie") == "False"
    assert render(step["if"], video="a" * 32, kind="tvshow") == "True"
    assert render(step["if"], video="", kind="tvshow") != "True"


@pytest.mark.parametrize("app,ready,status,key,valid", [
    ("Jellyfin", "on", "playing", "a" * 32, True),
    ("Jellyfin", "on", "paused", "f" * 32, True),
    ("YouTube", "on", "playing", "a" * 32, False),
    ("Jellyfin", "on", "idle", "a" * 32, False),
    ("Jellyfin", "off", "playing", "a" * 32, False),
    ("Jellyfin", "on", "playing", None, False),
    ("Jellyfin", "on", "playing", "../unknown", False),
])
def test_poster_binding(app, ready, status, key, valid):
    expr = poster_block()["actions"][0]["variables"]["video"]
    assert poster_render(expr, content_id=key, **{
        "sensor.tv_app": app, "binary_sensor.tv_ready": ready, "media_player.jellyfin_rocktek_gx1": status,
    }) == (key if valid else "")


@pytest.mark.parametrize("changes", [
    {}, {"Type": "Movie"}, {"Id": "b" * 32}, {"SeriesId": None}, {"SeriesId": "bad/../path"},
])
def test_poster_uses_parent_series(changes):
    block = poster_block()
    expr = block["actions"][-1]["variables"]["poster"]
    image = block["image"][0]
    video = "a" * 32
    series = "d" * 32
    item = {"Id": video, "Type": "Episode", "SeriesId": series} | changes
    reply = {"status": 200, "content": {"TotalRecordCount": 1, "Items": [item]}}
    assert poster_render(expr, video=video, kind="movie", reply={}) == video
    assert poster_render(expr, video=video, kind="tvshow", reply=reply) == ("" if changes else series)
    assert poster_render(expr, video=video, kind="tvshow", reply={}) == ""
    assert poster_render(expr, video=video, kind="tvshow", reply=reply | {"status": 403}) == ""
    assert poster_render(image["url"], poster=series) == f"http://media-nas:8096/Items/{series}/Images/Primary?maxWidth=360"
    assert poster_render(image["availability"], poster=series, video=video, content_id=video) == "True"
    assert poster_render(image["availability"], poster=series, video=video, content_id="b" * 32) == "False"
    assert render(image["attributes"]["video"], video=video) == "jf-" + video


def test_cinema_resume_and_diagnostics_use_independent_sources():
    cards = cinema_cards()
    resume = next(c for c in cards if c.get("tap_action", {}).get("perform_action") == "script.tv_jellyfin_resume")
    assert resume["entity"] == "sensor.jellyfin_resume"
    assert "PlaybackPositionTicks" in str(resume) and "10000000" in str(resume)
    live = next(c for c in cards if c.get("entity") == "sensor.gx1_adb")
    history = next(c for c in cards if c.get("entity") == "sensor.gx1_result")
    assert "ready" in str(live) and "busy" in str(live)
    assert "sensor.gx1_adb" in str(history) and ".at" in str(history)


def test_resume_targets_only_the_box_session():
    """Просмотр на телефоне не должен получать команду от сценария телевизора."""
    steps = scenario("tv_jellyfin_resume")
    wait = next(step["wait_template"] for step in steps if "wait_template" in step)
    target = next(step["variables"]["jf_target"] for step in steps
                  if "jf_target" in step.get("variables", {}))
    env = jinja2.Environment()
    env.globals["integration_entities"] = lambda _: ["media_player.jellyfin_phone"]
    env.globals["states"] = lambda name: (
        "playing" if name == "media_player.jellyfin_phone" else "unavailable"
    )
    assert env.from_string(wait).render().strip() == "False"
    assert env.from_string(target).render().strip() == ""
    env.globals["states"] = lambda _: "idle"
    assert env.from_string(wait).render().strip() == "True"
    assert env.from_string(target).render().strip() == "media_player.jellyfin_rocktek_gx1"


def test_public_scripts_and_jellyfin_reply():
    scripts = package("media_tv.yaml")["script"]
    assert set(scripts) == {
        "tv_wake", "tv_on", "tv_off", "tv_home", "tv_volume", "tv_jellyfin", "tv_youtube",
        "tv_jellyfin_resume", "tv_jellyfin_stop", "tv_jellyfin_seek",
    }
    steps = scripts["tv_jellyfin"]["sequence"]
    assert next(item["variables"]["confirmed"] for item in steps if "variables" in item) == {"ready": True}
    replies = [step["then"][-1] for step in steps if "then" in step]
    assert len(replies) == 2
    assert replies[0]["response_variable"] == "confirmed"
    assert replies[1]["if"] == "{{ wait.completed }}"
    assert replies[1]["then"][0]["response_variable"] == "confirmed"
    for name in ("tv_jellyfin", "tv_youtube", "tv_jellyfin_resume", "tv_jellyfin_stop", "tv_jellyfin_seek"):
        text = str(scripts[name])
        assert all(term not in text for term in ("lg_tv", "webostv.", "HDMI 2", "wake_on_lan."))
