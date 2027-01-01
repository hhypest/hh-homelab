"""Состояния двух пар Android TV Remote и границы команд кинотеатра."""

import pytest
from test_ha_audit import automation, package, render, sensor

FILE = "media_tv.yaml"
TV, BOX = "media_player.xiaomi_tv", "media_player.rocktek_gx1"
RT, RB = "remote.xiaomi_tv", "remote.rocktek_gx1"
LINK = "sensor.tv_link"
HOME = "com.google.android.apps.tv.launcherx"
JF = "org.jellyfin.androidtv"
YT = "com.google.android.youtube.tv"
LIVE = "com.mitv.livetv"


def link(app=HOME, source=LIVE, changes=None, attrs=None):
    states = dict.fromkeys((TV, BOX, RT, RB), "on")
    fields = {(TV, "app_id"): source, (RT, "current_activity"): source,
              (BOX, "app_id"): app, (RB, "current_activity"): app}
    return render(sensor(FILE, "tv_link")["state"], states | (changes or {}), fields | (attrs or {}))


def power(status, player="idle", **changes):
    states = {LINK: status, "media_player.jellyfin_rocktek_gx1": player,
              "media_player.rocktek_gx1_cast": "idle", "media_player.xiaomi_tv_cast": "off"}
    return render(sensor(FILE, "tv_power")["state"], states | changes)


@pytest.mark.parametrize("entity", [TV, BOX, RT, RB])
def test_one_missing_or_conflicting_peer_stops_control(entity):
    for state in ("unknown", "unavailable", "off"):
        status = link(changes={entity: state})
        assert status in ("missing", "mixed")
        assert render(sensor(FILE, "tv_ready")["state"], {LINK: status}) == "False"
        assert power(status) in ("unavailable", "source_unknown")


@pytest.mark.parametrize("source,app,attrs,expected", [
    (LIVE, HOME, {}, "ready"), (LIVE, JF, {}, "jellyfin"), (LIVE, YT, {}, "youtube"),
    ("com.google.android.tvlauncher", HOME, {}, "tv_native"),
    ("com.android.tv.settings", JF, {}, "tv_native"),
    (None, JF, {}, "source_unknown"), (LIVE, None, {}, "source_unknown"),
    (LIVE, "com.android.systemui", {}, "source_unknown"),
    (LIVE, JF, {(RB, "current_activity"): HOME}, "source_unknown"),
    (LIVE, JF, {(RT, "current_activity"): None}, "source_unknown"),
])
def test_sources_and_stale_clients(source, app, attrs, expected):
    status = link(app, source, attrs=attrs)
    assert status == expected
    assert power(status) == expected
    if status == "jellyfin":
        for state in ("playing", "paused"):
            assert power(status, state) == state
    else:
        assert power(status, "playing") == expected


def test_transient_loss_after_sleep():
    peers = dict.fromkeys((TV, RT, BOX, RB), "off")
    gap = peers | {TV: "unavailable", RT: "unavailable"}
    grace = {"input_boolean.tv_shutdown_confirmed": "on"}
    assert power(link(changes=peers)) == "off"
    assert power(link(changes=gap), **grace) == "restoring"  # +92 с
    assert power(link(changes=peers), **grace) == "off"  # +103 с
    assert power(link(changes=gap)) == "unavailable"
    rule = automation(FILE, "tv_clear_shutdown")
    assert rule["mode"] == "restart" and "00:03:00" in str(rule)


def test_single_xiaomi_command_and_stable_foreground():
    scripts = package(FILE)["script"]
    for service, name in (("turn_on", "tv_on"), ("turn_off", "tv_off")):
        seq = scripts[name]["sequence"]
        assert scripts[name]["mode"] == "single"
        assert str(scripts).count("media_player." + service) == 1
        assert str(seq).count("media_player." + service) == 1
        assert "wake_on_lan" not in str(scripts) and "toggle" not in str(seq)
    seq = scripts["tv_on"]["sequence"]
    assert [s["timeout"] for s in seq if "wait_template" in s] == ["00:01:00", "00:01:00"]
    repeat = next(s["repeat"] for s in seq if "repeat" in s)
    assert repeat["sequence"][0]["delay"] == "00:00:02"
    assert "stable >= 3" in repeat["until"]
    assert "media_player.turn_on" not in str(repeat)
    for name in ("tv_jellyfin", "tv_youtube"):
        launch = scripts[name]["sequence"]
        pos = next(i for i, step in enumerate(launch) if step.get("action") == "script.tv_on")
        assert launch[pos]["response_variable"] == "power"
        guard = launch[pos + 1]["value_template"]
        for reply, allowed in ((None, False), ({}, False), ({"foreground": "ready"}, True),
                               ({"foreground": "youtube"}, False)):
            assert render(guard, {LINK: "ready"}, power=reply) == str(allowed)


@pytest.mark.parametrize("delay,transition,expected", [
    (4, 3, "jellyfin"), (22, None, "youtube"), (59, None, "youtube"),
])
def test_wake_timeline(delay, transition, expected):
    seq = package(FILE)["script"]["tv_on"]["sequence"]
    wake = next(step for step in seq if "media_player.turn_on" in str(step))
    asleep = dict.fromkeys((TV, RT, BOX, RB), "off")
    assert render(wake["if"], {LINK: link(changes=asleep)}) == "True"
    guard, command = wake["then"]
    assert command["target"]["entity_id"] == TV
    assert render(guard["value_template"], asleep | {"script.tv_off": "off"}) == "True"
    for peer in asleep:
        assert render(guard["value_template"], asleep | {"script.tv_off": "off", peer: "on"}) == "False"
    wait = [s for s in seq if "wait_template" in s][-1]
    assert wait["timeout"] == "00:01:00" and delay <= 60
    assert render(wait["wait_template"], {LINK: "off"}) == "False"
    first = link(HOME if transition else YT)
    assert render(wait["wait_template"], {LINK: first}) == "True"
    loop = next(s["repeat"] for s in seq if "repeat" in s)
    values = {"stable": 1, "foreground": first}
    for i in range(1, 16):
        status = link(JF) if transition and i * 2 >= transition else first
        states = {LINK: status, "binary_sensor.tv_ready": "on"}
        for key, expr in loop["sequence"][-1]["variables"].items():
            value = render(expr, states, **values)
            values[key] = int(value) if key == "stable" else value
        if render(loop["until"], states, repeat={"index": i}, **values) == "True":
            break
    assert i == (4 if transition else 2)
    assert values["foreground"] == expected and values["stable"] == 3


def test_reconnect_before_wake_and_no_blind_retry():
    seq = package(FILE)["script"]["tv_on"]["sequence"]
    wait = next(s for s in seq if "wait_template" in s)
    wake = next(step for step in seq if "media_player.turn_on" in str(step))
    for status in ("missing", "unknown", "unavailable"):
        assert render(wait["wait_template"], {LINK: status}) == "False"
    for status in ("mixed", "tv_native", "source_unknown", "missing", "ready", "youtube"):
        assert render(wake["if"], {LINK: status}) == "False"
    assert "stop" in seq[seq.index(wait) + 1]["then"][-1]
    assert all("media_player.turn_on" not in str(step) for step in seq[seq.index(wake) + 1:])


def test_local_buttons_have_fixed_targets():
    scripts = package(FILE)["script"]
    sound = scripts["tv_volume"]["sequence"]
    choices = sound[-1]["choose"]
    assert [row["sequence"][0]["action"] for row in choices] == [
        "media_player.volume_down", "media_player.volume_up", "media_player.volume_mute"]
    assert all(row["sequence"][0]["target"]["entity_id"] == TV for row in choices)
    assert render(sound[0]["value_template"], {TV: "off", RT: "off"}) == "False"
    home = scripts["tv_home"]["sequence"]
    assert home[1] == {"action": "remote.send_command", "target": {"entity_id": RB}, "data": {"command": "HOME"}}
    assert render(home[0]["value_template"], {LINK: "tv_native"}) == "False"
    assert "turn_on" not in str(home + sound)
