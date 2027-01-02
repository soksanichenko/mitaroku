"""Every static file a page references must be in the built manifest."""

import pytest
from django.core.management import call_command
from django.test import override_settings

pytestmark = [pytest.mark.manifest, pytest.mark.django_db]

MANIFEST_STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'
    },
}
PAGES = ['/', '/settings/', '/settings/import/', '/settings/export/', '/sources/']


def test_every_static_reference_is_in_the_manifest(
    tmp_path, client, alice, portal_headers
):
    with override_settings(STATIC_ROOT=tmp_path, STORAGES=MANIFEST_STORAGES):
        call_command('collectstatic', interactive=False, verbosity=0)
        assert (tmp_path / 'staticfiles.json').exists()
        for page in PAGES:
            # A reference missing from the manifest raises ValueError.
            response = client.get(page, follow=True, **portal_headers)
            assert response.status_code == 200, page
