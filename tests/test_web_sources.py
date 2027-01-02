import hashlib
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.django_db

PAGE = '/sources/'
NOTICE = (
    'This application uses TMDB and the TMDB APIs but is not endorsed, '
    'certified, or otherwise approved by TMDB.'
)
LOGO = Path(__file__).parents[1] / 'sources/web/static/web/tmdb-logo.svg'
# The SHA-256 is also part of the official file name.
LOGO_SHA256 = '8e7b30f73a4020692ccca9c88bafe5dcb6f8a62a4c6bc55cd9ba82bb2cd95f6c'
LINKS = (
    'https://www.themoviedb.org',
    'https://anilist.co',
    'https://www.tvmaze.com',
    'https://github.com/Fribb/anime-lists',
    'https://creativecommons.org/licenses/by-sa/4.0/',
)


def get_page(client, headers, path=PAGE):
    return client.get(path, **headers).content.decode()


def russian(user):
    user.profile.interface_language = 'ru'
    user.profile.save()


def test_requires_login(client):
    assert client.get(PAGE).status_code == 401


def test_the_page_carries_the_tmdb_notice_verbatim_in_both_locales(
    client, portal_headers, alice
):
    assert NOTICE in get_page(client, portal_headers)
    russian(alice)
    assert NOTICE in get_page(client, portal_headers)


def test_the_logo_is_a_local_image_with_alt_text(client, portal_headers, alice):
    # Only the page body: the account menu shows the member's Discord avatar.
    html = get_page(client, portal_headers)
    body = re.search(r'<main.*?</main>', html, re.S).group(0)
    sources = re.findall(r'<img[^>]*\ssrc="([^"]+)"', body)
    assert any(s.startswith('/static/') and 'tmdb-logo' in s for s in sources)
    assert 'alt="TMDB"' in body
    assert not [s for s in sources if s.startswith('http')]


def test_every_source_is_linked(client, portal_headers, alice):
    html = get_page(client, portal_headers)
    for link in LINKS:
        assert f'href="{link}' in html, link
    assert 'CC BY-SA' in html


def test_the_page_is_translated_to_russian(client, portal_headers, alice):
    russian(alice)
    html = get_page(client, portal_headers)
    assert re.search(r'<h1[^>]*>\s*Источники данных\s*</h1>', html)
    assert 'Назад к настройкам' in html


def test_the_logo_file_is_the_official_one_unchanged():
    assert hashlib.sha256(LOGO.read_bytes()).hexdigest() == LOGO_SHA256


def test_settings_links_to_the_page(client, portal_headers, alice):
    assert 'href="/sources/"' in get_page(client, portal_headers, '/settings/')


def test_post_is_not_allowed(client, portal_headers, alice):
    assert client.post(PAGE, **portal_headers).status_code == 405
