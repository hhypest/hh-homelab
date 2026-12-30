"""Проверка адресов на копии только публичных файлов, без ключей и сети."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT, load

ep = load(ROOT / "scripts/check_endpoints.py")
SERVER = "192.0.2.20"


@pytest.fixture
def sample(tmp_path):
    source = ROOT / "homeassistant/config"
    tmp_path = tmp_path / "homeassistant/config"
    tmp_path.mkdir(parents=True)
    for path in ["packages/monitoring.yaml", "packages/slack.yaml", "packages/media_tv.yaml",
                 "dashboards/hh-home.yaml", "bin/jellyfin_resume.py"]:
        (tmp_path / path).parent.mkdir(exist_ok=True)
        shutil.copyfile(source / path, tmp_path / path)
    shutil.copytree(source / "cinema", tmp_path / "cinema")
    secrets = tmp_path / "secrets.yaml"
    shutil.copyfile(source / "secrets.yaml.example", secrets)
    media = {}
    for name, (_, target, _) in ep.SERVICES.items():
        local = name in {"slack-notifier", "flaresolverr"}
        media[name] = {"ports": [{"host_ip": "127.0.0.1" if local else SERVER,
                                  "target": target, "published": str(target), "protocol": "tcp"}]}
    media["jellyfin"]["environment"] = {"JELLYFIN_PublishedServerUrl": f"http://{SERVER}:8096"}
    ha = {"extra_hosts": ["media-nas=" + SERVER], "environment": {
        "HA_INTERNAL_URL": f"http://{SERVER}:8123", "DOCKER_PROXY_URL": "http://127.0.0.1:2375"}}
    proxy = {"ports": [{"host_ip": "127.0.0.1", "target": 2375, "published": "2375"}]}
    return media, {"homeassistant": ha, "dockerproxy": proxy}, tmp_path, secrets


def replace(path: Path, old, new):
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize("name", ep.SERVICES)
def test_one_changed_port_finds_exact_service(sample, name):
    assert not ep.check(*sample)
    sample[0][name]["ports"][0]["published"] = "19080"
    errors = ep.check(*sample)
    assert errors and all(issue.startswith(ep.SERVICES[name][0]) for issue in errors)


def test_custom_ports_checks_every_consumer(sample):
    media, _, config, secrets = sample
    media["jellyfin"]["ports"][0]["published"] = "18096"
    media["jellyfin"]["environment"]["JELLYFIN_PublishedServerUrl"] = f"http://{SERVER}:18096"
    media["slack-notifier"]["ports"][0]["published"] = "18796"
    errors = ep.check(*sample)
    assert len(errors) == 9
    for target in ("monitoring.yaml", "jellyfin_episode", "jellyfin_sessions", "Resume", "gx1_poster",
                   "jellyfin_resume.py", "slack.yaml", "slack_webhook_url", "hh-home.yaml"):
        assert any(target in error for error in errors)
    for path in ["packages/monitoring.yaml", "packages/media_tv.yaml", "bin/jellyfin_resume.py",
                 "cinema/templates/poster.yaml", "dashboards/hh-home.yaml"]:
        replace(config / path, "8096", "18096")
    replace(config / "packages/slack.yaml", "8796", "18796")
    replace(secrets, "8796", "18796")
    assert not ep.check(*sample)


def test_split_requires_media_links_and_loopback_review(sample):
    _, home, config, _ = sample
    home["homeassistant"]["environment"]["HA_INTERNAL_URL"] = "http://192.0.2.21:8123"
    assert ep.check(*sample)
    errors = ep.check(*sample, split=True)
    assert len(errors) == 2 and "SLACK_PORT" in errors[0] and "hh-home.yaml" in errors[1]
    replace(config / "dashboards/hh-home.yaml", "host: null", "host: " + SERVER)
    assert not ep.check(*sample, split=True, forwarded=True)
    home["homeassistant"]["extra_hosts"] = ["media-nas=192.0.2.21"]
    assert ep.check(*sample, split=True, forwarded=True)[0].startswith("NAS_HOST")


@pytest.mark.parametrize("name", ["slack-notifier", "flaresolverr"])
def test_wide_bind_is_rejected(sample, name):
    sample[0][name]["ports"][0]["host_ip"] = "0.0.0.0"
    assert ep.check(*sample)


@pytest.mark.parametrize("secret", ["http://127.0.0.1:8888/homeassistant/private-value", "[private-value", ""])
def test_cli_does_not_disclose_webhook(sample, monkeypatch, capsys, secret):
    media, home, config, secrets = sample
    secrets.write_text("slack_webhook_url: " + secret, encoding="utf-8")
    monkeypatch.setattr(ep, "model", lambda name, *args: media if name == "media" else home)
    monkeypatch.setattr(sys, "argv", ["check_endpoints.py", "--state", str(config.parents[1])])
    assert ep.main() == 1
    assert capsys.readouterr().err.strip() == "SLACK_PORT — secrets.yaml · slack_webhook_url"


def test_compose_failure_and_isolated_example(monkeypatch, capsys):
    def fail(command, **kwargs):
        assert "JELLYFIN_PORT" not in kwargs["env"]
        assert command[3].endswith(".env.example")
        raise subprocess.CalledProcessError(1, command, stderr="private-value")

    monkeypatch.setenv("JELLYFIN_PORT", "22222")
    monkeypatch.setattr(sys, "argv", ["check_endpoints.py", "--example"])
    monkeypatch.setattr(subprocess, "run", fail)
    assert ep.main() == 2
    assert "private-value" not in capsys.readouterr().err


@pytest.mark.parametrize("host", [None, "192.0.2.20"])
def test_dashboard_opens_media_host(sample, host):
    card = ep.load(sample[2] / "dashboards/hh-home.yaml")["button_card_templates"]["service"]
    expression = card["tap_action"]["url_path"].strip()[3:-3]
    js = f"""
    const variables = {{host: {json.dumps(host)}, port: 18096}};
    const window = {{location: {{hostname: '192.0.2.21'}}}};
    console.log((() => {{ {expression} }})());
    """
    result = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == f"http://{host or '192.0.2.21'}:18096/"


@pytest.mark.parametrize("failure", ["missing", "extra", "duplicate", "unexpected_path"])
def test_cinema_includes_cannot_silently_change(sample, failure):
    config = sample[2]
    scripts = config / "cinema/scripts"
    if failure == "missing":
        (config / "cinema/templates/status.yaml").unlink()
    elif failure == "extra":
        (scripts / "local.yaml").write_text("extra: {}", encoding="utf-8")
    elif failure == "duplicate":
        replace(scripts / "launch.yaml", "tv_youtube:", "tv_off:")
    else:
        replace(config / "packages/media_tv.yaml", "../cinema/scripts", "../packages")
    with pytest.raises(ep.yaml.YAMLError):
        ep.check(*sample)
