"""Сверяем маршруты установки, навигацию и таблицу профилей с Compose."""

import re
from html import unescape
from html.parser import HTMLParser
from itertools import product

import pytest
import yaml
from conftest import ROOT
from jinja2 import Environment, StrictUndefined

DOCS = ROOT / "docs"
NAS_GUIDES = ("synology", "qnap", "tos", "xpenology", "truenas")
PLATFORMS = ("synology", "qnap", "tos", "xpenology", "truenas", "podman")
OPTIONS = (("ha", ""), *product(("media", "both"), ("new", "existing")))


class Route(HTMLParser):
    """Проверяем ссылки в статической разметке, включая вложенные фильтры."""

    def __init__(self, **selection):
        super().__init__()
        self.selection = selection
        self.depth = 0
        self.platforms = []
        self.links = set()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        filters = {name[5:]: values.split() for name, values in attrs if name.startswith("data-")}
        if self.depth or any(self.selection[key] not in values for key, values in filters.items()):
            self.depth += 1
        elif tag == "a":
            self.links.add(attributes["href"])
        elif tag == "p" and "data-platform" in attributes:
            self.platforms.append(attributes["data-platform"])

    def handle_endtag(self, tag):
        if self.depth:
            self.depth -= 1


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("stack,library", OPTIONS)
def test_install_route(platform, stack, library):
    text = (DOCS / "index.html").read_text(encoding="utf-8")
    runtime = "podman" if platform == "podman" else "compose"
    route = Route(platform=platform, stack=stack, library=library, runtime=runtime)
    block = text.split('<div class="directions">')[1].split("</ol>")[0]
    route.feed(block)
    assert route.depth == 0
    assert route.platforms == [platform]
    for target in NAS_GUIDES:
        selected = target == platform
        assert (f"{target}.html" in route.links) == selected
        assert (f"{target}-media.html" in route.links) == (selected and stack != "ha")
        assert (f"{target}-homeassistant.html" in route.links) == (selected and stack != "media")
    assert {"prepare.html#hardware", "prepare.html#access", "prepare.html#network"} <= route.links
    assert ("prepare.html#fresh" in route.links) == (library == "new")
    assert ("prepare.html#existing" in route.links) == (library == "existing")
    assert ("prepare.html#verify" in route.links) == (runtime == "compose")
    assert ("media-stack.html#data" in route.links) == (runtime == "compose" and stack != "ha")
    assert ("homeassistant.html#setup" in route.links) == (runtime == "compose" and stack != "media")
    assert ("podman-media.html" in route.links) == (runtime == "podman" and stack != "ha")
    assert ("podman-homeassistant.html" in route.links) == (runtime == "podman" and stack != "media")
    assert ("podman.html#mount" in route.links) == (runtime == "podman" and stack != "ha")
    assert ("podman.html#storage" in route.links) == (runtime == "podman" and stack != "ha")
    assert ("podman.html#ha" in route.links) == (runtime == "podman" and stack != "media")

    for target in ("jellyfin.html", "downloads.html", "seerr.html#trial", "slack.html#start"):
        assert (target in route.links) == (stack != "ha")
    assert ("homeassistant.html#owner" in route.links) == (stack != "media")
    assert ("jellyfin.html#episodes" in route.links) == (library == "existing")


@pytest.mark.parametrize("platform", PLATFORMS)
def test_platform_to_app_setup(platform):
    for guide, target in (("media", "jellyfin.html"), ("homeassistant", "homeassistant.html#owner")):
        body = (DOCS / f"{platform}-{guide}.html").read_text(encoding="utf-8").split("<main>")[1]
        assert f'href="{target}"' in body


def test_setup_connection_table():
    """В настройках соседнего сервиса нужен порт контейнера, даже если на хосте он другой."""
    services = yaml.safe_load((ROOT / "media/compose.yaml").read_text(encoding="utf-8"))["services"]
    text = (DOCS / "downloads.html").read_text(encoding="utf-8")
    table = text.split('id="connections">')[1].split("</table>")[0]
    for name in ("radarr", "sonarr", "prowlarr", "qbittorrent", "jellyfin", "seerr"):
        port = services[name]["ports"][0].rsplit(":", 1)[1]
        assert port.isdecimal()
        assert f"<code>http://{name}:{port}</code>" in table
    for name in ("radarr", "sonarr", "qbittorrent"):
        assert any(mount.endswith(":/data") for mount in services[name]["volumes"])
    assert any(mount.endswith(":/data/media:ro") for mount in services["jellyfin"]["volumes"])


@pytest.mark.parametrize("path", ["slack", "slack/cinema"])
def test_slack_start_scopes(path):
    manifest = yaml.safe_load((ROOT / path / "app-manifest.yaml").read_text(encoding="utf-8"))
    start = (DOCS / "slack.html").read_text(encoding="utf-8").split('id="start">')[1].split("</section>")[0]
    row = start.split(f"<code>{path}/app-manifest.yaml</code>")[1].split("</tr>")[0]
    scopes = re.findall(r"<code>([a-z:-]+)</code>", row)
    assert scopes and sorted(scopes) == sorted(manifest["oauth_config"]["scopes"]["bot"])


def test_choices_match_routes():
    text = (DOCS / "index.html").read_text(encoding="utf-8")
    assert 'src="route.js"' in text
    groups = {"platform": PLATFORMS, "stack": ["both", "media", "ha"], "library": ["new", "existing"]}
    for field, values in groups.items():
        assert re.findall(f'name="{field}" value="([^"]+)"', text) == list(values)


def test_preparation_link_everywhere():
    assert (DOCS / "prepare.html").is_file()
    for path in DOCS.glob("*.html"):
        nav = path.read_text(encoding="utf-8").split('<nav aria-label="Справочник">')[1].split("</nav>")[0]
        assert nav.count('href="prepare.html"') == 1, path
        assert f'aria-current="page" href="{path.name}"' in nav, path


def test_profile_totals():
    def services(project):
        path = ROOT / project / "compose.yaml"
        return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]

    media = services("media")
    ha = services("homeassistant")
    assert media and ha
    base = sum(not service.get("profiles") for service in media.values())
    expected = [("Медиастек", "—", base), ("Home Assistant", "—", len(ha))]
    for profiles in ([], ["slack"], ["cinema"], ["slack", "cinema"]):
        count = sum(not s.get("profiles") or bool(set(profiles).intersection(s["profiles"])) for s in media.values())
        expected.append(("Оба проекта", " + ".join(profiles) or "—", count + len(ha)))
    text = (DOCS / "prepare.html").read_text(encoding="utf-8")
    table = text.split('<table id="services">')[1].split("</table>")[0]
    rows = re.findall(r'<th scope="row">([^<]+)</th><td>([^<]+)</td><td>(\d+)</td>', table)
    assert [(project, profile, int(n)) for project, profile, n in rows] == expected


@pytest.mark.parametrize("platform", NAS_GUIDES)
@pytest.mark.parametrize("suffix", ["", "-media", "-homeassistant"])
def test_nas_navigation(platform, suffix):
    page = platform + suffix
    pages = {platform, f"{platform}-media", f"{platform}-homeassistant"}
    text = (DOCS / f"{page}.html").read_text(encoding="utf-8")
    article = text.split("<main>")[1].split("</main>")[0]
    for other in pages - {page}:
        assert f'href="{other}.html' in article
    assert 'id="trouble"' in article and 'id="restore"' in article
    assert 'class="language-sh"' in article
    assert not re.search(r"chmod\s+777|chown\s+-R\b|down\s+(?:-v|--volumes)\b|docker system prune", article)


@pytest.mark.parametrize("platform", NAS_GUIDES)
@pytest.mark.parametrize("stack", ["media", "homeassistant"])
def test_nas_mounts(platform, stack):
    page = f"{platform}-{stack}"
    text = (DOCS / f"{page}.html").read_text(encoding="utf-8")
    services = yaml.safe_load((ROOT / stack / "compose.yaml").read_text(encoding="utf-8"))["services"]
    assert services
    for name, service in services.items():
        assert name in text
        for mount in service.get("volumes", []):
            # Подстановка MEDIA_ROOT сама содержит двоеточие в сообщении об ошибке.
            target = mount["target"] if isinstance(mount, dict) else re.sub(r"\$\{[^}]+\}", "root", mount).split(":")[1]
            assert target and target in text, (name, target)


def test_synology_standalone_ha():
    text = (DOCS / "synology-homeassistant.html").read_text(encoding="utf-8")
    base = (ROOT / "homeassistant/config/configuration.yaml").read_text(encoding="utf-8")
    line = "packages: !include_dir_merge_named profiles"
    assert line in base and "# " + line in text
    assert "sudo docker compose up -d homeassistant\n" in text
    assert "sudo docker compose up -d dockerproxy homeassistant" in text
    script = (ROOT / "scripts/check_ha.sh").read_text(encoding="utf-8")
    assert "standalone" in script and "packages: !include_dir_merge_named profiles" in script


@pytest.mark.parametrize("platform", NAS_GUIDES)
def test_nas_media_profiles(platform):
    text = (DOCS / f"{platform}-media.html").read_text(encoding="utf-8")
    for profile in ("slack", "cinema"):
        assert f"--profile {profile}" in text
    services = yaml.safe_load((ROOT / "media/compose.yaml").read_text(encoding="utf-8"))["services"]
    assert "media:/data/media:ro" in services["jellyfin"]["volumes"][-1]
    assert "media:/data/media:ro" in text
    assert text.index("config -q") < text.index("compose up -d")


def test_nas_architectures():
    page = (DOCS / "portability.html").read_text(encoding="utf-8")
    table = page.split('<table id="images">')[1].split("</table>")[0]
    rows = dict(re.findall(r'<th scope="row">([^<]+)</th><td><code>([^<]+)</code>', table))
    assert rows
    for stack in ("media", "homeassistant"):
        data = yaml.safe_load((ROOT / stack / "compose.yaml").read_text(encoding="utf-8"))
        for name, service in data["services"].items():
            image = service.get("image") or service["build"]["args"]["BASE_IMAGE"]
            assert rows[name] == image.split("@")[0], name
    env = (ROOT / "media/compose.yaml").read_text(encoding="utf-8")
    mod = re.search(r"DOCKER_MODS=(\S+)", env).group(1)
    assert rows["VueTorrent"] == mod.split("@")[0] and "arm64" in table and "amd64" in table


def test_qnap_ha_without_dsm():
    guide = (DOCS / "qnap-homeassistant.html").read_text(encoding="utf-8")
    section = guide.split('id="standalone"')[1].split("</section>")[0]
    assert "# packages: !include_dir_merge_named profiles" in section
    assert "docker compose config homeassistant" in section
    assert re.findall(r"docker compose up -d (.*)", section) == ["homeassistant"]
    assert "System Monitoring" in guide and "https://www.home-assistant.io/integrations/qnap/" in guide
    assert "network_mode: host" in guide and "8123" in guide


def test_qnap_bind_paths():
    for suffix in ("", "-media", "-homeassistant"):
        text = (DOCS / f"qnap{suffix}.html").read_text(encoding="utf-8")
        blocks = re.findall(r'<code class="language-sh">(.*?)</code>', text, re.S)
        assert blocks and any("/share/Containers" in cmd for cmd in blocks)
        for cmd in blocks:
            assert not re.search(r"/volume\d+|/share/(?:CACHEDEV|ZFS)\d+", cmd)
    media = (DOCS / "qnap-media.html").read_text(encoding="utf-8")
    mounts = re.search(r'<code class="language-yaml">(.*?)</code>', media, re.S)
    assert mounts
    assert yaml.safe_load(mounts.group(1)) == [
        "/share/MediaData/Movies:/data/media/movies:ro",
        "/share/MediaData/Series:/data/media/tv:ro",
    ]


def test_tos_projects():
    for suffix in ("", "-media", "-homeassistant"):
        text = (DOCS / f"tos{suffix}.html").read_text(encoding="utf-8")
        blocks = re.findall(r'<code class="language-sh">(.*?)</code>', text, re.S)
        assert blocks and any("/Volume1/Containers" in cmd for cmd in blocks)
        assert all(not re.search(r"/volume\d+/|/share/|/mnt/tank/", cmd) for cmd in blocks)
        assert "Container Station" not in text and "File Station" not in text
    setup = (DOCS / "tos.html").read_text(encoding="utf-8")
    assert "portability.html#images" in setup
    assert "docker-compose.yml" in setup and "compose.yaml" in setup
    assert "TOS7/application/container-manager" in setup and "TOS6/application/docker-manager" in setup
    assert "TOS7/controlpanel/access-permission/shared-folder" in setup


def test_tos_existing_media():
    text = (DOCS / "tos-media.html").read_text(encoding="utf-8")
    sample = text.split('id="existing"')[1].split("</section>")[0]
    mounts = re.search(r'<code class="language-yaml">(.*?)</code>', sample, re.S)
    assert mounts
    assert yaml.safe_load(unescape(mounts.group(1))) == [
        "/Volume1/MediaData/Movies:/data/media/movies:ro",
        "/Volume1/MediaData/Series:/data/media/tv:ro",
    ]
    assert "docker compose up -d jellyfin\n" in sample


def test_tos_ha_without_dsm():
    guide = (DOCS / "tos-homeassistant.html").read_text(encoding="utf-8")
    section = guide.split('id="standalone"')[1].split("</section>")[0]
    assert "# packages: !include_dir_merge_named profiles" in section
    assert re.findall(r"docker compose up -d (.*)", section) == ["homeassistant"]
    assert "docker compose config homeassistant" in section
    assert "network_mode: host" in guide and "8123" in guide
    assert "127.0.0.1" in guide and "SNMP" in guide


@pytest.mark.parametrize("data,expected", [
    ({"error": "", "total": 2, "down": 0}, "0"),
    ({"error": "", "total": 2, "down": 1}, "1"),
    ({"error": "timeout", "total": 0, "down": 0}, "unknown"),
    ({"error": "", "total": 0, "down": 0}, "unknown"),
    ({}, "unknown"),
])
def test_tos_docker_sensor(data, expected):
    text = (DOCS / "tos-homeassistant.html").read_text(encoding="utf-8")
    example = text.split('id="docker-sensor"')[1].split("</section>")[0]
    block = re.search(r'<code class="language-yaml">(.*?)</code>', example, re.S)
    assert block
    sensor = yaml.safe_load(unescape(block.group(1)))["command_line"][0]["sensor"]
    services = yaml.safe_load((ROOT / "homeassistant/compose.yaml").read_text(encoding="utf-8"))["services"]
    names = [service["container_name"] for service in services.values()]
    assert sensor["command"].split() == ["python3", "-B", "/config/bin/docker_state.py", *names]
    assert "error" in sensor["json_attributes"]
    template = Environment(undefined=StrictUndefined).from_string(sensor["value_template"])
    assert template.render(value_json=data).strip() == expected


def test_xpenology_jellyfin_overrides():
    text = (DOCS / "xpenology-media.html").read_text(encoding="utf-8")
    existing = text.split('id="existing"')[1].split("</section>")[0]
    mounts = re.search(r'<code class="language-yaml">(.*?)</code>', existing, re.S)
    assert mounts
    assert yaml.safe_load(unescape(mounts.group(1))) == [
        "/volume2/Films:/data/media/movies:ro",
        "/volume2/Series:/data/media/tv:ro",
    ]
    assert re.findall(r"docker compose up -d (.*)", existing) == ["jellyfin"]
    gpu = text.split('id="gpu"')[1].split("</section>")[0]
    block = re.search(r'<code class="language-yaml">(.*?)</code>', gpu, re.S)
    assert block
    node = "/dev/dri/renderD128"
    service = {"devices": [f"{node}:{node}"]}
    assert yaml.safe_load(unescape(block.group(1))) == {"services": {"jellyfin": service}}
    base = yaml.safe_load((ROOT / "media/compose.yaml").read_text(encoding="utf-8"))
    assert not base["services"]["jellyfin"].get("devices")
    assert text.index("Direct Play") < text.index('id="gpu"')
    prefix = "docker compose -f compose.yaml -f compose.gpu.local.yaml "
    assert gpu.index(prefix + "config -q") < gpu.index(prefix + "up -d --no-deps jellyfin")
    assert "docker compose -f compose.yaml up -d --no-deps --force-recreate jellyfin" in text


def test_xpenology_guest_and_standalone():
    setup = (DOCS / "xpenology.html").read_text(encoding="utf-8")
    assert all(f'id="{key}"' in setup for key in ("physical", "vm"))
    assert "portability.html#images" in setup
    guide = (DOCS / "xpenology-homeassistant.html").read_text(encoding="utf-8")
    section = guide.split('id="standalone"')[1].split("</section>")[0]
    assert "# packages: !include_dir_merge_named profiles" in section
    assert re.findall(r"docker compose up -d (.*)", section) == ["homeassistant"]
    assert "network_mode: host" in guide and "8123" in guide


@pytest.mark.parametrize("general,smart,expected", [
    ("normal", "normal", "Норма"),
    ("normal", "critical", "Проверить диск"),
    ("failure", "normal", "Проверить диск"),
    ("unknown", "critical", "Проверить диск"),
    ("normal", "unavailable", "Нет данных"),
    ("unknown", "normal", "Нет данных"),
    ("normal", "", "Нет данных"),
    ("other", "normal", "Проверить диск"),
])
def test_xpenology_disk_template(general, smart, expected):
    text = (DOCS / "xpenology-homeassistant.html").read_text(encoding="utf-8")
    example = text.split('id="disk-example"')[1].split("</section>")[0]
    block = re.search(r'<code class="language-jinja2">(.*?)</code>', example, re.S)
    assert block
    values = {"sensor.example_disk_status": general, "sensor.example_disk_smart_status": smart}
    template = Environment(undefined=StrictUndefined).from_string(unescape(block.group(1)))
    assert template.render(states=values.__getitem__).strip() == expected


@pytest.mark.parametrize("stack", ["media", "homeassistant"])
def test_truenas_apps_paths(stack):
    text = (DOCS / f"truenas-{stack}.html").read_text(encoding="utf-8")
    example = unescape(text.split('id="render"')[1].split("</section>")[0])
    assert "--no-path-resolution" in example and "config -q" in example
    assert "Install via YAML" in example
    pattern, replacement = re.search(r"s\|(source: [^|]+)\|(source: [^|]+)\|g", example).groups()
    services = yaml.safe_load((ROOT / stack / "compose.yaml").read_text(encoding="utf-8"))["services"]
    mounts = [
        mount.split(":")[0] for service in services.values() if not service.get("profiles")
        for mount in service.get("volumes", []) if mount.startswith("./")
    ]
    assert mounts
    for path in mounts:
        expected = f"source: /mnt/tank/apps/hh-homelab/{stack}/{path[2:]}"
        assert re.sub(pattern, replacement, "source: " + path) == expected
    assert re.sub(pattern, replacement, "source: /mnt/tank/data") == "source: /mnt/tank/data"


def test_truenas_library_first():
    setup = (DOCS / "truenas.html").read_text(encoding="utf-8")
    for item in ("POSIX", "NFSv4", "tank/data", "tank/apps", "tank/apps/hh-homelab/homeassistant", "25.10", "Linux"):
        assert item in setup
    guide = (DOCS / "truenas-media.html").read_text(encoding="utf-8")
    assert "MEDIA_ROOT=/mnt/tank/data" in guide and "ln " in guide
    assert "config --no-path-resolution jellyfin" in guide
    assert "Direct Play" in guide and "NVIDIA" in guide
    assert "findmnt" in guide and "mountpoint -q" in guide


def test_truenas_snmp():
    guide = (DOCS / "truenas-homeassistant.html").read_text(encoding="utf-8")
    assert "# packages: !include_dir_merge_named profiles" in guide
    assert "network_mode: host" in guide and "8123" in guide
    assert "config --no-path-resolution homeassistant" in guide
    example = guide.split('id="snmp"')[1].split("</section>")[0]
    block = re.search(r'<code class="language-yaml">(.*?)</code>', example, re.S)
    assert block
    sample = unescape(block.group(1))
    keys = re.findall(r"!secret (\w+)", sample)
    assert set(keys) == {"tn_host", "tn_user", "tn_auth", "tn_priv"}
    sensor, = yaml.safe_load(sample.replace("!secret ", ""))["sensor"]
    assert sensor["platform"] == "snmp" and sensor["version"] == "3"
    assert sensor["baseoid"] == "1.3.6.1.2.1.1.3.0"
    assert sensor["accept_errors"] is True and "default_value" not in sensor
    assert sensor["auth_protocol"] == "hmac-sha" and sensor["priv_protocol"] == "aes-cfb-128"
    assert "truenas-homeassistant.html" in (ROOT / "scripts/check_ha.sh").read_text(encoding="utf-8")
