"""Entry plans: what each source id of an import file contributes."""

import logging
from dataclasses import dataclass, field
from typing import NamedTuple

from tracking.models import LibraryEntry
from tracking.services import MAX_NOTE_LENGTH

from .records import Moment, Row

logger = logging.getLogger(__name__)

NOTE_LIMIT = MAX_NOTE_LENGTH

# Entry kind of each file row kind; episodes and seasons belong to their show.
KINDS = {
    'movie': 'movie',
    'tv': 'tv',
    'season': 'tv',
    'episode': 'tv',
    'anime': 'anime',
}
# Provider of each (kind, source) pair that can be looked up by id.
PROVIDERS = {
    ('movie', 'tmdb'): 'tmdb_movie',
    ('tv', 'tmdb'): 'tmdb_tv',
    ('anime', 'mal'): 'mal',
}


class Key(NamedTuple):
    """Identity of a source title.

    Attributes:
        provider: ``tmdb_movie``, ``tmdb_tv``, ``mal``, or ``''`` for a row with
            no usable id.
        external_id: Id at the provider; the title when ``provider`` is empty.
    """

    provider: str
    external_id: str

    def __str__(self) -> str:
        return f'{self.provider}:{self.external_id}'


@dataclass(frozen=True)
class EpisodeViewing:
    """One watched episode.

    ``show`` is the TMDB show id the numbers belong to, ``''`` when the plan has
    none: one catalog title can hold episodes of several TMDB shows.
    """

    season: int
    episode: int
    when: Moment
    show: str = ''


@dataclass
class AnimePart:
    """One MAL entry: how many episodes were watched and when."""

    mal_id: str
    progress: int
    when: Moment | None


@dataclass(frozen=True)
class SeasonMark:
    """A Completed season whose episodes have no rows in the file.

    ``show`` is the TMDB show id the season belongs to, ``''`` when unknown.
    """

    season: int
    when: Moment
    show: str = ''


@dataclass
class EntryPlan:
    """Everything one source id contributes to the library.

    Attributes:
        key: Identity of the title.
        kind: ``movie``, ``tv`` or ``anime``.
        name: Title as written in the file (of the first row).
        status: A ``LibraryEntry.Status`` value.
        score: Whole score from 0 to 10; 0 is unrated.
        note: Note, at most ``NOTE_LIMIT`` characters.
        movie_viewings: Moments the movie was watched.
        placeholder_viewings: Moments that only stand for a viewing the file does
            not date (a Completed movie with no date: the moment it was added to
            the source tracker). Written only for a title with no viewing.
        episode_viewings: Watched episodes of a show.
        season_marks: Completed seasons known only as a whole.
        anime_parts: MAL entries of an anime.
        flags: Anything lossy that happened: ``bad_date``, ``note_cut`` or
            ``bad_episode_row``.

    Later steps that key anything by plan (the resolve map, the report) must use
    ``ref``, never ``str(key)``: title keys of different kinds share one string.
    """

    key: Key
    kind: str
    name: str
    status: str
    score: int
    note: str
    movie_viewings: list[Moment] = field(default_factory=list)
    placeholder_viewings: list[Moment] = field(default_factory=list)
    episode_viewings: list[EpisodeViewing] = field(default_factory=list)
    season_marks: list[SeasonMark] = field(default_factory=list)
    anime_parts: list[AnimePart] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)

    @property
    def ref(self) -> str:
        """Identity of the plan that is unique within a file and stable.

        ``str(key)`` for a plan with a provider id (``tmdb_movie:603``); otherwise
        the kind and title behind a ``title/`` prefix, which no provider key has.
        """
        if self.key.provider:
            return str(self.key)
        return f'title/{self.kind}:{self.key.external_id}'


def _key_of(row: Row, kind: str) -> Key:
    """Key of a row: its provider id, or its title when the id is unusable."""
    provider = PROVIDERS.get((kind, row.source))
    if provider and row.media_id.isascii() and row.media_id.isdigit():
        return Key(provider, row.media_id)
    return Key('', row.title)


def _append_new[T](items: list[T], seen: set[T], item: T) -> None:
    """Append ``item`` to ``items`` unless ``seen`` has it; ``seen`` tracks ``items``.

    A set, not a scan of the list: a show can have tens of thousands of rows.
    """
    if item not in seen:
        seen.add(item)
        items.append(item)


def _record(rows: list[Row]) -> tuple[str, int, str]:
    """Merge the title-level rows of a group into one status, score and note.

    The status is the first non-empty one, rows without an ``end`` (the entry
    rows) first; the score is the largest; notes are joined by a blank line
    without repeats.
    """
    entry_rows_first = sorted(rows, key=lambda row: row.end is not None)
    status = next((row.status for row in entry_rows_first if row.status), '')
    notes: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if row.note.strip():
            _append_new(notes, seen, row.note.strip())
    return status, max((row.score for row in rows), default=0), '\n\n'.join(notes)


def _plan_movie(plan: EntryPlan, rows: list[Row]) -> None:
    """Fill the viewings of a movie: each dated row is one."""
    seen: set[Moment] = set()
    for row in rows:
        if row.end is not None:
            # A date and a datetime on the same day differ on purpose: they are
            # different moments (a day without a time vs an exact time).
            _append_new(plan.movie_viewings, seen, row.end)
    if plan.movie_viewings or plan.status != LibraryEntry.Status.COMPLETED:
        return
    imported = next((row.imported_at for row in rows if row.imported_at), None)
    if imported is None:
        plan.flags.add('bad_date')
    else:
        # Whether it is written, and so reported as import-dated, is decided when
        # the title is written: the user may have real viewings of it already.
        plan.placeholder_viewings.append(imported)


def _plan_tv(plan: EntryPlan, rows: list[Row]) -> None:
    """Fill the episodes and seasons of a show."""
    # The key is all ASCII digits; "01396" is the show 1396, as ``resolve`` reads it.
    show = str(int(plan.key.external_id)) if plan.key.provider == 'tmdb_tv' else ''
    watched: set[EpisodeViewing] = set()
    marked: set[SeasonMark] = set()
    seasons_with_episodes = {row.season for row in rows if row.media_type == 'episode'}
    for row in rows:
        if row.media_type == 'episode':
            if row.season is None or row.episode is None:
                plan.flags.add('bad_episode_row')
            elif row.end is None:
                plan.flags.add('bad_date')
            else:
                _append_new(
                    plan.episode_viewings,
                    watched,
                    EpisodeViewing(row.season, row.episode, row.end, show),
                )
        elif (
            row.media_type == 'season'
            and row.status == LibraryEntry.Status.COMPLETED
            and row.season is not None
            and row.season not in seasons_with_episodes
        ):
            if row.end is None:
                plan.flags.add('bad_date')
            else:
                _append_new(
                    plan.season_marks, marked, SeasonMark(row.season, row.end, show)
                )


def _plan_anime(plan: EntryPlan, rows: list[Row]) -> None:
    """Fill the MAL entries of an anime: one part per row."""
    for row in rows:
        plan.anime_parts.append(
            AnimePart(row.media_id, row.progress, row.end or row.imported_at)
        )


def build_entries(rows: list[Row]) -> list[EntryPlan]:
    """Group rows by source id and work out what each contributes.

    Args:
        rows: Tracked rows of a parsed file, in file order.

    Returns:
        One plan per source id, in order of first appearance. A row with no
        usable id is keyed by its title, with an empty provider.
    """
    groups: dict[tuple[str, Key], list[Row]] = {}
    for row in rows:
        kind = KINDS[row.media_type]
        groups.setdefault((kind, _key_of(row, kind)), []).append(row)

    plans = []
    for (kind, key), group in groups.items():
        # A show's own record is its ``tv`` rows; seasons and episodes only add
        # viewings. Without a ``tv`` row the show is simply being watched.
        record_rows = [row for row in group if row.media_type == 'tv'] or (
            [] if kind == 'tv' else group
        )
        status, score, note = _record(record_rows)
        plan = EntryPlan(
            key=key,
            kind=kind,
            name=group[0].title,
            status=status or (LibraryEntry.Status.WATCHING if kind == 'tv' else ''),
            score=score,
            note=note,
        )
        if len(plan.note) > NOTE_LIMIT:
            plan.note = plan.note[:NOTE_LIMIT]
            plan.flags.add('note_cut')
        if any(row.bad_date for row in group):
            plan.flags.add('bad_date')
        {'movie': _plan_movie, 'tv': _plan_tv, 'anime': _plan_anime}[kind](plan, group)
        plans.append(plan)
    logger.info('Planned %s entries from %s rows', len(plans), len(rows))
    return plans
