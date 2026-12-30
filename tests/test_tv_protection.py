"""Разовая защита кинотеатра. Исполняем шаблоны пакета с заданными местными часами."""

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from test_ha_audit import automation, package, render

FLAG = "input_boolean.tv_no_auto_off"
UNTIL = "input_text.tv_no_auto_off_until"
LOCAL = timezone(timedelta(hours=3))


def protection():
    """Проверяем все пути выбора, включая отсутствие обходного действия."""
    rule = automation("media_tv.yaml", "tv_reset_no_auto_off")
    assert rule["initial_state"] is True and rule["mode"] == "restart"
    assert not rule.get("conditions")
    assert len(rule["actions"]) == 1 and set(rule["actions"][0]) == {"choose"}
    start, clear, reset = rule["actions"][0]["choose"]
    for branch, event in [(start, "protect"), (clear, "clear")]:
        assert branch["conditions"] == [{"condition": "trigger", "id": event}]
        action, = branch["sequence"]
        assert action["action"] == "input_text.set_value"
        assert action["target"] == {"entity_id": UNTIL}
    assert clear["sequence"][0]["data"] == {"value": ""}
    assert reset["sequence"] == [{"action": "input_boolean.turn_off", "target": {"entity_id": FLAG}}]
    assert reset["conditions"][:2] == [
        {"condition": "trigger", "id": ["morning", "startup"]},
        {"condition": "state", "entity_id": FLAG, "state": "on"},
    ]
    assert len(reset["conditions"]) == 3 and reset["conditions"][2]["condition"] == "template"
    return start["sequence"][0]["data"]["value"], reset["conditions"][2]["value_template"]


def test_reset_is_independent_of_legacy_device_rules():
    tv = package("media_tv.yaml")
    assert "initial" not in tv["input_boolean"]["tv_no_auto_off"]
    helper = tv["input_text"]["tv_no_auto_off_until"]
    assert "initial" not in helper and helper["max"] >= 19
    rule = automation("media_tv.yaml", "tv_reset_no_auto_off")
    assert rule["triggers"] == [
        {"trigger": "state", "entity_id": FLAG, "from": "off", "to": "on", "id": "protect"},
        {"trigger": "state", "entity_id": FLAG, "to": "off", "id": "clear"},
        {"trigger": "time", "at": "06:00:00", "id": "morning"},
        {"trigger": "homeassistant", "event": "start", "id": "startup"},
    ]
    assert "tv_night_enabled" not in str(rule)
    assert {a["id"] for a in tv["automation"]} == {
        "tv_reset_no_auto_off", "tv_refresh_resume", "tv_lg_wol", "tv_clear_shutdown",
    }
    night = package("media_night.yaml")
    assert set(night) == {"automation"}
    assert [a["id"] for a in night["automation"]] == ["tv_night_idle_off", "tv_night_sleep_check"]


@pytest.mark.parametrize("selected,day", [
    ("2026-12-31T23:59:59", "2027-01-01"),
    ("2027-01-01T00:00:00", "2027-01-01"),
    ("2027-01-01T05:59:59", "2027-01-01"),
    ("2027-01-01T06:00:00", "2027-01-02"),
    ("2027-01-01T06:05:00", "2027-01-02"),
    ("2028-02-28T22:00:00", "2028-02-29"),
])
def test_deadline_is_next_local_morning(selected, day):
    stamp = datetime.fromisoformat(selected).replace(tzinfo=LOCAL).astimezone(UTC)
    event = SimpleNamespace(to_state=SimpleNamespace(last_changed=stamp))
    value = render(protection()[0], trigger=event, as_local=lambda instant: instant.astimezone(LOCAL),
                   timedelta=timedelta)
    assert value == day + "T06:00:00"


def parse(value, fmt, default):
    try:
        return datetime.strptime(value, fmt)
    except ValueError:
        return default


@pytest.mark.parametrize("instant,deadline,expired", [
    ("05:55:00", "2027-01-01T06:00:00", False),
    ("05:59:59", "2027-01-01T06:00:00", False),
    ("06:00:00", "2027-01-01T06:00:00", True),
    ("06:05:00", "2027-01-01T06:00:00", True),
    ("06:05:00", "2027-01-02T06:00:00", False),
    ("00:01:00", "2026-12-31T06:00:00", True),
    ("06:05:00", "unknown", False),
    ("06:05:00", "unavailable", False),
    ("06:05:00", "", False),
    ("06:05:00", "2026-02-30T06:00:00", False),
    ("06:05:00", "2026-12-31T05:59:00", False),
    ("06:05:00", "2026-1-1T06:00:00", False),
])
def test_morning_and_restart_share_expiry_check(instant, deadline, expired):
    current = datetime.fromisoformat("2027-01-01T" + instant).replace(tzinfo=LOCAL)
    values = {UNTIL: deadline, FLAG: "on", "input_boolean.tv_night_enabled": "off"}
    assert render(protection()[1], values, strptime=parse, now=lambda: current) == str(expired)
