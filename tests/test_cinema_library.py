"""Проверка наличия без сети. Все имена, номера и сеансы вымышленные."""

import json
import os
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from cinema.availability import ABSENT, PRESENT, UNKNOWN, annotate
from cinema.cards import catalog_page
from cinema.config import load_library
from cinema.database import Draft
from cinema.enroll import enroll
from cinema.jellyfin import DENY, Library, get_json
from cinema.seerr import Catalog, CatalogError

CONFIG = {"user": "1" * 32, "device": "2" * 32, "folders": ["3" * 32, "4" * 32], "token": "t" * 32}
POLICY = dict.fromkeys(DENY, False) | {"EnabledFolders": CONFIG["folders"], "IsHidden": True}
ME = {"Id": CONFIG["user"], "Name": "hh_cinema", "Policy": POLICY}
FILM = {"mediaType": "movie", "title": "Дюна", "id": 3}
SHOW = {
    "mediaType": "tv",
    "name": "Сериал",
    "id": 3,
    "seasons": [
        {"seasonNumber": 0, "episodeCount": 8},
        {"seasonNumber": 1, "episodeCount": 2},
        {"seasonNumber": 2, "episodeCount": 1},
    ],
}
MOVIE = {
    "Type": "Movie",
    "Id": "5" * 32,
    "ProviderIds": {"Tmdb": "3", "Imdb": "tt9"},
    "LocationType": "FileSystem",
    "MediaSources": [{"Size": 1, "Path": "hidden"}],
}
SERIES = {"Type": "Series", "Id": "6" * 32, "ProviderIds": {"Tmdb": "3"}}
EP = MOVIE | {"Type": "Episode", "ParentIndexNumber": 1, "IndexNumber": 1, "SeriesId": SERIES["Id"]}
EPS = [EP, EP | {"IndexNumber": 2, "Id": "7" * 32}, EP | {"ParentIndexNumber": 2, "Id": "8" * 32}]


def page(items, offset=0, count=None):
    return {"Items": items, "StartIndex": offset, "TotalRecordCount": len(items) if count is None else count}


def season(sn):
    return {
        "episodes": [
            {"seasonNumber": sn, "episodeNumber": i, "id": i + 2000, "airDate": "2000-01-01"}
            for i in ([1, 2] if sn == 1 else [1])
        ]
    }


def catalog(movies=None, eps=None):
    def get(config, path):
        assert config == CONFIG
        if path == "/Users/Me":
            return ME
        query = parse_qs(urlsplit(path).query)
        assert query["enableUserData"] == ["false"] and query["isMissing"] == ["false"]
        kind = query["includeItemTypes"][0]
        if kind == "Episode":
            assert query["parentId"] == [SERIES["Id"]]
            return page(EPS if eps is None else eps)
        if kind == "Series":
            return page([SERIES])
        return page([MOVIE] if movies is None else movies)

    api = Catalog({}, Mock())
    api.library = Library(CONFIG, Mock(side_effect=get))
    api.get = Mock(side_effect=lambda path: season(int(path.split("?")[0].split("/")[-1])))
    return api


def status(api, item=FILM, detail=True, fresh=False):
    row = item.copy()
    annotate(api, [row], detail, fresh)
    return row["_availability"]


def test_same_title_and_internal_id():
    api = catalog()
    assert status(api) == PRESENT
    assert status(api, FILM | {"id": 4}) == ABSENT
    assert status(api, FILM | {"id": 4, "mediaInfo": {"status": 5}}) == UNKNOWN
    assert status(api, FILM | {"mediaInfo": {"jellyfinMediaId": "9" * 32}}) == UNKNOWN
    assert status(api, FILM | {"externalIds": {"imdbId": "tt8"}}) == UNKNOWN
    assert status(api, FILM | {"id": 8, "externalIds": {"imdbId": "tt9"}}) == UNKNOWN
    assert status(api, FILM | {"mediaInfo": {"tmdbId": 5}}) == UNKNOWN
    assert status(api, FILM | {"mediaInfo": {"jellyfinMediaId": MOVIE["Id"]}}) == PRESENT


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [MOVIE, MOVIE | {"Id": "8" * 32}],
        [MOVIE | {"ProviderIds": {}}],
        [MOVIE | {"LocationType": "Virtual"}],
        [MOVIE | {"IsMissing": True}],
        [MOVIE | {"MediaSources": [{"Size": 0}]}],
        [MOVIE | {"MediaSources": None}],
        [MOVIE | {"IsVirtualItem": True}],
    ],
)
def test_unknown_movie(rows):
    assert status(catalog(rows)) == UNKNOWN


def test_two_types_and_cache(monkeypatch):
    now = [10]
    monkeypatch.setattr("cinema.jellyfin.time.monotonic", lambda: now[0])
    api = catalog()
    assert status(api) == PRESENT
    assert status(api, SHOW, False).endswith("серий 3")
    assert "3/3" in status(api, SHOW)
    assert "3/3" in status(api, SHOW)
    assert api.library.get.call_count == 6 and api.get.call_count == 2
    assert "hidden" not in str(api.library.cache)
    now[0] += 61
    assert "3/3" in status(api, SHOW)
    assert api.library.get.call_count == 10 and api.get.call_count == 2
    now[0] += 900
    assert "3/3" in status(api, SHOW)
    assert api.get.call_count == 4
    assert "3/3" in status(api, SHOW, fresh=True)
    assert api.get.call_count == 6


def test_specials_double_and_duplicate():
    rows = [EP | {"IndexNumberEnd": 2}, EPS[-1], EP | {"ParentIndexNumber": 0, "Id": "9" * 32}, EP | {"Id": "0" * 32}]
    s = status(catalog(eps=rows), SHOW)
    assert "Все вышедшие" in s and "Сезон 0" not in s and "3/3" in s


def test_partial_season():
    s = status(catalog(eps=EPS[1:]), SHOW)
    assert "Частично" in s and "Сезон 1 · 1/2" in s and "2/3" in s


def test_missing_season():
    s = status(catalog(eps=EPS[:2]), SHOW)
    assert "Частично" in s and "Сезон 2 · 0/1" in s


def test_future():
    api = catalog(eps=EPS[:2])
    future = season(2)
    future["episodes"][0]["airDate"] = "2999-03-30"
    api.get.side_effect = [season(1), future]
    assert "2/2" in status(api, SHOW)


@pytest.mark.parametrize(
    "fields",
    [
        {"IndexNumberEnd": 0},
        {"ParentIndexNumber": None},
        {"IndexNumber": True},
        {"IndexNumber": 77},
        {"SeriesId": "a" * 32},
        {"IsVirtualItem": True},
        {"IndexNumberEnd": 500},
    ],
)
def test_unexpected_episode(fields):
    assert status(catalog(eps=[EP | fields]), SHOW) == UNKNOWN


@pytest.mark.parametrize(
    "fields", [{"episodeNumber": 2}, {"airDate": None}, {"airDate": "unknown"}, {"seasonNumber": 2}, {"showId": 4}]
)
def test_unexpected_season(fields):
    api = catalog()
    bad = season(1)
    bad["episodes"][0].update(fields)
    api.get.side_effect = [bad, season(2)]
    assert status(api, SHOW) == UNKNOWN


def test_paging():
    lib = Library(CONFIG, Mock(side_effect=[ME, page([MOVIE], 0, 2), page([MOVIE | {"Id": "7" * 32}], 1, 2)]))
    assert len(lib.rows("Movie")) == 2
    assert "startIndex=1" in lib.get.call_args.args[1]


@pytest.mark.parametrize(
    "last",
    [
        page([], 1, 2),
        page([MOVIE], 1, 2),
        page([MOVIE], 1, 3),
        page([SERIES], 1, 2),
        page([MOVIE | {"Id": "9" * 32}], 0, 2),
    ],
)
def test_fail_closed_pages(last):
    api = catalog()
    api.library.get.side_effect = [ME, page([MOVIE], 0, 2), last]
    assert status(api) == UNKNOWN and not api.library.cache


@pytest.mark.parametrize("key", [*DENY, "IsHidden", "EnabledFolders", "EnableContentDeletionFromFolders"])
def test_refuse_account(key):
    api = catalog()
    api.library.get.side_effect = [ME | {"Policy": POLICY | {key: key != "IsHidden"}}, page([MOVIE])]
    assert status(api) == UNKNOWN and api.library.get.call_count == 1


def test_outage_retry_and_status():
    api = catalog()
    api.detail = Mock(return_value=FILM | {"mediaInfo": {"status": 2}})
    api.library.get.side_effect = [OSError("hidden"), ME, page([MOVIE])]
    args = api, Draft(title="test"), "f" * 24, ("movie", "3"), 5, False
    bad = catalog_page(*args)
    assert UNKNOWN in bad["text"] and "Ожидает" in bad["text"] and "hidden" not in str(bad)
    assert "cinema_check" in str(bad) and "Дюна" in bad["text"]
    assert PRESENT in catalog_page(*args, fresh=True)["text"]
    api = catalog()
    api.get.side_effect = CatalogError("unavailable")
    assert status(api, SHOW) == UNKNOWN


def test_reader():
    with patch("cinema.jellyfin.http.client.HTTPConnection") as http:
        conn = http.return_value
        conn.getresponse.return_value.status = 302
        with pytest.raises(OSError):
            get_json(CONFIG, "/Users/Me")
        assert http.call_args.args == ("jellyfin", 8096)
        assert conn.request.call_args.args == ("GET", "/Users/Me")
        conn.close.assert_called_once()


def test_enroll(tmp_path):
    assert load_library(tmp_path) is None
    with patch("cinema.enroll.call", side_effect=[{"AccessToken": CONFIG["token"]}, ME]) as call:
        enroll("fake", tmp_path)
        with pytest.raises(ValueError):
            enroll("fake", tmp_path)
        assert call.call_count == 2
    assert load_library(tmp_path)["user"] == CONFIG["user"]
    path = tmp_path / "jellyfin.json"
    assert "fake" not in path.read_text()
    if os.name == "posix":
        path.chmod(0o644)
        with pytest.raises(ValueError):
            load_library(tmp_path)


def test_revoke_wrong_profile(tmp_path):
    with patch(
        "cinema.enroll.call", side_effect=[{"AccessToken": CONFIG["token"]}, ME | {"Name": "other"}, None]
    ) as call:
        with pytest.raises(ValueError):
            enroll("fake", tmp_path)
        assert call.call_args.args[0] == "/Sessions/Logout"
    assert load_library(tmp_path) is None


@pytest.mark.parametrize("data", [{"user": "other"}, {"token": "invalid\nheader"}, {"folders": []}, {"unknown": 1}])
def test_bad_file(tmp_path, data):
    path = tmp_path / "jellyfin.json"
    path.write_text(json.dumps(CONFIG | data))
    path.chmod(0o600)
    with pytest.raises(ValueError):
        load_library(tmp_path)


def test_mixed_search_unavailable():
    api = catalog()
    api.search = Mock(return_value=[FILM, FILM | {"id": 7}, SHOW])
    api.library.get.side_effect = [OSError(), ME, page([SERIES]), ME, page(EPS)]
    reply = catalog_page(api, Draft(title="test"), "a" * 24, None, 5, False)
    assert reply["text"].count(UNKNOWN) == 2 and "серий 3" in reply["text"]
    assert "cinema_retry" in str(reply) and api.library.get.call_count == 5


def test_no_stale_positive_on_failed_refresh():
    api = catalog()
    assert status(api) == PRESENT
    api.library.get.side_effect = OSError()
    assert status(api, fresh=True) == UNKNOWN
    assert status(api) == UNKNOWN


def test_season_count_changed():
    api = catalog()
    assert "3/3" in status(api, SHOW)
    changed = season(2)
    changed["episodes"].append({"seasonNumber": 2, "episodeNumber": 2, "airDate": "2001-01-01"})
    api.get.side_effect = [changed]
    updated = SHOW | {"seasons": [SHOW["seasons"][1], {"seasonNumber": 2, "episodeCount": 2}]}
    assert "3/4" in status(api, updated)
