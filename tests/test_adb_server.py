"""Ограничения пилотного ADB и проверка живого сервера без запуска второго процесса."""

import io
import subprocess

import pytest
import yaml
from conftest import ROOT, load

ADB = ROOT / "homeassistant" / "adb"


def test_compose_is_local_and_passive():
    config = yaml.safe_load((ADB / "compose.yaml").read_text(encoding="utf-8"))
    assert list(config["services"]) == ["adb-server"]
    service = config["services"]["adb-server"]
    assert "@sha256:" in service["build"]["args"]["BASE_IMAGE"]
    assert service["network_mode"] == "host"
    assert service["user"] == "65532:65532"
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["read_only"]
    assert service["volumes"] == ["keys:/home/adb/.android"]
    assert config["volumes"] == {"keys": None}
    assert not service.keys() & {"ports", "devices", "privileged", "cap_add", "entrypoint"}
    for key in ("ADB_MDNS", "ADB_MDNS_AUTO_CONNECT", "ADB_USB", "ADB_EMU"):
        assert service["environment"][key] == "0"
    assert service["command"] == ["/bin/sh", "-ec", "umask 077; exec adb -L tcp:127.0.0.1:5037 server nodaemon"]


@pytest.mark.parametrize("extra", ["00000000:13AD", "0" * 32 + ":13AD", "0101A8C0:13AD"])
def test_unexpected_listener_fails_even_with_loopback(extra):
    probe = load(ADB / "probe.py")
    rows = ["0: 0100007F:13AD 00000000:0000 0A", "1: 00000000:1234 00000000:0000 0A"]
    assert probe.local_only(rows)
    assert not probe.local_only([])
    assert not probe.local_only([*rows, f"2: {extra} 00000000:0000 0A"])


@pytest.mark.parametrize("reply", [b"FAIL", b"OKAY0004ab", b"OKAYzzzz", b"OKAYffff"])
def test_bad_response_fails(reply):
    with pytest.raises(ValueError):
        load(ADB / "probe.py").read_reply(io.BytesIO(reply))


def test_version_and_empty_list():
    probe = load(ADB / "probe.py")
    assert probe.read_reply(io.BytesIO(b"OKAY00040029")) == b"0029"
    assert probe.read_reply(io.BytesIO(b"OKAY0000")) == b""


def test_key_files_ignored():
    for name in ("adbkey", "adbkey.pub", "adb_known_hosts.pb", ".android/secret"):
        subprocess.run(["git", "check-ignore", "-q", f"homeassistant/adb/{name}"], cwd=ROOT, check=True)


def test_archive_rejected_before_extraction():
    with pytest.raises(ValueError, match="SHA-256"):
        load(ADB / "fetch.py").install(b"wrong archive")
