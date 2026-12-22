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
