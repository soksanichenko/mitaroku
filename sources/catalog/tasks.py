"""Background tasks that keep the catalog fresh."""

import logging
from collections.abc import Callable
from datetime import timedelta

from accounts.models import Profile
from catalog.models import EpisodeTranslation, Title, TitleTranslation
from catalog.sync import get_or_create_title, sync_title
from catalog.sync.common import default_clients
from catalog.translations import (
    FALLBACK_LANGUAGE,
    ensure_episode_translations,
    ensure_title_translation,
)
from django.db import transaction
from django.db.models import Case, Exists, IntegerField, OuterRef, Q, Value, When
from django.utils import timezone
from huey import crontab
from huey.contrib.djhuey import db_periodic_task, db_task, lock_task
from huey.exceptions import TaskLockedException
from providers.clients import connect_redis
from providers.http import ProviderError
from redis.exceptions import RedisError
from tracking.adding import (
    EXTERNAL_ID,
    PROVIDER_KIND,
    discard_placeholder,
    placeholder_hit,
)
from tracking.models import LibraryEntry

logger = logging.getLogger(__name__)

# At most this many titles are queued per scheduler run, so a large backlog
# cannot flood the rate-limited providers.
DUE_BATCH = 20
# A crashed worker must not block a title for ever: the lock expires.
LOCK_TTL = 900
# A queued title is pushed this far into the future, so one that keeps failing
# moves to the back of the queue instead of blocking the others. A successful
# sync overwrites it with the real schedule.
LEASE = timedelta(hours=1)
CLAIM_PREFIX = 'mitaroku:claims:'
# A page view may ask for a sync at most this often per title.
SYNC_CLAIM_TTL = 300
# A language job is not queued again for the same title and language this soon.
LANGUAGE_CLAIM_TTL = 3600
# "Try again" on a title page forces a sync at most this often per title.
REFRESH_CLAIM_TTL = 60
# Opening a title nobody has added yet is claimed this long: a job that dies
# lets the opening page report a failure instead of waiting for ever.
OPEN_CLAIM_TTL = 600
# The fill job looks at this many of a user's titles at a time; the next batch is
# queued behind their language jobs, so other jobs are not starved.
LANGUAGE_BATCH = 20
# Saving the language twice, or finishing two imports, queues one fill per window.
FILL_CLAIM_TTL = 300


@db_task(retries=3, retry_delay=300)
def sync_title_task(title_id: int, force: bool = False) -> str:
    """Sync one title; a failing provider is retried by Huey.

    Args:
        title_id: Primary key of the title.
        force: Sync even when the title is not due yet.

    Returns:
        ``synced``, or why nothing was done: ``missing``, ``not due``, ``busy``.
    """
    title = Title.objects.filter(pk=title_id).first()
    if title is None:
        return 'missing'
    now = timezone.now()
    if not force and title.next_sync_at and title.next_sync_at > now:
        return 'not due'
    try:
        with lock_task(f'sync-title-{title_id}', ttl=LOCK_TTL):
            sync_title(title)
    except TaskLockedException:
        return 'busy'
    return 'synced'


def enqueue_sync(title: Title, force: bool = False) -> None:
    """Queue a sync of ``title`` once the surrounding transaction commits."""
    transaction.on_commit(lambda: sync_title_task(title.pk, force))


def claim(key: str, ttl: int) -> bool:
    """Claim ``key`` for ``ttl`` seconds.

    Args:
        key: What is being claimed, for example ``sync-queued:42``.
        ttl: How long the claim holds, in seconds.

    Returns:
        True only for the first caller within the window.
    """
    return bool(connect_redis().set(f'{CLAIM_PREFIX}{key}', '1', nx=True, ex=ttl))


def release(key: str) -> None:
    """Release the claim on ``key``; best effort, because the claim expires anyway.

    Args:
        key: A key given to ``claim``.
    """
    try:
        connect_redis().delete(f'{CLAIM_PREFIX}{key}')
    except (RedisError, OSError):
        pass


def claimed(key: str) -> bool:
    """Return whether ``key`` is claimed right now; False when Redis is down.

    Args:
        key: A key given to ``claim``.

    Returns:
        True while the claim holds.
    """
    try:
        return bool(connect_redis().exists(f'{CLAIM_PREFIX}{key}'))
    except (RedisError, OSError):
        return False


def queue_once(
    key: str, ttl: int, title: Title | None, enqueue: Callable[[], object]
) -> bool:
    """Claim ``key`` and run ``enqueue``; never raise because Redis is down.

    Page views call this inline, so a Redis outage must cost a background job,
    not the page. A claim whose enqueue failed is released, so the next view
    can retry.

    Args:
        key: The claim key.
        ttl: How long the claim holds, in seconds.
        title: The title, for the log line; None when there is none yet.
        enqueue: Queues the job.

    Returns:
        True when the job was queued.
    """
    subject = title.pk if title is not None else None
    try:
        if not claim(key, ttl):
            return False
    except (RedisError, OSError) as error:
        logger.warning('Claim %s failed for title %s: %s', key, subject, type(error))
        return False
    try:
        enqueue()
    except (RedisError, OSError) as error:
        logger.warning('Enqueue %s failed for title %s: %s', key, subject, type(error))
        release(key)
        return False
    return True


def enqueue_sync_once(title: Title) -> bool:
    """Queue a non-forced sync of a never-synced or due title, at most once per window.

    Args:
        title: The title whose page was opened.

    Returns:
        True when a sync was queued.
    """
    due = title.next_sync_at is None or title.next_sync_at <= timezone.now()
    if not due:
        return False
    return queue_once(
        f'sync-queued:{title.pk}',
        SYNC_CLAIM_TTL,
        title,
        lambda: sync_title_task(title.pk),
    )


def refresh_key(title: Title) -> str:
    """Return the claim key of a forced refresh of ``title``."""
    return f'refresh-queued:{title.pk}'


def enqueue_refresh_once(title: Title) -> bool:
    """Queue a forced sync of ``title``, at most once a minute.

    Args:
        title: The title whose "Try again" button was pressed.

    Returns:
        True when a sync was queued.
    """
    return queue_once(
        refresh_key(title),
        REFRESH_CLAIM_TTL,
        title,
        lambda: sync_title_task(title.pk, True),
    )


@db_task(retries=2, retry_delay=60)
def ensure_language_task(title_id: int, language: str) -> str:
    """Fetch the title and episode translations of a title in ``language``.

    A failing provider raises ``ProviderError``, so Huey retries the job.

    Args:
        title_id: Primary key of the title.
        language: Metadata language to fetch.

    Returns:
        ``done``, ``missing`` (no such title) or ``no tmdb`` (no token set).
    """
    title = Title.objects.filter(pk=title_id).first()
    if title is None:
        return 'missing'
    tmdb = default_clients().tmdb
    if tmdb is None:
        return 'no tmdb'
    ensure_title_translation(title, language, tmdb)
    for season in title.seasons.all():
        ensure_episode_translations(season, language, tmdb)
    return 'done'


def enqueue_language_once(title: Title, language: str) -> bool:
    """Queue a translation job for ``title``, at most once an hour per language.

    Args:
        title: The title whose page was opened.
        language: The viewer's metadata language; English is always stored.

    Returns:
        True when a job was queued.
    """
    if language == FALLBACK_LANGUAGE:
        return False
    return queue_once(
        f'language-queued:{title.pk}:{language}',
        LANGUAGE_CLAIM_TTL,
        title,
        lambda: ensure_language_task(title.pk, language),
    )


@db_task()
def fill_language_task(user_id: int, language: str, after_id: int = 0) -> int:
    """Queue the translation jobs of a user's titles that lack ``language``.

    One batch of ``LANGUAGE_BATCH`` titles, in id order from ``after_id``; the next
    batch is queued behind their jobs, so the provider limits and the other jobs
    are respected. The hourly claim of ``enqueue_language_once`` stops a title
    that TMDB has no translation for from being asked for again and again.

    Args:
        user_id: Primary key of the user.
        language: The metadata language to fill; English is always stored.
        after_id: Only titles with a greater primary key are looked at.

    Returns:
        The number of titles looked at; 0 when the language is English or is no
        longer the user's.
    """
    if language == FALLBACK_LANGUAGE:
        return 0
    profile = Profile.objects.filter(user_id=user_id).first()
    if profile is None or profile.metadata_language != language:
        return 0
    titles = list(
        Title.objects.filter(
            pk__in=LibraryEntry.objects.filter(user_id=user_id).values('title_id'),
            pk__gt=after_id,
        )
        .exclude(translations__language=language)
        .order_by('pk')[:LANGUAGE_BATCH]
    )
    for title in titles:
        enqueue_language_once(title, language)
    if len(titles) == LANGUAGE_BATCH:
        fill_language_task(user_id, language, titles[-1].pk)
    return len(titles)


def enqueue_fill_language(user) -> bool:
    """Queue the fill of the user's library in their metadata language.

    Args:
        user: The owner of the library.

    Returns:
        True when a fill was queued; False for English, inside the window, or
        when Redis is down.
    """
    language = user.profile.metadata_language
    if language == FALLBACK_LANGUAGE:
        return False
    return queue_once(
        f'fill-language:{user.pk}:{language}',
        FILL_CLAIM_TTL,
        None,
        lambda: fill_language_task(user.pk, language),
    )


def open_key(provider: str, external_id: str) -> str:
    """Return the claim key of opening a title by its provider id."""
    return f'open:{provider}:{external_id}'


@db_task()
def open_title_task(provider: str, external_id: str) -> str:
    """Create and sync the title of a provider id that nobody has added yet.

    It touches no user data: the title only enters the shared catalog. The
    values come from a URL, so they are checked again here. The provider layer
    already retries, so Huey does not; "Try again" on the opening page queues a
    new job. The claim on the id is always released at the end.

    Args:
        provider: ``tmdb_movie``, ``tmdb_tv`` or ``anilist``.
        external_id: The id at that provider: 1 to 10 digits, without leading zeros.

    Returns:
        ``done``, ``failed`` (the provider failed) or ``missing`` (the provider
        or the id is not valid).
    """
    if provider not in PROVIDER_KIND or not EXTERNAL_ID.fullmatch(external_id):
        return 'missing'  # the view never claims such a pair, so nothing to release
    external_id = str(int(external_id))
    hit = placeholder_hit(provider, external_id)
    # One pair of clients per job: each opens a connection that is not closed.
    clients = default_clients()
    created = False
    title = None
    try:
        title, created = get_or_create_title(hit, clients)
        sync_title(title, clients)
    except ProviderError as error:
        logger.warning('Opening %s:%s failed: %s', provider, external_id, error)
        if created:
            discard_placeholder(title, provider, external_id)
        return 'failed'
    except Exception:
        logger.exception('Opening %s:%s crashed', provider, external_id)
        if created:
            discard_placeholder(title, provider, external_id)
        raise
    finally:
        release(open_key(provider, external_id))
    return 'done'


def enqueue_open_once(provider: str, external_id: str) -> bool:
    """Queue the opening of a title by its provider id, at most once per window.

    Args:
        provider: A key of ``PROVIDER_KIND``.
        external_id: The normalised provider id.

    Returns:
        True when a job was queued; False when one is already running or when
        Redis is down.
    """
    return queue_once(
        open_key(provider, external_id),
        OPEN_CLAIM_TTL,
        None,
        lambda: open_title_task(provider, external_id),
    )


@db_periodic_task(crontab(day_of_week='0', hour='4', minute='30'))
def gc_translations() -> int:
    """Delete translations in languages that no profile uses (English is kept).

    Returns:
        How many title and episode translations were deleted.
    """
    in_use = {
        FALLBACK_LANGUAGE,
        *Profile.objects.values_list('metadata_language', flat=True),
    }
    deleted = 0
    for model in (TitleTranslation, EpisodeTranslation):
        deleted += model.objects.exclude(language__in=in_use).delete()[0]
    return deleted


@db_periodic_task(crontab(minute='*/15'))
def sync_due_titles() -> int:
    """Queue the never-synced titles and the due titles that are in a library.

    Every queued title gets a lease: its ``next_sync_at`` moves ``LEASE`` into
    the future (``synced_at`` is untouched, so a never-synced title stays
    recognisable). The sync is then queued with ``force``, because the lease
    itself would make the task answer "not due". Titles nobody has in a library
    are left to be synced when their page is opened. The order is never-synced
    first, then titles somebody is watching, then planned ones, then the rest.

    Returns:
        How many titles were queued.
    """
    now = timezone.now()
    # Built from Title (not LibraryEntry): "is it in anyone's library" is a
    # cross-user fact about the shared catalog, so no user scope applies.
    in_library = Exists(
        Title.objects.filter(pk=OuterRef('pk'), library_entries__isnull=False)
    )
    watching = Exists(
        Title.objects.filter(
            pk=OuterRef('pk'), library_entries__status=LibraryEntry.Status.WATCHING
        )
    )
    planned = Exists(
        Title.objects.filter(
            pk=OuterRef('pk'), library_entries__status=LibraryEntry.Status.PLANNED
        )
    )
    due = list(
        Title.objects.annotate(
            in_library=in_library, watching=watching, planned=planned
        )
        .filter(Q(next_sync_at__isnull=True) | Q(next_sync_at__lte=now))
        .filter(Q(synced_at__isnull=True) | Q(in_library=True))
        .order_by(
            Case(
                When(synced_at__isnull=True, then=Value(0)),
                When(watching=True, then=Value(1)),
                When(planned=True, then=Value(2)),
                default=Value(3),
                output_field=IntegerField(),
            ),
            'next_sync_at',
            'pk',
        )
        .values_list('pk', flat=True)[:DUE_BATCH]
    )
    Title.objects.filter(pk__in=due).update(next_sync_at=now + LEASE)
    for pk in due:
        sync_title_task(pk, True)
    return len(due)
