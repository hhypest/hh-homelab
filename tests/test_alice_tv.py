"""Контракт отдельного голосового профиля. ИК-пульт и отчёт о NAS не входят в него."""

import re

import pytest
import yaml
from test_ha_audit import PACKAGES, Loader, package, render
from test_tv_controls import APP, GX, JF, YT, steps

PROFILES = PACKAGES.parent / "profiles"
ALLOWED = {"script.tv_jellyfin", "script.tv_youtube", "script.tv_jellyfin_resume"}
JUMPS = {"tv_back_30": -30, "tv_forward_30": 30, "tv_back_120": -120, "tv_forward_120": 120}
PLAYBACK = {"script.tv_jellyfin_stop", *(f"script.{key}" for key in JUMPS)}


def test_voice_is_opt_in():
    base = yaml.load((PROFILES / "base.yaml").read_text(encoding="utf-8"), Loader=Loader)
    sample = (PROFILES / "local.yaml.example").read_text(encoding="utf-8")
    for profile in (base, yaml.load(sample, Loader=Loader)):
        for key in ("alice_tv", "alice_playback"):
            assert f"# {key}: !include ../packages/{key}.yaml" in sample.splitlines()
            assert key not in profile and f"../packages/{key}.yaml" not in profile.values()
        for path in profile.values():
            data = yaml.load((PROFILES / path).read_text(encoding="utf-8"), Loader=Loader)
            assert "yandex_smart_home" not in data


@pytest.mark.parametrize("filename,expected", [("alice_tv.yaml", ALLOWED), ("alice_playback.yaml", PLAYBACK)])
def test_voice_exports_only_selected_scripts(filename, expected):
    data = package(filename)
    keys = {"yandex_smart_home", "script"} if filename == "alice_playback.yaml" else {"yandex_smart_home"}
    assert set(data) == keys
    component = data["yandex_smart_home"]
    assert set(component) == {"filter", "entity_config"}
    selection = component["filter"]
    assert set(selection) == {"include_entities"}
    assert sorted(selection["include_entities"]) == sorted(expected)
    assert component["entity_config"].keys() == expected


def test_voice_names_do_not_override_actions():
    config = package("alice_tv.yaml")["yandex_smart_home"]["entity_config"]
    config.update(package("alice_playback.yaml")["yandex_smart_home"]["entity_config"])
    assert config.keys() == ALLOWED | PLAYBACK
    names = set()
    for options in config.values():
        assert set(options) == {"name"}
        name = options["name"].casefold()
        assert len(name) <= 25 and re.fullmatch(r"[а-яё]+(?: [а-яё]+)*", name)
        assert name not in {"телевизор", "пауза", "продолжи"}
        names.add(name)
    assert len(names) == len(ALLOWED | PLAYBACK)


def test_voice_uses_existing_single_run_scripts():
    scripts = package("media_tv.yaml")["script"]
    scripts.update(package("alice_playback.yaml")["script"])
    assert scripts["tv_jellyfin_seek"]["mode"] == "single"
    for entity in ALLOWED | PLAYBACK:
        target = scripts[entity.removeprefix("script.")]
        assert target["mode"] == "single"
        assert not any(field.get("required") for field in target.get("fields", {}).values())


def actions(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"action", "service"} and isinstance(child, str):
                yield child
            yield from actions(child)
    elif isinstance(value, list):
        for child in value:
            yield from actions(child)


def test_voice_wake_path_has_one_owner():
    scripts = package("media_tv.yaml")["script"]
    chain = {
        "tv_jellyfin_resume": "script.tv_jellyfin",
        "tv_jellyfin": "script.tv_on",
        "tv_youtube": "script.tv_on",
        "tv_wake": "script.tv_on",
        "tv_on": "media_player.turn_on",
    }
    for name, expected in chain.items():
        calls = actions(scripts[name]["sequence"])
        power = [
            a for a in calls if a.startswith(("script.", "remote.", "wake_on_lan.")) or a == "media_player.turn_on"
        ]
        assert power == [expected]


@pytest.mark.parametrize("key,offset", JUMPS.items())
def test_fixed_jump_calls_only_guarded_seek(key, offset):
    voice = package("alice_playback.yaml")
    assert voice["script"].keys() == JUMPS.keys()
    assert voice["script"][key]["sequence"] == [{"action": "script.tv_jellyfin_seek", "data": {"offset": offset}}]
    direction = "Вперёд" if offset > 0 else "Назад"
    interval = "полминуты" if abs(offset) == 30 else "две минуты"
    assert voice["yandex_smart_home"]["entity_config"][f"script.{key}"]["name"] == f"{direction} на {interval}"


@pytest.mark.parametrize("command", ["stop", "seek"])
def test_transport_requires_current_session_and_no_competing_command(command):
    sequence = steps(f"tv_jellyfin_{command}")
    guard = next(s["value_template"] for s in sequence if s.get("condition") == "template")
    issued = list(actions(sequence))
    expected = (["media_player.media_stop"] if command == "stop"
                else ["media_player.media_seek", "media_player.media_pause"])
    assert [a for a in issued if a != "persistent_notification.create"] == expected
    other = "seek" if command == "stop" else "stop"
    idle = dict.fromkeys(ALLOWED | {"script.tv_on", "script.tv_off", f"script.tv_jellyfin_{other}"}, "off")

    def permits(session="playing", app=APP, ready="on", item="movie", age=1, **busy):
        states = {JF: session, "binary_sensor.tv_ready": ready, **idle, **busy}
        attrs = {(GX, "app_id"): app, (JF, "media_content_id"): item}
        return render(guard, states, attrs, player=JF, item=item, position=120, duration=3600,
                      offset=30, was_paused=session == "paused", age=age) == "True"

    assert permits() and permits(session="paused", age=60)
    assert not permits(session="idle") and not permits(session="unavailable")
    assert not permits(ready="off") and not permits(app=YT) and not permits(item=None)
    for entity in idle:
        assert not permits(**{entity: "on"}), entity
    if command == "seek":
        assert not permits(age=30)


@pytest.mark.parametrize("command", [*sorted(ALLOWED), "script.tv_off"])
def test_no_launch_or_power_off_during_stop(command):
    guard = steps(command.removeprefix("script."))[0]["value_template"]
    states = dict.fromkeys(ALLOWED | {"script.tv_on", "script.tv_off", "script.tv_jellyfin_seek"}, "off")
    states.update({"media_player.xiaomi_tv": "on", "remote.xiaomi_tv": "on",
                   "binary_sensor.tv_ready": "on", "script.tv_home": "off"})
    attrs = {}
    for status, permitted in (("off", True), ("on", False)):
        states["script.tv_jellyfin_stop"] = status
        assert render(guard, states, attrs) == str(permitted)
