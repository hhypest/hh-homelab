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


def test_gx1_service_ports_in_guide():
    """Порты команд и сопряжения Android TV Remote отличаются от Google Cast."""
    page = (ROOT / "docs/homeassistant.html").read_text(encoding="utf-8")
    table = page.split('id="devices"', 1)[1].split("</table>", 1)[0]
    rows = [row for row in re.findall(r"<tr>(.*?)</tr>", table, re.S) if "RockTek GX1" in row]
    assert len(rows) == 1
    ports = re.findall(r"<td>(.*?)</td>", rows[0], re.S)[-1]
    assert re.findall(r"\b\d{4}\b", ports) == ["6466", "6467", "8009"]


def test_tv_entity_table_matches_package():
    """В перечне устройств должна быть и отдельная медиасессия Jellyfin."""
    page = (ROOT / "docs/homeassistant.html").read_text(encoding="utf-8")
    table = page.split('id="entities"', 1)[1].split("</table>", 1)[0]
    listed = re.findall(r"<td><code>((?:media_player|remote)\.\w+)</code></td>", table)
    config = json.dumps(package("media_tv.yaml"))
    refs = re.findall(
        r"""(?:states\(|is_state\(|state_attr\(|"entity_id": )['"]((?:remote|media_player)\.\w+)""", config
    )
    assert refs
    assert sorted(listed) == sorted(set(refs))


def test_ha_config_has_no_retired_lg_dependencies():
    """Старый пакет, панель или сценарий не должны вернуть управление webOS."""
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "*.yaml", "*.yml"], cwd=CONFIG
    ).decode("utf-8").split("\0")
    files = {path for path in paths if path}
    assert {"configuration.yaml", "dashboards/cinema.yaml", "packages/media_tv.yaml",
            "cinema/scripts/power_xiaomi.yaml"} <= files
    assert "cinema/scripts/power_lg.yaml" not in files
    retired = re.compile(
        r"\b(?:webostv|tv_lg_mac|tv_lg_wol|media_player\.lg_tv|notify\.lg_tv|"
        r"automation\.tv_probuzhdenie_s_kartochki_lg)\b|\bswitch\.lg_webos_tv_",
        re.IGNORECASE,
    )
    for path in sorted(files):
        config = yaml.load((CONFIG / path).read_text(encoding="utf-8"), Loader=Loader)
        assert not retired.search(str(config)), path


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
            python, script, url, *options = shlex.split(item["command"])
            if file == "monitoring.yaml":
                assert options == ["--json"]
                assert item["value_template"] == "{{ value_json.status }}"
                assert set(item["json_attributes"]) == {"response_ms", "http_code"}
            else:
                assert not options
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
    tv = package("media_tv.yaml")
    assert "wake_on_lan" not in tv
    assert "media_player.xiaomi_tv" in str(tv["script"]["tv_on"])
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


def dashboard():
    return yaml.safe_load((CONFIG / "dashboards/hh-home.yaml").read_text(encoding="utf-8"))


def test_panel_navigation_and_read_only_actions():
    panel = dashboard()
    views = panel["views"]
    assert [v["path"] for v in views] == ["overview", "server", "containers", "media"]
    assert all(v["theme"] == "HH Home" for v in views)
    resources = set()
    for view in views:
        hashes = set()
        targets = set()

        def walk(node, hashes=hashes, targets=targets):
            if isinstance(node, dict):
                if str(node.get("type")).startswith("custom:"):
                    resources.add(node["type"])
                if "action" in node:
                    assert node["action"] in {"none", "more-info", "navigate", "url"}
                if "hash" in node:
                    assert node["hash"] not in hashes
                    hashes.add(node["hash"])
                if "navigation_path" in node:
                    targets.add(node["navigation_path"])
                for value in node.values():
                    walk(value)
            if isinstance(node, list):
                for value in node:
                    walk(value)

        walk([view, panel["button_card_templates"]])
        cinema = "/hh-cinema/cinema"
        if view["path"] == "media":
            assert cinema in targets
            targets.remove(cinema)
        assert all(t in hashes or t in {"/hh-home/" + v["path"] for v in views} for t in targets)
        assert hashes <= targets
    assert resources == {"custom:button-card", "custom:bubble-card", "custom:apexcharts-card"}


def test_panel_tracks_configured_services_and_containers():
    panel = dashboard()

    def cards(path):
        view = next(v for v in panel["views"] if v["path"] == path)
        return [c for section in view["sections"] for c in section["cards"]]

    containers = package("docker_metrics.yaml")["monitor_docker"][0]["containers"]
    ranking = panel["button_card_templates"]["memory_rank"]
    assert sorted(ranking["variables"]["names"]) == sorted(name.replace("-", "_") for name in containers)
    rows = [c for c in cards("containers") if c.get("template") == "container"]
    assert sorted(c["entity"] for c in rows) == sorted(
        f"sensor.docker_{name.replace('-', '_')}_state" for name in containers
    )
    (cinema,) = [c for c in cards("media") if c.get("entity") == "sensor.tv_power"]
    assert cinema["tap_action"] == {"action": "navigate", "navigation_path": "/hh-cinema/cinema"}
    assert cinema["visibility"][0]["entity"] == "script.tv_on"
    services = [c for c in cards("media") if c.get("template") == "service"]
    commands = package("monitoring.yaml")["command_line"]
    checks = {"binary_sensor." + c["binary_sensor"]["name"].lower().replace(" ", "_"):
              urlsplit(shlex.split(c["binary_sensor"]["command"])[2]) for c in commands}
    assert len(services) == len(checks) == 7
    assert {c["entity"] for c in services} == set(checks)
    for service in services:
        address = checks[service["entity"]]
        if address.hostname == "127.0.0.1":
            assert "port" not in service["variables"]
            assert service["tap_action"]["action"] == "more-info"
        else:
            assert service["variables"]["port"] == address.port


def test_container_label_and_icon_follow_minute_poll():
    """Исполняем шаблоны карточки при расхождении минутной и часовой проверок."""
    template = dashboard()["button_card_templates"]["container"]
    program = """
        const card = JSON.parse(require("fs").readFileSync(0, "utf8"));
        function check(name, hourly, down, error = '') {
          const entity = {entity_id: 'sensor.docker_' + name + '_state', state: hourly};
          const states = {
            'sensor.docker_down': {state: String(down.length), attributes: {
              down_names: down, running: 10 - down.length, total: 10, error
            }},
            ['sensor.docker_' + name + '_memory']: {state: '45'}
          };
          const variables = {};
          const run = text => Function('entity','states','variables',text.trim().slice(3,-3))(entity,states,variables);
          for (const [k,v] of Object.entries(card.variables || {})) variables[k] = run(v);
          return [run(card.label), run(card.styles.icon[0].color)];
        }
        console.log(JSON.stringify([
          check('seerr', 'exited', []),
          check('seerr', 'running', ['seerr']),
          check('slack_notifier', 'running', ['slack-notifier']),
          check('seerr', 'running', [], 'TimeoutError'),
          check('seerr', 'running', ['radarr'])
        ]));
    """
    result = subprocess.run(
        ["node", "-e", program], input=json.dumps(template), capture_output=True,
        encoding="utf-8", check=True, timeout=10,
    )
    recovered, stopped, notifier, lost, running = json.loads(result.stdout)
    assert recovered == ["Работает · ожидание метрик", "var(--primary-color)"]
    assert stopped == notifier == ["Контейнер недоступен", "var(--error-color)"]
    assert lost == ["Нет связи с Docker", "var(--warning-color)"]
    assert "45 МиБ" in running[0] and running[1] == "var(--primary-color)"
