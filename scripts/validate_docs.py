#!/usr/bin/env python3
"""Проверка HTML, внутренней навигации и обезличивания публичных файлов."""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

ROOT = pathlib.Path(__file__).resolve().parent.parent

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

# Что не должно вернуться в публичные файлы.
# Заглушки вида AA:BB:CC пропускаем — они для того и заведены.
PERSONAL = [
    (re.compile(r"\b(?!AA:BB:CC)[0-9a-f]{2}(:[0-9a-f]{2}){5}\b", re.I), "похоже на реальный MAC-адрес"),
    (re.compile(r"\bhh(NAS|TV|PC|Phone|Home|IoT)\b"), "имя устройства или Wi-Fi сети"),
    (re.compile(r"\bRed Shield\b"), "название VPN-провайдера"),
    (re.compile(r"\b10\.254\.254\.254\b"), "адрес DNS-сервера туннеля"),
    (re.compile(r"api\.pachca\.com/webhooks/[A-Za-z0-9_-]{8,}"), "боевой вебхук Пачки"),
    (re.compile(r"hooks\.slack\.com/services/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]{16,}"), "вебхук Slack"),
    (re.compile(r'MediaBrowser Token="[0-9a-f]{16,}"'), "боевой ключ Jellyfin"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "приватный ключ"),
    # Конфигурация sing-box — файл с учётными данными, а не с настройками:
    # по UUID подключаются к серверу VLESS, по токену — к локальному API
    # роутера. В документацию попадают её фрагменты, и вместе с ними легко
    # уезжает боевое значение. UUID из одних нулей пропускаем — он для того
    # и заведён, как заглушки AA:BB:CC выше.
    (re.compile(
        r'"uuid"\s*:\s*"(?!0{8}(-0{4}){3}-0{12}")'
        r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"', re.I),
     "UUID клиента VLESS из конфигурации sing-box"),
    (re.compile(r"\btoken=[0-9a-f]{32,}"), "токен доступа в ссылке"),
    # Ключ WireGuard — сорок четыре символа base64. Требуем именно значение,
    # а не слово: строка «PrivateKey берётся из интерфейса приложения» должна
    # спокойно жить в документации, а «PrivateKey = <ключ>» — нет.
    (re.compile(r"\b(?:Private|Preshared)Key\s*=\s*[A-Za-z0-9+/]{43}="),
     "приватный ключ WireGuard"),
]

SKIP_BINARY = {".png", ".jpg", ".jpeg", ".gif", ".zip", ".ico", ".woff", ".woff2"}

# Файл, в котором эти образцы записаны, проверять на них же бессмысленно.
# Сейчас он и не срабатывает — по случайности, из-за \b в самих выражениях, —
# но полагаться на такое нельзя: стоит переписать один шаблон, и проверка
# начнёт ругаться на собственный исходник.
SKIP_SELF = {"scripts/validate_docs.py", "scripts/validate_config.py"}


class Checker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.errors: list[str] = []
        self.links: list[str] = []
        self.ids: set[str] = set()
        self.seen: set[str] = set()

    def handle_starttag(self, tag: str, attrs) -> None:
        self.seen.add(tag)
        for key, value in attrs:
            if key in ("href", "src") and value:
                self.links.append(value)
            if key == "id" and value:
                if value in self.ids:
                    self.errors.append(f"повторяется id={value}")
                self.ids.add(value)
        if tag in VOID_TAGS:
            return
        raw = self.get_starttag_text() or ""
        if raw.endswith("/>"):
            return
        self.stack.append((tag, self.getpos()[0]))

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_TAGS:
            return
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()
        else:
            near = ", ".join(t for t, _ in self.stack[-3:])
            self.errors.append(f"строка {self.getpos()[0]}: закрывается </{tag}>, а открыт был [{near}]")


def check_target(source: pathlib.Path, target: str, problems: list[str]) -> None:
    url = urlsplit(target)
    if url.netloc == "hhypest.github.io" and url.path.startswith("/hh-homelab/"):
        dest = ROOT / "docs" / (unquote(url.path[len("/hh-homelab/"):]) or "index.html")
    elif url.scheme or url.netloc:
        return
    else:
        dest = source.parent / unquote(url.path) if url.path else source
    if not dest.exists():
        problems.append(f"{source.name}: нет цели {target}")
    elif url.fragment and dest.suffix == ".html":
        checker = Checker()
        checker.feed(dest.read_text(encoding="utf-8"))
        if unquote(url.fragment) not in checker.ids:
            problems.append(f"{source.name}: нет раздела {target}")


def check_html(path: pathlib.Path, problems: list[str]) -> None:
    text = path.read_text(encoding="utf-8")
    rel = path.relative_to(ROOT)

    checker = Checker()
    checker.feed(text)
    for err in checker.errors:
        problems.append(f"{rel}: {err}")
    for tag, line in checker.stack:
        problems.append(f"{rel}: тег <{tag}> со строки {line} так и не закрыт")

    if not text.lstrip().lower().startswith("<!doctype html>"):
        problems.append(f"{rel}: нет <!doctype html> — страница откроется в режиме совместимости")
    for required in ("html", "head", "body", "title"):
        if required not in checker.seen:
            problems.append(f"{rel}: нет тега <{required}>")
    if 'lang="ru"' not in text[:400]:
        problems.append(f"{rel}: не указан язык страницы (lang)")

    for target in checker.links:
        check_target(path, target, problems)
    print(f"  HTML   ok  {rel}")


def check_markdown_links(path: pathlib.Path, problems: list[str]) -> None:
    text = path.read_text(encoding="utf-8")
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        check_target(path, target, problems)


def tracked_files() -> list[str]:
    """
    Файлы под версией. Ошибка git — это отказ, а не пустой список.

    Раньше вызов стоял с check=False, и результат брался прямо из stdout.
    Недоступный git давал пустой список, цикл не выполнялся ни разу,
    и проверка печатала успех, ничего не проверив. Пустой ответ исправного
    git означает то же самое: проверять нечего, и это не повод для зелёного
    кода возврата.

    Такой же помощник есть в check_files.py, validate_config.py
    и validate_docs.py — все трое читают индекс одинаково.
    """
    try:
        rendered = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=False,
        )
    except OSError as err:
        sys.exit(f"git недоступен: {err}")
    if rendered.returncode != 0:
        sys.exit(f"git ls-files вернул {rendered.returncode}: {rendered.stderr.strip()}")
    paths = rendered.stdout.splitlines()
    if not paths:
        sys.exit("git ls-files не вернул ни одного файла — проверять нечего, это не успех")
    return paths


def main() -> int:
    problems: list[str] = []

    pages = sorted((ROOT / "docs").glob("*.html"))
    if not pages:
        problems.append("В docs нет HTML-страниц")
    for path in pages:
        check_html(path, problems)

    for path in sorted(ROOT.rglob("*.md")):
        if ".git" in path.parts:
            continue
        check_markdown_links(path, problems)

    tracked = tracked_files()

    scanned = 0
    for name in tracked:
        path = ROOT / name
        if not path.is_file() or path.suffix.lower() in SKIP_BINARY or name in SKIP_SELF:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        scanned += 1
        for pattern, label in PERSONAL:
            found = pattern.search(content)
            if found:
                problems.append(f"{name}: {label} — «{found.group(0)[:48]}»")

    print(f"\nПроверено файлов на обезличивание: {scanned}")

    if problems:
        print(f"Найдено проблем: {len(problems)}\n")
        for item in problems:
            print(f"  ✗ {item}")
        return 1

    print("Страницы целы, ссылки ведут куда надо, личных данных не найдено.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
