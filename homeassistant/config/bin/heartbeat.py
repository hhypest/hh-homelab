"""Сигнал Healthchecks.io. В аргументах, выводе и ошибках нет секретного адреса."""

from contextlib import closing
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from time import sleep
from uuid import UUID

TOKEN = Path("/config/healthchecks.token")


def ping(secret: Path) -> bool:
    try:
        url = secret.read_text(encoding="ascii").strip()
        identifier = UUID(url.rsplit("/", 1)[-1])
    except (OSError, ValueError):
        return False
    if url != f"https://hc-ping.com/{identifier}":
        return False

    # Не следуем за перенаправлениями. Повторяем только при сетевой ошибке.
    for attempt in range(2):
        try:
            with closing(HTTPSConnection("hc-ping.com", timeout=8)) as conn:
                conn.request("POST", f"/{identifier}")
                response = conn.getresponse()
                # Для удалённой проверки тоже возможен HTTP 200, но тело будет другим.
                return response.status == 200 and response.read(64).strip() == b"OK"
        except (OSError, HTTPException):
            if attempt == 0:
                sleep(2)
    return False


def main(secret: Path = TOKEN) -> None:
    print("ON" if ping(secret) else "OFF")


if __name__ == "__main__":
    main()
