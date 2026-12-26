"""Сверяем маршруты установки, навигацию и таблицу профилей с Compose."""

import re
from html.parser import HTMLParser
from itertools import product

import pytest
import yaml
from conftest import ROOT

DOCS = ROOT / "docs"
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
    for target in ("synology", "qnap"):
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
    assert ("podman.html#mount" in route.links) == (runtime == "podman" and stack != "ha")
    assert ("podman.html#storage" in route.links) == (runtime == "podman" and stack != "ha")
    assert ("podman.html#ha" in route.links) == (runtime == "podman" and stack != "media")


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


NAS_GUIDES = ("synology", "qnap")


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


def test_qnap_architectures():
    page = (DOCS / "qnap.html").read_text(encoding="utf-8")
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
    assert rows["VueTorrent"] == mod and "arm64" in table and "amd64" in table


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
