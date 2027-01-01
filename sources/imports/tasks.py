"""Huey tasks of the import pipeline.

``runner`` imports this module (it queues ``run_import_task``), so this one
imports ``runner`` only inside the task, never at module level.
"""

import logging
from datetime import datetime

from accounts.models import User
from catalog.tasks import enqueue_fill_language
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import db_periodic_task, db_task
from redis.exceptions import RedisError

from . import limits
from .models import ImportJob

logger = logging.getLogger(__name__)

ACTIVE = (ImportJob.State.QUEUED, ImportJob.State.RUNNING)
FINISHED = (ImportJob.State.DONE, ImportJob.State.STOPPED, ImportJob.State.FAILED)


def fail_job(user: User, job_id: int, reason: str, now: datetime) -> bool:
    """Fail a job that has not ended and drop its uploaded bytes.

    Args:
        user: The owner of the job.
        job_id: Primary key of the ``ImportJob``.
        reason: The ``stop_reason`` to record.
        now: The moment the job ended.

    Returns:
        Whether the job was changed; a job that has ended already is left as it is.
    """
    return bool(
        ImportJob.objects.for_user(user)
        .filter(pk=job_id, state__in=ACTIVE)
        .update(
            state=ImportJob.State.FAILED,
            stop_reason=reason,
            payload=None,
            finished_at=now,
        )
    )


@db_task()
def run_import_task(job_id: int) -> str:
    """Run one chunk of an import and queue the next one while work is left.

    Args:
        job_id: Primary key of the ``ImportJob``.

    Returns:
        ``skipped`` (the job is missing or has ended), ``more`` (the next chunk
        is queued), or the state the job ended in: ``done``, ``stopped`` or
        ``failed``.
    """
    from .runner import run_chunk

    # Reads of a job go through its owner, like everywhere else.
    user = User.objects.filter(import_jobs__pk=job_id).first()
    if user is None:
        return 'skipped'
    job = (
        ImportJob.objects.for_user(user)
        .select_related('user')
        .filter(pk=job_id, state__in=ACTIVE)
        .first()
    )
    if job is None:
        return 'skipped'
    run_chunk(job, timezone.now())
    # The chunk may have ended the job, or the cleanup may have closed it meanwhile.
    state = (
        ImportJob.objects.for_user(user)
        .filter(pk=job_id)
        .values_list('state', flat=True)
        .first()
    )
    if state != ImportJob.State.RUNNING:
        if state in (ImportJob.State.DONE, ImportJob.State.STOPPED):
            # The imported titles have English texts only; fetch the user's language.
            enqueue_fill_language(user)
        return state or 'skipped'
    try:
        run_import_task(job_id)
    except (RedisError, OSError) as error:
        logger.warning(
            'Queueing the next chunk of import job %s failed: %s',
            job_id,
            type(error).__name__,
        )
        fail_job(user, job_id, 'unavailable', timezone.now())
        return 'failed'
    return 'more'


@db_periodic_task(crontab(minute='20'))
def cleanup_imports() -> int:
    """Close lost jobs and delete old finished ones.

    Runs hourly, so the uploaded bytes of a lost job do not stay long. A job
    that is queued or running and that no chunk has saved for ``STALE_AFTER``
    belongs to a worker that died or a queue that lost it: it fails with
    ``stale`` and its uploaded bytes are dropped (a long import whose chunks
    keep arriving is never closed). A finished job older than ``RETENTION`` is
    deleted. Jobs are reached through their owners.

    Returns:
        How many jobs were closed or deleted.
    """
    from .runner import expire_stale

    now = timezone.now()
    touched = 0
    stale = User.objects.filter(
        import_jobs__state__in=ACTIVE,
        import_jobs__touched_at__lt=now - limits.STALE_AFTER,
    ).distinct()
    for user in stale:
        touched += expire_stale(user, now)
    expired_before = now - limits.RETENTION
    old = User.objects.filter(
        import_jobs__state__in=FINISHED, import_jobs__finished_at__lt=expired_before
    ).distinct()
    for user in old:
        deleted, _ = (
            ImportJob.objects.for_user(user)
            .filter(state__in=FINISHED, finished_at__lt=expired_before)
            .delete()
        )
        touched += deleted
    return touched
