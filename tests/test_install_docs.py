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
    synology = platform == "synology"
    assert ("synology.html" in route.links) == synology
    assert ("synology-media.html" in route.links) == (synology and stack != "ha")
    assert ("synology-homeassistant.html" in route.links) == (synology and stack != "media")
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


SYN_PAGES = ("synology", "synology-media", "synology-homeassistant")


@pytest.mark.parametrize("page", SYN_PAGES)
def test_synology_navigation(page):
    text = (DOCS / f"{page}.html").read_text(encoding="utf-8")
    article = text.split("<main>")[1].split("</main>")[0]
    for other in set(SYN_PAGES) - {page}:
        assert f'href="{other}.html' in article
    assert 'id="trouble"' in article and 'id="restore"' in article
    assert 'class="language-sh"' in article
    assert not re.search(r"chmod\s+777|chown\s+-R\b|down\s+(?:-v|--volumes)\b|docker system prune", article)


@pytest.mark.parametrize("stack,page", [("media", "synology-media"), ("homeassistant", "synology-homeassistant")])
def test_synology_mounts(stack, page):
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


def test_synology_media_profiles():
    text = (DOCS / "synology-media.html").read_text(encoding="utf-8")
    for profile in ("slack", "cinema"):
        assert f"--profile {profile}" in text
    services = yaml.safe_load((ROOT / "media/compose.yaml").read_text(encoding="utf-8"))["services"]
    assert "media:/data/media:ro" in services["jellyfin"]["volumes"][-1]
    assert "media:/data/media:ro" in text
    assert text.index("config -q") < text.index("compose up -d")
