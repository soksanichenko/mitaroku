"""Adding titles to a library, through a background request when needed.

The browser sends only a provider, an id and a status. Everything else comes
from the provider, so a forged request cannot put data into the shared catalog.
"""

import logging
import re
from datetime import datetime, timedelta

from accounts.models import User
from catalog.models import ExternalId, Title
from catalog.sync import default_clients, get_or_create_title, sync_title
from django.db import IntegrityError, transaction
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import db_periodic_task, db_task
from providers.http import ProviderError
from providers.types import SearchHit
from redis.exceptions import RedisError
from tracking import services
from tracking.models import AddRequest, LibraryEntry

logger = logging.getLogger(__name__)

PROVIDER_KIND = {'tmdb_movie': 'movie', 'tmdb_tv': 'tv', 'anilist': 'anime'}
MAX_PENDING = 5
# A pending request this old belongs to a job that died or was lost.
PENDING_TIMEOUT = timedelta(hours=1)
# How long a finished request stays, so the page can still poll its result.
FINISHED_RETENTION = timedelta(days=7)

EXTERNAL_ID = re.compile(r'[0-9]{1,10}')


class TooManyPending(Exception):
    """The user already has ``MAX_PENDING`` requests in progress."""


def _add_to_library(user: User, title: Title, status: str) -> LibraryEntry:
    """Return the user's entry for ``title``, creating it with ``status``.

    A new entry goes through ``services.set_status``, so Completed marks the
    aired episodes of a series (or the movie) watched. An entry that exists
    keeps its status.
    """
    with transaction.atomic():
        entry, created = LibraryEntry.objects.get_or_create(
            user=user, title=title, defaults={'status': status}
        )
        if created:
            entry = services.set_status(user, title, status)
    if created:
        # Imported here: catalog.tasks imports this module.
        from catalog.tasks import enqueue_language_once

        enqueue_language_once(title, user.profile.metadata_language)
    return entry


def request_add(
    user: User, provider: str, external_id: str, status: str
) -> LibraryEntry | AddRequest:
    """Add a title to the user's library now, or start a background request.

    Args:
        user: Who adds the title.
        provider: ``tmdb_movie``, ``tmdb_tv`` or ``anilist``.
        external_id: The id at that provider: 1 to 10 digits (an int is fine).
        status: The wanted ``LibraryEntry`` status. An entry that already exists
            keeps its own status.

    Returns:
        The library entry when the title is already synced in the catalog,
        otherwise the pending request (an existing one for the same id is
        reused). The job is queued once the transaction commits.

    Raises:
        ValueError: The provider, the id or the status is not valid.
        TooManyPending: The user has ``MAX_PENDING`` other requests in progress.
    """
    external_id = str(external_id)
    if provider not in PROVIDER_KIND:
        raise ValueError(f'Unknown provider: {provider!r}')
    if not EXTERNAL_ID.fullmatch(external_id):
        raise ValueError(f'Invalid external id: {external_id!r}')
    if status not in LibraryEntry.Status.values:
        raise ValueError(f'Unknown status: {status!r}')
    if status == LibraryEntry.Status.COMPLETED and PROVIDER_KIND[provider] != 'movie':
        raise ValueError('Completed is automatic for a series')
    # "007" and "7" are the same provider id.
    return _request_add(user, provider, str(int(external_id)), status)


def expire_stale(user: User, now: datetime) -> int:
    """Fail the user's pending requests that are older than ``PENDING_TIMEOUT``."""
    return (
        AddRequest.objects.for_user(user)
        .filter(state=AddRequest.State.PENDING, created_at__lt=now - PENDING_TIMEOUT)
        .update(
            state=AddRequest.State.FAILED,
            error=AddRequest.Error.TIMEOUT,
            finished_at=now,
        )
    )


def _request_add(
    user: User, provider: str, external_id: str, status: str, retry: bool = True
) -> LibraryEntry | AddRequest:
    """Do the work of ``request_add`` on validated values."""
    link = (
        ExternalId.objects.select_related('title')
        .filter(
            provider=provider, external_id=external_id, title__synced_at__isnull=False
        )
        .first()
    )
    if link is not None:
        return _add_to_library(user, link.title, status)

    # A request whose job died must neither be reused nor count as pending.
    expire_stale(user, timezone.now())
    pending = AddRequest.objects.for_user(user).filter(state=AddRequest.State.PENDING)
    existing = pending.filter(provider=provider, external_id=external_id).first()
    if existing is not None:
        return existing
    if pending.count() >= MAX_PENDING:
        raise TooManyPending(f'{MAX_PENDING} titles are already being added')
    try:
        with transaction.atomic():
            request = AddRequest.objects.create(
                user=user, provider=provider, external_id=external_id, status=status
            )
    except IntegrityError:
        # A concurrent request for the same id won. Look once more: if its job
        # has finished meanwhile, the title is synced now and this returns the
        # entry. A second conflict is not expected, so it is raised.
        if not retry:
            raise
        return _request_add(user, provider, external_id, status, retry=False)
    transaction.on_commit(lambda: _enqueue(request))
    return request


def _enqueue(request: AddRequest) -> None:
    """Queue the job of ``request``; a queue that is down fails the request.

    Without a job nothing would ever finish the request, so it fails at once
    with ``unavailable`` and the user can try again. The instance is updated
    too: outside a wider transaction this runs before ``request_add`` returns,
    so the caller sees the failure.
    """
    try:
        add_title_task(request.pk)
    except (RedisError, OSError) as error:
        logger.warning(
            'Queueing add request %s failed: %s', request.pk, type(error).__name__
        )
        request.state = AddRequest.State.FAILED
        request.error = AddRequest.Error.UNAVAILABLE
        request.finished_at = timezone.now()
        AddRequest.objects.for_user(request.user).filter(
            pk=request.pk, state=AddRequest.State.PENDING
        ).update(
            state=request.state, error=request.error, finished_at=request.finished_at
        )


def placeholder_hit(provider: str, external_id: str) -> SearchHit:
    """Return the search hit that stands in for a title nobody has searched for."""
    return SearchHit(
        provider=provider,
        external_id=external_id,
        kind=PROVIDER_KIND[provider],
        # The sync fills in the real text; this only keeps the placeholder named.
        title='',
        original_title=f'{provider}:{external_id}',
        year=None,
        poster_url='',
        overview='',
    )


def discard_placeholder(title: Title, provider: str, external_id: str) -> None:
    """Delete a title that a job created and no provider ever described.

    A title that was synced meanwhile, that someone already tracks or that
    another pending request for the same id is about to sync is kept. The title
    row is locked first, and the delete itself re-checks "never synced" and "no
    library entry" in one statement.
    """
    with transaction.atomic():
        locked = Title.objects.select_for_update().filter(pk=title.pk).first()
        if locked is None:
            return
        # Other users' requests are reached through their owners.
        awaited = User.objects.filter(
            add_requests__provider=provider,
            add_requests__external_id=external_id,
            add_requests__state=AddRequest.State.PENDING,
        ).exists()
        if awaited:
            return
        Title.objects.filter(
            pk=title.pk, synced_at__isnull=True, library_entries__isnull=True
        ).delete()


@db_task()
def add_title_task(request_id: int) -> str:
    """Create, sync and add the title of a pending request.

    The provider layer already retries, so Huey does not.

    Args:
        request_id: Primary key of the ``AddRequest``.

    Returns:
        ``done``, ``failed`` (the provider failed; the request says so) or
        ``skipped`` (the request is missing or no longer pending).
    """
    # Reads of a request go through its owner, like everywhere else.
    user = User.objects.filter(add_requests__pk=request_id).first()
    if user is None:
        return 'skipped'
    request = (
        AddRequest.objects.for_user(user)
        .filter(pk=request_id, state=AddRequest.State.PENDING)
        .first()
    )
    if request is None:
        return 'skipped'
    hit = placeholder_hit(request.provider, request.external_id)
    # One pair of clients per job: each opens a connection that is not closed.
    clients = default_clients()
    created = False
    title = None
    try:
        title, created = get_or_create_title(hit, clients)
        sync_title(title, clients)
        _add_to_library(user, title, request.status)
    except ProviderError as error:
        logger.warning('Adding %s:%s failed: %s', hit.provider, hit.external_id, error)
        _fail(user, request, title if created else None, AddRequest.Error.PROVIDER)
        return 'failed'
    except Exception:
        logger.exception('Adding %s:%s crashed', hit.provider, hit.external_id)
        _fail(user, request, title if created else None, AddRequest.Error.UNEXPECTED)
        raise
    # A success also overrides a timeout that happened while the job was running.
    AddRequest.objects.for_user(user).filter(
        pk=request.pk,
        state__in=[AddRequest.State.PENDING, AddRequest.State.FAILED],
    ).update(
        state=AddRequest.State.DONE,
        title=title,
        error=AddRequest.Error.NONE,
        finished_at=timezone.now(),
    )
    return 'done'


def _fail(
    user: User, request: AddRequest, placeholder: Title | None, error: str
) -> None:
    """Fail a pending request, then drop the placeholder title this job created.

    A request that is no longer pending (finished or timed out) is not touched.
    """
    AddRequest.objects.for_user(user).filter(
        pk=request.pk, state=AddRequest.State.PENDING
    ).update(state=AddRequest.State.FAILED, error=error, finished_at=timezone.now())
    if placeholder is not None:
        discard_placeholder(placeholder, request.provider, request.external_id)


@db_periodic_task(crontab(hour='4', minute='10'))
def cleanup_add_requests() -> int:
    """Time out lost requests and delete old finished ones.

    A pending request older than ``PENDING_TIMEOUT`` fails with ``timeout``; a
    finished one older than ``FINISHED_RETENTION`` is deleted. Requests are
    reached through their owners, like all reads of user data.

    Returns:
        How many requests were changed or deleted.
    """
    now = timezone.now()
    touched = 0
    stale = User.objects.filter(
        add_requests__state=AddRequest.State.PENDING,
        add_requests__created_at__lt=now - PENDING_TIMEOUT,
    ).distinct()
    for user in stale:
        touched += expire_stale(user, now)
    old = User.objects.filter(
        add_requests__state__in=[AddRequest.State.DONE, AddRequest.State.FAILED],
        add_requests__finished_at__lt=now - FINISHED_RETENTION,
    ).distinct()
    for user in old:
        deleted, _ = (
            AddRequest.objects.for_user(user)
            .filter(
                state__in=[AddRequest.State.DONE, AddRequest.State.FAILED],
                finished_at__lt=now - FINISHED_RETENTION,
            )
            .delete()
        )
        touched += deleted
    return touched
