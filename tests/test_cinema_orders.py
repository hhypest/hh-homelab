"""Подтверждение заявок без доступа к домашним сервисам."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import count
from unittest.mock import Mock, call

import pytest
from cinema.config import order_user
from cinema.database import DATABASE, initialize
from cinema.dialog import handle
from cinema.orders import inspect_title, unrequested
from cinema.seerr import BASE, Catalog, CatalogError
from test_cinema_catalog import ACCOUNT, ME, MOVIE, TV, response
from test_cinema_socket import BOT, CONFIG, button_value, click, event

FILM = MOVIE | {"mediaInfo": None}
SHOW = TV | {
    "mediaInfo": None,
    "seasons": [
        {"seasonNumber": n, "airDate": "2020-01-01" if n < 4 else "2999-01-01", "episodeCount": 6} for n in range(5)
    ],
}
USER = ME | {"permissions": 160}
ROW = {"Id": "b" * 32, "ProviderIds": {"Tmdb": "7"}}
OK = {"type": "movie", "id": 8, "is4k": False, "status": 2, "media": {"tmdbId": 42}}


@pytest.fixture
def api(tmp_path):
    with closing(sqlite3.connect(tmp_path / DATABASE)) as db:
        initialize(db)
    catalog = Catalog(ACCOUNT, Mock())
    catalog.order_user = 7
    catalog.library = Mock()
    catalog.library.rows.return_value = [ROW]
    return catalog


@pytest.fixture
def dialog(api, tmp_path):
    sequence = count(1)
    api.submit = Mock(return_value="Одобрена")

    def send(item, page=None):
        n = next(sequence)
        if isinstance(item, dict):
            api.search = Mock(return_value=[item])
            api.detail = Mock(return_value=item)
            payload = event(text="Дюна") | {"event_id": f"Ev{n}"}
        else:
            key = "cinema_" + item
            payload = click(key, button_value(page, key), f"1700000000.{n:06}")
        sent = Mock()
        handle(payload, CONFIG, BOT, tmp_path, sent, catalog=api)
        sent.assert_called_once()
        return sent.call_args.kwargs

    return send


def test_movie_atomic_confirmation(api, dialog, tmp_path):
    page = dialog("order", dialog(FILM))
    assert "TMDB 42" in page["text"]
    api.submit.assert_not_called()
    with closing(sqlite3.connect(tmp_path / DATABASE)) as db:
        initialize(db)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: dialog("confirm", page), range(2)))
    assert sum("Одобрена" in m["text"] for m in results) == 1
    assert "заблокирован" in dialog("confirm", dialog("order", dialog(FILM)))["text"]
    api.submit.assert_called_once_with("movie", 42, [])
    assert api.library.rows.call_args_list.count(call("Movie", fresh=True)) >= 4


@pytest.mark.parametrize("reason", ["cancel", "back", "expired", "changed", "present", "offline", "new", "pending"])
def test_late_click(api, dialog, tmp_path, reason):
    page = dialog("order", dialog(FILM))
    if reason in ("cancel", "back"):
        dialog(reason, page)
    elif reason == "new":
        dialog(SHOW)
    elif reason == "expired":
        with closing(sqlite3.connect(tmp_path / DATABASE)) as db, db:
            db.execute("UPDATE checkout SET expires=1")
    elif reason == "changed":
        api.detail.return_value = FILM | {"title": "Другая версия"}
    elif reason == "pending":
        api.detail.return_value = FILM | {"mediaInfo": {"status": 2}}
    elif reason == "present":
        api.library.rows.return_value = [ROW | {"ProviderIds": {"Tmdb": "42"}}]
    else:
        api.library.rows.side_effect = TimeoutError
    dialog("confirm", page)
    api.submit.assert_not_called()


def test_cancel_while_rechecking(api, dialog):
    page = dialog("order", dialog(FILM))

    def cancel(*args):
        dialog("cancel", page)
        return FILM

    api.detail.side_effect = cancel
    dialog("confirm", page)
    api.submit.assert_not_called()


def test_no_cross_channel_or_home(api, dialog, tmp_path):
    page = dialog("order", dialog(FILM))
    token = button_value(page, "cinema_confirm")
    for op in ("home", "channel", "user"):
        payload = click("cinema_confirm", token, home=op == "home")
        if op == "channel":
            payload["channel"]["id"] = payload["container"]["channel_id"] = "D111111111"
        if op == "user":
            payload["user"]["id"] = "U111111111"
        handle(payload, CONFIG, BOT, tmp_path, Mock(), publish=Mock(), catalog=api)
    api.submit.assert_not_called()


def test_choose_edit_and_submit(api, dialog):
    page = dialog("choose", dialog(SHOW))
    assert "сезоны — 1" in page["text"]
    empty = dialog("pick_0", page)
    assert "пока нет" in empty["text"]
    assert "cinema_review" not in str(empty)
    all_page = dialog("all", empty)
    assert "1, 2, 3" in all_page["text"] and "3, 4" not in all_page["text"]
    review = dialog("review", all_page)
    changed = dialog("edit", review)
    dialog("confirm", review)
    first = dialog("first", changed)
    selected = dialog("pick_2", first)
    api.submit.assert_not_called()
    dialog("confirm", dialog("review", selected))
    api.submit.assert_called_once_with("tv", 42, [1, 3])


def test_partial_pending_and_specials(api):
    api.detail = Mock(return_value=SHOW | {"mediaInfo": {"status": 4, "seasons": [{"seasonNumber": 2, "status": 4}]}})
    api.library.rows.side_effect = [
        [ROW | {"ProviderIds": {"Tmdb": "42"}}],
        [{"IndexNumber": 1, "IndexNumberEnd": None, "ParentIndexNumber": 1, "local": True}],
    ]
    assert inspect_title(api, "tv", 42)["options"] == [3]
    assert unrequested({"status": 3, "requests": [{"status": 2, "seasons": [{"seasonNumber": 3}]}]}, "tv") == {3}


@pytest.mark.parametrize(
    "media", [{"status": s} for s in (True, 2, 3, 4, 5, 6, 9)] + [{"status": 1, "requests": [{"status": 1}]}]
)
def test_movie_conflict(media):
    with pytest.raises(CatalogError):
        unrequested(media, "movie")


@pytest.mark.parametrize(
    "item",
    [
        MOVIE,
        FILM | {"id": 2},
        FILM | {"releaseDate": "2999-01-01"},
        SHOW | {"seasons": []},
        SHOW | {"seasons": SHOW["seasons"] * 2},
    ],
)
def test_ineligible(item, api):
    api.detail = Mock(return_value=item)
    with pytest.raises((CatalogError, ValueError)):
        inspect_title(api, item["mediaType"], 42)


@pytest.mark.parametrize("uid", [None, True, 0, 1, "7"])
def test_opt_in(tmp_path, uid):
    path = tmp_path / "requests.json"
    assert order_user(tmp_path) is None
    path.write_text(json.dumps({"user_id": uid}))
    path.chmod(0o600)
    with pytest.raises(ValueError):
        order_user(tmp_path)
    path.write_text('{"user_id":7}')
    assert order_user(tmp_path) == 7


@pytest.mark.parametrize("item", [MOVIE, FILM | {"mediaInfo": {"status": 3}}])
def test_hidden(item, dialog, api):
    assert "cinema_order" not in str(dialog(item))
    api.order_user = None
    assert "cinema_order" not in str(dialog(FILM))


@pytest.mark.parametrize("member", [ME, USER | {"id": 8}, USER | {"permissions": 161}, USER | {"email": "other"}])
def test_permissions(api, member):
    api.request.return_value = response(member)
    with pytest.raises(CatalogError):
        api.submit("movie", 42, [])
    api.request.assert_called_once_with("GET", BASE + "auth/me")


@pytest.mark.parametrize(
    "result",
    [
        TimeoutError(),
        response({}, 500),
        response({}, 401),
        response({}, 409),
        response({}, 429),
        response({}, 202),
        response(OK | {"is4k": True}, 201),
        response(OK | {"media": {"tmdbId": 2}}, 201),
        response({}, 201),
    ],
)
def test_only_one_post(api, result):
    api.request.side_effect = [response(USER), result]
    assert "одобрена" not in api.submit("movie", 42, [])
    assert api.request.call_args_list == [
        call("GET", BASE + "auth/me"),
        call("POST", BASE + "request", json={"mediaType": "movie", "mediaId": 42, "is4k": False}),
    ]


@pytest.mark.parametrize("kind,seasons", [("tv", []), ("tv", [1, 1]), ("tv", [0]), ("movie", [1]), ("tv", [True])])
def test_bad_seasons(api, kind, seasons):
    with pytest.raises(CatalogError):
        api.submit(kind, 42, seasons)
    api.request.assert_not_called()


@pytest.mark.parametrize("kind,seasons", [("tv", [2, 3]), ("movie", [])])
def test_approved(api, kind, seasons):
    api.request.side_effect = [
        response(USER),
        response(OK | {"type": kind, "seasons": [{"seasonNumber": n} for n in seasons]}, 201),
    ]
    assert "№8 в Seerr · одобрена" in api.submit(kind, 42, seasons)
    payload = {"mediaType": kind, "mediaId": 42, "is4k": False}
    if seasons:
        payload["seasons"] = seasons
    api.request.assert_called_with("POST", BASE + "request", json=payload)


@pytest.mark.parametrize("date_value", ["", None])
def test_empty_season_date_checks_episodes_twice(date_value, api, dialog):
    seasons = [{"seasonNumber": n, "episodeCount": 1, "airDate": date_value} for n in (1, 2)]
    api.get = Mock(
        side_effect=[
            {
                "episodes": [
                    {
                        "episodeNumber": 1,
                        "seasonNumber": sn,
                        "showId": 42,
                        "airDate": "2020-05-01" if sn == 1 else "2999-05-01",
                    }
                ]
            }
            for sn in (1, 2, 1, 2)
        ]
    )
    page = dialog("choose", dialog(SHOW | {"seasons": seasons}))
    assert "сезоны — 1" in page["text"] and "cinema_pick_1" not in str(page)
    dialog("confirm", dialog("review", page))
    api.submit.assert_called_once_with("tv", 42, [1])
    assert api.get.call_count == 4


@pytest.mark.parametrize("change", [{"airDate": ""}, {"seasonNumber": 2}, {"showId": 1}])
def test_unreliable_episode_dates(change, api, dialog):
    api.get = Mock(
        return_value={"episodes": [{"episodeNumber": 1, "seasonNumber": 1, "airDate": "2008-01-20"} | change]}
    )
    show = SHOW | {"seasons": [{"seasonNumber": 1, "episodeCount": 1, "airDate": ""}]}
    page = dialog("choose", dialog(show))
    assert "Не удалось сверить" in page["text"]
    api.submit.assert_not_called()
