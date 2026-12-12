"""Контракт чистой установки HA и двух адресов публикации медиастека."""

import json
import re
import shlex
import subprocess
from urllib.parse import urlsplit

import yaml
from conftest import ROOT
from test_ha_audit import Loader, States, automation, package, render

HA = ROOT / "homeassistant"
CONFIG = HA / "config"
SERVICES = yaml.safe_load((HA / "compose.yaml").read_text(encoding="utf-8"))["services"]


def test_polls_match_media_bindings():
    """Проверяем реальные команды вместе с портами из образца Compose."""
    ports = dict(
        line.split("=", 1)
        for line in (ROOT / "media/.env.example").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#") and "=" in line
    )
    expected = {
        "svc_qbittorrent_http": ("media-nas", ports["QBITTORRENT_WEBUI_PORT"], "/"),
        "svc_prowlarr_http": ("media-nas", ports["PROWLARR_PORT"], "/ping"),
        "svc_radarr_http": ("media-nas", ports["RADARR_PORT"], "/ping"),
        "svc_sonarr_http": ("media-nas", ports["SONARR_PORT"], "/ping"),
        "svc_jellyfin_http": ("media-nas", ports["JELLYFIN_PORT"], "/health"),
        "svc_seerr_http": ("media-nas", ports["SEERR_PORT"], "/api/v1/status"),
        "svc_flaresolverr_http": ("127.0.0.1", ports["FLARESOLVERR_PORT"], "/"),
        "slack_notifier_http": ("127.0.0.1", ports["SLACK_PORT"], "/health"),
    }
    checks = {}
    for file in ("monitoring.yaml", "slack.yaml"):
        for row in package(file)["command_line"]:
            item = row["binary_sensor"]
            python, script, url = shlex.split(item["command"])
            assert (python, script) == ("python3", "/config/bin/http_check.py")
            assert item["unique_id"] not in checks
            checks[item["unique_id"]] = url
    assert checks == {key: f"http://{host}:{port}{path}" for key, (host, port, path) in expected.items()}
    resume = urlsplit(package("media_tv.yaml")["rest"][0]["resource"])
    assert resume.netloc == urlsplit(checks["svc_jellyfin_http"]).netloc


def test_local_access_and_proxy():
    ha = SERVICES["homeassistant"]
    assert ha["network_mode"] == "host"
    assert ha["extra_hosts"] == ["media-nas:${NAS_HOST:?см. .env.example}"]
    assert not any("docker.sock" in v for v in ha["volumes"])
    proxy = SERVICES["dockerproxy"]
    assert "POST=0" in proxy["environment"]
    assert proxy["ports"] == ["127.0.0.1:${DOCKERPROXY_PORT:?см. .env.example}:2375"]
    assert "HA_INTERNAL_URL=http://${NAS_HOST}:8123" in ha["environment"]


def test_base_profile_needs_no_hacs_tv_or_voice():
    config = (CONFIG / "configuration.yaml").read_text(encoding="utf-8")
    assert "packages: !include_dir_merge_named profiles" in config
    assert "internal_url: !env_var HA_INTERNAL_URL" in config
    assert "name: !env_var HA_NAME" in config
    profile = CONFIG / "profiles/base.yaml"
    base = yaml.load(profile.read_text(encoding="utf-8"), Loader=Loader)
    assert set(base) == {"infrastructure", "monitoring", "docker", "slack"}
    sources = [config]
    for name, path in base.items():
        assert path == f"../packages/{name}.yaml"
        sources.append((profile.parent / path).read_text(encoding="utf-8"))
    active = "\n".join(line for s in sources for line in s.splitlines() if not line.lstrip().startswith("#"))
    assert set(re.findall(r"!secret (\w+)", active)) == {
        "home_latitude",
        "home_longitude",
        "home_elevation",
        "slack_webhook_url",
        "slack_emergency_url",
    }
    assert not re.search(r"^(monitor_docker|wake_on_lan):|media_player\.", active, re.M)
    assert "docker_state.py" in active
    assert "slack_daily_report" in active
    assert {s["name"] for s in package("infrastructure.yaml")["template"][0]["sensor"]} >= {
        "Server temperature",
        "Server CPU load",
        "Server RAM load",
    }


def test_opt_in_packages():
    example = CONFIG / "profiles/local.yaml.example"
    opts = yaml.load(example.read_text(encoding="utf-8"), Loader=Loader)
    assert set(opts) == {"docker_metrics"}
    assert opts["docker_metrics"] == "../packages/docker_metrics.yaml"
    assert package("docker_metrics.yaml")["monitor_docker"][0]["switchenabled"] is False
    assert "wake_on_lan" in package("media_tv.yaml")
    ignored = subprocess.check_output(
        ["git", "check-ignore", "homeassistant/config/profiles/local.yaml", "homeassistant/config/.ha_run.lock"],
        cwd=ROOT,
        text=True,
    )
    assert len(ignored.splitlines()) == 2


def test_start_report_does_not_depend_on_hacs():
    text = automation("slack.yaml", "slack_ha_started")["actions"][-1]["data"]["text"]

    class Registry(States):
        def __len__(self):
            return 10

    data = {("sensor.docker_down", "total"): 10}
    assert "под наблюдением: 10" in render(text, attrs=data, states=Registry({}))
    assert "нет данных" in render(text, states=Registry({}))
    data[("sensor.docker_down", "error")] = "timeout"
    assert "нет данных" in render(text, attrs=data, states=Registry({}))


def test_native_check_in_both_workflows():
    for name in ("validate", "release"):
        workflow = (ROOT / ".github/workflows" / f"{name}.yml").read_text(encoding="utf-8")
        assert "bash scripts/check_ha.sh" in workflow
    script = (ROOT / "scripts/check_ha.sh").read_text(encoding="utf-8")
    assert "--network none" in script and "check_config --fail-on-warnings" in script
    assert "git archive HEAD:homeassistant/config" in script


def test_dsm_monitor_loads_after_synology_and_checks_real_actions():
    manifest = json.loads((CONFIG / "local_integrations/hh_dsm_monitor/manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "hh_dsm_monitor"
    assert manifest["dependencies"] == ["synology_dsm"]
    assert not manifest["requirements"]
    script = (ROOT / "scripts/check_ha.sh").read_text(encoding="utf-8")
    assert "async_setup_services(hass)" in script
    assert "await hh_dsm_monitor.async_setup(hass, {})" in script
    assert 'assert not hass.services.has_service("synology_dsm", action)' in script
