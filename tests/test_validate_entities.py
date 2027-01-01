"""
Что считать ссылкой на сущность, а что — именем службы.

Скрипт сверяет ссылки на сущности и существует ради одного класса ошибок:
опечатка в entity_id загружается молча, а автоматизация просто никогда
не срабатывает. Против этого же класса он и был слеп.

Ключи action и service целиком лежали в списке «здесь сущностей не бывает»,
потому что «action: input_boolean.turn_off» — это имя службы. Но в Home
Assistant 2024.8+ «action: script.имя» — основная форма вызова скрипта,
и в этом репозитории через неё проходят все семнадцать обращений. Опечатка
в любом из них проходила проверку с нулевым кодом возврата.

Отличать нужно не по ключу, а по второй части: в домене script служб всего
четыре — turn_on, turn_off, toggle, reload, — а любое другое имя за точкой
уже сущность. Здесь зафиксировано именно это правило, по одному тесту
на каждую сторону границы.
"""

from __future__ import annotations

import re

import pytest
import yaml
from conftest import ROOT, load

ve = load(ROOT / "scripts" / "validate_entities.py")

PACKAGES = sorted((ROOT / "homeassistant" / "config" / "packages").glob("*.yaml"))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("action", "script.slack_notify"),
        ("action", "script.tv_off"),
        ("service", "script.tv_jellyfin"),
        ("entity_id", "sensor.docker_down"),
        ("state", "binary_sensor.tv_idle"),
    ],
)
def test_entities_pass(key: str, value: str) -> None:
    assert ve.looks_like_entity(key, value)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        # Службы: имя за точкой — действие, а не объект.
        ("action", "input_boolean.turn_off"),
        ("action", "media_player.media_pause"),
        ("action", "notify.lg_tv"),
        ("action", "script.turn_on"),
        ("action", "script.reload"),
        ("service", "homeassistant.update_entity"),
        # Не вызовы вовсе: платформа, тип триггера, класс устройства.
        ("platform", "template"),
        ("trigger", "state"),
        ("device_class", "problem"),
    ],
)
def test_services_and_types_do_not_pass(key: str, value: str) -> None:
    assert not ve.looks_like_entity(key, value)


def test_script_call_is_visible_to_the_walk() -> None:
    """Та самая форма записи, которую обход выбрасывал целиком."""
    chunk = {
        "automation": [
            {
                "id": "demo",
                "actions": [
                    {"action": "script.slack_notify", "data": {"title": "тест"}},
                    {"action": "input_boolean.turn_off", "target": {"entity_id": "input_boolean.flag"}},
                ],
            }
        ]
    }
    found = set(ve.walk_strings(chunk))
    assert "script.slack_notify" in found
    assert "input_boolean.turn_off" not in found
    assert "input_boolean.flag" in found


def test_every_called_script_is_defined() -> None:
    """
    Регрессия во весь репозиторий: имя скрипта, вызванного через action,
    обязано существовать. Проверка идёт по тексту файлов, мимо обхода,
    чтобы тест не повторял ту же ошибку, что и проверяемый код.
    """
    class Loader(yaml.SafeLoader):
        pass

    for tag in ("!secret", "!include", "!include_dir_named", "!include_dir_list",
                "!include_dir_merge_list", "!include_dir_merge_named", "!env_var"):
        Loader.add_constructor(tag, lambda loader, node: None)

    docs = {path_str: ve.load_package(path_str, Loader) for path_str in PACKAGES}
    defined, _ = ve.collect_defined(docs)

    called: dict[str, str] = {}
    for path_str in [*PACKAGES, *ve.CONFIG.glob("cinema/*/*.yaml")]:
        for name in re.findall(r"(?:action|service):\s*(script\.[a-z0-9_]+)",
                              path_str.read_text(encoding="utf-8")):
            if name.split(".", 1)[1] not in ve.SCRIPT_SERVICES:
                called[name] = path_str.name

    assert called, "в конфигурации не нашлось ни одного вызова скрипта — тест бесполезен"
    missing = {name: path for name, path in called.items() if name not in defined}
    assert not missing, f"вызываются несуществующие скрипты: {missing}"


@pytest.mark.parametrize("rename_entity,expected", [(False, "homeassistant"), (True, "home_assistant")])
def test_monitor_docker_rename_is_a_label_unless_enabled(rename_entity, expected) -> None:
    """Monitor Docker 1.20: sensor.py строит entity_id отдельно от имени."""
    docs = {ROOT / "demo.yaml": {"monitor_docker": [{
        "name": "Docker", "containers": ["homeassistant"],
        "rename": {"homeassistant": "Home Assistant"}, "rename_entity": rename_entity,
    }]}}
    defined, problems = ve.collect_defined(docs)
    assert not problems
    assert f"sensor.docker_{expected}_state" in defined
    other = "home_assistant" if not rename_entity else "homeassistant"
    assert f"sensor.docker_{other}_state" not in defined


def test_monitor_docker_global_ids_follow_description_names() -> None:
    """const.py: метрики containers_cpu_percentage/memory называются CPU/Memory."""
    docs = {ROOT / "demo.yaml": {"monitor_docker": [{"name": "Docker", "containers": []}]}}
    defined, _ = ve.collect_defined(docs)
    assert "sensor.docker_cpu" in defined
    assert "sensor.docker_memory" in defined
    assert "sensor.docker_containers_cpu_percentage" not in defined
    assert "sensor.docker_containers_memory" not in defined


def test_cinema_image_reference_in_dashboard(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ve, "CONFIG", tmp_path)
    monkeypatch.setattr(ve, "DASHBOARD", tmp_path / "empty.yaml")
    config = tmp_path / "profile.yaml"
    monkeypatch.setattr(ve, "PACKAGES", [config])
    config.write_text("template: [{image: [{name: GX1 poster}]}]", encoding="utf-8")
    panel = tmp_path / "dashboards" / "cinema.yaml"
    panel.parent.mkdir()
    panel.write_text("entity: image.gx1_poster", encoding="utf-8")
    assert ve.main() == 0
    panel.write_text("entity: image.gx1_typo", encoding="utf-8")
    assert ve.main() == 1
    assert "image.gx1_typo" in capsys.readouterr().out


@pytest.mark.parametrize("entity", [
    "binary_sensor.gx1_available", "sensor.tv_app", "sensor.jellyfin_resume",
    "sensor.gx1_activity", "binary_sensor.slack_notifier",
])
def test_local_entity_typo_in_cinema(tmp_path, monkeypatch, capsys, entity):
    """Настоящие карточки, включая ссылки в JavaScript, плюс два датчика из пакетов."""
    panel = ve.CONFIG / "dashboards" / "cinema.yaml"
    source = panel.read_text(encoding="utf-8")
    if entity in {"sensor.gx1_activity", "binary_sensor.slack_notifier"}:
        source = f"entity: {entity}\n"
    assert entity in source
    target = tmp_path / "dashboards" / panel.name
    target.parent.mkdir()
    monkeypatch.setattr(ve, "CONFIG", tmp_path)
    target.write_text(source, encoding="utf-8")
    assert ve.main() == 0
    broken = entity + "x"
    target.write_text(source.replace(entity, broken), encoding="utf-8")
    assert ve.main() == 1
    assert broken in capsys.readouterr().out


def test_external_devices_are_not_owned(tmp_path, monkeypatch, capsys):
    panel = tmp_path / "devices.yaml"
    panel.write_text("entities: [sensor.ds725_external, media_player.jellyfin_external]", encoding="utf-8")
    monkeypatch.setattr(ve, "DASHBOARD", panel)
    monkeypatch.setattr(ve.sys, "argv", ["validate_entities.py", "--verbose"])
    assert ve.main() == 0
    output = capsys.readouterr().out
    assert "? sensor.ds725_external" in output and "? media_player.jellyfin_external" in output


def test_empty_entity_scan_is_not_success(tmp_path, monkeypatch):
    monkeypatch.setattr(ve, "CONFIG", tmp_path)
    monkeypatch.setattr(ve, "PACKAGES", [])
    monkeypatch.setattr(ve, "DASHBOARD", tmp_path / "missing.yaml")
    assert ve.main() == 1
