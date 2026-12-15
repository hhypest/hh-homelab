"""Прямой запуск, подтверждение медиатеки и сохранение активной сессии GX1."""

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
        "script.tv_jellyfin_stop", "script.tv_jellyfin_seek", "media_player.media_play_pause",
    }
    assert next(a for a in actions if a.get("perform_action") == "script.tv_off")["confirmation"]["text"]
    panel = cinema_panel()
    assert "shell_command" not in str(panel) and "tv_night" not in str(panel)


def test_cinema_transport_requires_active_player_and_exact_offsets():
    player = "media_player.jellyfin_rocktek_gx1"
    transport = {"script.tv_jellyfin_seek", "script.tv_jellyfin_stop", "media_player.media_play_pause"}
    offsets = []
    for card in cinema_cards():
        action = card.get("tap_action", {})
        if action.get("perform_action") not in transport:
            continue
        assert action["action"] == "perform-action"
        checks = {c["entity"]: c["state"] for c in card["visibility"]}
        assert checks["binary_sensor.tv_ready"] == "on"
        assert checks["sensor.tv_app"] == "Jellyfin"
        assert set(checks[player]) == {"playing", "paused"}
        if action["perform_action"] == "script.tv_jellyfin_seek":
            offsets.append(action["data"]["offset"])
        if action["perform_action"] == "media_player.media_play_pause":
            assert action["target"] == {"entity_id": player}
    assert sorted(offsets) == [-120, -30, 30, 120]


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
