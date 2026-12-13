#!/usr/bin/env python3
"""
Проверка доступности HTTP-сервиса для command_line-сенсоров Home Assistant.

Зачем отдельный скрипт, а не однострочник с curl:
  * python3 гарантированно есть в контейнере HA, curl — не обязательно;
  * без --json скрипт печатает ON или OFF и завершается с кодом 0, поэтому
    сенсор никогда не уходит в состояние "unavailable" из-за ошибки команды;
  * коды 401/403 (сервис жив, но требует авторизации) считаются успехом.

С --json возвращаются статус, код и время до заголовков в мс. Без ответа код и время равны null.

Второй аргумент ДОБАВЛЯЕТ коды к набору по умолчанию, а не заменяет его.
Раньше он заменял — при том, что docstring обещал «доп. коды». Сегодня это
не стреляло только потому, что во всех семи сенсорах перечислен 200.
Стоило Radarr или Prowlarr включить аутентификацию и начать отвечать на
/ping кодом 401, как пришло бы «сервис не отвечает» о полностью живом
сервисе — то есть ровно та ошибка, ради которой 401 и 403 внесены
в набор по умолчанию.

Возможности сузить набор больше нет, и это осознанно: сенсоры отвечают
на вопрос «сервис жив?», а не «сервис отвечает именно так, как я жду».

Использование:
    python3 /config/bin/http_check.py <URL> [доп.коды через запятую]

Примеры:
    python3 /config/bin/http_check.py http://media-nas:8096/health
    python3 /config/bin/http_check.py http://media-nas:9080/ 418
"""

import json
import ssl
import sys
import time
import urllib.error
import urllib.request

OK_CODES = {200, 201, 204, 301, 302, 401, 403}
TIMEOUT = 6


def main() -> None:
    args = [arg for arg in sys.argv[1:] if arg != "--json"]
    structured = "--json" in sys.argv[1:]
    if not args:
        print(json.dumps({"status": "OFF", "response_ms": None, "http_code": None}) if structured else "OFF")
        return

    url = args[0]
    codes = set(OK_CODES)
    for piece in (args[1].split(",") if len(args) > 1 else []):
        piece = piece.strip()
        if not piece:
            continue
        if piece.isdigit():
            codes.add(int(piece))
        else:
            # Нецифровой аргумент раньше давал пустой набор кодов, то есть
            # OFF при любом ответе сервера. Сообщение уходит в stderr:
            # stdout читает сенсор.
            print(f"http_check: «{piece}» — не код ответа, пропущен", file=sys.stderr)

    # Самоподписанные сертификаты DSM не должны валить проверку
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    start = time.monotonic()
    try:
        # Построение Request тоже внутри try: на строке, которая не похожа
        # на URL, оно бросает ValueError — и без этого скрипт падал бы
        # с трассировкой, ничего не напечатав. Сенсор при пустом выводе
        # уходит в unknown, и автоматизация «сервис не отвечает» молчит.
        request = urllib.request.Request(
            url, method="GET",
            headers={"User-Agent": "HomeAssistant-check/1.0"},
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=ctx) as response:
            code = response.status
    except urllib.error.HTTPError as err:
        # Сервис ответил — значит, он жив, даже если код «неуспешный»
        code = err.code
        err.close()
    except Exception:
        # Таймаут, отказ в соединении, DNS, битый адрес — считаем недоступным
        code = None

    status = "ON" if code in codes else "OFF"
    if structured:
        elapsed = round((time.monotonic() - start) * 1000) if code is not None else None
        print(json.dumps({"status": status, "response_ms": elapsed, "http_code": code}))
    else:
        print(status)


if __name__ == "__main__":
    main()
