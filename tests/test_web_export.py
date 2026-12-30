import csv
import io
import json
import re

import pytest
from django.utils import translation
from exports import LOSSES
from test_export import movie_of, show_of

pytestmark = pytest.mark.django_db

PAGE = '/settings/export/'
DOWNLOAD = '/settings/export/download/'


def test_requires_login(client):
    assert client.get(PAGE).status_code == 401
    assert client.get(DOWNLOAD, {'format': 'json'}).status_code == 401


def test_page_lists_losses_for_both_formats(client, portal_headers, alice):
    html = client.get(PAGE, **portal_headers).content.decode()

    for sentence in (*LOSSES['json'], *LOSSES['yamtrack']):
        assert str(sentence).replace("'", '&#x27;') in html
    assert 'href="/settings/export/download/?format=json"' in html
    assert 'href="/settings/export/download/?format=yamtrack"' in html
    assert 'href="/settings/"' in html


def test_the_losses_say_what_is_really_left_out():
    json_losses = [str(sentence) for sentence in LOSSES['json']]
    csv_losses = [str(sentence) for sentence in LOSSES['yamtrack']]

    assert 'Nothing from your library is lost.' not in json_losses
    assert (
        'Viewings of titles that you removed from your library are not included.'
        in json_losses
    )
    assert (
        'Anime keep the number of watched episodes and one date per season '
        '(the latest viewing), not per-episode dates.' in csv_losses
    )
    assert 'Movies and shows that have no TMDB id are not exported.' in csv_losses
    assert not any('not their dates' in sentence for sentence in csv_losses)


def test_page_is_translated(client, portal_headers, alice):
    alice.profile.interface_language = 'ru'
    alice.profile.save()

    html = client.get(PAGE, **portal_headers).content.decode()

    assert 'Экспорт' in html
    for sentence in (*LOSSES['json'], *LOSSES['yamtrack']):
        with translation.override('ru'):
            russian = str(sentence)
        with translation.override('en'):
            assert russian != str(sentence)
        assert russian.replace("'", '&#x27;') in html


def test_download_json_headers_and_body(client, portal_headers, alice):
    movie_of(alice)

    response = client.get(DOWNLOAD, {'format': 'json'}, **portal_headers)

    assert response.status_code == 200
    assert re.fullmatch(
        r'attachment; filename="mitaroku-backup-\d{4}-\d\d-\d\d\.json"',
        response['Content-Disposition'],
    )
    assert response['Cache-Control'] == 'no-store'
    assert response['Content-Type'] == 'application/json'
    data = json.loads(response.content)
    assert data['format'] == 'mitaroku-backup'
    assert [entry['title'] for entry in data['entries']] == ['The Matrix']


def test_download_yamtrack_streams_csv(client, portal_headers, alice):
    movie_of(alice)
    show_of(alice)

    response = client.get(DOWNLOAD, {'format': 'yamtrack'}, **portal_headers)

    assert response.status_code == 200
    assert response.streaming
    assert re.fullmatch(
        r'attachment; filename="mitaroku-yamtrack-\d{4}-\d\d-\d\d\.csv"',
        response['Content-Disposition'],
    )
    assert response['Cache-Control'] == 'no-store'
    assert response['Content-Type'] == 'text/csv; charset=utf-8'
    body = b''.join(response.streaming_content).decode()
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0][:3] == ['media_id', 'source', 'media_type']
    assert {row[2] for row in rows[1:]} == {'tv', 'season', 'episode', 'movie'}


@pytest.mark.parametrize('query', [{}, {'format': 'xml'}, {'format': ''}])
def test_unknown_format_is_400(client, portal_headers, alice, query):
    assert client.get(DOWNLOAD, query, **portal_headers).status_code == 400


def test_download_only_contains_own_data(client, portal_headers, alice, bob):
    movie_of(alice)
    movie_of(bob, name='Bobs Secret Movie', tmdb=1)

    for fmt in ('json', 'yamtrack'):
        response = client.get(DOWNLOAD, {'format': fmt}, **portal_headers)
        body = (
            b''.join(response.streaming_content)
            if response.streaming
            else response.content
        ).decode()
        assert 'The Matrix' in body
        assert 'Bobs Secret Movie' not in body


def test_other_methods_are_refused(client, portal_headers, alice):
    assert (
        client.post(DOWNLOAD, {'format': 'json'}, **portal_headers).status_code == 405
    )
    assert client.post(PAGE, **portal_headers).status_code == 405
