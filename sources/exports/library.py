"""Read the library of a user for an export, in a constant number of queries."""

from dataclasses import dataclass, field

from accounts.models import User
from catalog.models import Episode, ExternalId, Season
from providers.models import AnimeMapping
from tracking.models import LibraryEntry, WatchEvent


@dataclass
class Item:
    """One library entry with what an export needs of its title.

    Attributes:
        entry: The entry, with its title loaded.
        external_ids: The first id of each provider (``{provider: id}``).
        viewings: The user's events of the title, oldest first, each with its
            episode and the episode's season loaded.
    """

    entry: LibraryEntry
    external_ids: dict[str, str] = field(default_factory=dict)
    viewings: list[WatchEvent] = field(default_factory=list)


def tmdb_numbers(episode: Episode) -> tuple[int, int]:
    """Return ``(season, episode)`` as TMDB numbers them, else as the catalog does.

    The importer finds an episode by its TMDB pair, and by the catalog pair only
    when the episode has no TMDB numbers, so the pair is never mixed.
    """
    if (
        episode.tmdb_season_number is not None
        and episode.tmdb_episode_number is not None
    ):
        return episode.tmdb_season_number, episode.tmdb_episode_number
    return episode.season.number, episode.number


def load(user: User) -> list[Item]:
    """Return the library of ``user``, oldest entry first, with ids and viewings.

    The cost is three queries however many viewings there are. Events of titles
    that are not in the library are left out.

    Args:
        user: The owner of the library.

    Returns:
        One item per library entry.
    """
    entries = LibraryEntry.objects.for_user(user)
    items = {
        entry.title_id: Item(entry)
        for entry in entries.select_related('title').order_by('added_at', 'pk')
    }
    for external in ExternalId.objects.filter(
        title__in=entries.values('title')
    ).order_by('pk'):
        items[external.title_id].external_ids.setdefault(
            external.provider, external.external_id
        )
    events = (
        WatchEvent.objects.for_user(user)
        .select_related('episode__season')
        .order_by('watched_at', 'pk')
    )
    for event in events:
        if event.title_id in items:
            items[event.title_id].viewings.append(event)
    return list(items.values())


def episodes_of(user: User, kind: str) -> dict[int, list[Episode]]:
    """Return every episode of the library titles of ``kind``, by title id.

    Args:
        user: The owner of the library.
        kind: A ``Title.Kind`` value.

    Returns:
        Episodes with their seasons loaded, in watching order.
    """
    titles = LibraryEntry.objects.for_user(user).filter(title__kind=kind)
    found: dict[int, list[Episode]] = {}
    for episode in (
        Episode.objects.filter(season__title__in=titles.values('title'))
        .select_related('season')
        .order_by('season__number', 'number')
    ):
        found.setdefault(episode.season.title_id, []).append(episode)
    return found


def anime_seasons(user: User) -> dict[int, list[tuple[Season, int | None]]]:
    """Return the AniList-linked seasons of the anime in the library with MAL ids.

    Args:
        user: The owner of the library.

    Returns:
        ``{title id: [(season, MAL id or None), ...]}``, seasons in order.
    """
    titles = LibraryEntry.objects.for_user(user).filter(title__kind='anime')
    seasons = Season.objects.filter(
        title__in=titles.values('title'), anilist_id__isnull=False
    ).order_by('number')
    mal = dict(
        AnimeMapping.objects.filter(
            anilist_id__in=seasons.values('anilist_id'), mal_id__isnull=False
        ).values_list('anilist_id', 'mal_id')
    )
    found: dict[int, list[tuple[Season, int | None]]] = {}
    for season in seasons:
        found.setdefault(season.title_id, []).append(
            (season, mal.get(season.anilist_id))
        )
    return found
