"""Ограниченные операции с одной GX1. Команды, пакеты и порт задаёт только этот модуль."""

import ipaddress
import re
import subprocess
import time
import xml.etree.ElementTree as ET

LAUNCHER = "com.google.android.apps.tv.launcherx"
HOME = f"{LAUNCHER}/{LAUNCHER}.home.HomeActivity"
DISPATCH = f"{LAUNCHER}/{LAUNCHER}.coreservices.bootmode.DispatchActivity"
DREAM = "com.google.android.apps.tv.dreamx/android.service.dreams.DreamActivity"
JF = "org.jellyfin.androidtv"
YT = "com.google.android.youtube.tv"
LIBRARY = f"{JF}/{JF}.ui.browsing.MainActivity"
STARTUP = f"{JF}/{JF}.ui.startup.StartupActivity"
YOUTUBE = f"{YT}/com.google.android.apps.youtube.tv.activity.MainActivity"
ENTRY = {
    "jellyfin": f"{JF}/.ui.startup.StartupActivity",
    "youtube": f"{YT}/com.google.android.apps.youtube.tv.activity.ShellActivity",
}
TARGET = {"jellyfin": LIBRARY, "youtube": YOUTUBE}
START = (
    "am start -W --user current -a android.intent.action.MAIN "
    "-c android.intent.category.LEANBACK_LAUNCHER -f 0x10200000 -n "
)
FOCUS = "dumpsys window | grep -m1 mCurrentFocus"
# Только чтение. Берём текущих проигрывателей без истории аудиособытий.
OBSERVE = (
    FOCUS + "; dumpsys input_method | grep -E 'mInputShown=|mIsInputViewShown='; "
    "dumpsys power | grep -E 'mWakefulness=|mLastInteractivePowerHintTime='; "
    "dumpsys display | grep -m1 mScreenState=; "
    "dumpsys audio | sed -n '/^ *players: *$/,/^ *ducked players piids:/p'; " + FOCUS
)
CHECK = (
    "dumpsys input_method | grep -E 'mInputShown=|mIsInputViewShown='; echo MEDIA; "
    "dumpsys media_session | grep -E 'MEDIA SESSION|Sessions Stack|active=(true|false)|^ *state=(PlaybackState|null)'; "
    "echo POWER; dumpsys power | grep -m1 mWakefulness=; "
    "dumpsys display | grep -m1 mScreenState=; echo WINDOW; " + FOCUS
)
IDENTITY = (
    "getprop ro.product.model; getprop ro.build.version.release; getprop ro.adb.secure; "
    "getprop service.adb.tcp.port; cat /sys/class/net/eth0/carrier; ip -4 addr show dev eth0"
)
EXIT_DREAM = "input keyevent KEYCODE_HOME"


class BlockedError(Exception):
    """Только фиксированные коды. Вывод Android содержит личные данные."""


def destination(host):
    address = ipaddress.IPv4Address(host)
    if not any(address in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Нужен локальный IPv4 GX1")
    return f"{address}:5555"


def focus(raw):
    if raw.strip() == "mCurrentFocus=null":
        return None
    match = re.fullmatch(r"mCurrentFocus=Window\{[0-9a-fA-F]+ u0 ([\w.]+/[\w.$]+)\}", raw.strip())
    if not match:
        raise BlockedError("unknown")
    return match[1]


def parse_observation(raw):
    """Не возвращаем имена приложений, строки dumpsys или идентификаторы проигрывателей."""
    lines = raw.strip().splitlines()
    if len(lines) < 8:
        raise BlockedError("unknown")
    screen = focus(lines[0])
    if not screen or focus(lines[-1]) != screen:
        raise BlockedError("changed")
    window = {HOME: "home", LIBRARY: "jellyfin", DREAM: "dream"}.get(screen, "protected")
    mode = "Dreaming" if window == "dream" else "Awake"
    if f"mWakefulness={mode}" not in raw or "mScreenState=ON" not in raw:
        raise BlockedError("sleep")
    if set(re.findall(r"\b(?:mInputShown|mIsInputViewShown)=(\w+)", raw)) != {"false"}:
        raise BlockedError("unknown")
    hints = re.findall(r"\bmLastInteractivePowerHintTime=([1-9]\d*)\s+\((\d+) ms ago\)", raw)
    audio = re.findall(r"^ *players: *\n(.*?)^ *ducked players piids:", raw, re.M | re.S)
    if len(hints) != 1 or len(audio) != 1:
        raise BlockedError("unknown")
    tracks = set()
    for line in audio[0].splitlines():
        if not line.strip():
            continue
        row = re.search(r"\bpiid:\d+.*?\bstate:(started|paused|stopped|idle|released)\b", line)
        if not row:
            raise BlockedError("unknown")
        tracks.add(row[1])
    hint, age = map(int, hints[0])
    return {"window": window, "hint": hint, "age_ms": age,
            "audio": "started" if "started" in tracks else "paused" if "paused" in tracks else "silent"}


def guard(raw, expected, *, restoring=False):
    try:
        ime, rest = raw.split("MEDIA\n", 1)
        sessions, rest = rest.split("POWER\n", 1)
        power, window = rest.split("WINDOW\n", 1)
    except ValueError as exc:
        raise BlockedError("unknown") from exc
    screen = focus(window)
    if screen != expected and not (restoring and expected == HOME and screen in (STARTUP, LIBRARY)):
        raise BlockedError("changed")
    mode = "Dreaming" if expected == DREAM else "Awake"
    if f"mWakefulness={mode}" not in power or "mScreenState=ON" not in power:
        raise BlockedError("sleep")
    if "true" in ime or not re.search(r"\b(?:mInputShown|mIsInputViewShown)=false\b", ime):
        raise BlockedError("unknown")
    active = None
    seen = 0
    for line in sessions.splitlines():
        line = line.strip()
        if line.startswith("active="):
            if active:
                raise BlockedError("unknown")
            active = line == "active=true"
        elif line.startswith("state="):
            seen += 1
            state = re.search(r"\bstate=(?:[A-Z_]+\()?(\d+)", line)
            if active is not False and line != "state=null" and (not state or state[1] not in {"0", "1"}):
                raise BlockedError("playback")
            active = None
    counts = re.findall(r"Sessions Stack\s*-\s*have (\d+) sessions?\b", sessions)
    if active or (not seen and not counts) or sum(map(int, counts)) > seen:
        raise BlockedError("unknown")
    return screen


def library(xml):
    start, end = xml.find("<hierarchy"), xml.find("</hierarchy>")
    if start < 0 or end < start or "<!" in xml:
        return False
    root = ET.fromstring(xml[start:end + len("</hierarchy>")])
    labels = set()
    for node in root.iter("node"):
        if node.get("package") != JF or node.get("password") == "true":
            return False
        if re.search(r"dialog|edittext|textinput|permission|password|pin_entry|buttonpanel|alerttitle",
                     node.get("class", "") + " " + node.get("resource-id", ""), re.I):
            return False
        labels.update(node.get(k, "").strip().lower() for k in ("text", "content-desc"))
    return {"главная", "фильмы", "сериалы", "сменить учётную запись"} <= labels and not labels & {
        "выберите пользователя", "пароль", "выполнить вход", "отмена", "разрешить", "запретить", "ок", "ok"
    }


class Box:
    def __init__(self, host):
        self.dest = destination(host)
        self.deadline = time.monotonic() + 42

    def adb(self, *args, cleanup=False):
        timeout = 3 if cleanup else min(12, self.deadline - time.monotonic())
        if timeout <= 0:
            raise BlockedError("timeout")
        result = subprocess.run(
            ["adb", "-H", "127.0.0.1", "-P", "5037", *args],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=True,
            encoding="utf-8", errors="replace",
        )
        return result.stdout.strip()

    def read(self, command):
        return self.adb("-s", self.dest, "shell", command)

    def verify(self):
        data = self.read(IDENTITY).splitlines()
        if data[:5] != ["UHD Google TV STB", "14", "1", "5555", "1"] or not any(
            row.strip().startswith("inet " + self.dest.split(":")[0] + "/") for row in data[5:]
        ):
            raise BlockedError("identity")
        for _ in range(8):
            if self.read("getprop sys.boot_completed") == "1":
                return
            time.sleep(1)
        raise BlockedError("booting")

    def current(self):
        return focus(self.read(FOCUS))

    def observe(self):
        return parse_observation(self.read(OBSERVE))

    def stable_home(self, first, *, restoring=False):
        # Только после DispatchActivity допускается короткий разрыв между окнами.
        end = time.monotonic() + 8
        screen = first
        gap = None
        while time.monotonic() < end:
            if gap is not None and time.monotonic() - gap > 1:
                raise BlockedError("changed")
            if restoring and screen in (STARTUP, LIBRARY):
                return screen
            if gap is not None and screen not in (None, HOME):
                raise BlockedError("changed")
            if screen == HOME:
                for _ in range(2 if restoring else 1):
                    time.sleep(0.55)
                    screen = self.current()
                    if restoring and screen in (STARTUP, LIBRARY):
                        return screen
                    if screen != HOME:
                        raise BlockedError("changed")
                return HOME
            if screen is None and first == DISPATCH:
                if gap is None:
                    gap = time.monotonic()
            elif screen != DISPATCH:
                raise BlockedError("unknown")
            time.sleep(0.25)
            screen = self.current()
        raise BlockedError("booting")

    def wait_for(self, allowed):
        end = time.monotonic() + 11
        while time.monotonic() < end:
            screen = self.current()
            if screen in allowed:
                return screen
            time.sleep(0.5)
        raise BlockedError("unconfirmed")

    def confirm_library(self):
        xml = self.adb("-s", self.dest, "shell", "-tt", "uiautomator dump /dev/tty")
        if not library(xml) or self.current() != LIBRARY:
            raise BlockedError("library")

    def restored_library(self, screen):
        # После Sleep Android может сам вернуть Jellyfin. Только наблюдение:
        # не посылаем START, HOME и не выбираем профиль за пользователя.
        end = min(self.deadline, time.monotonic() + 8)
        while screen == STARTUP:
            if time.monotonic() >= end:
                raise BlockedError("booting")
            time.sleep(0.35)
            screen = self.current()
        if screen != LIBRARY:
            raise BlockedError("changed")
        time.sleep(0.55)
        guard(self.read(CHECK), LIBRARY)
        self.confirm_library()
        guard(self.read(CHECK), LIBRARY)
        return "already"

    def launch(self, operation):
        target = TARGET[operation]
        restoring = target == LIBRARY
        screen = self.current()
        if screen == target == YOUTUBE:
            return "already"
        if screen == DREAM:
            guard(self.read(CHECK), DREAM)
            time.sleep(0.6)
            guard(self.read(CHECK), DREAM)
            self.read(EXIT_DREAM)
            screen = self.wait_for({HOME, DISPATCH})
        if screen in (HOME, DISPATCH):
            screen = self.stable_home(screen, restoring=restoring)
        if restoring and screen in (STARTUP, LIBRARY):
            return self.restored_library(screen)
        if screen == LIBRARY:
            self.confirm_library()
        elif screen not in (HOME, YOUTUBE):
            raise BlockedError("unknown")
        final = guard(self.read(CHECK), screen, restoring=restoring)
        if final != screen:
            return self.restored_library(final)
        self.read(START + ENTRY[operation])
        self.wait_for({target})
        if target == LIBRARY:
            self.confirm_library()
        return "opened"
