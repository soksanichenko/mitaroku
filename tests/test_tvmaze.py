from datetime import date

import httpx
import pytest
from providers.clients import get_tvmaze
from providers.http import ProviderError, ProviderHttp
from providers.tvmaze import TvmazeClient

SHOW_ID = 78665


def episode(season, number, airdate):
    return {'season': season, 'number': number, 'airdate': airdate}


def client_with(provider_http, episodes, *, known=True):
    """Return a client over a fake TVmaze and the list of requests it received."""
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        if request.url.path == '/lookup/shows':
            if not known:
                return httpx.Response(404)
            return httpx.Response(200, json={'id': SHOW_ID, 'name': 'Show'})
        if request.url.path == f'/shows/{SHOW_ID}/episodes':
            return httpx.Response(200, json=episodes)
        return httpx.Response(404)

    return TvmazeClient(provider_http(handler, name='tvmaze')), seen


def test_episode_dates_map_season_and_number_to_the_air_date(provider_http):
    client, _ = client_with(
        provider_http,
        [episode(2, 1, '2026-10-30'), episode(2, 2, '2026-11-06')],
    )
    assert client.episode_dates('tt33043892') == {
        (2, 1): date(2026, 10, 30),
        (2, 2): date(2026, 11, 6),
    }


def test_the_lookup_is_by_imdb_id(provider_http):
    client, seen = client_with(provider_http, [episode(1, 1, '2025-07-11')])
    client.episode_dates('tt33043892')
    lookup = next(r for r in seen if r.url.path == '/lookup/shows')
    assert lookup.url.params['imdb'] == 'tt33043892'


def test_an_unknown_show_gives_none_and_no_episode_request(provider_http):
    client, seen = client_with(provider_http, [], known=False)
    assert client.episode_dates('tt0000001') is None
    assert [r.url.path for r in seen] == ['/lookup/shows']


def test_specials_and_unscheduled_episodes_are_skipped(provider_http):
    client, _ = client_with(
        provider_http,
        [
            {'season': 1, 'number': None, 'airdate': '2026-01-01'},
            episode(1, 2, ''),
            episode(1, 3, None),
            {'season': 1, 'number': 4},
            episode(1, 5, 'not-a-date'),
            episode(1, 6, '2026-02-01'),
        ],
    )
    assert client.episode_dates('tt1') == {(1, 6): date(2026, 2, 1)}


def test_a_server_error_raises_provider_error(provider_http):
    client = TvmazeClient(
        provider_http(lambda request: httpx.Response(503), name='tvmaze')
    )
    with pytest.raises(ProviderError):
        client.episode_dates('tt1')


def test_get_tvmaze_follows_redirects():
    # The lookup endpoint answers with a redirect to the show, and ProviderHttp
    # treats any non-error status as a JSON body, so the client must follow it.
    client = get_tvmaze()
    assert isinstance(client, TvmazeClient)
    assert client._http._client.follow_redirects is True


def redirecting_client(redis_client, redis_prefix, handler):
    """Return a client whose HTTP layer follows redirects, like ``get_tvmaze``."""
    http = ProviderHttp(
        'tvmaze',
        client=httpx.Client(
            transport=httpx.MockTransport(handler), follow_redirects=True
        ),
        redis=redis_client,
        prefix=redis_prefix,
        sleep=lambda seconds: None,
    )
    return TvmazeClient(http)


def test_the_lookup_redirect_is_followed_to_the_show(redis_client, redis_prefix):
    def handler(request):
        if request.url.path == '/lookup/shows':
            return httpx.Response(301, headers={'Location': f'/shows/{SHOW_ID}'})
        if request.url.path == f'/shows/{SHOW_ID}':
            return httpx.Response(200, json={'id': SHOW_ID})
        return httpx.Response(200, json=[episode(1, 1, '2025-07-11')])

    client = redirecting_client(redis_client, redis_prefix, handler)
    assert client.episode_dates('tt1') == {(1, 1): date(2025, 7, 11)}


def test_a_redirect_loop_is_a_provider_error_not_a_crash(redis_client, redis_prefix):
    client = redirecting_client(
        redis_client,
        redis_prefix,
        lambda request: httpx.Response(301, headers={'Location': str(request.url)}),
    )
    with pytest.raises(ProviderError):
        client.episode_dates('tt1')


def test_malformed_episode_items_are_skipped(provider_http):
    client, _ = client_with(
        provider_http,
        [
            'not an object',
            {'number': 1, 'airdate': '2026-01-01'},
            episode(1, 2, '2026-01-08'),
        ],
    )
    assert client.episode_dates('tt1') == {(1, 2): date(2026, 1, 8)}


def test_an_optional_source_gets_a_short_timeout_and_few_retries():
    http = get_tvmaze()._http
    assert http._max_attempts == 2
    assert http._client.timeout.read == 10.0
