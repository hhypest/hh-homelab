"""Строгая проверка локальных настроек до открытия базы."""

import json
from dataclasses import dataclass, fields
from pathlib import Path

STATE = Path("/state")


@dataclass(frozen=True)
class Config:
    mode: str
    result_limit: int
    selection_seconds: int
    confirmation_seconds: int


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Повторяющиеся ключи")
    return data


def load_config(state: Path) -> Config:
    data = json.loads((state / "config.json").read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if not isinstance(data, dict) or set(data) != {field.name for field in fields(Config)}:
        raise ValueError("Неверный набор параметров")
    config = Config(**data)
    if config.mode != "diagnostic":
        raise ValueError("Доступна только автономная диагностика")
    for value, low, high in (
        (config.result_limit, 3, 5),
        (config.selection_seconds, 60, 1800),
        (config.confirmation_seconds, 60, 600),
    ):
        if type(value) is not int or not low <= value <= high:
            raise ValueError("Значение вне диапазона")
    if config.confirmation_seconds > config.selection_seconds:
        raise ValueError("Подтверждение действует дольше выбора")
    return config
