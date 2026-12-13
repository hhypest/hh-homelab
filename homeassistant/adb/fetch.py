"""В локальный образ попадают только adb и уведомления о лицензиях."""

import hashlib
import io
import urllib.request
import zipfile
from pathlib import Path

URL = "https://dl.google.com/android/repository/platform-tools_r37.0.3-linux.zip"
SHA256 = "214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1"


def install(data):
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Не совпадает SHA-256 архива Platform Tools")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        adb = Path("/usr/local/bin/adb")
        adb.write_bytes(archive.read("platform-tools/adb"))
        adb.chmod(0o755)
        Path("/usr/local/share/adb-NOTICE.txt").write_bytes(archive.read("platform-tools/NOTICE.txt"))


if __name__ == "__main__":
    with urllib.request.urlopen(URL, timeout=60) as response:
        install(response.read(16 * 1024 * 1024))
