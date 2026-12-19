"""Эмуляция проверенных состояний Android и отказов транспорта без подключения к сети."""

import json
import socket
import subprocess
import threading
from pathlib import Path

import pytest
import yaml
from conftest import BIN, ROOT, load

ADB = ROOT / "homeassistant/adb"
client = load(BIN / "gx1.py")
gx = load(ADB / "gx1.py")
probe = load(ADB / "probe.py")
bridge = load(ADB / "bridge.py")
HOST = "192.168.10.30"
XML = "<hierarchy>" + "".join(
    f'<node package="{gx.JF}" text="{name}"/>'
    for name in ("Главная", "Фильмы", "Сериалы", "Сменить учётную запись")
) + "</hierarchy>"


def window(name):
    return "mCurrentFocus=Window{f01 u0 " + name + "}" if name else "mCurrentFocus=null"


def sample(name, media="Sessions Stack - have 0 sessions:", mode="Awake"):
    return (f"mInputShown=false\nMEDIA\n{media}\nPOWER\nmWakefulness={mode}\n"
            f"mScreenState=ON\nWINDOW\n{window(name)}")


class FakeBox(gx.Box):
    def __init__(self):
        super().__init__(HOST)
        self.calls = []
        self.screen = gx.HOME
        self.media = "Sessions Stack - have 0 sessions:"
        self.xml = XML
        self.identity = f"UHD Google TV STB\n14\n1\n5555\n1\n    inet {HOST}/24 brd"
        self.changed = False

    def adb(self, *args, cleanup=False):
        self.calls.append(args)
        if args[0] in ("connect", "disconnect"):
            return ""
        assert args[:3] == ("-s", self.dest, "shell")
        command = args[-1]
        if command == gx.IDENTITY:
            return self.identity
        if command == "getprop sys.boot_completed":
            return "1"
        if command == gx.FOCUS:
            return window(self.screen)
        if command == gx.CHECK:
            name = "other/dialog" if self.changed else self.screen
            return sample(name, self.media, "Dreaming" if name == gx.DREAM else "Awake")
        if command == gx.EXIT_DREAM:
            self.screen = gx.HOME
            return ""
        if command == "uiautomator dump /dev/tty":
            return self.xml
        for action, entry in gx.ENTRY.items():
            if command == gx.START + entry:
                self.screen = gx.TARGET[action]
                return "Status: ok"
        raise AssertionError(args)

    @property
    def actions(self):
        return [args[-1] for args in self.calls if args[-1].startswith(("am ", "input "))]


@pytest.fixture
def box(monkeypatch):
    item = FakeBox()
    monkeypatch.setattr(gx.time, "sleep", lambda _: None)
    replies = iter([b"", f"{item.dest}\tdevice\n".encode(), b""])
    monkeypatch.setattr(probe, "query", lambda _: next(replies))
    return item


@pytest.mark.parametrize("operation", ["jellyfin", "youtube"])
@pytest.mark.parametrize("screen", [gx.HOME, gx.DREAM])
def test_open_once_then_preserve(box, screen, operation):
    box.screen = screen
    assert bridge.run(box, operation) == "opened"
    assert box.calls[-1] == ("disconnect", box.dest)
    assert box.launch(operation) == "already"
    assert box.actions == ([gx.EXIT_DREAM] if screen == gx.DREAM else []) + [gx.START + gx.ENTRY[operation]]
    assert box.screen == gx.TARGET[operation]


@pytest.mark.parametrize("screen", ["other.app/Activity", "android/Dialog", None, gx.JF + "/LoginActivity"])
def test_foreign_window_is_not_dismissed(box, screen):
    box.screen = screen
    with pytest.raises(gx.BlockedError):
        bridge.run(box, "jellyfin")
    assert not box.actions and box.calls[-1][0] == "disconnect"


@pytest.mark.parametrize("state", ["2", "3", "6", "PAUSED(2)", "PLAYING(3)", "?", ""])
@pytest.mark.parametrize("screen", [gx.DREAM, gx.HOME, gx.YOUTUBE])
def test_playback_and_unknown_sessions_block_every_key(box, state, screen):
    box.screen = screen
    box.media = "active=true\nstate=PlaybackState {state=" + state + "}"
    with pytest.raises(gx.BlockedError):
        bridge.run(box, "jellyfin")
    assert not box.actions


@pytest.mark.parametrize("before,after", [
    ("mInputShown=false", ""), ("false", "true"), ("Awake", "Asleep"),
    ("=ON", "=OFF"), ("Sessions Stack - have 0 sessions:", ""),
    ("have 0 sessions:", "have 1 session:"), ("Sessions Stack - have 0 sessions:", "MEDIA SESSION MANAGER"),
    ("MEDIA\n", ""), ("mCurrentFocus", "other"),
])
def test_incomplete_measurement_fails_closed(before, after):
    with pytest.raises(gx.BlockedError):
        gx.guard(sample(gx.HOME).replace(before, after), gx.HOME)


def test_dream_checked_twice_and_focus_race_stops(box, monkeypatch):
    box.screen = gx.DREAM
    monkeypatch.setattr(gx.time, "sleep", lambda _: setattr(box, "changed", True))
    with pytest.raises(gx.BlockedError, match="changed"):
        bridge.run(box, "youtube")
    assert not box.actions


def test_short_focus_gap_only_after_dispatch(box, monkeypatch):
    screens = iter([None, gx.HOME, gx.HOME])
    monkeypatch.setattr(box, "current", lambda: next(screens))
    box.stable_home(gx.DISPATCH)
    with pytest.raises(gx.BlockedError):
        box.stable_home(None)


STARTUP = f"{gx.JF}/{gx.JF}.ui.startup.StartupActivity"


def wake(box, monkeypatch, screens, *, final=None):
    """Воспроизводим переходы до команды запуска и смену окна в последней проверке."""
    sequence = iter(screens)
    original = box.read

    def read(command):
        nonlocal final
        if command == gx.FOCUS:
            box.screen = next(sequence, box.screen)
        if command == gx.CHECK and final is not None:
            box.screen, final = final, None
        return original(command)

    monkeypatch.setattr(box, "read", read)


@pytest.mark.parametrize("screens,final", [
    ([gx.HOME, gx.LIBRARY], None),
    ([gx.HOME, gx.HOME, gx.LIBRARY], None),
    ([gx.DISPATCH, None, gx.LIBRARY], None),
    ([gx.DISPATCH, STARTUP, gx.LIBRARY], None),
    ([STARTUP, STARTUP, gx.LIBRARY], None),
    ([gx.HOME], gx.LIBRARY),
])
def test_restored_library_no_second_launch(box, monkeypatch, screens, final):
    wake(box, monkeypatch, screens, final=final)
    assert bridge.run(box, "jellyfin") == "already"
    assert not box.actions
    assert any(args[-1] == "uiautomator dump /dev/tty" for args in box.calls)
    assert box.calls[-1] == ("disconnect", box.dest)


@pytest.mark.parametrize("window_name", ["android/Dialog", gx.YOUTUBE, gx.JF + "/LoginActivity", None])
def test_restored_library_never_skips_foreign_focus(box, monkeypatch, window_name):
    wake(box, monkeypatch, [gx.HOME, window_name, gx.LIBRARY])
    with pytest.raises(gx.BlockedError):
        bridge.run(box, "jellyfin")
    assert not box.actions and box.calls[-1][0] == "disconnect"


@pytest.mark.parametrize("failure", ["picker", "playing", "paused", "keyboard", "changed"])
def test_restored_library_still_requires_full_confirmation(box, monkeypatch, failure):
    wake(box, monkeypatch, [gx.HOME, gx.LIBRARY])
    if failure == "picker":
        box.xml = XML.replace("Главная", "Выберите пользователя")
    elif failure == "keyboard":
        original = box.read
        monkeypatch.setattr(box, "read", lambda cmd: original(cmd).replace("mInputShown=false", "mInputShown=true"))
    elif failure == "changed":
        box.changed = True
    else:
        box.media = "active=true\nstate=PlaybackState {state=" + ("3" if failure == "playing" else "2") + "}"
    with pytest.raises(gx.BlockedError):
        bridge.run(box, "jellyfin")
    assert not box.actions and box.calls[-1][0] == "disconnect"


def test_restored_library_timeout(box, monkeypatch):
    wake(box, monkeypatch, [STARTUP])
    clock = iter(range(50))
    monkeypatch.setattr(gx.time, "monotonic", lambda: next(clock))
    with pytest.raises(gx.BlockedError, match="booting"):
        bridge.run(box, "jellyfin")
    assert not box.actions and box.calls[-1][0] == "disconnect"


def test_youtube_cannot_take_over_restoring_jellyfin(box, monkeypatch):
    wake(box, monkeypatch, [gx.HOME, gx.LIBRARY])
    with pytest.raises(gx.BlockedError, match="changed"):
        bridge.run(box, "youtube")
    assert not box.actions and box.calls[-1][0] == "disconnect"


@pytest.mark.parametrize("at", ["before", "after"])
def test_restored_library_rechecks_playback_around_ui_dump(box, monkeypatch, at):
    wake(box, monkeypatch, [gx.HOME, gx.LIBRARY])
    original = box.read

    def read(command):
        dumped = any(args[-1] == "uiautomator dump /dev/tty" for args in box.calls)
        if command == gx.CHECK and dumped == (at == "after"):
            return sample(gx.LIBRARY, "active=true\nstate=PlaybackState {state=PLAYING(3)}")
        return original(command)

    monkeypatch.setattr(box, "read", read)
    with pytest.raises(gx.BlockedError, match="playback"):
        bridge.run(box, "jellyfin")
    assert not box.actions and box.calls[-1][0] == "disconnect"


def test_startup_cannot_skip_login_or_return_to_launcher(box, monkeypatch):
    wake(box, monkeypatch, [STARTUP, gx.HOME, gx.LIBRARY])
    with pytest.raises(gx.BlockedError, match="changed"):
        bridge.run(box, "jellyfin")
    assert not box.actions and box.calls[-1][0] == "disconnect"


def test_guard_keeps_media_checks_when_home_changes_to_jellyfin():
    raw = sample(gx.LIBRARY, "active=true\nstate=PlaybackState {state=PAUSED(2)}")
    with pytest.raises(gx.BlockedError, match="playback"):
        gx.guard(raw, gx.HOME, restoring=True)
    with pytest.raises(gx.BlockedError, match="changed"):
        gx.guard(sample(gx.LIBRARY), gx.HOME)


@pytest.mark.parametrize("xml", [
    "", XML.replace("Главная", "Вход"), XML.replace("Фильмы", "Выберите пользователя"),
    XML.replace("<node ", '<node password="true" '), XML.replace(gx.JF, "other"),
    XML.replace("<node ", '<node class="AlertDialog" '),
])
def test_no_false_success_on_picker_or_dialog(box, xml):
    box.xml = xml
    with pytest.raises(gx.BlockedError, match="library"):
        bridge.run(box, "jellyfin")
    assert len(box.actions) == 1 and box.calls[-1][0] == "disconnect"


@pytest.mark.parametrize("bad", ["127.0.0.1", "localhost", "::1", "8.8.8.8", HOST + ":1234", HOST + "; id"])
def test_fixed_local_destination(bad):
    with pytest.raises(ValueError):
        gx.destination(bad)


def test_wrong_device_or_interface(box):
    box.identity = box.identity.replace(HOST, "192.168.10.31")
    with pytest.raises(gx.BlockedError, match="identity"):
        bridge.run(box, "youtube")
    assert not box.actions and box.calls[-1][0] == "disconnect"


def test_existing_transport_is_not_taken_over(box, monkeypatch):
    monkeypatch.setattr(probe, "query", lambda _: b"other\tdevice\n")
    assert bridge.run(box, "jellyfin") == "busy"
    assert not box.calls


def test_timeout_still_disconnects(box, monkeypatch):
    def fail():
        raise subprocess.TimeoutExpired("adb", 1)

    monkeypatch.setattr(box, "verify", fail)
    with pytest.raises(subprocess.TimeoutExpired):
        bridge.run(box, "youtube")
    assert box.calls[-1] == ("disconnect", box.dest)


def test_socket_rejects_injection_and_never_queues():
    service = bridge.Bridge(HOST)
    with service.lock:
        for command, expected in [(b"status", "busy"), (b"youtube", "busy"), (b"jellyfin; reboot", "invalid")]:
            left, right = socket.socketpair()
            with left, right:
                right.sendall(command + b"\n")
                service.accept(left)
                reply = json.loads(right.recv(512))
                assert reply.get("status", reply["result"]) == expected


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or not Path("/tmp").exists(), reason="Unix-сокет на Linux")
def test_real_client_and_socket(tmp_path, monkeypatch, box):
    path = str(tmp_path / "gx1")
    monkeypatch.setattr(client, "PATH", path)
    monkeypatch.setattr(bridge, "Box", lambda _: box)
    assert client.request("status")["result"] == "absent"
    service = bridge.Bridge(HOST)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        server.listen()
        for op in ("jellyfin", "status"):
            worker = threading.Thread(target=lambda: service.accept(server.accept()[0]), daemon=True)
            worker.start()
            reply = client.request(op)
            worker.join(timeout=3)
            assert reply["result"] == "opened"
        assert reply["status"] == "ready" and reply["action"] == "jellyfin"
        assert len(box.actions) == 1


def test_override_keeps_keys_private():
    config = yaml.safe_load((ADB / "gx1.yaml").read_text(encoding="utf-8"))
    server = config["services"]["adb-server"]
    assert server["command"] == ["python", "-B", "/bridge.py"]
    assert not server.keys() & {"ports", "user", "cap_add", "devices"}
    assert server["volumes"] == [{"type": "bind", "source": "../config/.gx1",
                                   "target": "/run/gx1", "bind": {"create_host_path": False}}]
    assert "--bridge" in server["healthcheck"]["test"]


@pytest.mark.parametrize("reply,code", [(b"unauthorized", "unauthorized"), (b"offline", "offline")])
def test_failed_connection_is_closed(box, monkeypatch, reply, code):
    replies = iter([b"", *([box.dest.encode() + b"\t" + reply] * (1 if code == "unauthorized" else 8)), b""])
    monkeypatch.setattr(probe, "query", lambda _: next(replies))
    assert bridge.run(box, "youtube") == code
    assert not box.actions and box.calls[-1][0] == "disconnect"


def test_failed_disconnect_overrides_success(box, monkeypatch):
    device = box.dest.encode() + b"\tdevice"
    replies = iter([b"", device, device])
    monkeypatch.setattr(probe, "query", lambda _: next(replies))
    with pytest.raises(gx.BlockedError, match="disconnect"):
        bridge.run(box, "jellyfin")


def test_active_playback_with_null_sessions_and_known_idle():
    gx.guard(sample(gx.HOME, "Sessions Stack - have 2 sessions:\nactive=true\nstate=null\n"
                    "active=true\nstate=PlaybackState {state=STOPPED(1)}"), gx.HOME)


def observation(screen, tracks=""):
    power = "Dreaming" if screen == gx.DREAM else "Awake"
    return (f"{window(screen)}\nmInputShown=false\nmWakefulness={power}\nmScreenState=ON\n"
            "mLastInteractivePowerHintTime=82660798 (2195 ms ago)\n"
            f"  players:\n{tracks}\n  ducked players piids:\n{window(screen)}")


@pytest.mark.parametrize("screen,kind", [
    (gx.HOME, "home"), (gx.DREAM, "dream"), (gx.LIBRARY, "jellyfin"),
    (gx.YOUTUBE, "protected"), ("settings/Private", "protected"),
])
def test_observe_only_reads_fixed_commands_and_disconnects(box, monkeypatch, screen, kind):
    original = box.read

    def read(command):
        if command == gx.OBSERVE:
            assert not any(token in command for token in ("keyevent", "am start", "uiautomator", "settings put"))
            return observation(screen)
        return original(command)

    monkeypatch.setattr(box, "read", read)
    data = bridge.run(box, "observe")
    assert data == {"window": kind, "hint": 82660798, "age_ms": 2195, "audio": "silent"}
    assert not box.actions and box.calls[-1] == ("disconnect", box.dest)


@pytest.mark.parametrize("tracks,audio", [
    ("piid:7 state:started", "started"), ("piid:1 state:paused", "paused"),
    ("piid:1 state:paused\npiid:3 state:started", "started"),
    ("piid:2 state:stopped", "silent"), ("piid:8 state:idle", "silent"),
])
def test_android_audio_priority(tracks, audio):
    assert gx.parse_observation(observation(gx.LIBRARY, tracks))["audio"] == audio


@pytest.mark.parametrize("before,after", [
    ("players:", ""), ("ducked players piids:", ""), ("2195 ms ago", "missing"),
    ("mInputShown=false", "mInputShown=true"), ("mScreenState=ON", "mScreenState=OFF"),
    ("mWakefulness=Awake", "mWakefulness=Asleep"), ("piid:2 state:idle", "piid:2 state:future"),
    ("piid:2 state:idle", "broken row"), ("82660798", "0"), ("2195", "-1"),
    (window(gx.HOME), "mCurrentFocus=null"), (window(gx.HOME), window(gx.LIBRARY)),
])
def test_invalid_or_changing_observation(before, after):
    raw = observation(gx.HOME, "piid:2 state:idle").replace(before, after, 1)
    with pytest.raises(gx.BlockedError):
        gx.parse_observation(raw)


@pytest.mark.parametrize("failure", [False, True])
def test_poll_does_not_replace_launch_history(box, monkeypatch, failure):
    def measure():
        if failure:
            raise gx.BlockedError("unknown")
        return {"audio": "paused", "window": "jellyfin", "hint": 456, "age_ms": 123}

    monkeypatch.setattr(box, "observe", measure)
    monkeypatch.setattr(bridge, "Box", lambda _: box)
    service = bridge.Bridge(HOST)
    previous = {"action": "youtube", "result": "opened", "at": 1234}
    service.last = previous.copy()
    left, right = socket.socketpair()
    with left, right:
        right.settimeout(3)
        right.sendall(b"observe\n")
        service.accept(left)
        reply = json.loads(right.recv(512))
    assert service.last == previous and not service.lock.locked()
    assert box.calls[-1] == ("disconnect", box.dest)
    if failure:
        assert reply["result"] == "unknown" and "hint" not in reply
    else:
        assert reply["result"] == "ok" and reply["at"] > 1234
        assert reply["hint"] == 456 and reply["audio"] == "paused"
