"""Проверки очереди без выхода в Slack."""

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest
from notifier import main
from notifier.cards import SERVICES, card, route
from notifier.main import CHANNELS, Handler, Queue


@pytest.fixture
def settings():
    return {
        "mode": "normal",
        "tokens": {s: f"{i:064x}" for i, s in enumerate(SERVICES)},
        "hooks": {c: "https://hooks.slack.com/services/" + "TEST/" + c + "/" + "x" * 20 for c in CHANNELS},
    }


@pytest.mark.parametrize(
    ("source", "kind", "channel"),
    [
        ("radarr", "Health", "monitoring"),
        ("sonarr", "Download", "media"),
        ("seerr", "MEDIA_FAILED", "monitoring"),
        ("seerr", "ISSUE_CREATED", "media"),
        ("jellyfin", "AuthenticationFailure", "security"),
        ("jellyfin", "UserLockedOut", "security"),
        ("homeassistant", "Report", "monitoring"),
        ("prowlarr", "Grab", None),
        ("jellyfin", "PlaybackStop", None),
        ("jellyfin", "AuthenticationSuccess", None),
    ],
)
def test_route(source, kind, channel):
    assert route(source, kind, "normal") == channel
    assert route(source, kind, "verbose") in CHANNELS
    assert route("jellyfin", "PlaybackStart", "minimal") is None


def test_secret_and_mentions():
    msg = card(
        "seerr",
        {
            "type": "MEDIA_PENDING",
            "subject": "<!channel> @here <@USER> https://tracker/path/key",
            "message": "API_KEY=never-send",
            "comment": "x" * 4000,
        },
    )
    text = json.dumps(msg, ensure_ascii=False)
    assert all(v not in text for v in ("<!", "@", "tracker", "never-send"))
    assert all(b["text"]["type"] == "plain_text" and len(b["text"]["text"]) <= 3000 for b in msg["blocks"])


def test_config_rejects_bad_hook_and_key(tmp_path, settings):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(settings))
    assert main.config(path) == settings
    settings["tokens"]["radarr"] = settings["tokens"]["sonarr"]
    path.write_text(json.dumps(settings))
    with pytest.raises(ValueError):
        main.config(path)
    settings["tokens"]["radarr"] = "d" * 64
    settings["hooks"]["media"] = "https://example.org"
    path.write_text(json.dumps(settings))
    with pytest.raises(ValueError):
        main.config(path)


def test_restart_rate_limits_and_retry(tmp_path, settings, monkeypatch):
    now = [1000]
    monkeypatch.setattr(main.time, "time", lambda: now[0])
    path = tmp_path / "jobs.db"
    q = Queue(path, settings)
    for _ in range(2):
        q.add("radarr", {"eventType": "Grab"})
    q.add("radarr", {"eventType": "MovieAdded"})
    q.add("sonarr", {"eventType": "Health"})
    q.step(lambda *_: (429, 60))
    q.db.close()
    q = Queue(path, settings)
    delivered = []

    def success(hook, payload):
        delivered.append(hook)
        return 200, 0

    q.step(success)
    now[0] += 59
    q.step(success)
    assert delivered == [settings["hooks"]["monitoring"]]
    now[0] += 1
    q.step(success)
    q.step(success)
    assert len(delivered) == 2
    now[0] += 2
    q.step(success)
    assert delivered.count(settings["hooks"]["media"]) == 2
    assert not q.db.execute("SELECT id FROM jobs").fetchall()


def test_transient_and_permanent_failure(settings):
    q = Queue(":memory:", settings)
    q.add("radarr", {"eventType": "Health"})

    def offline(*_):
        raise TimeoutError

    q.step(offline)
    assert q.db.execute("SELECT attempts FROM jobs").fetchone() == (1,)
    q.db.execute("UPDATE jobs SET due=0")
    q.db.execute("DELETE FROM limits")
    q.step(lambda *_: (403, 0))
    assert not q.db.execute("SELECT id FROM jobs").fetchall()


def test_batch_and_correlate(settings):
    q = Queue(":memory:", settings)
    for i in range(13):
        q.add(
            "sonarr",
            {
                "eventType": "Download",
                "downloadId": "A",
                "series": {"tvdbId": 1, "title": "Сезон"},
                "episodes": [{"seasonNumber": 1, "episodeNumber": i + 1}],
            },
        )
    assert q.db.execute("SELECT total FROM jobs").fetchall() == [(13,)]
    q.db.execute("UPDATE jobs SET due=0")
    sent = []
    q.step(lambda _, data: (sent.append(data) or 200, 0))
    assert "13" in sent[0]
    q.add("radarr", {"eventType": "Download", "movie": {"tmdbId": 8}})
    q.add("seerr", {"type": "MEDIA_AVAILABLE", "mediaType": "movie", "tmdbId": "8"})
    q.add("seerr", {"type": "MEDIA_AVAILABLE", "mediaType": "tv", "tmdbId": "8"})
    assert q.db.execute("SELECT count(*) FROM jobs").fetchone() == (2,)


def test_authenticated_source_and_health(settings):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.queue = Queue(":memory:", settings)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:

            def request(path, body=None):
                c = http.client.HTTPConnection(*server.server_address, timeout=3)
                c.request("GET" if body is None else "POST", path, body)
                status = c.getresponse().status
                c.close()
                return status

            assert request("/health") == 200
            token = settings["tokens"]["jellyfin"]
            assert request("/radarr/" + token, b"{}") == 403
            assert request("/jellyfin/" + token, b"{") == 400
            assert request("/jellyfin/" + token, b"[]") == 400
            assert request("/jellyfin/" + token, b'{"event":"UserLockedOut","service":"seerr"}') == 200
            assert server.queue.db.execute("SELECT channel FROM jobs").fetchall() == [("security",)]
        finally:
            server.shutdown()


def test_partial_batch_with_link(settings):
    settings["links"] = {"sonarr": "http://sonarr:8989"}
    q = Queue(":memory:", settings)
    for ident in (1, 2):
        q.add(
            "sonarr",
            {
                "eventType": "Download",
                "downloadId": "A",
                "series": {"tvdbId": 1},
                "episodeFile": {"id": ident},
            },
        )
    q.db.execute("UPDATE jobs SET due=0")
    sent = []
    q.step(lambda _, data: (sent.append(json.loads(data)) or 200, 0))
    header, section, actions = sent[0]["blocks"]
    assert header["type"] == "header" and actions["type"] == "actions"
    assert section["text"]["text"] == "Событий импорта в группе: 2"
    assert "Автоматическая заявка" in card("seerr", {"type": "MEDIA_AUTO_REQUESTED"})["text"]
