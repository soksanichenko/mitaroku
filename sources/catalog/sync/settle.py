"""The status of every user's entry of a series, settled after a catalog sync."""

from datetime import datetime

from catalog.models import Title
from django.db.models import Count
from django.utils import timezone
from tracking.models import LibraryEntry, WatchEvent
from tracking.queries import main_episodes
from tracking.services import settled_status

Status = LibraryEntry.Status


def settle_title(title: Title, now: datetime | None = None) -> int:
    """Re-apply the automatic status to every user's entry of a series.

    Run after a catalog sync, which may have added or removed episodes. A system
    job spanning all users, so it does not use ``for_user``; its number of
    queries does not depend on the number of users.

    Args:
        title: The synced title; a movie is skipped.
        now: The moment to stamp on the changed entries; defaults to the clock.

    Returns:
        The number of entries changed.
    """
    if title.kind == Title.Kind.MOVIE:
        return 0
    now = now or timezone.now()
    main = main_episodes(title)
    total = main.count()
    watched = dict(
        WatchEvent.objects.filter(title=title, episode__in=main.values('pk'))
        .values_list('user_id')
        .annotate(count=Count('episode', distinct=True))
    )
    complete: list[int] = []
    reopen: list[int] = []
    entries = LibraryEntry.objects.filter(
        title=title, status__in=(Status.WATCHING, Status.COMPLETED)
    ).values_list('pk', 'status', 'user_id')
    for pk, status, user_id in entries:
        target = settled_status(status, watched.get(user_id, 0), total)
        if target != status:
            (complete if target == Status.COMPLETED else reopen).append(pk)
    # The status in the filter keeps a user's own change, made meanwhile, intact.
    LibraryEntry.objects.filter(pk__in=complete, status=Status.WATCHING).update(
        status=Status.COMPLETED, updated_at=now
    )
    LibraryEntry.objects.filter(pk__in=reopen, status=Status.COMPLETED).update(
        status=Status.WATCHING, updated_at=now
    )
    return len(complete) + len(reopen)
