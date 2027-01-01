"""Проверки справочника перед публикацией. Сеть и работающие сервисы не нужны."""

import ast
import re
import shutil
import subprocess
import sys
from html import unescape
from pathlib import Path

import pytest
import yaml
from conftest import ROOT

DOCS = ROOT / "docs"


def page(name):
    return (DOCS / f"{name}.html").read_text(encoding="utf-8")


def test_keyboard_shortcut_to_article():
    pages = list(DOCS.glob("*.html"))
    assert pages
    for path in pages:
        text = page(path.stem)
        first = text.split("<body>", 1)[1].split("<header>", 1)[0]
        assert 'href="#article"' in first, path
        assert text.count('<h1 id="article" tabindex="-1">') == 1, path


def test_separate_platform_prerequisites():
    source = page("prepare").split('<section id="source">')[1].split("</section>")[0]
    assert "scripts/render_quadlet.py" in source and "git archive" in source
    assert "docker compose version" not in source.split('<h3 id="compose-version">')[0]
    assert "docker compose version" in source.split('<h3 id="compose-version">')[1]
    assert 'href="prepare.html#source"' in page("podman-homeassistant")


def test_recovery_before_updates():
    rules = page("prepare").split('<section id="recovery">')[1].split("</section>")[0]
    for item in ("media/config", "homeassistant/config", ".storage", ".env", "hh-adb_keys"):
        assert item in rules
    for name in ("media-stack", "homeassistant", "slack", "logs", "index"):
        assert 'href="prepare.html#recovery"' in page(name), name


def test_http_targets_match_published_examples():
    """Проверяем путь от образца .env через HTTP-датчик до строки конкретного сервиса."""
    sample = (ROOT / "media/.env.example").read_text(encoding="utf-8")
    ports = dict(re.findall(r"^(\w+_PORT)=(\d+)$", sample, re.M))
    services = yaml.safe_load((ROOT / "media/compose.yaml").read_text(encoding="utf-8"))["services"]
    package = ROOT / "homeassistant/config/packages/monitoring.yaml"
    targets = dict(re.findall(r'unique_id: svc_(\w+)_http\s+command: "[^"]+?http://([^/]+)',
                              package.read_text(encoding="utf-8")))
    expected = {name for name, service in services.items() if not service.get("profiles")}
    assert expected and set(targets) == expected
    table = page("media-stack").split('id="addresses">')[1].split("</table>")[0]
    for name in expected:
        variable, internal = re.search(r"\$\{(\w+_PORT)[^}]*\}:(\d+)$", services[name]["ports"][0]).groups()
        prefix = "127.0.0.1" if name == "flaresolverr" else "media-nas"
        assert targets[name] == f"{prefix}:{ports[variable]}"
        row, = [row for row in table.split("</tr>") if f"<code>{name}:{internal}</code>" in row]
        assert f"<code>{targets[name]}</code>" in row
        if name != "flaresolverr":
            assert f"<code>192.0.2.20:{ports[variable]}</code>" in row


def test_log_limits_follow_compose():
    table = page("logs").split('id="rotation">')[1].split("</table>")[0]
    for project in ("media", "homeassistant", "homeassistant/adb"):
        services = yaml.safe_load((ROOT / project / "compose.yaml").read_text(encoding="utf-8"))["services"]
        assert services
        for name, service in services.items():
            settings = service["logging"]["options"]
            row, = [row for row in table.split("</tr>") if f"<code>{name}</code>" in row]
            assert f'<td>{settings["max-size"]}</td><td>{settings["max-file"]}</td>' in row


def test_shell_examples_parse_without_execution():
    if sys.platform == "win32":
        # bash.exe из System32 может запустить WSL. Для Windows нужен именно Git Bash.
        git = shutil.which("git")
        assert git, "Для проверки рабочих файлов нужен Git"
        bash = Path(git).parents[1] / "bin/bash.exe"
        if not bash.is_file():
            pytest.skip("Проверка синтаксиса Bash выполняется на Linux или с Git Bash")
    else:
        bash = "bash"
    count = embedded = 0
    for path in sorted(DOCS.glob("*.html")):
        text = page(path.stem)
        for tag, source in re.findall(r"<pre><code([^>]*)>(.*?)</code></pre>", text, re.S):
            assert "language-" in tag, (path, source[:40])
            if tag.strip() not in ('class="language-bash"', 'class="language-sh"'):
                continue
            command = unescape(source)
            assert command.strip(), path
            assert not re.search(r"\bgit\s+clean\b|\bcompose\s+down\s+(?:-v|--volumes)\b", command), path
            result = subprocess.run([bash, "--noprofile", "--norc", "-n"], input=command.encode(),
                                    capture_output=True, timeout=10)
            assert result.returncode == 0 and not result.stderr, (path, command[:80], result.stderr)
            count += 1
            for code in re.findall(r"<<'PY'\n(.*?)\nPY", command, re.S):
                ast.parse(code, filename=path.name)
                embedded += 1
    assert count and embedded
