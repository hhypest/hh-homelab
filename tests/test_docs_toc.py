"""Статическая навигация, границы платформ и отсутствие трекера прогресса."""

import re

import pytest
from conftest import ROOT, load

DOCS = ROOT / "docs"
PAGES = sorted(DOCS.glob("*.html"))
vd = load(ROOT / "scripts" / "validate_docs.py")


def test_topic_guides():
    expected = {"index", "homeassistant", "media-stack", "overview", "portability",
                "podman", "logs", "roadmap", "changelog", "slack"}
    assert expected <= {page.stem for page in PAGES}
    assert not (DOCS / "keenetic.html").exists()
    for path in [*PAGES, ROOT / "README.md"]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(
            r'keenetic\.html|чек[- ]?лист|data-key=|localStorage|type="checkbox"|class="step"', text, re.I
        ), path.name


def test_static_toc_excludes_badges():
    assert PAGES
    for page in PAGES:
        html = page.read_text(encoding="utf-8")
        toc = re.search(r'<nav aria-label="На странице">(.*?)</nav>', html, re.S)
        assert toc, page.name
        links = re.findall(r'<a href="#([^"]+)">([^<]+)</a>', toc[1])
        sections = re.findall(r'<section id="([^"]+)">\s*<h2>(.*?)</h2>', html, re.S)
        assert sections, page.name
        assert links == [(key, title.split("<span")[0].strip()) for key, title in sections], page.name


def test_split_host_constraints():
    page = (DOCS / "podman.html").read_text(encoding="utf-8")
    for term in ("MEDIA_ROOT", "NAS_HOST", "FLARESOLVERR_BIND_ADDR", "RequiresMountsFor",
                 "dockerproxy", "NFS", "SMB", "Quadlet", "PUID", "PGID", "откат"):
        assert term.casefold() in page.casefold(), term


@pytest.mark.parametrize("target", ["missing.html", "index.html#unknown", "#unknown", "broken.css"])
def test_missing_document_or_fragment(tmp_path, target):
    path = tmp_path / "index.html"
    path.write_text('<section id="known"></section>', encoding="utf-8")
    issues = []
    vd.check_target(path, target, issues)
    assert issues
    issues.clear()
    vd.check_target(path, "#known", issues)
    assert not issues


def test_release_workflow_can_find_current_version():
    text = (DOCS / "changelog.html").read_text(encoding="utf-8")
    versions = re.findall(r"текущий выпуск <b>(\d+\.\d+\.\d+)</b>", text)
    assert len(versions) == 1
    assert text.count(f'<div class="kicker">{versions[0]}</div>') == 1
    assert f"/releases/tag/v{versions[0]}" in text
