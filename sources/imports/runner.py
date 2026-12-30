"""Run an import: start a job, then work through it in chunks.

A chunk is one call of ``run_chunk``: it rebuilds the entry plans from the
uploaded bytes, does a bounded amount of work and saves the job, so a worker that
dies loses at most one chunk. The ``resolve`` phase finds the catalog title of
every entry; the ``write`` phase then writes the library entries and watch
events, one catalog title at a time.
"""

import logging
import time
import traceback
from datetime import date, datetime, timedelta

from accounts.models import User
from catalog.models import Title
from catalog.sync.common import default_clients
from django.db import transaction
from django.utils import timezone
from notifications.moments import local_day
from redis.exceptions import RedisError

from . import limits, report, yamtrack
from .entries import EntryPlan, build_entries
from .models import ImportJob
from .resolve import Resolution, resolve
from .tasks import ACTIVE, fail_job, run_import_task
from .write import merge, write_title

logger = logging.getLogger(__name__)

# Flags of a plan and of a written title, with the report bucket and reason each
# one is listed under. A flag that is in neither table is not reported.
PLAN_FLAGS = {
    'note_cut': ('notes_cut', 'note_cut'),
    'bad_date': ('unreadable_dates', 'bad_date'),
    'bad_episode_row': ('unreadable_dates', 'bad_episode_row'),
}
WRITE_FLAGS = {
    'not_aired': ('unaired', 'not_aired'),
    'future': ('unaired', 'future'),
    'bad_date': ('unreadable_dates', 'bad_date'),
    'import_dated': ('import_dated', 'import_dated'),
    'episode_not_found': ('incomplete', 'episode_not_found'),
    'anime_season_not_found': ('incomplete', 'anime_season_not_found'),
    'incomplete': ('incomplete', 'incomplete'),
}
ENTRY_COUNTS = {
    'added': 'entries_added',
    'kept': 'entries_kept',
    'overwritten': 'entries_overwritten',
}


def _describe(error: BaseException) -> str:
    """Name an error and where it was raised, without its message.

    A message can hold what the file said (a title in a ``KeyError``, a value in
    a database error), so logs of an import carry this instead of a traceback.
    """
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return type(error).__name__
    last = frames[-1]
    return f'{type(error).__name__} at {last.filename}:{last.lineno}'


class UploadTooLarge(Exception):
    """The uploaded file is larger than ``limits.MAX_UPLOAD_BYTES``."""


class ImportBusy(Exception):
    """The user already has an import that is queued or running."""


class ImportLimit(Exception):
    """The user started ``limits.MAX_JOBS_PER_DAY`` imports in the last 24 hours."""


class ProviderNotConfigured(Exception):
    """No TMDB token is configured, so no title could be looked up."""


def start_import(
    user: User, data: bytes, *, overwrite: bool, fmt: str = 'yamtrack'
) -> ImportJob:
    """Validate an uploaded file and queue an import job for it.

    Args:
        user: Who imports.
        data: The uploaded file.
        overwrite: Whether the file wins over the user's existing entries.
        fmt: The format of the file; only ``yamtrack`` exists.

    Returns:
        The queued job, which holds the bytes. The task is queued when the
        transaction commits; a queue that is down fails the job at once.

    Raises:
        ValueError: The format is unknown.
        UploadTooLarge: The file is over ``limits.MAX_UPLOAD_BYTES``.
        yamtrack.FormatError: The file is not a Yamtrack export.
        ProviderNotConfigured: No TMDB token is configured.
        ImportBusy: The user has a job that is queued or running.
        ImportLimit: The user has started too many jobs in the last 24 hours.
    """
    if fmt != ImportJob.Format.YAMTRACK:
        raise ValueError(f'Unknown import format: {fmt!r}')
    if len(data) > limits.MAX_UPLOAD_BYTES:
        raise UploadTooLarge(f'The file is over {limits.MAX_UPLOAD_BYTES} bytes')
    parsed = yamtrack.parse(data)
    # Without a TMDB token every entry would fail, and the outage breaker would
    # stop the job after a few of them.
    if default_clients().tmdb is None:
        raise ProviderNotConfigured('TMDB is not configured')
    plans = build_entries(parsed.rows)
    counts = report.new_counts()
    counts['rows'] = len(parsed.rows) + len(parsed.skipped)
    counts['entries'] = len(plans)
    job_report: dict = {}
    for skipped in parsed.skipped:
        report.add(job_report, 'skipped_type', skipped.title, skipped.media_type)
    with transaction.atomic():
        # Two uploads at once must not both pass the checks below.
        User.objects.select_for_update().filter(pk=user.pk).first()
        # A lost job must not block the user until the next cleanup.
        expire_stale(user, timezone.now())
        jobs = ImportJob.objects.for_user(user)
        if jobs.filter(state__in=ACTIVE).exists():
            raise ImportBusy('An import is already in progress')
        recent = jobs.filter(created_at__gte=timezone.now() - timedelta(days=1))
        if recent.count() >= limits.MAX_JOBS_PER_DAY:
            raise ImportLimit('Too many imports in the last 24 hours')
        job = ImportJob.objects.create(
            user=user,
            format=fmt,
            overwrite=overwrite,
            payload=data,
            total=len(plans),
            counts=counts,
            report=job_report,
        )
        transaction.on_commit(lambda: _enqueue(job))
    logger.info('Queued import job %s: %s entries', job.pk, len(plans))
    return job


def expire_stale(user: User, now: datetime) -> int:
    """Fail the user's queued or running jobs that nobody has touched lately.

    A job is stale when no chunk saved it for ``limits.STALE_AFTER``: its worker
    died or the queue lost it. Its uploaded bytes are dropped.

    Args:
        user: The owner of the jobs.
        now: The current moment.

    Returns:
        How many jobs were closed.
    """
    return (
        ImportJob.objects.for_user(user)
        .filter(state__in=ACTIVE, touched_at__lt=now - limits.STALE_AFTER)
        .update(
            state=ImportJob.State.FAILED,
            stop_reason='stale',
            payload=None,
            finished_at=now,
        )
    )


def _enqueue(job: ImportJob) -> None:
    """Queue the first chunk of ``job``; a queue that is down fails the job.

    Without a task nothing would ever run the job, so it fails at once with
    ``unavailable`` and the user can try again. The instance is updated too.
    """
    try:
        run_import_task(job.pk)
    except (RedisError, OSError) as error:
        logger.warning(
            'Queueing import job %s failed: %s', job.pk, type(error).__name__
        )
        now = timezone.now()
        fail_job(job.user, job.pk, 'unavailable', now)
        job.state = ImportJob.State.FAILED
        job.stop_reason = 'unavailable'
        job.payload = None
        job.finished_at = now


class _Budget:
    """The work one chunk may do: ``CHUNK_TITLES`` units or ``CHUNK_SECONDS``."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.used = 0

    def spent(self) -> bool:
        """Whether the chunk has done as much as it may."""
        return (
            self.used >= limits.CHUNK_TITLES
            or time.monotonic() - self.started >= limits.CHUNK_SECONDS
        )


def _persist(job: ImportJob, fields: list[str]) -> bool:
    """Save ``fields`` of a job that has not ended.

    Returns:
        False when the job has ended meanwhile (the cleanup closed it): nothing is
        written then, so a closed job is never brought back.
    """
    values = {name: getattr(job, name) for name in fields}
    # Every save shows the job is alive, which is what keeps it from going stale.
    values['touched_at'] = job.touched_at = timezone.now()
    changed = (
        ImportJob.objects.for_user(job.user)
        .filter(pk=job.pk, state__in=ACTIVE)
        .update(**values)
    )
    if not changed:
        logger.info('Import job %s ended while a chunk was running', job.pk)
    return bool(changed)


def _finish(job: ImportJob, state: str, reason: str, now: datetime) -> list[str]:
    """Set the end state of a job and return the fields that changed with it."""
    job.state = state
    job.stop_reason = reason
    job.finished_at = now
    job.payload = None
    return ['state', 'stop_reason', 'finished_at', 'payload']


def run_chunk(job: ImportJob, now: datetime) -> None:
    """Do one chunk of work of a job and save it.

    Args:
        job: A job that is queued or running, with its payload loaded.
        now: The current moment: the start time of a first chunk, the moment later
            viewings are dropped at and the end time of a job that ends here.

    A crash marks the job ``failed`` with ``stop_reason='error'``, drops the
    payload and re-raises.
    """
    try:
        _run_chunk(job, now)
    except Exception as error:
        # Not logger.exception: the traceback prints the message, which can hold
        # what the file said.
        logger.error('Import job %s crashed: %s', job.pk, _describe(error))
        fail_job(job.user, job.pk, 'error', timezone.now())
        raise


def _run_chunk(job: ImportJob, now: datetime) -> None:
    """Do the work of ``run_chunk``."""
    if job.state == ImportJob.State.QUEUED:
        job.state = ImportJob.State.RUNNING
        job.started_at = now
        if not _persist(job, ['state', 'started_at']):
            return
    # The plans are rebuilt every chunk; the order is stable, so cursors hold.
    entries = build_entries(yamtrack.parse(bytes(job.payload)).rows)
    budget = _Budget()
    fields = ['phase', 'cursor', 'counts', 'report']
    ended: list[str] = []
    if job.phase == ImportJob.Phase.RESOLVE:
        fields.append('resolved')
        if _resolve_phase(job, entries, budget):
            if job.cursor >= len(entries):
                job.phase = ImportJob.Phase.WRITE
                job.cursor = 0
        else:
            ended = _finish(job, ImportJob.State.STOPPED, 'provider', now)
    if not ended and job.phase == ImportJob.Phase.WRITE:
        if 'resolved' in fields:
            # Save the resolved titles first, so a job that ended meanwhile is
            # not written for.
            if not _persist(job, fields) or budget.spent():
                return
            fields = [name for name in fields if name != 'resolved']
        if _write_phase(job, entries, budget, now):
            ended = _finish(job, ImportJob.State.DONE, '', now)
    _persist(job, fields + ended)


def _resolve_phase(job: ImportJob, entries: list[EntryPlan], budget: _Budget) -> bool:
    """Resolve entries from the cursor on, until the budget is spent.

    Returns:
        False when ``MAX_CONSECUTIVE_FAILURES`` provider failures in a row ended
        the job's work; True otherwise.
    """
    clients = default_clients()
    language = job.user.profile.metadata_language
    # The streak survives chunks, so a small chunk cannot hide an outage.
    streak = job.report.get('streak', 0)
    while job.cursor < len(entries) and not budget.spent():
        entry = entries[job.cursor]
        try:
            result = resolve(entry, clients, language)
        except Exception as error:
            # One odd title must not end the job: every rerun would meet it again.
            # The position and provider are all the log may say about the entry.
            logger.error(
                'Import job %s: resolving entry %s (%s) failed: %s',
                job.pk,
                job.cursor,
                entry.key.provider or 'by name',
                _describe(error),
            )
            # It says nothing about the providers, so the streak is left as it is.
            result = Resolution(None, 'error')
        budget.used += 1
        job.cursor += 1
        if result.created:
            report.bump(job.counts, 'titles_created')
        if not result.reason:
            job.resolved[entry.ref] = result.title_id
            streak = 0
            continue
        job.resolved[entry.ref] = result.reason
        # A provider failure is not the file's fault, so it is listed as failed;
        # so is an unexpected error.
        bucket = 'failed' if result.reason in ('provider', 'error') else result.reason
        report.add(job.report, bucket, entry.name, result.reason)
        if result.reason == 'provider':
            streak += 1
            if streak >= limits.MAX_CONSECUTIVE_FAILURES:
                job.report['streak'] = streak
                logger.warning('Import job %s: the providers are failing', job.pk)
                return False
    job.report['streak'] = streak
    return True


def _groups(entries: list[EntryPlan], resolved: dict) -> list[list[EntryPlan]]:
    """Group the resolved entries by title, ordered by their first entry."""
    groups: dict[int, list[EntryPlan]] = {}
    for entry in entries:
        title_id = resolved.get(entry.ref)
        # A string is the reason an entry did not resolve.
        if isinstance(title_id, int):
            groups.setdefault(title_id, []).append(entry)
    return list(groups.values())


def _write_phase(
    job: ImportJob, entries: list[EntryPlan], budget: _Budget, now: datetime
) -> bool:
    """Write the titles from the cursor on, until the budget is spent.

    Returns:
        Whether every title has been written.
    """
    groups = _groups(entries, job.resolved)
    today = local_day(now, job.user.profile.timezone)
    while job.cursor < len(groups) and not budget.spent():
        _write_group(job, groups[job.cursor], now, today)
        budget.used += 1
        job.cursor += 1
    return job.cursor >= len(groups)


def _write_group(
    job: ImportJob, group: list[EntryPlan], now: datetime, today: date
) -> None:
    """Merge and write the entries of one title; a failure is only reported."""
    name = group[0].name
    title_id = job.resolved[group[0].ref]
    try:
        title = Title.objects.get(pk=title_id)
        plan = merge(group)
        result = write_title(
            job.user, title, plan, overwrite=job.overwrite, now=now, today=today
        )
    except Exception as error:
        # One title must not stop the others; the id is all the log may hold.
        logger.error(
            'Writing title %s of import job %s failed: %s',
            title_id,
            job.pk,
            _describe(error),
        )
        report.add(job.report, 'failed', name, 'error')
        return
    report.bump(job.counts, ENTRY_COUNTS[result.entry])
    report.bump(job.counts, 'viewings_added', result.viewings_added)
    report.bump(job.counts, 'viewings_existing', result.viewings_existing)
    listed = {PLAN_FLAGS[flag] for flag in plan.flags if flag in PLAN_FLAGS}
    listed |= {WRITE_FLAGS[flag] for flag in result.flags if flag in WRITE_FLAGS}
    if plan.anime_parts and result.viewings_added + result.viewings_existing:
        listed.add(('anime_approximated', 'progress_dated'))
    for bucket, reason in sorted(listed):
        report.add(job.report, bucket, name, reason)
