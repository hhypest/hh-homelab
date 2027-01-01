"""Проверки комплекта Podman без контейнеров, пользовательских настроек и сети."""

import re
from html import unescape

import pytest
import yaml
from conftest import ROOT, load

quad = load(ROOT / "scripts/render_quadlet.py")
SERVICES = yaml.safe_load((ROOT / "media/compose.yaml").read_text(encoding="utf-8"))["services"]
HOST = "192.0.2.20"
SOURCE = "192.0.2.10:/data"


def render(mode="media", **options):
    return quad.render(mode, HOST, 1200, 1300, SOURCE, "Europe/Moscow", **options)


@pytest.mark.parametrize("name", SERVICES)
def test_media_mapping(name):
    units = render(slack=True, cinema=True)
    spec = SERVICES[name]
    text = units[f"hh-{name.removeprefix('hh-')}.container"]
    assert f"Image={spec.get('image', 'localhost/hh-cinema:local')}\n" in text
    assert "Network=hh.network" in text and f"--network-alias={name}\n" in text
    assert "docker.sock" not in text and "podman.sock" not in text
    assert "${" not in text and "0.0.0.0:" not in text and "/volume1/" not in text
    volumes = re.findall("^Volume=(.+)$", text, re.M)
    assert len(volumes) == len(spec.get("volumes", []))
    assert all(v.startswith(("/srv/hh-state/", "/srv/media-data")) for v in volumes)
    assert text.count("PublishPort=") == len(spec.get("ports", []))
    dependent = name in {"qbittorrent", "radarr", "sonarr", "jellyfin"}
    for guard in ("RequiresMountsFor=/srv/media-data", "ConditionPathIsMountPoint=", SOURCE, ".hh-media-root"):
        assert (guard in text) == dependent
    if name == "jellyfin":
        assert "Volume=/srv/media-data/media:/data/media:ro\n" in text
        assert f"JELLYFIN_PublishedServerUrl=http://{HOST}:8096" in text
    elif dependent:
        assert "Volume=/srv/media-data:/data\n" in text
    if spec.get("profiles"):
        for key in ("User=1200", "Group=1300", "DropCapability=ALL", "NoNewPrivileges=true", "ReadOnly=true"):
            assert key in text
        assert "HealthCmd=" in text


def test_selections():
    assert set(render("library")) == {"hh.network", "hh-jellyfin.container"}
    assert set(render()) == {"hh.network"} | {f"hh-{k}.container" for k, s in SERVICES.items() if not s.get("profiles")}
    slack = render(slack=True)["hh-slack-notifier.container"]
    assert "MemoryMax=128M\n" in slack and "TasksMax=32\n" in slack
    assert "PublishPort=127.0.0.1:8796:8796" in render(slack=True)["hh-slack-notifier.container"]
    assert "PublishPort=127.0.0.1:8191:8191" in render()["hh-flaresolverr.container"]
    assert "Pull=never" in render(cinema=True)["hh-cinema.container"]
    assert "Exec=python -Bu -m notifier.main" in render(slack=True)["hh-slack-notifier.container"]


def test_independent_home():
    units = quad.render("home", HOST, None, None, None, "UTC")
    assert set(units) == {"hh-homeassistant.container"}
    unit = units["hh-homeassistant.container"]
    assert "WantedBy=default.target" in unit
    assert "Network=host" in unit and "Volume=/srv/hh-state/homeassistant/config:/config" in unit
    for term in (".sock", "dockerproxy", "media-data", "RequiresMountsFor", "hh.network", "Privileged=true"):
        assert term not in unit


@pytest.mark.parametrize("bad", [
    {"host": "0.0.0.0"}, {"host": "127.0.0.1"}, {"uid": 0}, {"gid": -1},
    {"source": ""}, {"source": "local"}, {"source": "//nas/share\nExecStart=/bin/true"},
    {"source": "nas:/../export"}, {"timezone": "UTC\nVolume=/etc:/etc"}, {"timezone": "%n"},
])
def test_bad_options(bad):
    options = {"host": HOST, "uid": 1200, "gid": 1300, "source": SOURCE, "timezone": "UTC"}
    with pytest.raises(ValueError):
        quad.render("media", **(options | bad))


def test_smb_and_output(tmp_path):
    units = quad.render("media", HOST, 1200, 1300, "//nas.example/data", "UTC")
    assert "//nas.example/data" in units["hh-jellyfin.container"]
    dest = tmp_path / "output"
    quad.save(dest, units)
    assert {p.name for p in dest.iterdir()} == set(units)
    with pytest.raises(FileExistsError):
        quad.save(dest, units)


@pytest.mark.parametrize("suffix", ["", "-media", "-homeassistant"])
def test_linux_guides(suffix):
    pages = {"podman", "podman-media", "podman-homeassistant"}
    page = "podman" + suffix
    text = (ROOT / f"docs/{page}.html").read_text(encoding="utf-8").split("<main>")[1]
    assert all(f'href="{other}.html' in text for other in pages - {page})
    assert 'id="trouble"' in text and 'id="restore"' in text
    commands = re.findall(r'<code class="language-sh">(.*?)</code>', text, re.S)
    assert commands and "/srv/hh-state" in text
    assert not re.search(r"chmod\s+777|git clean|--privileged|podman\.sock|docker\.sock", unescape("\n".join(commands)))


def test_http_probe():
    text = (ROOT / "docs/podman-homeassistant.html").read_text(encoding="utf-8")
    section = text.split('id="monitor"')[1].split("</section>")[0]
    sample = section.split('<code class="language-yaml">')[1].split("</code>")[0]
    sensor, = yaml.safe_load(unescape(sample))["binary_sensor"]
    assert sensor["resource"] == f"http://{HOST}:8096/health"
    assert sensor["timeout"] < sensor["scan_interval"]
    assert "podman-homeassistant.html" in (ROOT / "scripts/check_ha.sh").read_text(encoding="utf-8")


def test_custom_published_ports_do_not_change_internal_ports():
    units = render(slack=True, ports=["JELLYFIN_PORT=18096", "SLACK_PORT=18796", "SEERR_PORT=15055"])
    assert f"PublishPort={HOST}:18096:8096" in units["hh-jellyfin.container"]
    assert f"JELLYFIN_PublishedServerUrl=http://{HOST}:18096" in units["hh-jellyfin.container"]
    assert f"PublishPort={HOST}:15055:5055" in units["hh-seerr.container"]
    assert "PublishPort=127.0.0.1:18796:8796" in units["hh-slack-notifier.container"]
    assert "127.0.0.1:8796/health" in units["hh-slack-notifier.container"]


@pytest.mark.parametrize("ports", [
    ["JELLYFIN_PORT=0"], ["SEERR_PORT=65536"], ["UNKNOWN=18096"], ["SLACK_PORT=18796"],
    ["JELLYFIN_PORT=5055"], ["JELLYFIN_PORT=88", "JELLYFIN_PORT=90"], ["JELLYFIN_PORT=80\nExec=bad"],
])
def test_bad_publication(ports):
    with pytest.raises(ValueError):
        render(ports=ports)


def test_separate_media_host():
    unit = render("home", media_host="192.0.2.21")["hh-homeassistant.container"]
    assert "media-nas:192.0.2.21" in unit and f"HA_INTERNAL_URL=http://{HOST}:8123" in unit
    with pytest.raises(ValueError):
        render("home", media_host="0.0.0.0")
