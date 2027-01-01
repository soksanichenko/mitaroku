from urllib.parse import urlsplit

import pytest
from django.contrib.auth import get_user_model

User = get_user_model()
pytestmark = pytest.mark.django_db


def test_profile_language_is_active_for_the_request(client, portal_headers):
    client.get('/library/', **portal_headers)
    profile = User.objects.get(discord_id='1001').profile
    profile.interface_language = 'ru'
    profile.save()
    response = client.get('/library/', **portal_headers)
    assert response.wsgi_request.LANGUAGE_CODE == 'ru'
    assert response['Content-Language'] == 'ru'


def test_set_language_saves_profile_and_cookie(client, portal_headers):
    client.get('/library/', **portal_headers)
    response = client.post(
        '/language/', {'language': 'ru', 'next': '/upcoming/'}, **portal_headers
    )
    assert response.status_code == 302
    assert response['Location'] == '/upcoming/'
    assert response.cookies['django_language'].value == 'ru'
    assert User.objects.get(discord_id='1001').profile.interface_language == 'ru'


def test_set_language_ignores_unknown_language(client, portal_headers):
    client.get('/library/', **portal_headers)
    response = client.post('/language/', {'language': 'xx'}, **portal_headers)
    assert User.objects.get(discord_id='1001').profile.interface_language == 'en'
    assert 'django_language' not in response.cookies


def test_set_language_rejects_open_redirect(client, portal_headers):
    client.get('/library/', **portal_headers)
    response = client.post(
        '/language/',
        {'language': 'ru', 'next': 'https://evil.example/'},
        **portal_headers,
    )
    assert response['Location'] == '/'


@pytest.mark.parametrize(
    'target',
    [
        '//evil.example/',
        '/\\evil.example/',
        'javascript:alert(1)',
        'https:evil.example',
    ],
)
def test_set_language_rejects_other_redirect_tricks(client, portal_headers, target):
    client.get('/library/', **portal_headers)
    response = client.post(
        '/language/', {'language': 'ru', 'next': target}, **portal_headers
    )
    location = urlsplit(response['Location'])
    # Whatever is left stays on this site: a path, no host, no scheme.
    assert not location.scheme and not location.netloc
    assert not response['Location'].startswith('//')


def test_set_language_requires_post(client, portal_headers):
    assert client.get('/language/', **portal_headers).status_code == 405


@pytest.fixture
def fill_jobs(monkeypatch):
    """Record the users whose translation fill is queued by the switch."""
    queued = []
    monkeypatch.setattr('accounts.views.enqueue_fill_language', queued.append)
    return queued


def test_the_header_switch_sets_the_metadata_language_too(
    client, portal_headers, fill_jobs
):
    client.get('/library/', **portal_headers)
    client.post('/language/', {'language': 'ru'}, **portal_headers)
    profile = User.objects.get(discord_id='1001').profile
    assert (profile.interface_language, profile.metadata_language) == ('ru', 'ru')
    client.post('/language/', {'language': 'en'}, **portal_headers)
    profile.refresh_from_db()
    assert (profile.interface_language, profile.metadata_language) == ('en', 'en')


def test_the_fill_is_queued_only_when_the_metadata_language_changed(
    client, portal_headers, fill_jobs
):
    client.get('/library/', **portal_headers)
    client.post('/language/', {'language': 'ru'}, **portal_headers)
    assert [user.discord_id for user in fill_jobs] == ['1001']
    client.post('/language/', {'language': 'ru'}, **portal_headers)  # no change
    assert len(fill_jobs) == 1
    profile = User.objects.get(discord_id='1001').profile
    profile.interface_language = 'en'  # a split choice made in Settings
    profile.save()
    client.post('/language/', {'language': 'ru'}, **portal_headers)
    assert len(fill_jobs) == 1  # the metadata language was already ru


def test_an_unknown_language_changes_nothing(client, portal_headers, fill_jobs):
    client.get('/library/', **portal_headers)
    client.post('/language/', {'language': 'xx'}, **portal_headers)
    profile = User.objects.get(discord_id='1001').profile
    assert (profile.interface_language, profile.metadata_language) == ('en', 'en')
    assert fill_jobs == []


def test_a_queue_failure_does_not_fail_the_switch(client, portal_headers, monkeypatch):
    client.get('/library/', **portal_headers)

    def down(user):
        raise ConnectionError('redis is down')

    monkeypatch.setattr('accounts.views.enqueue_fill_language', down)
    response = client.post('/language/', {'language': 'ru'}, **portal_headers)
    assert response.status_code == 302
    profile = User.objects.get(discord_id='1001').profile
    assert (profile.interface_language, profile.metadata_language) == ('ru', 'ru')


def test_a_signed_out_visitor_only_gets_the_cookie(client, settings, fill_jobs):
    settings.AUTH_MODE = 'local'
    response = client.post('/language/', {'language': 'ru'})
    assert response.status_code == 302
    assert response.cookies['django_language'].value == 'ru'
    assert fill_jobs == []
