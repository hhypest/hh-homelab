"""Синтетические ошибки распознавания. Библиотека, сеть и реальные вебхуки не нужны."""

import json

import pytest
from notifier import episodes
from notifier.main import Queue


def item(key, number=1, season=1, series="a", name="Test.mp4"):
    return {
        "Id": str(key),
        "SeriesId": series,
        "SeriesName": "Тест @here",
        "Type": "Episode",
        "ParentIndexNumber": season,
        "IndexNumber": number,
        "Name": "Эпизод",
        "Path": "/private/" + name,
    }


def test_no_false_positives():
    rows = [
        item(1, 1, name="Show - S01E01-E03.mkv") | {"IndexNumberEnd": 3},
        item(2, 5),
        item(3, 1, 2),
        item(4, 1, 0),
        item(5, 1, series="b"),
        item(6, 1) | {"LocationType": "Virtual"},
        item(7, 7, name="S01E07-S01E08.mp4"),
    ]
    assert episodes.problems(rows) == {}


@pytest.mark.parametrize(
    ("row", "part"),
    [
        (item(1, None), "Без номера"),
        (item(1, 1, None), "Без номера"),
        (item(1, 1, name="Show - S01E02.mp4"), "расходится"),
        (item(1, 1, name="s02e01.mkv"), "расходится"),
    ],
)
def test_unrecognized(row, part):
    ((_, text),) = episodes.problems([row]).values()
    assert part in text


def test_repeat_restart_recovery(tmp_path):
    path = tmp_path / "queue.db"
    q = Queue(path, {})
    rows = [item(i, name=f"Сериал - 1х{i:02}.mp4") for i in range(1, 14)]
    issues = episodes.problems(rows)
    previous = episodes.record(q, issues, {})
    assert not q.db.execute("SELECT * FROM jobs").fetchall()
    episodes.record(q, episodes.problems(rows[::-1]), previous)
    q.db.close()
    q = Queue(path, {})
    previous = episodes.record(q, issues, {})
    episodes.record(q, issues, previous)
    ((channel, payload),) = q.db.execute("SELECT channel,body FROM jobs")
    assert channel == "media"
    assert "13" in payload and "номеров — 12" in payload
    assert "@here" not in payload and "private" not in payload and ".mp4" not in payload
    assert json.loads(payload)["blocks"][1]["text"]["type"] == "plain_text"
    episodes.record(q, {}, previous)
    episodes.record(q, issues, episodes.record(q, issues, {}))
    assert q.db.execute("SELECT COUNT(*) FROM jobs").fetchone() == (2,)
    q.db.close()


def test_failed_scan_breaks_confirmation(monkeypatch, caplog):
    q = Queue(":memory:", {})
    scans = iter([[item(1), item(2)], None, [item(1), item(2)], [item(1), item(2)]])

    def read(_):
        rows = next(scans)
        if not rows:
            raise TimeoutError("private-token")
        return rows

    monkeypatch.setattr(episodes, "read_episodes", read)
    monkeypatch.setattr(episodes, "load_session", lambda: {})
    previous = {}
    for count in (0, 0, 0, 1):
        previous = episodes.poll(q, previous)
        assert q.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == count
    assert "private-token" not in caplog.text


@pytest.mark.parametrize("last", [[], [item(1)], [item(2)]])
def test_pagination(monkeypatch, last):
    def page(path, _auth):
        start = int(path.split("startIndex=")[1])
        return {"TotalRecordCount": 2, "StartIndex": start, "Items": last if start else [item(1)]}

    monkeypatch.setattr(episodes, "request", page)
    session = {"user": "test", "auth": "test"}
    if last == [item(2)]:
        assert len(episodes.read_episodes(session)) == 2
    else:
        with pytest.raises(ValueError):
            episodes.read_episodes(session)


def test_admin_rejected_and_logged_out(tmp_path, monkeypatch):
    calls = []

    def login(path, _auth, body):
        calls.append(path)
        return {"AccessToken": "test", "User": {"Name": "test", "Policy": {"IsAdministrator": True}}}

    monkeypatch.setattr(episodes.getpass, "getpass", lambda _: "test")
    monkeypatch.setattr(episodes, "request", login)
    target = tmp_path / "session.json"
    with pytest.raises(ValueError):
        episodes.provision(target, "test")
    assert not target.exists()
    assert calls == ["/Users/AuthenticateByName", "/Sessions/Logout"]


def test_saved_session_has_no_password(tmp_path, monkeypatch):
    def login(path, _auth, body):
        assert path == "/Users/AuthenticateByName"
        assert body["Pw"] == "private-password"
        return {"AccessToken": "example", "User": {"Name": "viewer", "Id": "u", "Policy": {"IsAdministrator": False}}}

    monkeypatch.setattr(episodes.getpass, "getpass", lambda _: "private-password")
    monkeypatch.setattr(episodes, "request", login)
    monkeypatch.setattr(episodes, "read_episodes", lambda _: [item(1)])
    target = tmp_path / "session.json"
    assert episodes.provision(target, "viewer") == 1
    saved = target.read_text()
    assert "private-password" not in saved and "example" in saved
    with pytest.raises(ValueError):
        episodes.provision(target, "viewer")
    assert target.read_text() == saved
