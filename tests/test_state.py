"""Репетиция только на временных файлах. Никаких обращений к устройствам."""

import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from conftest import ROOT, load

check = load(ROOT / "scripts/check_state.py")
DSM = "homeassistant/config/custom_components/hh_dsm_monitor"


def make_stage(base):
    state, data = base / "hh-state", base / "library"
    for folder in ("media", "torrents"):
        (data / folder).mkdir(parents=True)
    for folder in check.MOUNTS.values():
        (state / folder).mkdir(parents=True, exist_ok=True)
    for app in check.APPS:
        name = "sample.conf" if app == "qbittorrent" else "sample.db"
        (state / "media/config" / app / name).write_bytes(b"fixture")
    for name in check.MARKERS:
        file = state / name
        file.parent.mkdir(parents=True, exist_ok=True)
        if file.suffix in (".db", ".sqlite3"):
            with closing(sqlite3.connect(file)) as db, db:
                db.execute("CREATE TABLE sample (n INTEGER)")
                db.execute("INSERT INTO sample VALUES (42)")
        else:
            file.write_bytes(b"fixture")
    link = state / DSM
    link.parent.mkdir()
    link.symlink_to(Path("../local_integrations/hh_dsm_monitor"), target_is_directory=True)
    for project in ("media", "homeassistant"):
        text = (ROOT / project / ".env.example").read_text(encoding="utf-8")
        (state / project / ".env").write_text(text.replace("/volume1/data", data.as_posix()), encoding="utf-8")
    (state / "homeassistant/adb/.env").write_text("GX1_HOST=192.0.2.19\n", encoding="utf-8")
    return state, data


def test_rehearsal(tmp_path):
    source, data = make_stage(tmp_path)
    restored = shutil.copytree(
        source, tmp_path / "restored",
        ignore=lambda p, _: ["hh_dsm_monitor"] if Path(p).name == "custom_components" else [],
    )
    # Windows при копировании может записать ссылку на каталог как ссылку на файл.
    (restored / DSM).symlink_to((source / DSM).readlink(), target_is_directory=True)
    source.rename(tmp_path / "offline")
    check.check_files(restored, data)
    assert (restored / DSM / "manifest.json").read_bytes() == b"fixture"
    bases = [restored / p for p in check.MARKERS if p.endswith((".db", ".sqlite3"))]
    assert len(bases) == 3
    for path in bases:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute("SELECT n FROM sample").fetchall() == [(42,)]
    check.check_files(tmp_path / "offline", data)


@pytest.mark.parametrize("name", [
    "media/config/sonarr/sample.db", "media/config/slack/queue.db", "media/config/hh-cinema/cinema.sqlite3",
    "homeassistant/config/.storage/core.config_entries", "homeassistant/config/profiles/local.yaml",
    "homeassistant/config/secrets.yaml", "homeassistant/adb/.env",
])
def test_empty_state(tmp_path, name):
    state, data = make_stage(tmp_path)
    (state / name).write_bytes(b"")
    with pytest.raises(check.LayoutError):
        check.check_files(state, data)


@pytest.mark.parametrize("name", ["media/config/jellyfin", "homeassistant/config/.gx1", DSM])
def test_wrong_link(tmp_path, name):
    state, data = make_stage(tmp_path)
    path = state / name
    path.rename(path.with_name("old"))
    path.symlink_to(data, target_is_directory=True)
    with pytest.raises(check.LayoutError):
        check.check_files(state, data)


def test_overlapping_roots(tmp_path, monkeypatch):
    state, data = make_stage(tmp_path)
    for repo in (tmp_path, state / "media", data):
        monkeypatch.setattr(check, "ROOT", repo)
        with pytest.raises(check.LayoutError, match="раздельными"):
            check.check_files(state, data)


def test_absent_directory_stays_absent(tmp_path):
    state, data = make_stage(tmp_path)
    watch = state / "media/watch"
    watch.rmdir()
    with pytest.raises(check.LayoutError, match="watch"):
        check.check_files(state, data)
    assert not watch.exists()


def test_explicit_overlay_only():
    seen = {}
    for project in ("media", "homeassistant", check.ADB):
        base = ROOT / project
        original = (base / "compose.yaml").read_text(encoding="utf-8")
        assert "HH_STATE_ROOT" not in original
        services = yaml.safe_load(original)["services"]
        overlay = yaml.safe_load((base / "state.yaml").read_text(encoding="utf-8"))
        assert set(overlay) == {"services"}
        for service, spec in overlay["services"].items():
            assert service in services and set(spec) == {"volumes"}
            for mount in spec["volumes"]:
                key = service, mount["target"]
                assert key not in seen and mount["type"] == "bind"
                assert mount["bind"]["create_host_path"] is False
                assert mount["source"].startswith("${HH_STATE_ROOT:?")
                seen[key] = mount["source"].split("}/")[1]
    assert len(seen) == 12 and seen == check.MOUNTS


def test_hidden_compose_error(monkeypatch, tmp_path):
    fault = subprocess.CalledProcessError(1, ["docker"], stderr=b"private-marker")
    run = Mock(side_effect=fault)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("MEDIA_ROOT", "private-marker")
    with pytest.raises(check.LayoutError) as error:
        check.render("media", str(tmp_path), example=False)
    assert "private-marker" not in str(error.value)
    assert "MEDIA_ROOT" not in run.call_args.kwargs["env"]
    command = run.call_args.args[0]
    assert command[-3:] == ["config", "--format", "json"]
    assert str(tmp_path / "media/.env") in command


def test_dsm_link_from_guide(tmp_path):
    guide = (ROOT / "docs/synology-homeassistant.html").read_text(encoding="utf-8")
    snippet = next(block.split("</code>")[0] for block in guide.split('<pre><code class="language-sh">')[1:]
                   if "ln -s " in block.split("</code>")[0])
    line = "ln -s ../local_integrations/hh_dsm_monitor custom_components/hh_dsm_monitor"
    assert line in (ROOT / "scripts/check_ha.sh").read_text(encoding="utf-8")
    # Выполняем только фиксированный блок после точного сравнения с руководством.
    commands = f"""(
  set -eu
  cd config
  test -f local_integrations/hh_dsm_monitor/manifest.json
  mkdir -p custom_components
  test ! -e custom_components/hh_dsm_monitor
  test ! -L custom_components/hh_dsm_monitor
  {line}
)"""
    assert snippet.strip() == commands
    target = tmp_path / "homeassistant/config/local_integrations/hh_dsm_monitor"
    target.mkdir(parents=True)
    (target / "manifest.json").write_bytes(b"{}")
    link = tmp_path / DSM

    def install():
        env = os.environ.copy()
        if os.name == "nt":
            # Git Bash по умолчанию может скопировать каталог вместо создания ссылки.
            env["MSYS"] = "winsymlinks:nativestrict"
        return subprocess.run(["sh", "-c", commands], cwd=tmp_path / "homeassistant",
                              env=env, capture_output=True, timeout=10).returncode

    link.mkdir(parents=True)
    assert install() != 0
    assert link.is_dir() and not link.is_symlink() and not list(link.iterdir())
    link.rmdir()
    link.symlink_to("missing", target_is_directory=True)
    assert install() != 0
    assert link.readlink() == Path("missing")
    link.unlink()
    assert install() == 0
    assert link.readlink() == Path("../local_integrations/hh_dsm_monitor")
    assert (link / "manifest.json").read_bytes() == b"{}"
    assert install() != 0
    assert link.resolve() == target and not (target / target.name).exists()


def make_models():
    models = {}
    for project in ("media", "homeassistant", check.ADB):
        base = ROOT / project
        original = yaml.safe_load((base / "compose.yaml").read_text(encoding="utf-8"))
        services = {name: {"volumes": []} for name in original["services"]}
        for name, spec in yaml.safe_load((base / "state.yaml").read_text(encoding="utf-8"))["services"].items():
            for item in spec["volumes"]:
                item["source"] = "/state" + item["source"].split("}", 1)[1]
                services[name]["volumes"].append(item)
        models[project] = {"services": services}
    models[check.ADB]["volumes"] = {"keys": {"name": "hh-adb_keys"}}
    for app in ("qbittorrent", "sonarr", "radarr"):
        models["media"]["services"][app]["volumes"].append({"type": "bind", "source": "/library", "target": "/data"})
    for project, service, source, target in (
        ("media", "jellyfin", "/library/media", "/data/media"),
        ("media", "slack-notifier", str(ROOT / "slack/notifier"), "/app/notifier"),
        ("homeassistant", "homeassistant", "/etc/localtime", "/etc/localtime"),
        ("homeassistant", "dockerproxy", "/var/run/docker.sock", "/var/run/docker.sock"),
    ):
        volume = {"type": "bind", "source": source, "target": target, "read_only": True}
        models[project]["services"][service]["volumes"].append(volume)
    models[check.ADB]["services"]["adb-server"]["volumes"].append(
        {"type": "volume", "source": "keys", "target": "/home/adb/.android"}
    )
    return models


@pytest.mark.parametrize("change", ["volume", "auto", "write", "missing", "extra", "old", "socket", "data"])
def test_model_rejects_drift(change):
    models = make_models()
    check.check_models(models, "/state", "/library")
    media = models["media"]["services"]
    mounts = media["jellyfin"]["volumes"]
    if change == "volume":
        models[check.ADB]["volumes"]["keys"]["name"] = "empty_keys"
    elif change == "auto":
        mounts[0]["bind"].clear()
    elif change == "write":
        mounts[-1]["read_only"] = False
    elif change == "missing":
        del media["hh-cinema"]
    elif change == "extra":
        mounts.append(mounts[0])
    elif change == "old":
        mounts[0]["source"] = "./config/jellyfin"
    elif change == "socket":
        models[check.ADB]["services"]["adb-server"]["volumes"][0]["source"] = "/old/.gx1"
    elif change == "data":
        media["sonarr"]["volumes"][-1]["source"] = "/other"
    with pytest.raises(check.LayoutError):
        check.check_models(models, "/state", "/library")


def test_both_pipelines_check_example():
    for name in ("validate", "release"):
        pipeline = (ROOT / ".github/workflows" / f"{name}.yml").read_text(encoding="utf-8")
        assert "python3 scripts/check_state.py --example" in pipeline
