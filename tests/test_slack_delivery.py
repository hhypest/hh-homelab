"""Проверки очереди без выхода в Slack."""

import http.client
import json
import sqlite3
import subprocess
import sys
import threading
from unittest.mock import Mock, call

import pytest
from conftest import ROOT
from notifier import main
from notifier.cards import SERVICES, card, route
from notifier.main import CHANNELS, Queue, Server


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
    with Server(("127.0.0.1", 0), Queue(":memory:", settings)) as server:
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


@pytest.mark.parametrize("stage", ["_next", "_finish"])
def test_temporary_db_error_does_not_repeat_post(settings, monkeypatch, stage):
    q = Queue(":memory:", settings)
    q.add("radarr", {"eventType": "Grab"})
    original = getattr(q, stage)
    sleeps = Mock()
    monkeypatch.setattr(main.time, "sleep", sleeps)
    send = Mock(return_value=(200, 0))

    def fail_twice(*args):
        if sleeps.call_count < 2:
            raise sqlite3.OperationalError("busy")
        return original(*args)

    monkeypatch.setattr(q, stage, fail_twice)
    q.step(send)
    assert sleeps.call_args_list == [call(1), call(2)]
    send.assert_called_once()
    assert q.db.execute("SELECT COUNT(*) FROM jobs").fetchone() == (0,)


def test_failed_sender_stops_process_and_retains_queue(settings, tmp_path, monkeypatch, caplog):
    path = tmp_path / "jobs.db"
    q = Queue(path, settings)
    q.add("radarr", {"eventType": "Grab"})
    error = sqlite3.OperationalError("sensitive-placeholder")
    fetch = Mock(side_effect=error)
    monkeypatch.setattr(q, "_next", fetch)
    monkeypatch.setattr(main.time, "sleep", Mock())
    with Server(("127.0.0.1", 0), q) as server:
        q.start(False)
        assert len(q.workers) == 1
        q.workers[0].join(3)
        assert fetch.call_count == 4 and not q.healthy()
        with pytest.raises(SystemExit) as exc:
            server.service_actions()
        assert exc.value.code == 1
    assert "sensitive-placeholder" not in caplog.text
    q.db.close()
    after = Queue(path, settings)
    send = Mock(return_value=(200, 0))
    after.step(send)
    after.step(send)
    send.assert_called_once()
    after.db.close()


@pytest.mark.parametrize(("body", "total", "channel"), [
    ("{", 1, "media"), ("[]", 1, "media"), ("{}", 2, "media"),
    ('{"text":"private-marker","blocks":[{},{"type":"section","text":null}]}', 2, "media"),
    ('{"text":"private-marker","blocks":[{}]}', 1, "private-marker"),
    ('{"text":"private-marker","blocks":[{}]}', 0, "media"),
])
def test_bad_row_isolated_before_next_delivery(settings, body, total, channel, caplog, tmp_path):
    path = tmp_path / "queue.db"
    q = Queue(path, settings)
    q.db.execute("INSERT INTO jobs(due,channel,body,total) VALUES(0,?,?,?)", (channel, body, total))
    q.add("radarr", {"eventType": "Grab"})
    send = Mock(return_value=(200, 0))
    q.step(send)
    send.assert_not_called()
    q.step(send)
    send.assert_called_once()
    assert "private-marker" not in caplog.text
    q.db.close()
    after = Queue(path, settings)
    assert after.db.execute("SELECT COUNT(*) FROM jobs").fetchone() == (0,)
    assert after.db.execute("SELECT body FROM quarantine").fetchall() == [(body,)]
    after.db.close()


def test_quarantine_bounded_and_atomic(settings):
    q = Queue(":memory:", settings)
    with q.db as db:
        db.executemany("INSERT INTO jobs(due,channel,body) VALUES(0,'media',?)", [(str(i),) for i in range(102)])
    for _ in range(101):
        q.step(Mock(side_effect=AssertionError))
    assert q.db.execute("SELECT COUNT(*),min(job_id) FROM quarantine").fetchone() == (100, 2)
    q.db.execute("CREATE TRIGGER blocked BEFORE DELETE ON jobs BEGIN SELECT RAISE(ABORT, 'busy'); END")
    with pytest.raises(sqlite3.IntegrityError):
        q.step(Mock(side_effect=AssertionError))
    assert q.db.execute("SELECT id FROM jobs").fetchall() == [(102,)]
    assert q.db.execute("SELECT MAX(job_id) FROM quarantine").fetchone() == (101,)


@pytest.mark.parametrize(("age", "scan", "healthy"), [
    (0, None, True), (44, None, True), (45, None, False),
    (0, 419, True), (0, 420, False),
])
def test_worker_heartbeat(settings, monkeypatch, age, scan, healthy):
    monkeypatch.setattr(main.time, "monotonic", lambda: 1000)
    q = Queue(":memory:", settings)
    q.tick -= age
    q.scan_tick = None if scan is None else 1000 - scan
    with Server(("127.0.0.1", 0), q) as server:
        handler = Mock(path="/health", server=server)
        main.Handler.do_GET(handler)
        handler.reply.assert_called_once_with(200 if healthy else 503)
        if healthy:
            server.service_actions()
        else:
            with pytest.raises(SystemExit):
                server.service_actions()


def test_monitor_unexpected_return(settings, monkeypatch):
    q = Queue(":memory:", settings)
    release = threading.Event()
    monkeypatch.setattr(q, "run", lambda: release.wait(5))
    monkeypatch.setattr(main.episodes, "run", lambda _: None)
    try:
        q.start(True)
        q.workers[1].join(2)
        assert q.workers[0].is_alive() and not q.healthy()
    finally:
        release.set()
        q.workers[0].join(2)


def test_episode_poll_failure_does_not_stop_notifications(settings, monkeypatch):
    q = Queue(":memory:", settings)
    monkeypatch.setattr(main.episodes, "load_session", Mock(side_effect=TimeoutError))
    monkeypatch.setattr(main.time, "sleep", Mock(side_effect=StopIteration))
    q.scan_tick = 0
    with pytest.raises(StopIteration):
        main.episodes.run(q)
    assert q.scan_tick > 0 and q.healthy()


def test_thread_limit_rejects_before_spawning_and_recovers(settings, monkeypatch):
    with Server(("127.0.0.1", 0), Queue(":memory:", settings)) as server:
        requests = [Mock() for _ in range(10)]
        spawn = Mock()
        monkeypatch.setattr(main.ThreadingHTTPServer, "process_request", spawn)
        for request in requests:
            server.process_request(request, None)
        assert spawn.call_count == 10
        busy = Mock()
        server.process_request(busy, None)
        assert spawn.call_count == 10
        assert busy.sendall.call_args.args[0].startswith(b"HTTP/1.0 503 Busy\r\n")
        busy.close.assert_called_once()
        server.finish_request = Mock(side_effect=OSError)
        server.process_request_thread(requests[0], None)
        spawn.side_effect = RuntimeError
        with pytest.raises(RuntimeError):
            server.process_request(Mock(), None)
        spawn.side_effect = None
        server.process_request(Mock(), None)
        assert spawn.call_count == 12


def test_post_slots_release_on_failure(settings):
    with Server(("127.0.0.1", 0), Queue(":memory:", settings)) as server:
        for _ in range(8):
            assert server.posts.acquire(blocking=False)
        handler = Mock(path="/health", server=server)
        main.Handler.do_POST(handler)
        handler.reply.assert_called_once_with(503)
        handler.accept_event.assert_not_called()
        main.Handler.do_GET(handler)
        handler.reply.assert_called_with(200)
        server.posts.release()
        handler.accept_event.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            main.Handler.do_POST(handler)
        assert server.posts.acquire(blocking=False)


def test_process_exit_and_reopen_after_sqlite_error(settings, tmp_path):
    path = tmp_path / "restart.db"
    q = Queue(path, settings)
    q.add("radarr", {"eventType": "Grab"})
    q.db.close()
    # Реальный сбой чтения в отдельном процессе. Внешней отправки здесь нет.
    program = '''
import sqlite3
import sys
from notifier.main import Queue, Server
q = Queue(sys.argv[1], {})
q.db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ else sqlite3.SQLITE_OK)
with Server(("127.0.0.1", 0), q) as server:
    q.start(False)
    server.serve_forever(poll_interval=0.05)
'''
    result = subprocess.run([sys.executable, "-B", "-c", program, str(path)], cwd=ROOT / "slack",
                            timeout=10, capture_output=True)
    assert result.returncode == 1 and b"sender" in result.stderr and b"Traceback" not in result.stderr
    restored = Queue(path, settings)
    send = Mock(return_value=(200, 0))
    restored.step(send)
    assert restored.healthy()
    assert restored.db.execute("SELECT COUNT(*) FROM jobs").fetchone() == (0,)
    send.assert_called_once()
    restored.db.close()


def test_burst_with_reserved_health_capacity(settings):
    q = Queue(":memory:", settings)
    with Server(("127.0.0.1", 0), q) as server:
        entered = threading.Barrier(9, timeout=5)
        release = threading.Event()

        def wait_for_release():
            entered.wait()
            release.wait(5)

        def occupy():
            main.Handler.do_POST(Mock(server=server, accept_event=wait_for_release))

        workers = [threading.Thread(target=occupy) for _ in range(8)]
        for worker in workers:
            worker.start()
        try:
            entered.wait()
            client = Mock(server=server, path="/health")
            for _ in range(50):
                main.Handler.do_POST(client)
            assert client.reply.call_args_list == [call(503)] * 50
            main.Handler.do_GET(client)
            client.reply.assert_called_with(200)
        finally:
            release.set()
            for worker in workers:
                worker.join(5)
        main.Handler.do_POST(client)
        client.accept_event.assert_called_once()
