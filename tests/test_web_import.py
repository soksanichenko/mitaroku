import re
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from import_helpers import csv_bytes, row
from imports import limits
from imports.models import ImportJob

pytestmark = pytest.mark.django_db

PAGE = '/settings/import/'
START = '/settings/import/start/'
GOOD = csv_bytes(
    row(media_id='603', media_type='movie', title='The Matrix', status='Completed')
)


def upload(name: str = 'yamtrack.csv', data: bytes = GOOD, **extra) -> dict:
    """Build the POST data of the import form."""
    return {'file': SimpleUploadedFile(name, data, 'text/csv'), **extra}


@pytest.fixture
def queued(monkeypatch) -> list[int]:
    """Replace the Huey task, so nothing touches the queue; collect its calls."""
    calls: list[int] = []
    monkeypatch.setattr('imports.runner.run_import_task', calls.append)
    return calls


def fragment_url(job: ImportJob) -> str:
    """Return the URL of the fragment of ``job``."""
    return f'{PAGE}{job.pk}/'


def job_of(user, **fields) -> ImportJob:
    """Create a job of ``user`` with the given fields."""
    return ImportJob.objects.create(user=user, **fields)


def test_requires_login(client):
    assert client.get(PAGE).status_code == 401
    assert client.post(START, upload()).status_code == 401
    assert client.get(f'{PAGE}1/').status_code == 401


def test_page_renders_form_and_history(client, portal_headers, alice, bob):
    old = job_of(alice, state='done')
    ImportJob.objects.for_user(alice).filter(pk=old.pk).update(
        created_at=timezone.now() - limits.RETENTION - timedelta(hours=1)
    )
    job_of(alice, state='failed', stop_reason='provider')
    newest = job_of(alice, state='done', total=4, counts={'entries_added': 4})
    other = job_of(bob, state='running')

    response = client.get(PAGE, **portal_headers)

    assert response.status_code == 200
    html = response.content.decode()
    form = re.search(
        r'<form[^>]*action="/settings/import/start/"[^>]*>.*?</form>', html, re.DOTALL
    ).group()
    assert 'method="post"' in form
    assert 'enctype="multipart/form-data"' in form
    assert 'csrfmiddlewaretoken' in form
    assert 'type="file"' in form and 'name="file"' in form and '.csv' in form
    assert 'name="overwrite"' in form
    # Two jobs of the last 7 days, newest first; the newest carries its fragment.
    assert f'id="import-job-{newest.pk}"' in html
    assert html.count('class="mt-imp-past"') == 1
    assert f'id="import-job-{old.pk}"' not in html
    # The one earlier job is listed by its state; another user's running job is
    # not there, and nothing on the page polls.
    past = re.search(r'<li class="mt-imp-past">(.*?)</li>', html, re.DOTALL).group(1)
    assert 'Failed' in past
    assert f'id="import-job-{other.pk}"' not in html
    assert 'Importing' not in html
    assert 'hx-trigger' not in html


def test_page_renders_the_first_visit(client, portal_headers, alice):
    html = client.get(PAGE, **portal_headers).content.decode()
    assert 'name="file"' in html
    assert 'import-job' not in html


def test_start_accepts_a_good_file(
    client, portal_headers, alice, queued, capture_on_commit, fake_clients
):
    with capture_on_commit():
        response = client.post(START, upload(overwrite='on'), **portal_headers)

    assert response.status_code == 302
    assert response['Location'] == PAGE
    job = ImportJob.objects.for_user(alice).get()
    assert (job.state, job.overwrite, job.total) == ('queued', True, 1)
    assert queued == [job.pk]


def test_start_without_overwrite_keeps_existing_entries(
    client, portal_headers, alice, queued, capture_on_commit, fake_clients
):
    with capture_on_commit():
        client.post(START, upload(), **portal_headers)
    assert ImportJob.objects.for_user(alice).get().overwrite is False


@pytest.mark.parametrize(
    ('data', 'message'),
    [
        ({}, 'Choose a file'),
        (upload('yamtrack.txt'), 'must be a .csv'),
        (upload(data=b''), 'is empty'),
        (upload(data=b'a,b\n1,2\n'), 'media_id'),
    ],
    ids=['no file', 'not csv', 'empty', 'not yamtrack'],
)
def test_start_rejects(
    client, portal_headers, alice, queued, fake_clients, data, message
):
    response = client.post(START, data, **portal_headers)

    assert response.status_code == 400
    assert message in response.content.decode()
    assert not ImportJob.objects.for_user(alice).exists()
    assert queued == []


def test_start_rejects_a_second_import(
    client, portal_headers, alice, queued, fake_clients
):
    job_of(alice, state='queued')

    response = client.post(START, upload(), **portal_headers)

    assert response.status_code == 400
    assert 'already' in response.content.decode()
    assert ImportJob.objects.for_user(alice).count() == 1
    assert queued == []


def test_start_rejects_too_many_imports(
    client, portal_headers, alice, queued, fake_clients, monkeypatch
):
    monkeypatch.setattr(limits, 'MAX_JOBS_PER_DAY', 1)
    job_of(alice, state='done')

    response = client.post(START, upload(), **portal_headers)

    assert response.status_code == 400
    assert 'too many' in response.content.decode().lower()
    assert ImportJob.objects.for_user(alice).count() == 1


def test_start_rejects_a_file_over_the_cap(
    client, portal_headers, alice, queued, fake_clients, monkeypatch
):
    monkeypatch.setattr(limits, 'MAX_UPLOAD_BYTES', 10)

    response = client.post(START, upload(), **portal_headers)

    assert response.status_code == 400
    assert 'too large' in response.content.decode()
    assert not ImportJob.objects.for_user(alice).exists()


def test_start_says_when_tmdb_is_not_configured(
    client, portal_headers, alice, queued, monkeypatch
):
    from catalog.sync.common import Clients

    monkeypatch.setattr(
        'imports.runner.default_clients', lambda: Clients(tmdb=None, anilist=None)
    )

    response = client.post(START, upload(), **portal_headers)

    assert response.status_code == 400
    assert 'TMDB key' in response.content.decode()
    assert not ImportJob.objects.for_user(alice).exists()


def test_a_rejected_page_is_russian_for_a_russian_user(client, portal_headers, alice):
    alice.profile.interface_language = 'ru'
    alice.profile.save()

    response = client.post(START, {}, **portal_headers)

    assert response.status_code == 400
    assert 'Выберите файл' in response.content.decode()


def test_job_fragment_polls_only_while_running(client, portal_headers, alice):
    running = job_of(alice, state='running', phase='resolve', cursor=2, total=5)
    writing = job_of(alice, state='running', phase='write', cursor=3, total=5)
    queued_job = job_of(alice, state='queued', total=5)
    progress = {
        running: 'Looking up titles: 2 of 5',
        writing: 'Writing your library: 3 done',
        queued_job: 'The import is in the queue',
    }

    for job, text in progress.items():
        html = client.get(fragment_url(job), **portal_headers).content.decode()
        assert 'hx-trigger="every 3s"' in html
        assert f'hx-get="{fragment_url(job)}"' in html
        assert 'hx-swap="outerHTML"' in html
        assert text in html

    for state in ('done', 'stopped', 'failed'):
        job = job_of(
            alice, state=state, stop_reason='provider' if state == 'stopped' else ''
        )
        html = client.get(fragment_url(job), **portal_headers).content.decode()
        assert 'hx-trigger' not in html
        assert 'hx-get' not in html


def test_a_finished_job_shows_the_report_escaped(client, portal_headers, alice):
    job = job_of(
        alice,
        state='done',
        total=2,
        counts={'rows': 9, 'entries': 2, 'entries_added': 1, 'viewings_added': 3},
        report={
            'lists': {
                'unmatched': [{'name': '<b>x</b>', 'reason': 'unmatched'}],
                'skipped_type': [{'name': 'Zelda', 'reason': '<i>game</i>'}],
            },
            'more': {'unmatched': 7},
            'streak': 3,
        },
    )

    html = client.get(fragment_url(job), **portal_headers).content.decode()

    assert '&lt;b&gt;x&lt;/b&gt;' in html
    assert '<b>x</b>' not in html
    assert '&lt;i&gt;game&lt;/i&gt;' in html
    assert '<i>game</i>' not in html
    assert 'Zelda' in html
    assert '7' in html and 'more' in html
    assert 'streak' not in html


def test_a_stopped_job_says_why(client, portal_headers, alice):
    job = job_of(alice, state='stopped', stop_reason='provider')
    html = client.get(fragment_url(job), **portal_headers).content.decode()
    assert 'stopped answering' in html
    # A stopped job has written nothing, and the page must not say it kept work.
    assert 'Nothing was added to your library yet' in html
    assert 'running the import again is faster' in html
    assert 'is kept' not in html


def test_a_stopped_job_says_why_in_russian(client, portal_headers, alice):
    alice.profile.interface_language = 'ru'
    alice.profile.save()
    job = job_of(alice, state='stopped', stop_reason='provider')

    html = client.get(fragment_url(job), **portal_headers).content.decode()

    assert 'В вашу библиотеку пока ничего не добавлено' in html
    assert 'Уже сделанное сохранено' not in html


def test_other_users_job_is_404(client, portal_headers, alice, bob):
    job = job_of(bob, state='done')
    assert client.get(fragment_url(job), **portal_headers).status_code == 404
    assert client.get(f'{PAGE}999999/', **portal_headers).status_code == 404


def test_the_poll_and_the_page_do_not_load_the_payload(client, portal_headers, alice):
    job = job_of(alice, state='running', payload=b'x' * 100)
    for url in (fragment_url(job), PAGE):
        with CaptureQueriesContext(connection) as queries:
            assert client.get(url, **portal_headers).status_code == 200
        reads = [q['sql'] for q in queries if 'FROM "imports_importjob"' in q['sql']]
        assert reads
        assert not any('"payload"' in sql or '"resolved"' in sql for sql in reads)


def test_settings_page_links_to_import_and_export(client, portal_headers, alice):
    html = client.get('/settings/', **portal_headers).content.decode()
    assert 'aria-labelledby="set-data"' in html
    assert 'href="/settings/import/"' in html
    assert 'href="/settings/export/"' in html
    assert 'later plan' not in html


def test_start_is_csrf_protected(portal_headers, alice, queued, fake_clients):
    strict = Client(enforce_csrf_checks=True)
    assert strict.post(START, upload(), **portal_headers).status_code == 403
    assert not ImportJob.objects.for_user(alice).exists()
    assert queued == []


def test_other_methods_are_refused(client, portal_headers, alice):
    assert client.get(START, **portal_headers).status_code == 405
    assert client.post(PAGE, **portal_headers).status_code == 405
    job = job_of(alice, state='done')
    assert client.post(fragment_url(job), **portal_headers).status_code == 405
