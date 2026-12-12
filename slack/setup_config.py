"""Подготовить локальную конфигурацию. При повторном запуске файл не заменяется."""

import json
import os
import secrets
from getpass import getpass
from pathlib import Path

from notifier.main import CHANNELS, SERVICES, config


def main():
    os.umask(0o077)
    path = Path(__file__).resolve().parents[1] / "media/config/slack/config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "mode": "normal",
        "tokens": {s: secrets.token_hex(32) for s in SERVICES},
        "hooks": {c: getpass(f"Slack Incoming Webhook для #{c} > ").strip() for c in CHANNELS},
    }
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2)
    try:
        config(path)
    except ValueError:
        path.unlink()
        raise
    print("Конфигурация создана", path)


if __name__ == "__main__":
    main()
