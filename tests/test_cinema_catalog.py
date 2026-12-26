"""Контракт чтения Seerr и карточки Slack без настоящих учётных записей."""

import json
import os
from unittest.mock import Mock

import pytest
from cinema.cards import catalog_page, info, section
from cinema.config import load_account
from cinema.database import Draft
from cinema.seerr import BASE, DENIED, INVALID, LIMITED, UNAVAILABLE, Catalog, CatalogError, ranked

ACCOUNT = {"email": "bot@example.invalid", "password": "test-only"}
ME = {"id": 7, "permissions": 0, "email": ACCOUNT["email"]}
MOVIE = {
    "mediaType": "movie",
    "id": 42,
    "title": "Дюна",
    "originalTitle": "Dune",
    "releaseDate": "2021-01-01",
    "voteCount": 20,
    "voteAverage": 7.82,
    "genreIds": [1],
    "posterPath": "/movie.jpg",
    "mediaInfo": {"status": 5},
}
TV = {"mediaType": "tv", "id": 42, "name": "Дюна", "firstAirDate": "2000-01-01", "mediaInfo": {"status": 4}}


def response(data, status=200):
    result = Mock(status_code=status)
    result.json.return_value = data
    return result


def client(*responses):
    return Catalog(ACCOUNT, Mock(side_effect=[response({}), response(ME), *responses]))


def test_account(tmp_path):
    assert load_account(tmp_path) is None
    path = tmp_path / "seerr.json"
    path.write_text(json.dumps(ACCOUNT))
    path.chmod(0o600)
    assert load_account(tmp_path) == ACCOUNT
    if os.name == "posix":
        path.chmod(0o644)
        with pytest.raises(ValueError):
            load_account(tmp_path)


@pytest.mark.parametrize(
    "value", [{}, ACCOUNT | {"password": ""}, ACCOUNT | {"email": "a"}, ACCOUNT | {"apiKey": "bad"}]
)
def test_invalid_account(tmp_path, value):
    path = tmp_path / "seerr.json"
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    with pytest.raises(ValueError):
        load_account(tmp_path)


@pytest.mark.parametrize(
    "me", [ME | {"id": 1}, ME | {"permissions": 2}, ME | {"permissions": 32}, ME | {"email": "other"}, {}]
)
def test_no_privileged_session(me):
    api = Catalog(ACCOUNT, Mock(side_effect=[response({}), response(me)]))
    with pytest.raises(CatalogError, match=DENIED):
        api.search(Draft(title="test"), 5)
    assert not api.ready and api.request.call_count == 2


@pytest.mark.parametrize(
    ("title", "encoded"),
    [
        ("The Batman", "The%20Batman"),
        ("Tom & Jerry", "Tom%20%26%20Jerry"),
        ("C++", "C%2B%2B"),
        ("100%", "100%25"),
        ("Дюна", "%D0%94%D1%8E%D0%BD%D0%B0"),
    ],
)
def test_query_encoding(title, encoded):
    api = client(response({"results": []}))
    assert api.search(Draft(title=title), 5) == []
    assert api.request.call_args.args == ("GET", BASE + "search?query=" + encoded + "&page=1&language=ru-RU")


def test_year_fallback_and_genres():
    api = client(
        response({"results": [TV]}),
        response({"results": [TV, MOVIE]}),
        response([{"id": 1, "name": "Фантастика"}]),
        response({"results": [MOVIE]}),
    )
    for _ in range(2):
        result = api.search(Draft("movie", "Dune", 2021), 5)
        assert len(result) == 1 and result[0]["genres"] == [{"name": "Фантастика"}]
    calls = api.request.call_args_list
    assert "Dune%20year%3A2021" in calls[2].args[1] and "Dune&page" in calls[3].args[1]
    assert [c.args[0] for c in calls] == ["POST", "GET", "GET", "GET", "GET", "GET"]
    assert calls[0].args[1] == BASE + "auth/local" and calls[0].kwargs == {"json": ACCOUNT}
    assert all(not call.kwargs for call in calls[1:])


def test_ranking():
    rows = [
        None,
        {},
        MOVIE | {"mediaType": "person"},
        MOVIE | {"mediaType": "collection"},
        MOVIE | {"id": 8, "title": "Луна", "originalTitle": "Moon", "popularity": 500},
        MOVIE | {"id": 9, "title": "Дюна 2", "originalTitle": "Dune II"},
        MOVIE,
        TV,
        MOVIE,
        MOVIE | {"id": 99, "title": "Планета", "originalTitle": "Дюна"},
    ]
    assert [r["id"] for r in ranked(rows, Draft(title="дюна"), 5)] == [42, 42, 99, 9, 8]
    assert ranked(rows, Draft("tv", "Дюна", 2000), 5) == [TV]
    assert ranked(rows, Draft("movie", "Дюна", 2000), 5) == []
    assert len(ranked(rows, Draft(title="дюна"), 3)) == 3


@pytest.mark.parametrize("code", [401, 403])
def test_reauth_once(code):
    api = client(response({}, code), response({}), response(ME), response({"results": []}))
    assert api.search(Draft(title="test"), 5) == []
    assert [c.args[0] for c in api.request.call_args_list].count("POST") == 2


@pytest.mark.parametrize(
    ("failure", "expected", "count"),
    [
        (OSError(), UNAVAILABLE, 4),
        (response({}, 503), UNAVAILABLE, 4),
        (response({}, 403), DENIED, 4),
        (response({}, 429), LIMITED, 3),
        (response({}, 302), INVALID, 3),
        (response({}, 400), INVALID, 3),
        (response({"results": None}), INVALID, 3),
    ],
)
def test_errors(failure, expected, count):
    api = client(failure, failure)
    with pytest.raises(CatalogError, match=expected):
        api.search(Draft(title="test"), 5)
    if expected == LIMITED:
        with pytest.raises(CatalogError, match=LIMITED):
            api.search(Draft(title="other"), 5)
    assert api.request.call_count == count


@pytest.mark.parametrize(
    "path", [None, "https://example.com/1.jpg", "/test.jpg?q", "/../test.jpg", "//localhost/foo.png"]
)
def test_no_arbitrary_images(path):
    assert "accessory" not in section(MOVIE | {"posterPath": path}, False)


def test_detail():
    api = client(response(MOVIE | {"runtime": 155, "overview": "Описание"}))
    page = catalog_page(api, Draft(title="Dune"), "r", ("movie", "42"), 5, False)
    assert "155 мин" in page["text"] and "7,8" in page["text"]
    assert "Описание" in str(page["blocks"]) and "К результатам" in str(page["blocks"])
    assert "https://image.tmdb.org/t/p/w342/movie.jpg" in str(page)
    assert "🟢 Доступно" in page["text"]
    assert api.request.call_args.args == ("GET", BASE + "movie/42?language=ru-RU")


def test_tv_seasons():
    text = info(
        TV
        | {
            "seasons": [
                {"seasonNumber": 0, "episodeCount": 2},
                {"seasonNumber": 1, "episodeCount": 13},
                {"seasonNumber": 2, "episodeCount": 14},
            ]
        },
        True,
    )
    assert "Сезонов — 2" in text and "Серий — 27" in text and "Частично" in text


def test_missing_fields():
    text = info(MOVIE | {"voteCount": 0, "genres": None, "mediaInfo": {"status4k": 5}}, False)
    assert "⭐" not in text and "не подтверждено" in text


@pytest.mark.parametrize(("kind", "ident"), [("movie", "-1"), ("movie", "../"), ("user", "1"), ("tv", "42")])
def test_no_unexpected_details(kind, ident):
    api = client(response(TV | {"id": 66}))
    with pytest.raises(CatalogError):
        api.detail(kind, ident)
    assert api.request.call_count == (3 if kind == "tv" else 0)


def test_empty_not_error():
    empty = catalog_page(client(response({"results": []})), Draft(title="A"), "x", None, 5, False)
    failure = catalog_page(client(response({}, 429)), Draft(title="A"), "x", None, 5, False)
    assert "Совпадений нет" in empty["text"] and LIMITED in failure["text"]
    assert "Совпадений нет" not in failure["text"]
