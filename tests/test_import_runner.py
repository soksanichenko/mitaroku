from datetime import timedelta

import pytest
from catalog.models import Title
from catalog.sync.common import Clients
from django.utils import timezone
from fakes import FakeAniList
from import_helpers import csv_bytes, row
from imports import limits, report
from imports.models import ImportJob
from imports.runner import (
    ImportBusy,
    ImportLimit,
    ProviderNotConfigured,
    UploadTooLarge,
    run_chunk,
    start_import,
)
from imports.tasks import cleanup_imports, run_import_task
from imports.yamtrack import FormatError
from providers.models import AnimeMapping
from redis.exceptions import RedisError
from tracking.models import LibraryEntry, WatchEvent

pytestmark = pytest.mark.django_db

MOVIE_DAY_1 = '2020-05-01T20:00:00Z'
MOVIE_DAY_2 = '2021-06-02T20:00:00Z'


def file_rows() -> list[dict[str, str]]:
    """A movie, a show, an anime and two rows of kinds that are not tracked."""
    return [
        row(
            media_id='603',
            media_type='movie',
            title='The Matrix',
            status='Completed',
            score='8.0',
        ),
        row(
            media_id='603', media_type='movie', title='The Matrix', end_date=MOVIE_DAY_1
        ),
        row(
            media_id='603', media_type='movie', title='The Matrix', end_date=MOVIE_DAY_2
        ),
        row(
            media_id='1396',
            media_type='tv',
            title='Show',
            status='In progress',
            score='9.0',
        ),
        row(
            media_id='1396',
            media_type='episode',
            title='Show',
            season_number='1',
            episode_number='1',
            end_date='2024-01-05',
        ),
        row(
            media_id='1396',
            media_type='episode',
            title='Show',
            season_number='1',
            episode_number='2',
            end_date='2024-01-06',
        ),
        row(
            media_id='1071',
            source='mal',
            media_type='anime',
            title='Anime',
            status='Completed',
            score='7.0',
            progress='3',
            end_date='2024-02-01',
        ),
        row(source='igdb', media_id='7', media_type='game', title='Zelda'),
        row(source='mal', media_id='9', media_type='animeseries', title='Naruto'),
    ]


@pytest.fixture
def file_bytes() -> bytes:
    return csv_bytes(*file_rows())


@pytest.fixture
def mapped_anime(db):
    AnimeMapping.objects.create(anilist_id=70, mal_id=1070)
    AnimeMapping.objects.create(anilist_id=71, mal_id=1071)


def run(user, data, capture_on_commit, overwrite=False) -> ImportJob:
    """Start an import and let the queue run it to its end."""
    with capture_on_commit():
        job = start_import(user, data, overwrite=overwrite)
    return ImportJob.objects.for_user(user).get(pk=job.pk)


def library(user) -> dict[str, tuple[str, int, int]]:
    """Return ``{original_title: (status, score, events)}`` of the user's library."""
    return {
        entry.title.original_title: (
            entry.status,
            entry.score,
            WatchEvent.objects.for_user(user).filter(title=entry.title).count(),
        )
        for entry in LibraryEntry.objects.for_user(user).select_related('title')
    }


def test_import_runs_end_to_end(
    alice, fake_clients, mapped_anime, file_bytes, capture_on_commit
):
    job = run(alice, file_bytes, capture_on_commit)

    assert job.state == 'done'
    assert job.payload is None
    assert job.finished_at is not None and job.started_at is not None
    assert (job.phase, job.total, job.stop_reason) == ('write', 3, '')
    entries = library(alice)
    assert len(entries) == 3
    by_kind = {
        entry.title.kind: entry
        for entry in LibraryEntry.objects.for_user(alice).select_related('title')
    }
    assert (by_kind['movie'].status, by_kind['movie'].score) == ('completed', 8)
    assert (by_kind['tv'].status, by_kind['tv'].score) == ('watching', 9)
    # Completed in the file, but not every episode is watched: the rule wins.
    assert (by_kind['anime'].status, by_kind['anime'].score) == ('watching', 7)
    events = {
        kind: WatchEvent.objects.for_user(alice).filter(title=entry.title).count()
        for kind, entry in by_kind.items()
    }
    assert events['movie'] == 2
    assert events['tv'] == 2
    assert job.counts == {
        'rows': 9,
        'entries': 3,
        'titles_created': 3,
        'entries_added': 3,
        'entries_kept': 0,
        'entries_overwritten': 0,
        'viewings_added': sum(events.values()),
        'viewings_existing': 0,
    }
    assert job.report['lists']['skipped_type'] == [
        {'name': 'Zelda', 'reason': 'game'},
        {'name': 'Naruto', 'reason': 'animeseries'},
    ]


def test_second_run_changes_nothing(
    alice, fake_clients, mapped_anime, file_bytes, capture_on_commit
):
    first = run(alice, file_bytes, capture_on_commit)
    before = (
        LibraryEntry.objects.for_user(alice).count(),
        WatchEvent.objects.for_user(alice).count(),
        Title.objects.count(),
    )

    second = run(alice, file_bytes, capture_on_commit)

    assert second.state == 'done'
    after = (
        LibraryEntry.objects.for_user(alice).count(),
        WatchEvent.objects.for_user(alice).count(),
        Title.objects.count(),
    )
    assert after == before
    assert second.counts['viewings_added'] == 0
    assert second.counts['viewings_existing'] == first.counts['viewings_added']
    assert second.counts['entries_added'] == 0
    assert second.counts['entries_kept'] == 3
    assert second.counts['titles_created'] == 0


def test_chunks_resume(
    alice, bob, fake_clients, mapped_anime, file_bytes, capture_on_commit, monkeypatch
):
    whole = run(alice, file_bytes, capture_on_commit)
    chunks = []
    original = run_chunk

    def counting(job, now):
        chunks.append((job.phase, job.cursor))
        return original(job, now)

    monkeypatch.setattr('imports.runner.run_chunk', counting)
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 1)

    resumed = run(bob, file_bytes, capture_on_commit)

    # Three entries resolve, then three titles are written, one per chunk.
    assert chunks == [
        ('resolve', 0),
        ('resolve', 1),
        ('resolve', 2),
        ('write', 0),
        ('write', 1),
        ('write', 2),
    ]
    assert resumed.state == 'done' and resumed.payload is None
    assert library(bob) == library(alice)
    assert resumed.counts['viewings_added'] == whole.counts['viewings_added']
    assert resumed.counts['entries_added'] == 3
    assert resumed.report['lists'] == whole.report['lists']


def test_provider_outage_stops_the_job(
    alice, synced_movie, failing_clients, capture_on_commit, monkeypatch
):
    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 2)
    data = csv_bytes(
        *(
            row(
                media_id=str(number),
                media_type='movie',
                title=f'Movie {number}',
                status='Completed',
            )
            for number in (603, 604, 605, 606)
        )
    )

    job = run(alice, data, capture_on_commit)

    assert job.state == 'stopped'
    assert job.stop_reason == 'provider'
    assert job.payload is None and job.finished_at is not None
    # The resolved titles are remembered: the one that needed no provider is
    # resolved, the two that failed are listed, and the one after them was never
    # tried. Nothing is written to the library.
    assert job.resolved == {
        'tmdb_movie:603': synced_movie.pk,
        'tmdb_movie:604': 'provider',
        'tmdb_movie:605': 'provider',
    }
    assert [item['reason'] for item in job.report['lists']['failed']] == [
        'provider',
        'provider',
    ]
    assert Title.objects.count() == 1


def test_a_provider_failure_between_chunks_still_counts(
    alice, synced_movie, failing_clients, capture_on_commit, monkeypatch
):
    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 2)
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 1)
    data = csv_bytes(
        *(
            row(media_id=str(number), media_type='movie', title=f'Movie {number}')
            for number in (604, 605, 606)
        )
    )

    job = run(alice, data, capture_on_commit)

    assert (job.state, job.stop_reason) == ('stopped', 'provider')
    assert list(job.resolved) == ['tmdb_movie:604', 'tmdb_movie:605']


def test_unmatched_and_ambiguous_do_not_trip_the_breaker(
    alice, fake_clients, capture_on_commit, monkeypatch
):
    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 1)
    # No MAL bridge: both are unmatched, which is not a provider failure.
    data = csv_bytes(
        row(media_id='1', source='mal', media_type='anime', title='One'),
        row(media_id='2', source='mal', media_type='anime', title='Two'),
        row(media_id='603', media_type='movie', title='The Matrix', status='Completed'),
    )

    job = run(alice, data, capture_on_commit)

    assert job.state == 'done'
    assert [item['name'] for item in job.report['lists']['unmatched']] == [
        'One',
        'Two',
    ]
    assert LibraryEntry.objects.for_user(alice).count() == 1


def test_one_bad_title_does_not_stop_the_rest(
    alice, fake_clients, mapped_anime, file_bytes, capture_on_commit, monkeypatch
):
    from imports import runner

    original = runner.write_title
    calls = []

    def flaky(user, title, plan, **kwargs):
        calls.append(title.pk)
        if len(calls) == 1:
            raise RuntimeError('boom')
        return original(user, title, plan, **kwargs)

    monkeypatch.setattr(runner, 'write_title', flaky)

    job = run(alice, file_bytes, capture_on_commit)

    assert job.state == 'done'
    assert job.report['lists']['failed'] == [{'name': 'The Matrix', 'reason': 'error'}]
    assert LibraryEntry.objects.for_user(alice).count() == 2
    assert not LibraryEntry.objects.for_user(alice).filter(title__kind='movie').exists()
    assert job.counts['entries_added'] == 2


def test_one_unexpected_resolve_error_does_not_kill_the_import(
    alice,
    fake_clients,
    mapped_anime,
    file_bytes,
    capture_on_commit,
    monkeypatch,
    caplog,
):
    from imports import runner

    original = runner.resolve

    def odd(entry, clients, language):
        if entry.key.external_id == '603':
            raise KeyError('Secret Title')
        return original(entry, clients, language)

    monkeypatch.setattr(runner, 'resolve', odd)

    job = run(alice, file_bytes, capture_on_commit)

    assert job.state == 'done'
    assert job.report['lists']['failed'] == [{'name': 'The Matrix', 'reason': 'error'}]
    assert job.resolved['tmdb_movie:603'] == 'error'
    assert LibraryEntry.objects.for_user(alice).count() == 2
    assert not LibraryEntry.objects.for_user(alice).filter(title__kind='movie').exists()
    # Neither the log line nor its traceback may carry the title.
    assert 'The Matrix' not in caplog.text
    assert job.report.get('streak', 0) == 0


def test_resolve_errors_do_not_count_toward_the_breaker(
    alice, fake_clients, capture_on_commit, monkeypatch
):
    from imports import runner

    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 1)

    def odd(entry, clients, language):
        raise KeyError('boom')

    monkeypatch.setattr(runner, 'resolve', odd)
    data = csv_bytes(
        row(media_id='603', media_type='movie', title='One'),
        row(media_id='604', media_type='movie', title='Two'),
    )

    job = run(alice, data, capture_on_commit)

    assert (job.state, job.stop_reason) == ('done', '')
    assert [item['name'] for item in job.report['lists']['failed']] == ['One', 'Two']


def undated_movie() -> bytes:
    return csv_bytes(
        row(
            media_id='603',
            media_type='movie',
            title='The Matrix',
            status='Completed',
            progressed_at='2024-03-01T10:00:00Z',
        )
    )


def test_an_undated_completed_movie_is_dated_by_the_import_moment_once(
    alice, fake_clients, capture_on_commit
):
    first = run(alice, undated_movie(), capture_on_commit)
    second = run(alice, undated_movie(), capture_on_commit)

    [event] = WatchEvent.objects.for_user(alice)
    assert event.watched_at.isoformat() == '2024-03-01T10:00:00+00:00'
    assert first.report['lists']['import_dated'] == [
        {'name': 'The Matrix', 'reason': 'import_dated'}
    ]
    assert (second.counts['viewings_added'], second.counts['viewings_existing']) == (
        0,
        1,
    )
    assert 'import_dated' not in second.report.get('lists', {})


def test_an_undated_completed_movie_adds_no_rewatch(
    alice, fake_clients, capture_on_commit
):
    planned = csv_bytes(
        row(media_id='603', media_type='movie', title='The Matrix', status='Planning')
    )
    run(alice, planned, capture_on_commit)
    matrix = Title.objects.get(original_title='The Matrix (original)')
    WatchEvent.objects.create(
        user=alice, title=matrix, watched_at=timezone.now() - timedelta(days=400)
    )

    job = run(alice, undated_movie(), capture_on_commit)

    assert WatchEvent.objects.for_user(alice).filter(title=matrix).count() == 1
    assert (job.counts['viewings_added'], job.counts['viewings_existing']) == (0, 1)
    assert 'import_dated' not in job.report.get('lists', {})


def test_a_nul_character_in_a_title_does_not_break_the_import(
    alice, fake_clients, capture_on_commit
):
    data = csv_bytes(
        row(media_type='movie', title='The\x00 Matrix', media_id='603'),
        row(source='igdb', media_id='7', media_type='game', title='Ze\x00lda'),
        row(media_type='movie', title='Nameless\x00', media_id='0'),
    )

    job = run(alice, data, capture_on_commit)

    assert job.state == 'done'
    assert job.report['lists']['skipped_type'] == [{'name': 'Zelda', 'reason': 'game'}]
    assert LibraryEntry.objects.for_user(alice).count() == 1


def test_a_crash_logs_the_error_type_and_not_its_message(
    alice, fake_clients, file_bytes, capture_on_commit, monkeypatch, caplog
):
    monkeypatch.setattr('imports.runner.run_import_task', lambda job_id: None)
    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=False)

    def boom(rows):
        raise RuntimeError('Secret Title')

    monkeypatch.setattr('imports.runner.build_entries', boom)

    with pytest.raises(RuntimeError):
        run_import_task.call_local(job.pk)

    assert 'RuntimeError' in caplog.text
    assert 'Secret Title' not in caplog.text


def test_a_zero_padded_tmdb_show_id_writes_its_episodes(
    alice, fake_clients, capture_on_commit
):
    data = csv_bytes(
        row(
            media_id='01396',
            media_type='episode',
            title='Show',
            season_number='1',
            episode_number='1',
            end_date='2024-01-05',
        )
    )

    job = run(alice, data, capture_on_commit)

    assert job.counts['viewings_added'] == 1
    assert 'incomplete' not in job.report.get('lists', {})


def test_the_report_lists_what_was_lossy(alice, fake_clients, capture_on_commit):
    long_note = 'x' * 6000
    data = csv_bytes(
        # Completed with no date: dated by the import moment.
        row(
            media_id='603',
            media_type='movie',
            title='The Matrix',
            status='Completed',
            notes=long_note,
            progressed_at='2024-03-01T10:00:00Z',
        ),
        row(
            media_id='1396',
            media_type='episode',
            title='Show',
            season_number='1',
            episode_number='1',
            end_date='not a date',
        ),
    )

    job = run(alice, data, capture_on_commit)

    lists = job.report['lists']
    assert lists['import_dated'] == [{'name': 'The Matrix', 'reason': 'import_dated'}]
    assert lists['notes_cut'] == [{'name': 'The Matrix', 'reason': 'note_cut'}]
    assert lists['unreadable_dates'] == [{'name': 'Show', 'reason': 'bad_date'}]


def test_start_import_creates_and_queues_the_job(
    alice, fake_clients, file_bytes, capture_on_commit, monkeypatch
):
    queued = []
    monkeypatch.setattr('imports.runner.run_import_task', queued.append)

    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=True)
        assert queued == []

    assert queued == [job.pk]
    stored = ImportJob.objects.for_user(alice).get(pk=job.pk)
    assert bytes(stored.payload) == file_bytes
    assert (stored.state, stored.total, stored.overwrite) == ('queued', 3, True)
    assert stored.counts['rows'] == 9 and stored.counts['entries'] == 3
    assert [item['name'] for item in stored.report['lists']['skipped_type']] == [
        'Zelda',
        'Naruto',
    ]


def test_a_queue_that_is_down_fails_the_job(
    alice, fake_clients, file_bytes, capture_on_commit, monkeypatch
):
    def down(job_id):
        raise RedisError('down')

    monkeypatch.setattr('imports.runner.run_import_task', down)

    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=False)

    assert (job.state, job.stop_reason, job.payload) == ('failed', 'unavailable', None)
    stored = ImportJob.objects.for_user(alice).get(pk=job.pk)
    assert (stored.state, stored.stop_reason, stored.payload) == (
        'failed',
        'unavailable',
        None,
    )
    # A failed job no longer blocks the next one.
    with capture_on_commit():
        start_import(alice, file_bytes, overwrite=False)


@pytest.mark.parametrize('state', ['queued', 'running'])
def test_a_running_import_blocks_the_next(alice, fake_clients, file_bytes, state):
    ImportJob.objects.create(user=alice, state=state)

    with pytest.raises(ImportBusy):
        start_import(alice, file_bytes, overwrite=False)


def test_the_daily_limit(alice, bob, fake_clients, file_bytes, monkeypatch):
    monkeypatch.setattr(limits, 'MAX_JOBS_PER_DAY', 2)
    old = ImportJob.objects.create(user=alice, state='done')
    ImportJob.objects.for_user(alice).filter(pk=old.pk).update(
        created_at=timezone.now() - timedelta(hours=25)
    )
    ImportJob.objects.create(user=alice, state='done')
    ImportJob.objects.create(user=bob, state='done')
    ImportJob.objects.create(user=bob, state='failed')
    # Two in the last 24 hours for bob, one for alice (the old one does not count).
    start_import(alice, file_bytes, overwrite=False)

    with pytest.raises(ImportLimit):
        start_import(bob, file_bytes, overwrite=False)


def test_an_oversized_upload_is_refused(alice, fake_clients, file_bytes, monkeypatch):
    monkeypatch.setattr(limits, 'MAX_UPLOAD_BYTES', 10)

    with pytest.raises(UploadTooLarge):
        start_import(alice, file_bytes, overwrite=False)
    assert not ImportJob.objects.for_user(alice).exists()


def test_a_bad_file_creates_no_job(alice, fake_clients):
    with pytest.raises(FormatError):
        start_import(alice, b'not,a,yamtrack\nfile', overwrite=False)
    assert not ImportJob.objects.for_user(alice).exists()


def test_no_tmdb_token_refuses_up_front(alice, file_bytes, monkeypatch):
    monkeypatch.setattr(
        'imports.runner.default_clients', lambda: Clients(None, FakeAniList())
    )

    with pytest.raises(ProviderNotConfigured):
        start_import(alice, file_bytes, overwrite=False)
    assert not ImportJob.objects.for_user(alice).exists()


def test_cleanup_closes_stale_jobs_and_expires_old_ones(alice, bob):
    now = timezone.now()
    stale = ImportJob.objects.create(user=alice, state='running', payload=b'x')
    queued = ImportJob.objects.create(user=bob, state='queued', payload=b'x')
    fresh = ImportJob.objects.create(user=alice, state='running', payload=b'x')
    old_done = ImportJob.objects.create(user=alice, state='done')
    recent_done = ImportJob.objects.create(user=alice, state='done')
    old_failed = ImportJob.objects.create(user=bob, state='failed')
    for job, created in ((stale, limits.STALE_AFTER), (queued, limits.STALE_AFTER)):
        ImportJob.objects.for_user(job.user).filter(pk=job.pk).update(
            touched_at=now - created - timedelta(minutes=1)
        )
    for job, age in (
        (old_done, limits.RETENTION),
        (old_failed, limits.RETENTION),
        (recent_done, timedelta(days=1)),
    ):
        ImportJob.objects.for_user(job.user).filter(pk=job.pk).update(
            finished_at=now - age - timedelta(minutes=1)
        )

    assert cleanup_imports.call_local() == 4

    closed = ImportJob.objects.for_user(alice).get(pk=stale.pk)
    assert (closed.state, closed.stop_reason, closed.payload) == (
        'failed',
        'stale',
        None,
    )
    assert closed.finished_at is not None
    other = ImportJob.objects.for_user(bob).get(pk=queued.pk)
    assert (other.state, other.stop_reason, other.payload) == ('failed', 'stale', None)
    assert ImportJob.objects.for_user(alice).get(pk=fresh.pk).state == 'running'
    assert ImportJob.objects.for_user(alice).filter(pk=recent_done.pk).exists()
    assert not ImportJob.objects.for_user(alice).filter(pk=old_done.pk).exists()
    assert not ImportJob.objects.for_user(bob).filter(pk=old_failed.pk).exists()


def test_a_job_that_was_closed_meanwhile_is_not_resurrected(
    alice, fake_clients, file_bytes, capture_on_commit, monkeypatch
):
    from imports import runner

    original = runner.resolve

    def closing(entry, clients, language):
        ImportJob.objects.for_user(alice).update(state='failed', stop_reason='stale')
        return original(entry, clients, language)

    monkeypatch.setattr(runner, 'resolve', closing)

    job = run(alice, file_bytes, capture_on_commit)

    assert (job.state, job.stop_reason) == ('failed', 'stale')
    assert not LibraryEntry.objects.for_user(alice).exists()


def test_the_task_skips_a_missing_or_finished_job(alice):
    done = ImportJob.objects.create(user=alice, state='done')

    assert run_import_task.call_local(999999) == 'skipped'
    assert run_import_task.call_local(done.pk) == 'skipped'


def test_the_task_reports_how_it_ended(
    alice, fake_clients, mapped_anime, file_bytes, capture_on_commit, monkeypatch
):
    queued = []
    monkeypatch.setattr('imports.runner.run_import_task', queued.append)
    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=False)
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 100)

    assert run_import_task.call_local(job.pk) == 'done'


def test_crash_marks_failed_and_clears_payload(
    alice, fake_clients, file_bytes, capture_on_commit, monkeypatch
):
    queued = []
    monkeypatch.setattr('imports.runner.run_import_task', queued.append)
    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=False)

    def boom(rows):
        raise RuntimeError('boom')

    monkeypatch.setattr('imports.runner.build_entries', boom)

    with pytest.raises(RuntimeError):
        run_import_task.call_local(job.pk)

    crashed = ImportJob.objects.for_user(alice).get(pk=job.pk)
    assert (crashed.state, crashed.stop_reason, crashed.payload) == (
        'failed',
        'error',
        None,
    )
    assert crashed.finished_at is not None


def test_run_chunk_marks_the_job_running(alice, fake_clients, file_bytes, monkeypatch):
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 1)
    job = ImportJob.objects.create(user=alice, payload=file_bytes, total=3)

    run_chunk(job, timezone.now())

    stored = ImportJob.objects.for_user(alice).get(pk=job.pk)
    assert stored.state == 'running' and stored.started_at is not None
    assert (stored.phase, stored.cursor) == ('resolve', 1)
    assert stored.payload is not None


def test_jobs_of_other_users_are_untouched(
    alice, bob, fake_clients, mapped_anime, file_bytes, capture_on_commit
):
    movie = Title.objects.create(kind='movie', original_title='Bob movie')
    LibraryEntry.objects.create(user=bob, title=movie, status='planned', score=3)
    bob_job = ImportJob.objects.create(user=bob, state='done')

    run(alice, file_bytes, capture_on_commit)

    assert library(bob) == {'Bob movie': ('planned', 3, 0)}
    assert not WatchEvent.objects.for_user(bob).exists()
    assert list(ImportJob.objects.for_user(bob)) == [bob_job]


def test_report_add_caps_the_lists(monkeypatch):
    monkeypatch.setattr(limits, 'REPORT_LIST_CAP', 2)
    data: dict = {}

    for name in 'abcd':
        report.add(data, 'unmatched', name, 'unmatched')

    assert data == {
        'lists': {
            'unmatched': [
                {'name': 'a', 'reason': 'unmatched'},
                {'name': 'b', 'reason': 'unmatched'},
            ]
        },
        'more': {'unmatched': 2},
    }


def test_report_add_cuts_long_text():
    data: dict = {}

    report.add(data, 'unmatched', 'n' * 5000, 'r' * 5000)

    [item] = data['lists']['unmatched']
    assert (len(item['name']), len(item['reason'])) == (200, 200)
    assert item['name'] == 'n' * 200


def test_report_bump_counts():
    counts: dict = {}
    report.bump(counts, 'rows')
    report.bump(counts, 'rows', 4)
    assert counts == {'rows': 5}


def test_the_task_queues_the_next_chunk_while_work_is_left(
    alice, fake_clients, mapped_anime, file_bytes, capture_on_commit, monkeypatch
):
    monkeypatch.setattr('imports.runner.run_import_task', lambda job_id: None)
    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=False)
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 1)

    # Immediate mode runs the queued chunks at once, so the job is over afterwards.
    assert run_import_task.call_local(job.pk) == 'more'
    assert ImportJob.objects.for_user(alice).get(pk=job.pk).state == 'done'


def test_the_task_returns_stopped_and_failed(
    alice, synced_movie, failing_clients, monkeypatch
):
    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 1)
    data = csv_bytes(row(media_id='604', media_type='movie', title='Movie'))
    job = ImportJob.objects.create(user=alice, payload=data, total=1)
    assert run_import_task.call_local(job.pk) == 'stopped'

    def down(job_id):
        raise RedisError('down')

    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 5)
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 1)
    monkeypatch.setattr('imports.tasks.run_import_task', down, raising=False)
    two = csv_bytes(
        row(media_id='604', media_type='movie', title='A'),
        row(media_id='605', media_type='movie', title='B'),
    )
    again = ImportJob.objects.create(user=alice, payload=two, total=2)
    assert run_import_task.call_local(again.pk) == 'failed'
    closed = ImportJob.objects.for_user(alice).get(pk=again.pk)
    assert (closed.state, closed.stop_reason, closed.payload) == (
        'failed',
        'unavailable',
        None,
    )


def test_unknown_ids_do_not_trip_the_breaker(
    alice, fake_clients, capture_on_commit, monkeypatch
):
    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 2)
    # TMDB answers "no such id" for the first three: the provider is not down.
    data = csv_bytes(
        row(media_id='901', media_type='movie', title='Dead one'),
        row(media_id='902', media_type='movie', title='Dead two'),
        row(media_id='903', media_type='tv', title='Dead three'),
        row(media_id='603', media_type='movie', title='The Matrix', status='Completed'),
    )

    job = run(alice, data, capture_on_commit)

    assert (job.state, job.stop_reason) == ('done', '')
    assert library(alice) == {'The Matrix (original)': ('completed', 0, 0)}
    assert job.report['lists']['unmatched'] == [
        {'name': 'Dead one', 'reason': 'unmatched'},
        {'name': 'Dead two', 'reason': 'unmatched'},
        {'name': 'Dead three', 'reason': 'unmatched'},
    ]
    assert 'failed' not in job.report['lists']
    assert Title.objects.count() == 1


def test_a_dead_job_does_not_block_the_next_import(
    alice, fake_clients, file_bytes, capture_on_commit
):
    dead = ImportJob.objects.create(user=alice, state='running', payload=b'x')
    ImportJob.objects.for_user(alice).filter(pk=dead.pk).update(
        touched_at=timezone.now() - timedelta(hours=3)
    )

    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=False)

    closed = ImportJob.objects.for_user(alice).get(pk=dead.pk)
    assert (closed.state, closed.stop_reason, closed.payload) == (
        'failed',
        'stale',
        None,
    )
    assert closed.finished_at is not None
    assert ImportJob.objects.for_user(alice).get(pk=job.pk).state == 'done'


def test_a_job_touched_recently_still_blocks(alice, fake_clients, file_bytes):
    busy = ImportJob.objects.create(user=alice, state='queued', payload=b'x')
    ImportJob.objects.for_user(alice).filter(pk=busy.pk).update(
        touched_at=timezone.now() - timedelta(hours=1)
    )

    with pytest.raises(ImportBusy):
        start_import(alice, file_bytes, overwrite=False)
    kept = ImportJob.objects.for_user(alice).get(pk=busy.pk)
    assert (kept.state, bytes(kept.payload)) == ('queued', b'x')


def test_a_long_import_whose_chunks_keep_arriving_is_never_stale(
    alice, bob, fake_clients, file_bytes, monkeypatch
):
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 1)
    job = ImportJob.objects.create(user=alice, payload=file_bytes, total=3)
    old = timezone.now() - timedelta(hours=1)
    # Created long ago, but the last chunk saved it a moment ago.
    ImportJob.objects.for_user(alice).filter(pk=job.pk).update(
        created_at=timezone.now() - timedelta(hours=5), touched_at=old
    )
    job = ImportJob.objects.for_user(alice).get(pk=job.pk)

    run_chunk(job, timezone.now())

    stored = ImportJob.objects.for_user(alice).get(pk=job.pk)
    assert stored.touched_at > old + timedelta(minutes=30)
    ImportJob.objects.for_user(alice).filter(pk=job.pk).update(
        touched_at=timezone.now() - timedelta(minutes=5)
    )
    assert cleanup_imports.call_local() == 0
    assert ImportJob.objects.for_user(alice).get(pk=job.pk).state == 'running'


def test_a_rerun_after_a_worker_died_mid_write_gives_the_clean_result(
    alice, bob, fake_clients, mapped_anime, file_bytes, capture_on_commit, monkeypatch
):
    clean = run(bob, file_bytes, capture_on_commit)
    monkeypatch.setattr(limits, 'CHUNK_TITLES', 1)
    monkeypatch.setattr('imports.runner.run_import_task', lambda job_id: None)
    with capture_on_commit():
        dead = start_import(alice, file_bytes, overwrite=False)
    # Three titles to resolve, then two of the three written before the worker dies.
    for _ in range(5):
        job = ImportJob.objects.for_user(alice).select_related('user').get(pk=dead.pk)
        run_chunk(job, timezone.now())
    midway = ImportJob.objects.for_user(alice).get(pk=dead.pk)
    assert (midway.state, midway.phase, midway.cursor) == ('running', 'write', 2)
    assert LibraryEntry.objects.for_user(alice).count() == 2
    written = WatchEvent.objects.for_user(alice).count()
    assert 0 < written < WatchEvent.objects.for_user(bob).count()

    ImportJob.objects.for_user(alice).filter(pk=dead.pk).update(
        touched_at=timezone.now() - timedelta(hours=3)
    )
    assert cleanup_imports.call_local() == 1

    closed = ImportJob.objects.for_user(alice).get(pk=dead.pk)
    assert (closed.state, closed.stop_reason, closed.payload) == (
        'failed',
        'stale',
        None,
    )
    # The partial result is still there, and nothing else has changed.
    assert LibraryEntry.objects.for_user(alice).count() == 2
    assert WatchEvent.objects.for_user(alice).count() == written

    monkeypatch.setattr('imports.runner.run_import_task', run_import_task)
    rerun = run(alice, file_bytes, capture_on_commit)

    assert rerun.state == 'done'
    assert library(alice) == library(bob)
    assert WatchEvent.objects.for_user(alice).count() == (
        WatchEvent.objects.for_user(bob).count()
    )
    assert (rerun.counts['entries_added'], rerun.counts['entries_kept']) == (1, 2)
    assert rerun.counts['viewings_existing'] == written
    assert rerun.counts['viewings_added'] == clean.counts['viewings_added'] - written


def test_a_finished_import_queues_the_language_fill(
    alice, fake_clients, file_bytes, capture_on_commit, monkeypatch
):
    monkeypatch.setattr('imports.runner.run_import_task', lambda job_id: None)
    with capture_on_commit():
        job = start_import(alice, file_bytes, overwrite=False)
    filled = []
    monkeypatch.setattr('imports.tasks.enqueue_fill_language', filled.append)
    assert run_import_task.call_local(job.pk) == 'done'
    assert filled == [alice]


def test_a_stopped_import_queues_it_too_and_a_failed_one_does_not(
    alice, synced_movie, failing_clients, monkeypatch
):
    filled = []
    monkeypatch.setattr('imports.tasks.enqueue_fill_language', filled.append)
    monkeypatch.setattr(limits, 'MAX_CONSECUTIVE_FAILURES', 1)
    data = csv_bytes(row(media_id='604', media_type='movie', title='Movie'))
    job = ImportJob.objects.create(user=alice, payload=data, total=1)
    assert run_import_task.call_local(job.pk) == 'stopped'
    assert filled == [alice]

    def boom(rows):
        raise RuntimeError('boom')

    monkeypatch.setattr('imports.runner.build_entries', boom)
    crashed = ImportJob.objects.create(user=alice, payload=data, total=1)
    with pytest.raises(RuntimeError):
        run_import_task.call_local(crashed.pk)
    assert filled == [alice]
