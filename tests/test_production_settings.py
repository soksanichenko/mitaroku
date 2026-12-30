"""Settings that make the app run behind the nginx proxy."""

import re

import pytest
from django.conf import settings
from django.test import Client, override_settings
from mitaroku.settings import middleware_for

ORIGIN = 'https://mitaroku.zelgray.work'
BEHIND_PROXY = {
    'HTTP_X_FORWARDED_PROTO': 'https',
    'HTTP_HOST': 'mitaroku.zelgray.work',
    'HTTP_ORIGIN': ORIGIN,
}


@pytest.mark.parametrize('mode', ['portal', 'local'])
def test_whitenoise_follows_security_middleware(mode):
    stack = middleware_for(mode)
    after = stack[stack.index('django.middleware.security.SecurityMiddleware') + 1]
    assert after == 'whitenoise.middleware.WhiteNoiseMiddleware'


def test_proxy_ssl_header_is_set():
    assert settings.SECURE_PROXY_SSL_HEADER == ('HTTP_X_FORWARDED_PROTO', 'https')


def test_static_files_use_the_manifest_storage_unless_debug():
    # conftest swaps the storage for tests, so read the module's own value.
    from mitaroku import settings as module

    expected = (
        'django.contrib.staticfiles.storage.StaticFilesStorage'
        if module.DEBUG
        else 'whitenoise.storage.CompressedManifestStaticFilesStorage'
    )
    assert module.STORAGES['staticfiles']['BACKEND'] == expected
    assert module.STORAGES['default']['BACKEND'] == (
        'django.core.files.storage.FileSystemStorage'
    )


def csrf_token(client: Client, headers: dict[str, str]) -> str:
    """Return the CSRF token that a signed-in page view embeds."""
    response = client.get('/settings/', **headers)
    assert response.status_code == 200
    found = re.search(r'"X-CSRFToken": "([^"]+)"', response.content.decode())
    assert found
    return found.group(1)


def post_email(trusted: list[str], forwarded: bool, portal_headers) -> int:
    """POST the email form of a signed-in member the way nginx would relay it."""
    headers = {**portal_headers, **BEHIND_PROXY}
    if not forwarded:
        del headers['HTTP_X_FORWARDED_PROTO']
    with override_settings(
        CSRF_TRUSTED_ORIGINS=trusted, ALLOWED_HOSTS=['mitaroku.zelgray.work']
    ):
        client = Client(enforce_csrf_checks=True)
        token = csrf_token(client, headers)
        response = client.post(
            '/settings/email/',
            {'action': 'nonsense', 'csrfmiddlewaretoken': token},
            **headers,
        )
    return response.status_code


@pytest.mark.django_db
def test_post_behind_proxy_passes_csrf_by_scheme_alone(alice, portal_headers):
    # No trusted origins: the Origin matches only because the forwarded scheme
    # (SECURE_PROXY_SSL_HEADER) and the Host make the request origin https.
    assert post_email([], True, portal_headers) != 403


@pytest.mark.django_db
def test_post_without_proxy_header_is_rejected(alice, portal_headers):
    # Differs from the test above only in the header.
    assert post_email([], False, portal_headers) == 403


@pytest.mark.django_db
def test_post_behind_proxy_passes_csrf(alice, portal_headers):
    assert post_email([ORIGIN], True, portal_headers) != 403


@pytest.mark.django_db
def test_trusted_origin_admits_the_post_without_the_header(alice, portal_headers):
    assert post_email([ORIGIN], False, portal_headers) != 403
