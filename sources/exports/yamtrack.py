"""The Yamtrack CSV export: a file that Yamtrack and our own import can read.

Rows come in the order Yamtrack writes them: anime, tv, season, episode, movie.
Every cell passes ``csv_safe.escape`` before it is quoted, and every cell is
quoted. What the format cannot carry is listed in ``exports.LOSSES``.
"""

import csv
import io
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import chain

from accounts.models import User
from catalog.models import Episode, Season
from django.utils import timezone
from notifications.moments import user_zone
from tracking.models import LibraryEntry, WatchEvent
from tracking.queries import has_aired

from .csv_safe import escape
from .library import Item, anime_seasons, episodes_of, load, tmdb_numbers

logger = logging.getLogger(__name__)

# The order of the columns of a real Yamtrack export.
COLUMNS = [
    'media_id',
    'source',
    'media_type',
    'title',
    'image',
    'season_number',
    'episode_number',
    'score',
    'progress',
    'status',
    'start_date',
    'end_date',
    'notes',
    'created_at',
    'progressed_at',
]
STATUSES = {
    LibraryEntry.Status.COMPLETED: 'Completed',
    LibraryEntry.Status.WATCHING: 'In progress',
    LibraryEntry.Status.PLANNED: 'Planning',
    LibraryEntry.Status.DROPPED: 'Dropped',
}


def _cells(**values: str | int) -> list[str]:
    """Return one row: the given cells in column order, escaped, the rest empty."""
    return [escape(str(values.get(column, ''))) for column in COLUMNS]


def _iso(moment: datetime) -> str:
    """Return ``moment`` as ISO 8601 in UTC (``+00:00``), keeping its fraction."""
    return moment.astimezone(UTC).isoformat()


def _entry_cells(item: Item) -> dict[str, str]:
    """Return the cells every row of an entry shares: title, status, score, note."""
    entry = item.entry
    return {
        'title': entry.title.original_title,
        'status': STATUSES[entry.status],
        'score': f'{entry.score}.0' if entry.score else '',
        'notes': entry.note,
        'created_at': _iso(entry.added_at),
    }


class _Rows:
    """The rows of the file, in the lists of the kinds they belong to."""

    def __init__(self, user: User, now: datetime) -> None:
        self.now = now
        self.today = now.astimezone(user_zone(user.profile.timezone)).date()
        self.anime: list[list[str]] = []
        self.tv: list[list[str]] = []
        self.seasons: list[list[str]] = []
        self.episodes: list[list[str]] = []
        self.movies: list[list[str]] = []
        episodes = episodes_of(user, 'tv')
        seasons = anime_seasons(user)
        for item in load(user):
            kind = item.entry.title.kind
            if kind == 'movie':
                self._movie(item)
            elif kind == 'tv':
                self._tv(item, episodes.get(item.entry.title_id, []))
            elif kind == 'anime':
                self._anime(item, seasons.get(item.entry.title_id, []))

    def __iter__(self) -> Iterator[list[str]]:
        return chain(self.anime, self.tv, self.seasons, self.episodes, self.movies)

    def _movie(self, item: Item) -> None:
        """Write the entry row of a movie and a dated row for each viewing."""
        tmdb = item.external_ids.get('tmdb_movie')
        if tmdb is None:
            logger.warning(
                'Movie title %s has no TMDB id: not exported', item.entry.title_id
            )
            return
        base = {'media_id': tmdb, 'source': 'tmdb', 'media_type': 'movie'}
        views = [event for event in item.viewings if event.episode_id is None]
        self.movies.append(
            _cells(**base, **_entry_cells(item), progress=1 if views else 0)
        )
        for event in views:
            self.movies.append(
                _cells(
                    **base,
                    title=item.entry.title.original_title,
                    progress=0,
                    end_date=_iso(event.watched_at),
                )
            )

    def _aired(self, episode: Episode, status: str) -> bool:
        """Return whether ``episode`` has aired; its season must be loaded."""
        return has_aired(
            episode.air_date, episode.season.start_date, status, self.today
        )

    def _tv(self, item: Item, episodes: list[Episode]) -> None:
        """Write the rows of a show: the show, its seasons with viewings, episodes."""
        tmdb = item.external_ids.get('tmdb_tv')
        if tmdb is None:
            logger.warning(
                'Show title %s has no TMDB id: not exported', item.entry.title_id
            )
            return
        title = item.entry.title
        base = {'media_id': tmdb, 'source': 'tmdb'}
        name = title.original_title
        views = [event for event in item.viewings if event.episode_id is not None]
        main = {e.episode_id for e in views if not e.episode.season.is_extra}
        self.tv.append(
            _cells(**base, **_entry_cells(item), media_type='tv', progress=len(main))
        )
        # Viewings of episodes that have not aired would be refused by the import.
        exported = [e for e in views if self._aired(e.episode, title.status)]
        by_season: dict[int, list[WatchEvent]] = {}
        for event in exported:
            by_season.setdefault(tmdb_numbers(event.episode)[0], []).append(event)
        for number, events in sorted(by_season.items()):
            seen = {event.episode_id for event in events}
            aired = {
                e.pk
                for e in episodes
                if tmdb_numbers(e)[0] == number and self._aired(e, title.status)
            }
            self.seasons.append(
                _cells(
                    **base,
                    title=name,
                    media_type='season',
                    season_number=number,
                    status='Completed' if aired <= seen else 'In progress',
                    progress=len(seen),
                    end_date=_iso(max(event.watched_at for event in events)),
                )
            )
        for event in exported:
            season, number = tmdb_numbers(event.episode)
            self.episodes.append(
                _cells(
                    **base,
                    title=name,
                    media_type='episode',
                    season_number=season,
                    episode_number=number,
                    end_date=_iso(event.watched_at),
                )
            )

    def _anime(self, item: Item, seasons: list[tuple[Season, int | None]]) -> None:
        """Write a row for each season with viewings that has a MAL id.

        An anime with no such season still keeps its entry, as one row for its
        first season with a MAL id and no progress; one with no MAL id at all is
        not exported.
        """
        mapped = [(season, mal) for season, mal in seasons if mal is not None]
        if not mapped:
            logger.warning(
                'Anime title %s has no MAL id: not exported', item.entry.title_id
            )
            return
        shared = _entry_cells(item)
        wrote = False
        for season, mal in mapped:
            events = [
                e
                for e in item.viewings
                if e.episode and e.episode.season_id == season.pk
            ]
            if not events:
                continue
            wrote = True
            self.anime.append(
                _cells(
                    **shared,
                    media_id=mal,
                    source='mal',
                    media_type='anime',
                    progress=len({event.episode_id for event in events}),
                    end_date=_iso(max(event.watched_at for event in events)),
                )
            )
        if not wrote:
            # With no end date the import reads the moment the title was added.
            self.anime.append(
                _cells(
                    **shared,
                    media_id=mapped[0][1],
                    source='mal',
                    media_type='anime',
                    progress=0,
                    progressed_at=shared['created_at'],
                )
            )


def rows(user: User, now: datetime | None = None) -> Iterator[list[str]]:
    """Return the rows of the Yamtrack export of ``user``, header first.

    The library is read before the first row is returned, in a number of queries
    that does not depend on how many viewings there are.

    Args:
        user: The owner of the library.
        now: The moment of the export; the current time by default.

    Returns:
        Lists of cells in ``COLUMNS`` order, already passed through ``escape``.
    """
    return chain([COLUMNS], _Rows(user, now or timezone.now()))


def lines(user: User, now: datetime | None = None) -> Iterator[str]:
    """Return the export as CSV text, one quoted row at a time, for streaming.

    Args:
        user: The owner of the library.
        now: The moment of the export; the current time by default.
    """
    return _encode(rows(user, now))


def _encode(source: Iterator[list[str]]) -> Iterator[str]:
    """Yield each row of ``source`` as a line of CSV with every cell quoted."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL, lineterminator='\n')
    for cells in source:
        writer.writerow(cells)
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()


def dumps(user: User, now: datetime | None = None) -> str:
    """Return the whole export of ``user`` as CSV text.

    Args:
        user: The owner of the library.
        now: The moment of the export; the current time by default.
    """
    return ''.join(lines(user, now))
