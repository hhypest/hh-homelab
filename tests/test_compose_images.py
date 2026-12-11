"""
Проверки версий образов в compose-файлах.

Плавающий тег — это отложенная поломка: `docker compose pull` однажды
принесёт мажорное обновление с изменённым форматом базы, и узнаете вы
об этом по нерабочему сервису вечером. Причём непонятно даже, какой
именно из восьми виноват, если обновились сразу несколько.

Поэтому версии закреплены, а обновления сверяются вручную —
scripts/check_image_updates.py. Здесь — то, что легко нарушить одной
правкой: вернуть :latest «на время» либо добавить сервис и забыть
про тег.
"""

from __future__ import annotations

import re
import subprocess

import pytest
import yaml
from conftest import ROOT, load

# Разбор образов живёт в скрипте сверки версий и берётся оттуда, а не
# повторяется здесь: список образов, который проверяет тест, и список,
# который сверяется с реестром, обязаны быть одним и тем же. Раньше
# разбор был написан дважды, и разойтись они могли молча.
#
# Ссылки прячутся не только в ключе image: у linuxserver-образов есть
# DOCKER_MODS, и перечисленные там образы init скачивает при КАЖДОМ старте
# контейнера, а не при `compose pull`. Плавающий тег здесь опаснее обычного —
# версия меняется от простого перезапуска, и `pull` этого даже не покажет.
ci = load(ROOT / "scripts" / "check_image_updates.py")
images = ci.images
COMPOSE = ci.COMPOSE

# Теги, которые указывают не на версию, а на «то, что сейчас новее всего».
FLOATING = {"latest", "stable", "dev", "develop", "nightly", "edge", "main", "master"}


@pytest.mark.parametrize("path", COMPOSE)
def test_every_image_is_pinned(path: str) -> None:
    """У каждого образа есть тег, и этот тег — не плавающий."""
    assert images(path), f"{path}: не нашлось ни одного образа — проверка бесполезна"
    for name, image in images(path).items():
        # Отрезаем реестр с портом: двоеточие в нём — не разделитель тега.
        tail = image.rsplit("/", 1)[-1]
        assert ":" in tail, f"{path}: у {name} образ без тега — это тот же :latest"
        _, repo, tag = ci.parse(image)
        if repo == "tecnativa/docker-socket-proxy":
            assert "@sha256:" in image, "недельная сборка прокси требует SHA-256"
        when = "при следующем старте контейнера" if "·" in name else "в момент очередного pull"
        assert tag.lower() not in FLOATING, (
            f"{path}: {name} стоит на плавающем теге «{tag}». "
            f"Обновление придёт молча, {when}"
        )
        assert re.search(r"\d", tag), (
            f"{path}: тег «{tag}» у {name} не содержит ни одной цифры — "
            f"на версию это не похоже"
        )


def test_version_check_knows_every_compose_file() -> None:
    """
    Закрепление версий имеет смысл, только если кто-то приносит обновления.

    Раньше этим занимался Dependabot, и проверка требовала, чтобы каждый
    каталог был указан в dependabot.yml. Экосистема docker-compose оттуда
    убрана — она две недели молчала, пока шесть образов уходили вперёд, —
    и обновления теперь сверяются вручную скриптом.

    Значит, защита от «добавили стек и забыли» переехала: единственный
    список, по которому скрипт ходит в реестр, — COMPOSE в нём самом.
    Ищем compose-файлы по репозиторию и требуем, чтобы каждый там был.

    Ищем по всему дереву, а не на один уровень вглубь: замечание Codex
    к PR 50. Первая версия смотрела `*/compose.yaml`, и стек, заведённый
    в корне или под `stacks/media/`, проходил бы мимо — причём тест
    остался бы зелёным, то есть обещанная защита оказалась бы пустой.

    Список берём у git, а не обходом каталога: под `media/config/` лежит
    состояние сервисов, оно в .gitignore, и случайный compose-файл оттуда
    проверке не подлежит.
    """
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert tracked.returncode == 0, "git ls-files не отработал"

    names = {"compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}
    found = sorted(
        path_str for path_str in tracked.stdout.splitlines()
        if path_str.rsplit("/", 1)[-1] in names
    )
    assert found, "в репозитории не нашлось ни одного compose-файла — проверка пуста"

    for path_str in found:
        assert path_str in COMPOSE, (
            f"{path_str} не указан в COMPOSE скрипта scripts/check_image_updates.py — "
            f"его версии образов не будут сверяться с реестром ни автоматически, "
            f"ни вручную"
        )


def test_dependabot_no_longer_watches_images() -> None:
    """
    Прямое утверждение, а не умолчание.

    Если экосистему вернут, она должна вернуться вместе с решением
    о том, что делать со скриптом: две системы, следящие за одним и тем
    же, разойдутся молча. Пусть возврат потребует сознательной правки
    и этого теста.
    """
    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    ecosystems = {u.get("package-ecosystem") for u in config.get("updates") or []}
    assert "docker-compose" not in ecosystems, (
        "docker-compose вернулся в .github/dependabot.yml. Тогда решите, кто "
        "следит за версиями: он или scripts/check_image_updates.py, — и "
        "поправьте этот тест вместе с документацией"
    )
