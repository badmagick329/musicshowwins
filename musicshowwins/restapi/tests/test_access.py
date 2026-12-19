import pytest

from restapi.tests.client import CatalogueClient


def test_api_excludes_all_crawlers_and_explicitly_opts_out_of_training(client):
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert response["Content-Type"] == "text/plain"
    assert set(response.content.decode().strip().split("\n\n")) == {
        f"User-agent: {token}\nDisallow: /"
        for token in ("*", "Applebot-Extended", "__usage_ai-training")
    }


@pytest.mark.parametrize(
    "path",
    [
        "v1/shows",
        "v1/artists/",
        "v1/artists/alpha",
        "v1/artists/3",
        "v1/songs",
        "v1/songs/1",
        "v1/wins/?page=1",
        "v1/episodes",
        "v1/leaderboards/artists",
        "v1/leaderboards/songs/",
        "v1/sitemap",
        "schema/?format=json",
        "docs/",
    ],
)
@pytest.mark.parametrize("key", [None, "wrong", "sécret"])
def test_denied_before_catalogue_or_budget_queries(client, path, key):
    # No database fixture. Even a budget reservation would fail this test.
    response = client.get(
        "/api/" + path,
        HTTP_X_KPOPWINS_PUBLIC_READ="1",
        HTTP_X_FORWARDED_FOR="127.0.0.1",
        HTTP_ACCEPT="text/html",
        **({"HTTP_X_KPOPWINS_INTERNAL_KEY": key} if key else {}),
    )
    assert response.status_code == 403
    assert response.json() == {"detail": "Forbidden."}
    assert "no-store" in response["Cache-Control"]


@pytest.mark.django_db
def test_only_direct_local_debug_can_read_without_key(client, settings):
    path = "/api/v1/shows"
    settings.INTERNAL_API_SECRET = ""
    assert client.get(path).status_code == 403
    settings.DEBUG = True
    assert client.get(path).status_code == 200
    assert client.get(path, REMOTE_ADDR="::1").status_code == 200
    assert client.get(path, REMOTE_ADDR="203.0.113.3").status_code == 403
    assert client.get(path, HTTP_X_FORWARDED_FOR="127.0.0.1").status_code == 403
    settings.INTERNAL_API_SECRET = "test-internal"
    assert client.get(path).status_code == 200
    assert client.get(path, HTTP_X_KPOPWINS_INTERNAL_KEY="wrong").status_code == 403
    assert "no-store" in CatalogueClient().get(path)["Cache-Control"]


@pytest.mark.parametrize(
    "method", ["head", "post", "put", "patch", "delete", "options"]
)
def test_key_only_allows_get(method):
    assert getattr(CatalogueClient(), method)("/api/v1/wins").status_code == 405


@pytest.mark.parametrize("path", ["/", "/artists", "/artists/1", "/wins", "/about"])
def test_temporary_archive_is_local_only(client, settings, path):
    assert client.get(path).status_code == 404
    settings.DEBUG = True
    assert client.get(path, REMOTE_ADDR="203.0.113.3").status_code == 404
