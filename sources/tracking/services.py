"""Write side of tracking: library status, score, note and watch events.

Every mutation runs in ``transaction.atomic()`` and locks the user's library
entry row (``get_or_create``, then ``select_for_update`` through ``for_user``),
so two simultaneous requests for one user and title cannot both pass the
"already watched" check. Only aired episodes can be watched; ``today`` and
``now`` are keyword arguments so that tests can fix the clock.
"""

from collections.abc import Iterable
from datetime import date, datetime

from catalog.models import Episode, Season, Title
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from tracking.models import LibraryEntry, WatchEvent
from tracking.queries import (
    aired_episodes,
    episode_aired,
    main_episodes,
    next_episode,
    progress,
    watched_episode_ids,
)

Status = LibraryEntry.Status

MAX_NOTE_LENGTH = 5000
MAX_SCORE = 10


class NotAired(ValueError):
    """Raised when something that has not been released is marked watched."""


class NotInLibrary(LookupError):
    """Raised when a score or note is set for a title not in the library."""


def is_aired(episode: Episode, today: date, title: Title | None = None) -> bool:
    """Return whether ``episode`` can be watched (see ``queries.has_aired``).

    Args:
        episode: The episode; its season is read, so load it with
            ``select_related('season')`` where that matters.
        today: The current date.
        title: The episode's title when the caller has it (saves a query).
    """
    return episode_aired(episode, title or episode.season.title, today)


def _create_and_lock(user, title: Title, status: str) -> tuple[LibraryEntry, bool]:
    """Create the user's entry for ``title`` if missing, and lock it for update.

    A concurrent removal can delete the entry between the create and the lock;
    the pair is then tried once more, and a second loss raises
    ``LibraryEntry.DoesNotExist``. Must run inside a transaction.

    Returns:
        The locked entry and whether this call created it.
    """
    for _ in range(2):
        entry, created = LibraryEntry.objects.get_or_create(
            user=user, title=title, defaults={'status': status}
        )
        locked = (
            LibraryEntry.objects.for_user(user)
            .select_for_update()
            .filter(pk=entry.pk)
            .first()
        )
        if locked is not None:
            return locked, created
    raise LibraryEntry.DoesNotExist(f'Library entry of title {title.pk} vanished')


def _lock_entry(user, title: Title) -> tuple[LibraryEntry, bool]:
    """Return the user's entry for ``title`` locked for update, and if it is new.

    A missing entry is created as Watching: the row is the lock that makes the
    "already watched" check safe. A caller that ends up adding nothing must pass
    the result to ``_discard_unused``. Must run inside a transaction.
    """
    return _create_and_lock(user, title, Status.WATCHING)


def _discard_unused(user, entry: LibraryEntry, created: bool) -> None:
    """Delete an entry that ``_lock_entry`` created for an action that did nothing.

    The delete happens in the same transaction, so a concurrent caller waiting on
    the row sees either the final entry or none.
    """
    if created:
        LibraryEntry.objects.for_user(user).filter(pk=entry.pk).delete()


def _lock_existing_entry(user, title: Title) -> LibraryEntry | None:
    """Return the user's entry for ``title`` locked for update, or None.

    Used by actions that must not create an entry. Must run inside a
    transaction.
    """
    return (
        LibraryEntry.objects.for_user(user)
        .select_for_update()
        .filter(title=title)
        .first()
    )


def _after_watching(user, entry: LibraryEntry, title: Title) -> None:
    """Apply the status rules after viewings were added and save the entry.

    A Planned entry becomes Watching: the first viewing starts the series. A
    Dropped one stays Dropped, so the owner can record what was watched before
    dropping it; the way back is the status menu. Then ``settled_status`` decides
    between Watching and Completed (it leaves Planned and Dropped alone).
    """
    if entry.status == Status.PLANNED:
        entry.status = Status.WATCHING
    state = progress(user, title)
    entry.status = settled_status(entry.status, state.watched, state.total)
    entry.save(update_fields=['status', 'updated_at'])


def settled_status(status: str, watched: int, total: int) -> str:
    """Return the status a series entry has, given its progress.

    Completed is automatic for a series: a Watching or Completed entry is
    Completed when it has main episodes and every one is watched, else Watching.
    That holds whatever the provider says about the title, so a show between
    seasons with nothing announced is Completed, and is Watching again the moment
    the catalog lists an episode the user has not seen. Planned and Dropped are
    the user's own choice and are never changed here.

    Args:
        status: The entry's current ``LibraryEntry.Status``.
        watched: The main episodes the user has watched.
        total: The main episodes the catalog has, dated or not.

    Returns:
        The status the entry should have.
    """
    if status not in (Status.WATCHING, Status.COMPLETED):
        return status
    return Status.COMPLETED if total and watched == total else Status.WATCHING


def _settle(user, entry: LibraryEntry, title: Title) -> None:
    """Re-apply the automatic status to a locked series entry after unwatching."""
    state = progress(user, title)
    status = settled_status(entry.status, state.watched, state.total)
    if status != entry.status:
        entry.status = status
        entry.save(update_fields=['status', 'updated_at'])


def _add_viewings(user, title: Title, episodes: list[Episode], now: datetime) -> int:
    """Add one viewing for each of the (aired) episodes the user has not watched.

    Must run inside a transaction with the entry locked.
    """
    watched = watched_episode_ids(user, title)
    events = [
        WatchEvent(user=user, title=title, episode=episode, watched_at=now)
        for episode in episodes
        if episode.pk not in watched
    ]
    WatchEvent.objects.bulk_create(events)
    return len(events)


def _delete_viewings(user, title: Title, episode: Episode | None) -> int:
    """Delete every viewing of ``episode`` (None: the movie) and return how many."""
    deleted, _ = (
        WatchEvent.objects.for_user(user).filter(title=title, episode=episode).delete()
    )
    return deleted


def set_status(
    user,
    title: Title,
    status: str | None,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> LibraryEntry | None:
    """Create or update the library entry, or remove it.

    Completed adds a viewing to a released movie that has none. For a series it is
    automatic (see ``settled_status``) and cannot be set. Setting Watching on a
    series settles at once, so a fully watched one becomes Completed. Removing the
    entry keeps the watch events, so adding the title again restores its progress.

    Args:
        user: The owner of the library.
        title: The title.
        status: A ``LibraryEntry.Status`` value, or None to remove the entry.
        now: The time of the viewings; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Returns:
        The entry, or None when it was removed.

    Raises:
        ValueError: If ``status`` is not a valid status, or is Completed for a
            series.
    """
    if status is not None and status not in Status.values:
        raise ValueError(f'Unknown status: {status!r}')
    if status == Status.COMPLETED and title.kind != Title.Kind.MOVIE:
        raise ValueError('Completed is automatic for a series')
    now = now or timezone.now()
    today = today or timezone.localdate()
    with transaction.atomic():
        if status is None:
            if _lock_existing_entry(user, title):
                LibraryEntry.objects.for_user(user).filter(title=title).delete()
            return None
        entry, _ = _create_and_lock(user, title, status)
        entry.status = status
        entry.save(update_fields=['status', 'updated_at'])
        if status == Status.COMPLETED:
            if title.kind == Title.Kind.MOVIE:
                released = title.release_date and title.release_date <= today
                seen = (
                    WatchEvent.objects.for_user(user)
                    .filter(title=title, episode__isnull=True)
                    .exists()
                )
                if released and not seen:
                    WatchEvent.objects.create(user=user, title=title, watched_at=now)
        elif title.kind != Title.Kind.MOVIE:
            _settle(user, entry, title)
        return entry


def set_score(user, title: Title, score: int) -> LibraryEntry:
    """Set the score of a library entry.

    Args:
        user: The owner of the library.
        title: The title.
        score: 0 (clears the score) to 10.

    Returns:
        The updated entry.

    Raises:
        ValueError: If ``score`` is outside 0 to 10.
        NotInLibrary: If the title is not in the user's library.
    """
    if not 0 <= score <= MAX_SCORE:
        raise ValueError(f'Score must be between 0 and {MAX_SCORE}')
    with transaction.atomic():
        entry = _lock_existing_entry(user, title)
        if entry is None:
            raise NotInLibrary(title.pk)
        entry.score = score
        entry.save(update_fields=['score', 'updated_at'])
        return entry


def set_note(user, title: Title, note: str) -> LibraryEntry:
    """Set the private note of a library entry.

    Args:
        user: The owner of the library.
        title: The title.
        note: The text, at most 5000 characters.

    Returns:
        The updated entry.

    Raises:
        ValueError: If the note is longer than 5000 characters.
        NotInLibrary: If the title is not in the user's library.
    """
    if len(note) > MAX_NOTE_LENGTH:
        raise ValueError(f'The note is longer than {MAX_NOTE_LENGTH} characters')
    with transaction.atomic():
        entry = _lock_existing_entry(user, title)
        if entry is None:
            raise NotInLibrary(title.pk)
        entry.note = note
        entry.save(update_fields=['note', 'updated_at'])
        return entry


def set_episode_watched(
    user,
    episode: Episode,
    watched: bool,
    *,
    again: bool = False,
    now: datetime | None = None,
    today: date | None = None,
) -> None:
    """Mark one episode watched or unwatched.

    Both states are idempotent: an episode that already has a viewing gets none
    unless ``again`` is set, which records one more, and unwatching deletes every
    viewing of the episode. A call that adds nothing changes nothing, entry
    included. Adding a viewing makes a missing or Planned entry Watching; a
    Dropped entry stays Dropped.

    Args:
        user: The viewer.
        episode: The episode.
        watched: The wanted state.
        again: Record one more viewing of an already watched episode.
        now: The time of the viewing; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Raises:
        NotAired: If the episode has not aired and ``watched`` is true.
    """
    title = episode.season.title
    if not watched:
        with transaction.atomic():
            entry = _lock_existing_entry(user, title)
            _delete_viewings(user, title, episode)
            if entry:
                _settle(user, entry, title)
        return
    now = now or timezone.now()
    today = today or timezone.localdate()
    if not is_aired(episode, today):
        raise NotAired(episode.pk)
    with transaction.atomic():
        entry, created = _lock_entry(user, title)
        seen = WatchEvent.objects.for_user(user).filter(episode=episode).exists()
        if again or not seen:
            WatchEvent.objects.create(
                user=user, title=title, episode=episode, watched_at=now
            )
            _after_watching(user, entry, title)
        else:
            _discard_unused(user, entry, created)


def mark_episodes(
    user,
    title: Title,
    episodes: Iterable[Episode],
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> int:
    """Add a viewing for each aired episode the user has not watched.

    Args:
        user: The viewer.
        title: The title the episodes belong to.
        episodes: The candidate episodes; unaired ones are skipped.
        now: The time of the viewings; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Returns:
        The number of viewings added.

    Raises:
        ValueError: If an episode does not belong to ``title``; nothing is
            written then.
    """
    now = now or timezone.now()
    today = today or timezone.localdate()
    episodes = list(episodes)
    foreign = (
        Episode.objects.filter(pk__in=[episode.pk for episode in episodes])
        .exclude(season__title=title)
        .exists()
    )
    if foreign:
        raise ValueError(f'Episodes of another title given for title {title.pk}')
    aired = aired_episodes(episodes, title, today)
    if not aired:
        return 0
    with transaction.atomic():
        entry, created = _lock_entry(user, title)
        added = _add_viewings(user, title, aired, now)
        if added:
            _after_watching(user, entry, title)
        else:
            _discard_unused(user, entry, created)
        return added


def mark_up_to(
    user,
    episode: Episode,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> int:
    """Mark the episode and every earlier one in its group as watched.

    The group of a main episode is all earlier main seasons plus its own season
    up to the episode; the group of an extra episode is its own season.

    Args:
        user: The viewer.
        episode: The last episode to mark.
        now: The time of the viewings; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Returns:
        The number of viewings added.
    """
    season = episode.season
    title = season.title
    if season.is_extra:
        group = Episode.objects.filter(season=season, number__lte=episode.number)
    else:
        group = main_episodes(title).filter(
            Q(season__number__lt=season.number)
            | Q(season=season, number__lte=episode.number)
        )
    return mark_episodes(user, title, group, now=now, today=today)


def set_season_watched(
    user,
    season: Season,
    watched: bool,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> int:
    """Mark a whole season watched or unwatched.

    Args:
        user: The viewer.
        season: The season (extras included).
        watched: The wanted state.
        now: The time of the viewings; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Returns:
        With ``watched`` true, the number of viewings added (unaired episodes are
        skipped); otherwise the number of the user's events deleted.
    """
    title = season.title
    if watched:
        return mark_episodes(user, title, season.episodes.all(), now=now, today=today)
    with transaction.atomic():
        entry = _lock_existing_entry(user, title)
        deleted, _ = (
            WatchEvent.objects.for_user(user).filter(episode__season=season).delete()
        )
        if entry:
            _settle(user, entry, title)
        return deleted


def set_title_watched(
    user,
    title: Title,
    watched: bool,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> int:
    """Mark every season of a title, extras included, watched or unwatched.

    A movie is delegated to ``set_movie_watched``.

    Args:
        user: The viewer.
        title: The title.
        watched: The wanted state.
        now: The time of the viewings; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Returns:
        What ``set_season_watched`` would return summed over the seasons; for a
        movie 1 when a viewing was added or deleted, else 0.

    Raises:
        NotAired: If the title is a movie that has not been released and
            ``watched`` is true.
    """
    now = now or timezone.now()
    today = today or timezone.localdate()
    if title.kind == Title.Kind.MOVIE:
        return _set_movie_watched(user, title, watched, False, now, today)
    if watched:
        episodes = Episode.objects.filter(season__title=title).order_by(
            'season__number', 'number'
        )
        return mark_episodes(user, title, episodes, now=now, today=today)
    with transaction.atomic():
        entry = _lock_existing_entry(user, title)
        deleted, _ = (
            WatchEvent.objects.for_user(user)
            .filter(title=title, episode__isnull=False)
            .delete()
        )
        if entry:
            _settle(user, entry, title)
        return deleted


def _set_movie_watched(
    user, title: Title, watched: bool, again: bool, now: datetime, today: date
) -> int:
    """Implement ``set_movie_watched``; return 1 when an event changed, else 0."""
    if not watched:
        with transaction.atomic():
            _lock_existing_entry(user, title)
            return int(_delete_viewings(user, title, None) > 0)
    if title.release_date is None or title.release_date > today:
        raise NotAired(title.pk)
    with transaction.atomic():
        entry, created = _lock_entry(user, title)
        seen = (
            WatchEvent.objects.for_user(user)
            .filter(title=title, episode__isnull=True)
            .exists()
        )
        if not again and seen:
            _discard_unused(user, entry, created)
            return 0
        WatchEvent.objects.create(user=user, title=title, watched_at=now)
        if entry.status != Status.COMPLETED:
            entry.status = Status.COMPLETED
            entry.save(update_fields=['status', 'updated_at'])
        return 1


def set_movie_watched(
    user,
    title: Title,
    watched: bool,
    *,
    again: bool = False,
    now: datetime | None = None,
    today: date | None = None,
) -> None:
    """Mark a movie watched or unwatched.

    Watching records a viewing and sets the entry to Completed, creating it if
    needed. When there is a viewing already and ``again`` is not set, nothing
    changes, entry included. Unwatching deletes every viewing and leaves the
    status alone, so repeating it changes nothing.

    Args:
        user: The viewer.
        title: The movie.
        watched: The wanted state.
        again: Record one more viewing of an already watched movie.
        now: The time of the viewing; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Raises:
        NotAired: If the movie has no release date or it is after ``today``,
            and ``watched`` is true.
    """
    _set_movie_watched(
        user,
        title,
        watched,
        again,
        now or timezone.now(),
        today or timezone.localdate(),
    )


def mark_next(
    user,
    title: Title,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> Episode | None:
    """Mark the next main episode as watched when it has aired.

    The next episode is the first unwatched main episode, the one the UI shows,
    whether or not it has aired.

    Args:
        user: The viewer.
        title: The series.
        now: The time of the viewing; defaults to ``timezone.now()``.
        today: The current date; defaults to ``timezone.localdate()``.

    Returns:
        The episode marked, or None when there is no next episode or it has not
        aired (nothing is written then).
    """
    now = now or timezone.now()
    today = today or timezone.localdate()
    with transaction.atomic():
        entry, created = _lock_entry(user, title)
        episode = next_episode(user, title)
        if episode is None or not is_aired(episode, today, title):
            _discard_unused(user, entry, created)
            return None
        _add_viewings(user, title, [episode], now)
        _after_watching(user, entry, title)
        return episode
