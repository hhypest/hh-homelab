"""Проверка внешнего сигнала без выхода из тестов в интернет."""

import subprocess
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from conftest import BIN, ROOT, load
from test_ha_audit import package


def test_optional_heartbeat():
    sensor, = package("heartbeat.yaml")["command_line"]
    check = sensor["binary_sensor"]
    assert check["command"] == "python3 /config/bin/heartbeat.py"
    assert check["scan_interval"] == 300
    assert check["command_timeout"] == 30
    assert not check["name"].startswith("svc ")
    profiles = BIN.parent / "profiles"
    assert "heartbeat" not in (profiles / "base.yaml").read_text(encoding="utf-8")
    assert "# heartbeat: !include ../packages/heartbeat.yaml" in (
        profiles / "local.yaml.example"
    ).read_text(encoding="utf-8")
    subprocess.run(["git", "check-ignore", "-q", "homeassistant/config/healthchecks.token"], cwd=ROOT, check=True)


@pytest.mark.parametrize("suffix", ["", "/fail", "?x", "\nother"])
def test_only_canonical_url(tmp_path, suffix, capsys):
    module = load(BIN / "heartbeat.py")
    secret = tmp_path / "secret"
    path = f"/{uuid4()}"
    bad = ["http://hc-ping.com", "https://hc-ping.com.example.org", "https://hc-ping.com@localhost"]
    with patch.object(module, "HTTPSConnection") as connect:
        module.main(secret)
        assert capsys.readouterr() == ("OFF\n", "")
        for prefix in bad + (["https://hc-ping.com"] if suffix else []):
            secret.write_text(prefix + path + suffix, encoding="utf-8")
            module.main(secret)
            assert capsys.readouterr() == ("OFF\n", "")
        connect.assert_not_called()


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, b"OK", "ON"), (200, b"OK (not found)", "OFF"), (200, b"OK (rate limited)", "OFF"),
    (302, b"OK", "OFF"), (503, b"OK", "OFF"),
])
def test_delivery(tmp_path, status, body, expected, capsys):
    module = load(BIN / "heartbeat.py")
    path = f"/{uuid4()}"
    secret = tmp_path / "secret"
    secret.write_text(f"https://hc-ping.com{path}\n", encoding="utf-8")
    response = MagicMock(status=status)
    response.read.return_value = body
    with patch.object(module, "HTTPSConnection") as connect:
        conn = connect.return_value
        conn.getresponse.return_value = response
        module.main(secret)
        assert capsys.readouterr() == (expected + "\n", "")
        connect.assert_called_once_with("hc-ping.com", timeout=8)
        conn.request.assert_called_once_with("POST", path)
        conn.close.assert_called_once()


def test_network_failure_does_not_log_url(tmp_path, capsys):
    module = load(BIN / "heartbeat.py")
    url = f"https://hc-ping.com/{uuid4()}"
    secret = tmp_path / "secret"
    secret.write_text(url, encoding="utf-8")
    with patch.object(module, "HTTPSConnection") as connect, patch.object(module, "sleep"):
        connect.return_value.request.side_effect = TimeoutError(url)
        module.main(secret)
        assert capsys.readouterr() == ("OFF\n", "")
        assert connect.call_count == connect.return_value.close.call_count == 2
