"""Контракт отдельного голосового профиля. ИК-пульт и отчёт о NAS не входят в него."""

import re

import yaml
from test_ha_audit import PACKAGES, Loader, package

PROFILES = PACKAGES.parent / "profiles"
ALLOWED = {"script.tv_jellyfin", "script.tv_youtube", "script.tv_jellyfin_resume"}


def test_voice_is_opt_in():
    base = yaml.load((PROFILES / "base.yaml").read_text(encoding="utf-8"), Loader=Loader)
    sample = (PROFILES / "local.yaml.example").read_text(encoding="utf-8")
    line = "alice_tv: !include ../packages/alice_tv.yaml"
    assert f"# {line}" in sample.splitlines()
    for profile in (base, yaml.load(sample, Loader=Loader)):
        assert "alice_tv" not in profile and "../packages/alice_tv.yaml" not in profile.values()
        for path in profile.values():
            assert "yandex_smart_home" not in yaml.load((PROFILES / path).read_text(encoding="utf-8"), Loader=Loader)


def test_voice_exports_only_three_scripts():
    data = package("alice_tv.yaml")
    assert set(data) == {"yandex_smart_home"}
    component = data["yandex_smart_home"]
    assert set(component) == {"filter", "entity_config"}
    selection = component["filter"]
    assert set(selection) == {"include_entities"}
    assert sorted(selection["include_entities"]) == sorted(ALLOWED)


def test_voice_names_do_not_override_actions():
    config = package("alice_tv.yaml")["yandex_smart_home"]["entity_config"]
    assert config.keys() == ALLOWED
    names = set()
    for options in config.values():
        assert set(options) == {"name"}
        name = options["name"].casefold()
        assert len(name) <= 25 and re.fullmatch(r"[а-яё]+(?: [а-яё]+)*", name)
        assert name not in {"телевизор", "пауза", "продолжи"}
        names.add(name)
    assert len(names) == len(ALLOWED)


def test_voice_uses_existing_single_run_scripts():
    scripts = package("media_tv.yaml")["script"]
    entities = package("alice_tv.yaml")["yandex_smart_home"]["filter"]["include_entities"]
    assert entities
    for entity in entities:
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
        "tv_on": "script.tv_wake",
        "tv_wake": "wake_on_lan.send_magic_packet",
    }
    for name, expected in chain.items():
        calls = actions(scripts[name]["sequence"])
        power = [
            a for a in calls if a.startswith(("script.", "remote.", "wake_on_lan.")) or a == "media_player.turn_on"
        ]
        assert power == [expected]
